"""
Talking to ESGF through esmporium: searching, and looking up what a solve asks for

Everything here is esmporium plumbing, wired the way a long unattended run needs it.
Where esmporium needs a fix, the workaround is marked `WORKAROUND(esmporium-N)`, N
being the item in `docs/esmporium-fixes.md`; when the fix lands, bump the pin and
delete the workaround.

Adapted from CMIP-Output-Tracking's `scripts/download-use-cases.py` (branch
`use-case-download`), written against the same esmporium commit.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field

import httpx
from esmporium.db import (
    aggregate_host_health,
    build_header_facts_provider,
    build_parent_searcher_with_file_access,
    build_result_processor_with_file_access,
    find_parents_by_id,
    record_search_api_calls,
)
from esmporium.db.search_health import build_health_selector
from esmporium.headers.sources import ReadBudget
from esmporium.requirements import (
    CLOSEST_FIRST,
    FIXED_FIRST,
    NEWEST_VERSION,
    Requirement,
    SameModelGrid,
)
from esmporium.search import search, search_single_project
from sqlalchemy import Engine
from sqlmodel import Session

from local.ranking import LowestVariantFirst
from local.use_cases import CONTROL

logger = logging.getLogger(__name__)

TIMEOUT = 120.0
"""Seconds to wait for any one node, search or data"""

DEAD_AFTER_CALLS = 3
"""An index which has failed this many calls, and never answered, is skipped"""

HEADER_BUDGET = ReadBudget(max_requests=128, max_bytes=8 * 1024 * 1024)
"""
WORKAROUND(esmporium-6): esmporium's default is 8 requests / 1 MiB

A netCDF-4 file written a step at a time spreads its metadata through the file:
measured 2026-12-18, a 449 MB CMIP6 piControl file needed 64-128 requests. Only a
file which needs them spends them.
"""

AUX_LINKER = SameModelGrid(
    rank=(*CLOSEST_FIRST, *FIXED_FIRST, *NEWEST_VERSION, LowestVariantFirst())
)
"""
WORKAROUND(esmporium-5): `SameModelGrid()` ranks nothing by default

So a model publishing `areacella` for every experiment ties and links none. Closest
run first, fixed fields before time-varying, then the newest version, then (ours)
the lowest variant, so candidates from several other variants of one model grid do
not tie (see `LowestVariantFirst`).
"""

SEARCH_WRITE_LOCK = threading.Lock()
"""
WORKAROUND(esmporium-14): one search thread at a time writes its results

The file-access processor holds SQLite's write lock (`BEGIN IMMEDIATE`) from storing
a page of results until it has fetched every file list for that page over HTTP,
which for a large page takes minutes. Searches run in parallel threads, so the others
waited on that lock until SQLite gave up: both full searches of 2026-12-21 died with
"database is locked". Waiting on this lock instead never times out; the searches
themselves still run in parallel.
"""

PARENT_CHUNK = 50
"""Versions per parent walk, so one failure costs at most this many retries"""


@contextmanager
def http_client() -> Iterator[httpx.Client]:
    """Open one HTTP client, with the same patience for every node"""
    with httpx.Client(follow_redirects=True, timeout=TIMEOUT) as client:
        yield client


class DeferredSearchHealth:
    """
    Search API call records, held until no write transaction is open

    WORKAROUND(esmporium-1): the file-access processor calls the observer inside its
    own write transaction, and `record_search_api_calls` opens a second session to
    write, which waits on the first until SQLite gives up ("database is locked"). So
    calls are held here and written by [flush][(c).flush] once the work holding the
    lock has committed. Nothing is lost; the records just land later.
    """

    def __init__(self, engine: Engine) -> None:
        self._write = record_search_api_calls(engine)
        self._pending: list = []
        self._lock = threading.Lock()

    def __call__(self, call) -> None:
        """Hold one call record"""
        with self._lock:
            self._pending.append(call)

    def flush(self) -> None:
        """Write every held call record"""
        with self._lock:
            pending, self._pending = self._pending, []
        for call in pending:
            self._write(call)


ESGF_NG_HOSTS = frozenset({"search.east.esgf.io", "search.west.esgf.io"})
"""The ESGF-NG (STAC) indexes, the only ones which hold CMIP7"""


def _cmip7_only(canonical) -> bool:
    """Whether a query asks for CMIP7 and nothing else"""
    projects = tuple(getattr(canonical, "project", ()) or ())
    return bool(projects) and set(projects) == {"CMIP7"}


def search_selector(engine: Engine):
    """
    Get esmporium's health selector, minus the indexes which have never answered

    WORKAROUND(esmporium-12): CMIP7 queries go to the ESGF-NG indexes only. NCI's
    Solr index is in esmporium's CMIP7 pool and answers CMIP7 queries fast and
    empty, so it ranks first, and a parent search took its empty answer as "not on
    ESGF" (fixed upstream on esmporium branch cmip7-stac-only-19f).

    WORKAROUND(esmporium-9): the health selector orders indexes by response time but
    still asks every one. An index which has failed at least `DEAD_AFTER_CALLS` calls
    and answered none is left out (2026-12-21: CEDA's Solr index answers 404, DKRZ's
    times out). Built fresh for each run, so an index which recovers is asked again.
    """
    health = aggregate_host_health(engine)
    dead = {
        host
        for host, each in health.items()
        if each.n_success == 0 and each.n_calls >= DEAD_AFTER_CALLS
    }
    if dead:
        logger.info(
            "skipping search indexes that have never answered: %s", sorted(dead)
        )
    ranked = build_health_selector(engine)

    def select(canonical, attempt: int):
        alive = 0
        underlying = 0
        while (facade := ranked(canonical, underlying)) is not None:
            underlying += 1
            if facade.search_api.host in dead:
                continue
            if _cmip7_only(canonical) and facade.search_api.host not in ESGF_NG_HOSTS:
                continue
            if alive == attempt:
                return facade
            alive += 1
        return None

    return select


@dataclass
class SearchReport:
    """What searching one requirement found, and whether every search answered"""

    requirement: str
    """The requirement's name"""

    n_searches: int = 0
    """How many searches (one per leaf and project) were made"""

    n_records: int = 0
    """How many dataset records came back, over every search"""

    unanswered: list[str] = field(default_factory=list)
    """The searches no index answered, as `project: roles`"""

    @property
    def complete(self) -> bool:
        """Whether every search was answered"""
        return not self.unanswered


