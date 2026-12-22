"""
`scm-data watch-search` and `scm-data watch-downloads`: live views in the terminal

Neither talks to the search or the worker. They run from cron with no terminal of
their own, so these views read what they leave behind, a few times a second:

- the search writes where it is up to into a small JSON file beside the database
  (see [local.progress][]);
- the download worker records every file's state in the database as it starts and
  finishes (esmporium does this), and a file being downloaded grows on disk as
  `<file>.part`.

The database is opened **read-only** (as `scm-data status` does), so watching never
waits on, or gets in the way of, a search or a download. Ctrl+C leaves the view and
stops nothing.
"""

from __future__ import annotations

import datetime
import sqlite3
import time
from collections import defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from esmporium.downloads import FileTarget, local_path
from rich.console import Console, Group, RenderableType
from rich.live import Live
from rich.panel import Panel
from rich.progress_bar import ProgressBar
from rich.table import Table
from rich.text import Text

from local.progress import SearchState, process_alive, progress_path, read_progress
from local.status import _has_table, _size, worker_running
from local.use_cases import PROJECTS

BAR_WIDTH = 30
DATASET_BAR_WIDTH = 16
MAX_DATASETS = 12
"""Most datasets listed under the queue bar"""


def _bar(done: float, total: float, width: int = BAR_WIDTH) -> ProgressBar:
    return ProgressBar(total=max(total, 1), completed=min(done, total), width=width)


def _pct(done: float, total: float) -> str:
    return f"{100 * done / total:5.1f}%" if total else "    -"


def _ago(iso: str | None) -> str:
    """Say how long ago a stored UTC time was, e.g. `5 s ago`"""
    if not iso:
        return "-"
    then = datetime.datetime.fromisoformat(iso)
    if then.tzinfo is None:
        then = then.replace(tzinfo=datetime.UTC)
    seconds = int((datetime.datetime.now(datetime.UTC) - then).total_seconds())
    if seconds < 120:  # noqa: PLR2004
        return f"{seconds} s ago"
    if seconds < 7200:  # noqa: PLR2004
        return f"{seconds // 60} min ago"
    return f"{seconds / 3600:.1f} h ago"


def live(build: Callable[[], RenderableType], *, interval: float, once: bool) -> int:
    """Show `build()`, rebuilt every `interval` seconds until Ctrl+C (or just once)"""
    console = Console()
    if once:
        console.print(build())
        return 0
    try:
        # Full screen (like `top`): redrawing in place in the scrollback leaves copies
        # of the frame behind whenever its height changes. Ctrl+C restores the terminal.
        with Live(build(), console=console, screen=True, auto_refresh=False) as view:
            while True:
                time.sleep(interval)
                view.update(build(), refresh=True)
    except KeyboardInterrupt:
        pass
    return 0


# ------------------------------------------------------------------------- search


def search_view(db_path: Path) -> RenderableType:
    """Build the search view from the progress file"""
    path = progress_path(db_path)
    state = read_progress(path)
    if state is None:
        return Panel(
            f"No search has written progress yet ({path}).\n"
            "It appears once a search started after this version begins.",
            title="Search",
        )
    return Panel(_search_body(state), title=_search_title(state))


def _search_title(state: SearchState) -> str:
    stage = f" - stage {state.stage}" if state.stage else ""
    if state.finished_at:
        how = "FAILED" if state.failed else "finished"
        return f"Search{stage}: {how} {_ago(state.finished_at)}"
    if not process_alive(state.pid):
        return f"Search{stage}: STOPPED (process {state.pid} gone, killed?)"
    return f"Search{stage}: running since {_ago(state.started_at)}"


def _search_body(state: SearchState) -> RenderableType:
    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="bold")
    grid.add_column()
    grid.add_column()
    grid.add_row("use cases", ", ".join(state.use_cases) or "-", "")

    if state.to_search:
        now = f" (now: {state.searching})" if state.searching else ""
        grid.add_row(
            "searching ESGF",
            _bar(state.searched, state.to_search),
            f"{state.searched} of {state.to_search} use case(s){now}",
        )
    else:
        grid.add_row("searching ESGF", "skipped: solved from the database", "")

    if state.round:
        step = state.step
        if step is not None and not state.finished_at:
            grid.add_row(
                f"round {state.round}",
                _bar(step.done, step.total),
                f"{step.name}: {step.done:,} of {step.total:,}",
            )
        elif state.finished_at:
            grid.add_row("resolving", f"done after {state.round} round(s)", "")
        else:
            grid.add_row(f"round {state.round}", "solving", "")

    verdicts = Table(box=None, padding=(0, 2), show_header=False)
    verdicts.add_column(style="cyan")
    verdicts.add_column()
    for key, text in state.verdicts.items():
        verdicts.add_row(key, text)

    milestones = Text("\n".join(state.milestones[-8:]) or "-", style="dim")
    return Group(
        grid,
        Text(""),
        Text("latest round", style="bold"),
        verdicts,
        Text(""),
        Text("recent (UTC)", style="bold"),
        milestones,
        Text(f"\nupdated {_ago(state.updated_at)}", style="dim"),
    )


