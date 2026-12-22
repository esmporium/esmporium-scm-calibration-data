"""
The download worker, and the retry policy that decides when a person must look

The worker downloads what the latest recorded run chose: every dataset version of
every satisfied group (parents and aux included). It reads that from the database
and never talks to the search job, which is what decouples the two: the search
records, the worker fetches, either can run without the other.

esmporium keeps one `Download` row per file (QUEUED, RUNNING, DONE, FAILED,
GIVEN_UP). On top of that, a file which fails gets a
[DownloadRetry][local.downloading.DownloadRetry] row here, which is the policy:

```text
     search finds it
           |
           v
   +---> QUEUED ---- worker picks it up ---> RUNNING
   |       ^                                   |
   |       | wait over         +---------------+----------------+
   |       |                   v               v                v
   |   RETRY_WAIT <-- temporary failure      DONE      permanent failure
   |       |          (timeout, 403/429/503,           (404 on every mirror, 401,
   |       |           5xx, cut-off transfer)           size mismatch)
   |       | still failing after ATTENTION_AFTER_ROUNDS     |
   |       | tries over >= ATTENTION_AFTER_DAYS             |
   |       v                                                v
   |   NEEDS_ATTENTION <------------------------------------+
   |       |
   +-------+-- the search finds different routes (a new mirror or version),
               or `scm-data download-retry`
```

Only NEEDS_ATTENTION reaches the email as "failed to download". A node down for a
weekend is RETRY_WAIT, and nobody hears about it.

WORKAROUND(esmporium-7): esmporium re-queues GIVEN_UP files on every plan and has no
notion of waiting, so the plan is filtered here before it is fetched.
"""

from __future__ import annotations

import datetime
import fcntl
import hashlib
import json
import logging
import os
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from esmporium.datasets import AccessService
from esmporium.db import (
    build_refreshing_data_node_health_selector,
    download_planned_files,
    plan_downloads_by_id,
    record_data_node_calls,
)
from esmporium.db.schema import (
    DataAccess,
    Dataset,
    DatasetVersion,
    Download,
    DownloadStatus,
    File,
)
from sqlalchemy import Engine
from sqlmodel import Field, Session, col, select

from local.esgf import http_client
from local.snapshots import (
    DailyRun,
    GroupResult,
    GroupStatus,
    LocalBase,
    get_results,
    get_run,
)

logger = logging.getLogger(__name__)

BACKOFF = (
    datetime.timedelta(hours=1),
    datetime.timedelta(hours=6),
    datetime.timedelta(days=1),
    datetime.timedelta(days=3),
)
"""How long to wait after the 1st, 2nd, 3rd and later failed rounds"""

HEALTH_REFRESH = datetime.timedelta(minutes=30)
"""
How often a running worker re-reads data node health: esmporium's default is 3 hours

A first day's queue keeps one worker going for many hours, and a node which goes bad
should be ranked down within the half hour, not three. A refresh is one database read
over the last week's calls, cheap beside a batch of downloads.
"""

ATTENTION_AFTER_ROUNDS = 5
"""A file failing temporarily this many rounds ..."""

ATTENTION_AFTER_DAYS = 3
"""... over at least this many days needs a person, rather than more waiting"""


def _utcnow() -> datetime.datetime:
    return datetime.datetime.now(datetime.UTC)


def _aware(value: datetime.datetime) -> datetime.datetime:
    """SQLite hands datetimes back naive; ours are all UTC"""
    return value if value.tzinfo else value.replace(tzinfo=datetime.UTC)


class DownloadRetry(LocalBase, table=True):
    """Our policy on one file which has failed to download (esmporium-7)"""

    file_id: int = Field(primary_key=True)
    first_failed_at: datetime.datetime
    last_failed_at: datetime.datetime
    failed_rounds: int = 0
    """Worker rounds this file failed in (a round may try several mirrors)"""

    next_attempt_after: datetime.datetime
    needs_attention: bool = Field(default=False, index=True)
    reason: str = ""
    """The last error, as esmporium rendered it"""

    data_nodes: str = "[]"
    """JSON list of the data nodes the file was tried from"""

    routes_key: str = ""
    """
    A fingerprint of the routes the file had when it last failed

    If the search later records different routes (a new mirror, a fixed URL), a file
    needing attention gets another chance by itself.
    """