def search_requirement(  # noqa: PLR0913
    engine: Engine,
    requirement: Requirement,
    *,
    client: httpx.Client,
    observer: DeferredSearchHealth,
    every_index: bool = True,
    max_workers: int = 4,
) -> SearchReport:
    """
    Search for every leaf of a requirement, saving the datasets *with their files*

    Parameters
    ----------
    engine
        The database

    requirement
        What to search for

    client
        The HTTP client

    observer
        Where API calls are recorded

    every_index
        Ask every index rather than stopping at the first to answer. Slower, and
        what we want: indexes hold different replicas.

    max_workers
        Searches run at once

    Returns
    -------
    :
        What was found, and which searches went unanswered
    """

    @contextmanager
    def save_with_files():
        with Session(engine) as session:
            inner = build_result_processor_with_file_access(
                session, client=client, api_call_observer=observer
            )

            def processor(facade, parsed_documents) -> None:
                with SEARCH_WRITE_LOCK:
                    inner(facade, parsed_documents)  # commits
                    observer.flush()

            yield processor

    outcomes = search(
        requirement,
        search_selector(engine),
        stop_at_first_result=not every_index,
        client=client,
        api_call_observer=observer,
        processor_factory=save_with_files,
        max_workers=max_workers,
        warn_on_pagination=False,
    )
    observer.flush()

    report = SearchReport(requirement=requirement.name)
    for outcome in outcomes:
        report.n_searches += 1
        report.n_records += sum(
            len(docs) for docs in outcome.outcome.parsed_docs.values()
        )
        if not outcome.answered:
            report.unanswered.append(f"{outcome.project}: {', '.join(outcome.roles)}")

    return report


def aux_searcher(selector, client: httpx.Client, observer: DeferredSearchHealth):
    """
    Get a searcher for aux datasets which saves them *with their files*

    WORKAROUND(esmporium-4): `find_aux_by_id`'s default searcher saves the datasets
    only, so linked cell areas would plan zero files to download.
    """

    def searcher(session: Session, query) -> None:
        search_single_project(
            query,
            selector,
            client=client,
            api_call_observer=observer,
            processor=build_result_processor_with_file_access(
                session, client=client, api_call_observer=observer
            ),
            warn_on_pagination=False,
        )

    return searcher


def walk_parents(  # noqa: PLR0913
    engine: Engine,
    ids: Sequence[int],
    *,
    client: httpx.Client,
    observer: DeferredSearchHealth,
    selector,
    header_selector,
) -> dict[int, str]:
    """
    Walk back to the control from each of `ids`, setting aside those whose walk fails

    WORKAROUND(esmporium-3): esmporium's walk is all or nothing, so one version whose
    header no node serves fails the lot. So walk in chunks, and walk a failed chunk
    one version at a time.

    Returns
    -------
    :
        The ids whose walk failed on their own, with why
    """
    failed: dict[int, str] = {}

    def one_walk(chunk: Sequence[int]) -> None:
        with Session(engine) as session:
            walk = find_parents_by_id(
                session,
                chunk,
                until_experiment=CONTROL,
                # CONTROL is an alias across eras: CMIP7 has no `esmControl` and
                # CMIP5 no `esm-piControl`, and checking that every name exists
                # refuses the whole walk (found 2026-12-21, 320 CMIP7 scenarios).
                check_until_exists=False,
                selector=selector,
                client=client,
                api_call_observer=observer,
                searcher=build_parent_searcher_with_file_access(
                    selector=selector, client=client, api_call_observer=observer
                ),
                facts_provider=build_header_facts_provider(
                    client=client, selector=header_selector, budget=HEADER_BUDGET
                ),
            )
            session.commit()
        observer.flush()
        logger.info(
            "  %d version(s): linked=%d ambiguous=%d variable_gaps=%d",
            len(chunk),
            len(walk.linked),
            len(walk.ambiguous),
            len(walk.variable_gaps),
        )

    def guarded(chunk: Sequence[int], on_fail: Callable[[Exception], None]) -> None:
        try:
            one_walk(chunk)
        except Exception as error:
            observer.flush()
            on_fail(error)

    for start in range(0, len(ids), PARENT_CHUNK):
        chunk = list(ids[start : start + PARENT_CHUNK])
        chunk_failed: list[Exception] = []
        guarded(chunk, chunk_failed.append)
        if not chunk_failed:
            continue
        if len(chunk) > 1:
            logger.warning(
                "  a walk of %d version(s) failed (%s), walking them one by one",
                len(chunk),
                type(chunk_failed[0]).__name__,
            )
        for each in chunk:
            guarded(
                [each],
                lambda error, each=each: failed.__setitem__(
                    each, f"{type(error).__name__}: {error}"
                ),
            )

    for version_id, why in failed.items():
        logger.warning("  parents of version %d not found: %s", version_id, why[:300])

    return failed