# ---------------------------------------------------------------------- downloads


@dataclass
class _Dataset:
    label: str
    files: int = 0
    files_done: int = 0
    bytes_total: int = 0
    bytes_done: int = 0
    running: int = 0


@dataclass
class DownloadSnapshot:
    """What the database (and the disk) say about the downloads, at one moment"""

    run_id: int | None = None
    files: int = 0
    files_done: int = 0
    bytes_total: int = 0
    bytes_done: int = 0
    by_project: dict[str, list[int]] = field(default_factory=dict)
    """project -> [files, files done, bytes, bytes done]"""

    datasets: list[_Dataset] = field(default_factory=list)
    """Datasets with a file being downloaded now"""

    waiting: int = 0
    attention: int = 0
    last_hour: str = ""


WANTED_FILES = """
with wanted as (
    select distinct cast(j.value as integer) as version_id
    from groupresult g, json_each(g.version_ids) j
    where g.run_id = ? and g.status = 'SATISFIED'
)
select f.id, coalesce(f.size, 0), coalesce(d.status, 'not started'), f.filename,
       v.id, v.version, ds.project, ds.model, ds.experiment, ds.variant_label,
       ds.variable, ds.reporting_interval, ds.id_project_specific
from file f
join wanted w on w.version_id = f.dataset_version_id
join datasetversion v on v.id = f.dataset_version_id
join dataset ds on ds.id = v.dataset_id
left join download d on d.file_id = f.id
"""


def _part_size(root: Path | None, id_: str, version: str, filename: str) -> int:
    """How much of a file being downloaded is on disk so far"""
    if root is None:
        return 0
    try:
        dest = local_path(
            root,
            FileTarget(id_project_specific=id_, version=version, filename=filename),
        )
        return dest.with_name(f"{dest.name}.part").stat().st_size
    except (OSError, ValueError):
        return 0


def download_snapshot(db_path: Path, roots: Mapping[str, Path]) -> DownloadSnapshot:
    """Read where the downloads are up to"""
    snap = DownloadSnapshot()
    if not db_path.exists():
        return snap
    db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        if not _has_table(db, "dailyrun"):
            return snap
        latest = db.execute(
            "select id from dailyrun where finished_at is not null "
            "order by id desc limit 1"
        ).fetchone()
        if latest is None:
            return snap
        snap.run_id = latest[0]

        by_project: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0, 0])
        datasets: dict[int, _Dataset] = {}
        active: set[int] = set()
        for (
            _file_id,
            size,
            status,
            filename,
            version_id,
            version,
            project,
            model,
            experiment,
            variant,
            variable,
            interval,
            id_,
        ) in db.execute(WANTED_FILES, (snap.run_id,)):
            done = status == "done"
            got = size if done else 0
            if status == "running":
                got = min(_part_size(roots.get(project), id_, version, filename), size)
                active.add(version_id)
            totals = by_project[project]
            totals[0] += 1
            totals[1] += done
            totals[2] += size
            totals[3] += got

            dataset = datasets.setdefault(
                version_id,
                _Dataset(f"{model} {experiment} {variant} {interval} {variable}"),
            )
            dataset.files += 1
            dataset.files_done += done
            dataset.bytes_total += size
            dataset.bytes_done += got
            dataset.running += status == "running"

        snap.by_project = dict(by_project)
        snap.files = sum(t[0] for t in by_project.values())
        snap.files_done = sum(t[1] for t in by_project.values())
        snap.bytes_total = sum(t[2] for t in by_project.values())
        snap.bytes_done = sum(t[3] for t in by_project.values())
        snap.datasets = sorted((datasets[i] for i in active), key=lambda d: d.label)

        if _has_table(db, "downloadretry"):
            snap.waiting, snap.attention = db.execute(
                "select coalesce(sum(not needs_attention), 0), "
                "coalesce(sum(needs_attention), 0) from downloadretry"
            ).fetchone()
        if _has_table(db, "datanodecallrecord"):
            since = (
                datetime.datetime.now(datetime.UTC) - datetime.timedelta(hours=1)
            ).strftime("%Y-%m-%d %H:%M:%S")
            ok, failed, moved = db.execute(
                "select coalesce(sum(outcome = 'success'), 0), "
                "coalesce(sum(outcome != 'success'), 0), "
                "coalesce(sum(bytes_transferred), 0) "
                "from datanodecallrecord where created_at >= ?",
                (since,),
            ).fetchone()
            snap.last_hour = (
                f"last hour: {ok} file(s) fetched, {failed} attempt(s) failed, "
                f"{_size(moved)} moved"
            )
    finally:
        db.close()
    return snap


