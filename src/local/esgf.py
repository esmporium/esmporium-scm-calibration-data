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
from esmporium.search import search
from sqlalchemy import Engine
from sqlmodel import Session

from local.ranking import LowestVariantFirst
from local.use_cases import CONTROL

logger = logging.getLogger(__name__)

TIMEOUT = 120.0
"""Seconds to wait for any one node, search or data"""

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
esmporium's default ranking (closest run first, fixed fields before time-varying,
then the newest version), then ours: the lowest variant, so candidates from several
other variants of one model grid do not tie (see `LowestVariantFirst`).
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

    WORKAROUND(esmporium-14, the lookups' half): `find_parents_by_id`,
    `find_aux_by_id` and `enrich_by_id` still search while the caller's session
    holds the write lock, and `record_search_api_calls` opens a second session to
    write, which would wait on the first until SQLite gives up. So calls are held
    here and written by [flush][(c).flush] once the work holding the lock has
    committed. Nothing is lost; the records just land later. (The search's own
    processor no longer holds the lock while it makes requests, as of 1657d9d.)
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


def search_selector(engine: Engine):
    """
    Get esmporium's health selector: fastest index first, failing ones skipped

    It leaves out an index which has failed repeatedly with no success lately, and
    sends CMIP7 queries to the ESGF-NG indexes only. Built fresh for each round, so
    what the last round learnt orders this one.
    """
    return build_health_selector(engine)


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

    esmporium now sets aside a version whose header no node serves (`without_facts`),
    but anything else that goes wrong (a search index failing mid-walk, say) still
    fails the whole walk. So walk in chunks, and walk a failed chunk one version at
    a time: costs nothing when no walk fails.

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
