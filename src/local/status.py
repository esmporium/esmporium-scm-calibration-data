"""
`scm-data status`: how the search and the downloads are getting on

Reads the database **read-only**, straight through `sqlite3`, so it can be run at any
time without waiting on, or getting in the way of, a running search or download.
(esmporium's sessions take SQLite's write lock even to read.)
"""

from __future__ import annotations

import datetime
import fcntl
import shutil
import sqlite3
from collections.abc import Mapping
from pathlib import Path


def _size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1000 or unit == "TB":  # noqa: PLR2004
            return f"{n:.1f} {unit}" if unit != "B" else f"{n:.0f} B"
        n /= 1000
    raise AssertionError  # pragma: no cover


def _when(value: str | None) -> str:
    """Show a stored UTC time to the minute, or a dash"""
    return value[:16] + " UTC" if value else "-"


def worker_running(lock_path: Path) -> bool:
    """Whether a download worker holds the lock right now"""
    if not lock_path.exists():
        return False
    with lock_path.open() as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        fcntl.flock(handle, fcntl.LOCK_UN)
        return False


def _has_table(db: sqlite3.Connection, name: str) -> bool:
    return (
        db.execute(
            "select 1 from sqlite_master where type='table' and name=?", (name,)
        ).fetchone()
        is not None
    )


def status_lines(  # noqa: PLR0912 - one section after another
    db_path: Path, download_roots: Mapping[str, Path], n_runs: int = 5
) -> list[str]:
    """
    Describe the state of things, for a person at a terminal

    Parameters
    ----------
    db_path
        The database

    download_roots
        Where each project's data goes, for the disk-space lines

    n_runs
        How many recent runs to list

    Returns
    -------
    :
        Lines to print
    """
    if not db_path.exists():
        return [f"no database yet at {db_path}: run `scm-data search` first"]

    db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    out: list[str] = [f"database: {db_path} ({_size(db_path.stat().st_size)})", ""]

    if not _has_table(db, "dailyrun"):
        return [*out, "no runs recorded yet"]

    # ---- runs
    out.append("RECENT RUNS")
    runs = db.execute(
        "select id, scope, started_at, finished_at, complete from dailyrun "
        "order by id desc limit ?",
        (n_runs,),
    ).fetchall()
    for run_id, scope, started, finished, complete in runs:
        if finished is None:
            state = "RUNNING (or was killed)"
        else:
            state = "complete" if complete else "finished, incomplete"
        out.append(f"  run {run_id}: {scope}")
        out.append(f"    started {_when(started)}, finished {_when(finished)}: {state}")
        counts = db.execute(
            "select use_case, status, count(*) from groupresult where run_id=? "
            "group by use_case, status order by use_case",
            (run_id,),
        ).fetchall()
        by_case: dict[str, dict[str, int]] = {}
        for use_case, status, n in counts:
            by_case.setdefault(use_case, {})[status.lower()] = n
        for use_case, statuses in by_case.items():
            parts = ", ".join(f"{n} {s}" for s, n in sorted(statuses.items()))
            out.append(f"    {use_case:<36} {parts}")

    # ---- downloads, for the latest finished run
    latest = db.execute(
        "select id from dailyrun where finished_at is not null order by id desc limit 1"
    ).fetchone()
    out += ["", "DOWNLOADS"]
    if latest is None:
        out.append("  no finished run yet, so nothing chosen to download")
    else:
        rows = db.execute(
            """
            with wanted as (
                select distinct cast(j.value as integer) as version_id
                from groupresult g, json_each(g.version_ids) j
                where g.run_id = ? and g.status = 'SATISFIED'
            )
            select coalesce(d.status, 'not started'), count(*), coalesce(sum(f.size), 0)
            from file f
            join wanted w on w.version_id = f.dataset_version_id
            left join download d on d.file_id = f.id
            group by 1
            """,
            (latest[0],),
        ).fetchall()
        n_files = sum(n for _, n, _ in rows)
        n_bytes = sum(b for _, _, b in rows)
        done = {s: (n, b) for s, n, b in rows}.get("done", (0, 0))
        out.append(
            f"  run {latest[0]} chose {n_files:,} files, {_size(n_bytes)}; "
            f"{done[0]:,} downloaded ({_size(done[1])}"
            + (f", {100 * done[1] / n_bytes:.1f}%)" if n_bytes else ")")
        )
        for status, n, size in sorted(rows):
            out.append(f"    {status:<12} {n:>8,} files  {_size(size):>10}")

        if _has_table(db, "downloadretry"):
            waiting, attention = db.execute(
                "select coalesce(sum(not needs_attention), 0), "
                "coalesce(sum(needs_attention), 0) from downloadretry"
            ).fetchone()
            out.append(
                f"  retry policy: {waiting} file(s) waiting to retry, "
                f"{attention} needing attention"
            )

    lock = db_path.parent / "download.lock"
    out.append(f"  worker: {'running' if worker_running(lock) else 'not running'}")

    # ---- recent download speed
    if _has_table(db, "datanodecallrecord"):
        since = (
            datetime.datetime.now(datetime.UTC) - datetime.timedelta(hours=1)
        ).strftime("%Y-%m-%d %H:%M:%S")
        n, ok, moved, seconds = db.execute(
            "select count(*), coalesce(sum(outcome = 'success'), 0), "
            "coalesce(sum(bytes_transferred), 0), coalesce(sum(seconds), 0) "
            "from datanodecallrecord where created_at >= ?",
            (since,),
        ).fetchone()
        speed = f", {moved / seconds / 1e6:.1f} MB/s per transfer" if seconds else ""
        out.append(
            f"  last hour: {n} attempt(s), {ok} succeeded, {_size(moved)} moved{speed}"
        )

    # ---- disk
    out += ["", "DISK"]
    for project, root in sorted(download_roots.items()):
        probe = root if root.exists() else root.parent
        if probe.exists():
            usage = shutil.disk_usage(probe)
            out.append(
                f"  {project}: {root} -- {_size(usage.free)} free of "
                f"{_size(usage.total)}"
            )
        else:
            out.append(f"  {project}: {root} -- does not exist yet")
    if not download_roots:
        out.append("  no DOWNLOAD_ROOT_CMIPx set")

    db.close()
    return out