@dataclass
class DownloadWatcher:
    """Builds the downloads view, remembering the last look to work out speeds"""

    db_path: Path
    roots: Mapping[str, Path]
    first_files: int | None = None
    last: tuple[float, int] | None = None
    """(when, bytes done) at the last look"""

    def __call__(self) -> RenderableType:
        """Build the view now"""
        snap = download_snapshot(self.db_path, self.roots)
        running = worker_running(self.db_path.parent / "download.lock")
        title = (
            f"Downloads: run {snap.run_id}, worker "
            f"{'running' if running else 'not running (cron starts it hourly)'}"
        )
        if snap.run_id is None:
            return Panel(
                "No finished run yet, so nothing chosen to download.", title=title
            )

        now = time.monotonic()
        speed = ""
        if self.last is not None and now > self.last[0]:
            rate = (snap.bytes_done - self.last[1]) / (now - self.last[0])
            if rate > 0:
                speed = f", {_size(rate)}/s"
        self.last = (now, snap.bytes_done)
        if self.first_files is None:
            self.first_files = snap.files
        grew = snap.files - self.first_files
        growth = f" (+{grew:,} added while watching)" if grew else ""

        grid = Table.grid(padding=(0, 2))
        grid.add_column(style="bold")
        grid.add_column()
        grid.add_column(justify="right")
        grid.add_column()
        grid.add_row(
            "queue",
            _bar(snap.bytes_done, snap.bytes_total),
            _pct(snap.bytes_done, snap.bytes_total),
            f"{_size(snap.bytes_done)} / {_size(snap.bytes_total)}, "
            f"{snap.files_done:,} / {snap.files:,} files{growth}{speed}",
        )
        for project in PROJECTS:
            if project not in snap.by_project:
                continue
            files, done, size, got = snap.by_project[project]
            grid.add_row(
                f"  {project}",
                _bar(got, size),
                _pct(got, size),
                f"{_size(got)} / {_size(size)}, {done:,} / {files:,} files",
            )

        datasets = Table(box=None, padding=(0, 1), header_style="bold", expand=False)
        datasets.add_column(
            "downloading now" if running else "interrupted mid-file (resumes next run)",
            no_wrap=True,
            overflow="ellipsis",
        )
        datasets.add_column("", no_wrap=True)
        datasets.add_column("", justify="right", no_wrap=True)
        datasets.add_column("files", no_wrap=True)
        for dataset in snap.datasets[:MAX_DATASETS]:
            datasets.add_row(
                dataset.label,
                _bar(dataset.bytes_done, dataset.bytes_total, DATASET_BAR_WIDTH),
                _pct(dataset.bytes_done, dataset.bytes_total),
                f"{dataset.files_done}/{dataset.files} (+{dataset.running})",
            )
        more = len(snap.datasets) - MAX_DATASETS
        footer = [
            Text(f"... and {more} more dataset(s)" if more > 0 else "", style="dim"),
            Text(
                f"retry policy: {snap.waiting} file(s) waiting to retry, "
                f"{snap.attention} needing attention",
            ),
            Text(snap.last_hour, style="dim"),
            Text(
                "files: done/total (+ in flight). The queue is the latest finished "
                "run's choice; each new run can add to it.",
                style="dim",
            ),
        ]
        body: list[RenderableType] = [grid, Text("")]
        body.append(datasets if snap.datasets else Text("Nothing downloading now."))
        return Panel(Group(*body, *footer), title=title)