def routes_key(urls: Iterable[str]) -> str:
    """Fingerprint a file's routes"""
    return hashlib.sha256("\n".join(sorted(urls)).encode()).hexdigest()[:16]


# ------------------------------------------------------------------------ the policy


@dataclass(frozen=True)
class Outcome:
    """What one round of trying one file came to"""

    file_id: int
    succeeded: bool
    permanent: bool
    """Every route failed in a way retrying cannot fix"""

    reason: str = ""
    data_nodes: tuple[str, ...] = ()
    routes: tuple[str, ...] = ()


def apply_outcome(
    retry: DownloadRetry | None, outcome: Outcome, now: datetime.datetime
) -> DownloadRetry | None:
    """
    Update a file's retry policy after one round of trying it

    Pure, so the policy can be tested without downloading anything.

    Parameters
    ----------
    retry
        The file's policy row, or `None` if it has not failed before

    outcome
        What came of this round

    now
        When it happened

    Returns
    -------
    :
        The updated row, or `None` if the file succeeded (no policy needed)
    """
    if outcome.succeeded:
        return None

    if retry is None:
        retry = DownloadRetry(
            file_id=outcome.file_id,
            first_failed_at=now,
            last_failed_at=now,
            next_attempt_after=now,
        )

    retry.failed_rounds += 1
    retry.last_failed_at = now
    retry.reason = outcome.reason
    retry.data_nodes = json.dumps(
        sorted(set(json.loads(retry.data_nodes)) | set(outcome.data_nodes))
    )
    retry.routes_key = routes_key(outcome.routes)
    retry.next_attempt_after = now + BACKOFF[min(retry.failed_rounds, len(BACKOFF)) - 1]

    failing_for = now - _aware(retry.first_failed_at)
    if outcome.permanent or (
        retry.failed_rounds >= ATTENTION_AFTER_ROUNDS
        and failing_for >= datetime.timedelta(days=ATTENTION_AFTER_DAYS)
    ):
        retry.needs_attention = True

    return retry


def may_try(
    retry: DownloadRetry | None, current_routes_key: str, now: datetime.datetime
) -> bool:
    """
    Decide whether a file may be tried now

    Parameters
    ----------
    retry
        The file's policy row, if it has failed before

    current_routes_key
        The fingerprint of the routes the file has now

    now
        Now

    Returns
    -------
    :
        `True` if it has never failed, its wait is over, or (needing attention) its
        routes have changed since it last failed
    """
    if retry is None:
        return True
    if retry.needs_attention:
        return retry.routes_key != current_routes_key
    return _aware(retry.next_attempt_after) <= now


# ---------------------------------------------------------------------- what to get


def wanted_versions(engine: Engine, run: DailyRun) -> dict[str, list[int]]:
    """
    Get the dataset versions a run chose, by project

    Every version of every satisfied group, parents and aux included.
    """
    ids: dict[int, None] = {}
    for row in get_results(engine, run.id):  # type: ignore[arg-type]
        if row.status == GroupStatus.SATISFIED:
            ids.update(dict.fromkeys(json.loads(row.version_ids)))

    by_project: dict[str, list[int]] = {}
    with Session(engine) as session:
        rows = session.exec(
            select(DatasetVersion.id, Dataset.project)
            .join(Dataset, col(Dataset.id) == col(DatasetVersion.dataset_id))
            .where(col(DatasetVersion.id).in_(list(ids)))
        ).all()
    for version_id, project in rows:
        by_project.setdefault(project, []).append(version_id)
    return by_project


def plan(
    engine: Engine,
    run: DailyRun,
    roots: Mapping[str, Path],
    now: datetime.datetime | None = None,
) -> tuple[list, list, list[str]]:
    """
    Plan what to fetch now, under the policy

    Parameters
    ----------
    engine
        The database

    run
        The run whose choices to download, or `None` to follow the latest finished
        run: checked before every batch, so a search finishing while the worker is
        busy has its new datasets queued within one batch, not after the whole
        backlog

    roots
        Where each project's data goes; projects without one are skipped

    now
        Now, for testing

    Returns
    -------
    :
        What to fetch now, what is waiting (retry wait or needing attention), and
        the projects skipped for having no download root
    """
    now = now or _utcnow()
    to_fetch, held = [], []
    skipped: list[str] = []
    # Read before opening the session below: esmporium's SQLite setup makes every
    # session take the one write lock, even to read, so a second session opened
    # inside the first waits on it until SQLite gives up ("database is locked").
    wanted = wanted_versions(engine, run)
    with Session(engine) as session:
        retries = {r.file_id: r for r in session.exec(select(DownloadRetry)).all()}
        for project, ids in sorted(wanted.items()):
            root = roots.get(project)
            if root is None:
                skipped.append(project)
                continue
            for item in plan_downloads_by_id(session, ids, root):
                key = routes_key(route.url for route in item.request.routes)
                if may_try(retries.get(item.file_id), key, now):
                    to_fetch.append(item)
                else:
                    held.append(item)
    return to_fetch, held, skipped


# --------------------------------------------------------------------------- worker


class WorkerBusyError(RuntimeError):
    """Raised when another download worker holds the lock"""


@contextmanager
def worker_lock(path: Path) -> Iterator[None]:
    """
    Hold the download worker's lock, or raise at once if another worker has it

    So an hourly cron entry starts a worker only when none is running. The lock is
    released by the operating system if the worker dies, so it never goes stale.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            msg = f"another download worker holds {path}"
            raise WorkerBusyError(msg) from error
        handle.write(f"{os.getpid()}\n")
        handle.flush()
        yield


def _outcome(result) -> Outcome:
    return Outcome(
        file_id=result.request.file_id,
        succeeded=result.succeeded,
        permanent=result.give_up,
        reason=result.last_error or "",
        data_nodes=tuple(sorted({f.route.data_node for f in result.failures})),
        routes=tuple(route.url for route in result.request.routes),
    )


def record_outcomes(
    engine: Engine, outcomes: Iterable[Outcome], now: datetime.datetime | None = None
) -> None:
    """Apply the policy to a batch of outcomes and store it"""
    now = now or _utcnow()
    with Session(engine) as session:
        for outcome in outcomes:
            existing = session.get(DownloadRetry, outcome.file_id)
            updated = apply_outcome(existing, outcome, now)
            if updated is None:
                if existing is not None:
                    session.delete(existing)
            else:
                session.add(updated)
        session.commit()


@dataclass
class WorkerReport:
    """What one worker session did"""

    fetched: int = 0
    failed: int = 0
    bytes_fetched: int = 0
    held: int = 0
    skipped_projects: list[str] = field(default_factory=list)
    stopped_for_time: bool = False
    run_id: int | None = None
    """The run whose choices were downloaded last"""


def run_worker(  # noqa: PLR0913
    engine: Engine,
    run: DailyRun | None,
    roots: Mapping[str, Path],
    *,
    max_hours: float | None = None,
    batch_size: int = 200,
    max_workers: int = 8,
    per_data_node: int = 4,
) -> WorkerReport:
    """
    Download what a run chose, batch by batch, until done or out of time

    Re-plans between batches, so a file failing in one batch is held back by the
    policy rather than retried straight away, and what finished is not planned again.

    Parameters
    ----------
    engine
        The database

    run
        The run whose choices to download, or `None` to follow the latest finished
        run: checked before every batch, so a search finishing while the worker is
        busy has its new datasets queued within one batch, not after the whole
        backlog

    roots
        Where each project's data goes

    max_hours
        Stop starting new batches after this long; `None` for no limit

    batch_size
        Files per batch

    max_workers
        Files fetched at once

    per_data_node
        Most files fetched at once from any one data node

    Returns
    -------
    :
        What it did
    """
    report = WorkerReport()
    started = _utcnow()
    deadline = started + datetime.timedelta(hours=max_hours) if max_hours else None
    tried: set[int] = set()

    with http_client() as client:
        selector = build_refreshing_data_node_health_selector(
            engine, refresh_after=HEALTH_REFRESH
        )
        observer = record_data_node_calls(engine)
        while True:
            current = run if run is not None else get_run(engine)
            if current is None:
                break
            if current.id != report.run_id:
                if report.run_id is not None:
                    logger.info("now following run %d", current.id)
                report.run_id = current.id
            to_fetch, held, skipped = plan(engine, current, roots)
            report.held = len(held)
            report.skipped_projects = skipped
            # Each file at most once per session: one which failed now waits.
            batch = [item for item in to_fetch if item.file_id not in tried][
                :batch_size
            ]
            if not batch:
                break
            if deadline is not None and _utcnow() >= deadline:
                report.stopped_for_time = True
                break

            for root in roots.values():
                root.mkdir(parents=True, exist_ok=True)
            logger.info(
                "batch of %d file(s), %d more to fetch, %d held back",
                len(batch),
                len(to_fetch) - len(batch),
                len(held),
            )
            results = download_planned_files(
                engine,
                batch,
                selector=selector,
                client=client,
                observer=observer,
                max_workers=max_workers,
                per_data_node=per_data_node,
            )
            tried.update(item.file_id for item in batch)
            record_outcomes(engine, (_outcome(r) for r in results))
            for result in results:
                if result.succeeded:
                    report.fetched += 1
                    if result.fetch is not None:
                        report.bytes_fetched += result.fetch.size_on_disk or 0
                else:
                    report.failed += 1
            logger.info(
                "batch done: %d fetched, %d failed so far, %.1f GB",
                report.fetched,
                report.failed,
                report.bytes_fetched / 1e9,
            )

    return report


# ------------------------------------------------------------------- for the email


@dataclass
class FailingVersion:
    """One dataset version of a satisfied group which a person needs to look at"""

    dataset_id: str
    """The ESGF dataset id, e.g. `CMIP6.CMIP.MIROC.MIROC6.piControl...Amon.tas.gn`"""

    experiment: str
    variable: str
    n_files: int
    n_failing: int
    """Files needing attention; 0 when the problem is that no files are recorded"""

    reasons: list[str] = field(default_factory=list)
    data_nodes: list[str] = field(default_factory=list)
    since: datetime.datetime | None = None
    """When its first file started failing"""

    version: str = ""
    """The dataset version, e.g. `20190311`"""

    urls: list[str] = field(default_factory=list)
    """Every HTTPS URL of every failing file, to paste where someone can look"""

    @property
    def full_id(self) -> str:
        """The dataset id with its version, as ESGF writes it (`...gn.v20190311`)"""
        return f"{self.dataset_id}.v{self.version}" if self.version else self.dataset_id

    @property
    def no_files(self) -> bool:
        """Whether the search recorded no file URLs for it at all"""
        return self.n_files == 0


@dataclass
class GroupDownload:
    """Where one satisfied group's files have got to"""

    group: GroupResult
    n_files: int = 0
    n_done: int = 0
    n_waiting: int = 0
    n_attention: int = 0
    failing: list[FailingVersion] = field(default_factory=list)

    @property
    def needs_attention(self) -> bool:
        """Whether a person has to look at this group's download"""
        return bool(self.failing)


@dataclass
class DownloadStatusReport:
    """The download state of every satisfied group of a run, from the database alone"""

    groups: list[GroupDownload]
    n_files: int
    n_done: int
    bytes_total: int
    bytes_done: int
    n_waiting: int
    n_attention: int

    @property
    def attention(self) -> list[GroupDownload]:
        """The groups a person needs to look at"""
        return [each for each in self.groups if each.needs_attention]


def download_status(engine: Engine, run: DailyRun) -> DownloadStatusReport:
    """
    Get the download state of a run's satisfied groups, without touching the disk

    Parameters
    ----------
    engine
        The database

    run
        The run

    Returns
    -------
    :
        Per group, and in total
    """
    rows = [
        r
        for r in get_results(engine, run.id)  # type: ignore[arg-type]
        if r.status == GroupStatus.SATISFIED
    ]
    all_ids = sorted({i for r in rows for i in json.loads(r.version_ids)})

    with Session(engine) as session:
        files = session.exec(
            select(File.id, File.dataset_version_id, File.size, Download.status)
            .join(Download, col(Download.file_id) == col(File.id), isouter=True)
            .where(col(File.dataset_version_id).in_(all_ids))
        ).all()
        described = {
            version_id: (id_ps, experiment, variable, version)
            for version_id, id_ps, experiment, variable, version in session.exec(
                select(
                    DatasetVersion.id,
                    Dataset.id_project_specific,
                    Dataset.experiment,
                    Dataset.variable,
                    DatasetVersion.version,
                )
                .join(Dataset, col(Dataset.id) == col(DatasetVersion.dataset_id))
                .where(col(DatasetVersion.id).in_(all_ids))
            ).all()
        }
        retries = {r.file_id: r for r in session.exec(select(DownloadRetry)).all()}
        stuck_ids = [i for i, r in retries.items() if r.needs_attention]
        urls_by_file: dict[int, list[str]] = {}
        for file_id, url in session.exec(
            select(DataAccess.file_id, DataAccess.url)
            .where(col(DataAccess.file_id).in_(stuck_ids))
            .where(col(DataAccess.service) == AccessService.HTTPS.value)
            .order_by(col(DataAccess.url))
        ).all():
            urls_by_file.setdefault(file_id, []).append(url)  # type: ignore[arg-type]

    by_version: dict[int, list[tuple[int, int, str | None]]] = {}
    for file_id, version_id, size, status in files:
        by_version.setdefault(version_id, []).append((file_id, size or 0, status))

    def failing_version(version_id: int) -> FailingVersion | None:
        entries = by_version.get(version_id, [])
        id_ps, experiment, variable, version = described.get(
            version_id, (f"#{version_id}", "", "", "")
        )
        if not entries:
            return FailingVersion(
                dataset_id=id_ps,
                version=version,
                experiment=experiment,
                variable=variable,
                n_files=0,
                n_failing=0,
                reasons=["the search recorded no file URLs for it"],
            )
        stuck = [
            retries[file_id]
            for file_id, _, status in entries
            if status != DownloadStatus.DONE
            and file_id in retries
            and retries[file_id].needs_attention
        ]
        if not stuck:
            return None
        failing = FailingVersion(
            dataset_id=id_ps,
            version=version,
            experiment=experiment,
            variable=variable,
            n_files=len(entries),
            n_failing=len(stuck),
            since=min(_aware(each.first_failed_at) for each in stuck),
        )
        for each in stuck:
            if each.reason and each.reason not in failing.reasons:
                failing.reasons.append(each.reason)
            failing.urls += [
                url
                for url in urls_by_file.get(each.file_id, [])
                if url not in failing.urls
            ]
            for node in json.loads(each.data_nodes):
                if node not in failing.data_nodes:
                    failing.data_nodes.append(node)
        return failing

    failing_by_version = {v: failing_version(v) for v in all_ids}

    def count(ids: Sequence[int]) -> tuple[int, int, int, int, int, int]:
        n = done = waiting = attention = size_all = size_done = 0
        for version_id in ids:
            for file_id, size, status in by_version.get(version_id, []):
                n += 1
                size_all += size
                if status == DownloadStatus.DONE:
                    done += 1
                    size_done += size
                elif (retry := retries.get(file_id)) is not None:
                    if retry.needs_attention:
                        attention += 1
                    else:
                        waiting += 1
        return n, done, waiting, attention, size_all, size_done

    groups = []
    for row in rows:
        ids = json.loads(row.version_ids)
        n, done, waiting, attention, _, _ = count(ids)
        failing = [f for v in ids if (f := failing_by_version.get(v)) is not None]
        groups.append(GroupDownload(row, n, done, waiting, attention, failing))

    n, done, waiting, attention, size_all, size_done = count(all_ids)
    return DownloadStatusReport(
        groups=groups,
        n_files=n,
        n_done=done,
        bytes_total=size_all,
        bytes_done=size_done,
        n_waiting=waiting,
        n_attention=attention,
    )


def retry_now(engine: Engine, file_ids: Iterable[int] | None = None) -> int:
    """
    Clear the policy for some files (or every file), so the next worker tries them

    Parameters
    ----------
    engine
        The database

    file_ids
        The files, or `None` for every file waiting or needing attention

    Returns
    -------
    :
        How many files were cleared
    """
    with Session(engine) as session:
        statement = select(DownloadRetry)
        if file_ids is not None:
            statement = statement.where(col(DownloadRetry.file_id).in_(list(file_ids)))
        rows = session.exec(statement).all()
        for row in rows:
            session.delete(row)
        session.commit()
    return len(rows)
