"""
The command line: `uv run scm-data <command>`

Commands so far:

- `use-cases`: list every table, use case and the searches each requirement compiles
  to. Offline.
- `init-db`: create the database (if new) and migrate it to esmporium's schema.
- `test-email`: send a sample email, to check the mail path end to end.
- `search`: search ESGF, resolve, and record what every use case concluded. Narrow it
  with `--model`/`--project`/`--use-case` for a quick run; `--send` emails the report.
- `status`: recent runs, download progress, worker, disk space. Read-only, so safe
  to run at any time.
- `download`: download what the latest run chose, under the retry policy.
- `report`: build the email for a recorded run from the database alone (no network),
  and print it, save it (`--html`) or send it (`--send`).

Anything that sends email goes to the first recipient only, unless given `--all`
(everyone) or `--to` (these addresses), so testing does not fill everybody's inbox.
"""

from __future__ import annotations

import argparse
import datetime
import logging
import os
import sys
import traceback
from collections.abc import Sequence
from html import escape
from pathlib import Path

from local.emailing import EmailSettings, build_message, send_message
from local.settings import REPO_ROOT, Settings, load_env
from local.use_cases import TABLE_GROUPS, all_use_cases

logger = logging.getLogger("scm-data")


def cmd_use_cases(args: argparse.Namespace) -> int:
    """Print every table, its use cases, and what each one searches for"""
    from esmporium.search.search.planning import to_search_plan  # noqa: PLC0415

    for group in TABLE_GROUPS:
        print(f"\n{group.title}  [{group.key}]")
        print("=" * (len(group.title) + len(group.key) + 4))
        for use_case in group.use_cases:
            req = use_case.requirement
            column = use_case.column or "one column per experiment"
            print(f"\n  {use_case.key}  ->  {column}")
            print(f"    requirement: {req.name}  (hash {req.requirement_hash()[:12]})")
            print(f"    group_by:    {', '.join(req.group_by)}")
            if not args.verbose:
                continue
            plan = to_search_plan(req)
            for leaf_search in plan.leaves:
                query = leaf_search.query
                experiments = ", ".join(query.experiment) or "(any)"
                print(
                    f"    search {', '.join(leaf_search.roles)}: "
                    f"variable={', '.join(query.variable)} experiment={experiments}"
                )
            for until in plan.ancestry_until:
                print(f"    parents back to: {', '.join(until.experiment)}")

    return 0


def cmd_init_db(args: argparse.Namespace) -> int:
    """Create the database if new, and migrate it to esmporium's schema"""
    from local.database import open_engine  # noqa: PLC0415

    settings = Settings.from_env()
    open_engine(settings.db_path)
    print(f"database ready: {settings.db_path}")
    return 0


SAMPLE_ROWS = (
    ("Total", 7, 5, 2),
    ("ACCESS-ESM1-6 (CMIP7)", 3, 3, 1),
    ("CanESM5 (CMIP6)", 4, 2, 1),
)
"""Made-up numbers for the test email: it checks the mail path, not the data"""


def _sample_html(now: str) -> str:
    """Build a small HTML table in roughly the shape the real email will have"""
    header = "".join(
        f'<th style="border:1px solid #999;padding:4px 8px">{escape(h)}</th>'
        for h in ("model", "ECS", "TCR", "TCRE 1pct")
    )
    rows = []
    for i, row in enumerate(SAMPLE_ROWS):
        style = "font-weight:bold;background:#eee" if i == 0 else ""
        cells = "".join(
            f'<td style="border:1px solid #999;padding:4px 8px;'
            f'text-align:{"left" if j == 0 else "right"}">{escape(str(v))}</td>'
            for j, v in enumerate(row)
        )
        rows.append(f'<tr style="{style}">{cells}</tr>')

    return (
        '<html><body style="font-family:sans-serif;font-size:14px">'
        f"<p>Test email from scm-calibration-data, sent {escape(now)}.</p>"
        "<p>The numbers below are made up: this only checks that mail gets "
        "through and that an HTML table renders.</p>"
        '<table style="border-collapse:collapse">'
        f"<tr>{header}</tr>{''.join(rows)}</table>"
        "</body></html>"
    )


def _sample_text(now: str) -> str:
    """Build the same as plain text"""
    lines = [f"Test email from scm-calibration-data, sent {now}.", ""]
    lines.append(f"{'model':<24}{'ECS':>5}{'TCR':>5}{'TCRE 1pct':>11}")
    lines += [f"{m:<24}{a:>5}{b:>5}{c:>11}" for m, a, b, c in SAMPLE_ROWS]
    return "\n".join(lines)


def cmd_test_email(args: argparse.Namespace) -> int:
    """Send a sample email"""
    settings = Settings.from_env()
    recipients = _recipients(args, settings)

    now = datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%d %H:%M UTC")
    email_settings = EmailSettings.from_env()
    message = build_message(
        email_settings,
        recipients=recipients,
        subject="test email",
        html=_sample_html(now),
        text=_sample_text(now),
    )
    if args.dry_run:
        print(message.get_body(("plain",)).get_content())  # type: ignore[union-attr]
        print(f"\n(dry run: would send to {', '.join(recipients)})")
        return 0

    send_message(email_settings, message)
    print(f"sent to {', '.join(recipients)}")
    return 0


def _recipients(args: argparse.Namespace, settings: Settings) -> tuple[str, ...]:
    """Who to send to: `--to`, or every recipient with `--all`, or the first only"""
    if args.to:
        return tuple(args.to)
    recipients = settings.require_recipients()
    return recipients if args.all else recipients[:1]


def _send_report(args: argparse.Namespace, engine, run) -> None:
    """Build the report for a run, then print, save and/or send it"""
    from local.report import (  # noqa: PLC0415
        build_report,
        render_html,
        render_text,
        subject,
    )

    report = build_report(engine, run)
    html, text = render_html(report), render_text(report)
    if args.html:
        args.html.write_text(html)
        print(f"html written to {args.html}")
    if not args.send:
        print(text)
        return

    settings = Settings.from_env()
    email_settings = EmailSettings.from_env()
    recipients = _recipients(args, settings)
    send_message(
        email_settings,
        build_message(
            email_settings,
            recipients=recipients,
            subject=subject(report),
            html=html,
            text=text,
        ),
    )
    print(f"sent to {', '.join(recipients)}")


SUMMARY_LOGGERS = ("local.pipeline", "local.cli")
"""Whose INFO lines are milestones: the summary log keeps these, and every ERROR"""


class _Milestones(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        return record.levelno >= logging.ERROR or (
            record.name in SUMMARY_LOGGERS and record.levelno >= logging.INFO
        )


def summary_log_path() -> Path:
    """Get this month's milestone-only search log, `logs/search-summary-YYYY-MM.log`"""
    month = datetime.datetime.now(datetime.UTC).strftime("%Y-%m")
    return REPO_ROOT / "logs" / f"search-summary-{month}.log"


def _log_milestones() -> None:
    """Also write the search's milestones (stages, rounds, results) to their own log"""
    path = summary_log_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(path)
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    )
    handler.addFilter(_Milestones())
    logging.getLogger().addHandler(handler)


def cmd_search(args: argparse.Namespace) -> int:
    """Search ESGF, resolve, record what every use case concluded, and report it"""
    from local.database import open_engine  # noqa: PLC0415
    from local.pipeline import narrowed, run_daily, scope_label  # noqa: PLC0415
    from local.progress import SearchProgress, progress_path  # noqa: PLC0415

    settings = Settings.from_env()
    every = all_use_cases()
    keys = args.use_case or list(every)
    use_cases = {
        key: narrowed(every[key], models=args.model or (), projects=args.project or ())
        for key in keys
    }
    search_only = args.search_only
    if search_only and not set(search_only) <= set(keys):
        print("--search-only names use cases not being run (add them with --use-case)")
        return 2
    scope = scope_label(models=args.model or (), projects=args.project or ())
    if set(keys) != set(every):
        scope += f";use_cases={'+'.join(sorted(keys))}"

    _log_milestones()
    engine = open_engine(settings.db_path)
    stamp = datetime.datetime.now(datetime.UTC).strftime("%Y%m%dT%H%M")
    progress = SearchProgress(
        progress_path(settings.db_path), stage=os.environ.get("SCM_STAGE", "")
    )
    try:
        run = run_daily(
            engine,
            use_cases,
            scope=scope,
            search=not args.no_search,
            search_only=search_only,
            every_index=not args.first_index_only,
            max_workers=args.workers,
            reports_dir=settings.db_path.parent / "explanations" / stamp,
            progress=progress,
        )
    except BaseException as error:
        progress.milestone("FAILED: see the log")
        progress.finish(failed=True)
        if args.send and isinstance(error, Exception):
            _send_failure(settings, scope, traceback.format_exc())
        raise
    progress.finish()
    _send_report(args, engine, run)
    return 0


def _send_failure(settings: Settings, scope: str, trace: str) -> None:
    """Tell the first recipient that the search died, rather than staying silent"""
    tail = "\n".join(trace.splitlines()[-40:])
    text = (
        f"The search ({scope}) failed, so there is no report today.\n"
        "The full log is in logs/ on the server.\n\n" + tail
    )
    try:
        email_settings = EmailSettings.from_env()
        send_message(
            email_settings,
            build_message(
                email_settings,
                recipients=settings.require_recipients()[:1],
                subject="search FAILED",
                html=f"<pre>{escape(text)}</pre>",
                text=text,
            ),
        )
    except Exception:
        logger.exception("could not send the failure email either")


def cmd_report(args: argparse.Namespace) -> int:
    """Build the email for a recorded run, from the database alone"""
    from local.database import open_engine  # noqa: PLC0415
    from local.snapshots import create_tables, get_run  # noqa: PLC0415

    settings = Settings.from_env()
    engine = open_engine(settings.db_path)
    create_tables(engine)
    run = get_run(engine, args.run)
    if run is None:
        print("no finished run in the database yet: run `scm-data search` first")
        return 1

    _send_report(args, engine, run)
    return 0


def cmd_download(args: argparse.Namespace) -> int:
    """Download what the latest run (or `--run N`) chose, under the retry policy"""
    from local.database import open_engine  # noqa: PLC0415
    from local.downloading import (  # noqa: PLC0415
        WorkerBusyError,
        plan,
        run_worker,
        worker_lock,
    )
    from local.snapshots import create_tables, get_run  # noqa: PLC0415

    settings = Settings.from_env()
    roots = dict(settings.download_roots)
    if not roots:
        settings.require_download_root("CMIP6")  # raises, naming the setting
    engine = open_engine(settings.db_path)
    create_tables(engine)
    run = get_run(engine, args.run)
    if run is None:
        # Not an error: the hourly cron entry runs this before the first search has
        # finished, and should wait quietly rather than mail a failure every hour.
        print("no finished run in the database yet: nothing to download")
        return 0

    if args.dry_run:
        to_fetch, held, skipped = plan(engine, run, roots)
        size = sum(item.request.expected_size or 0 for item in to_fetch)
        print(
            f"run {run.id} ({run.scope}): {len(to_fetch)} file(s) to fetch now, "
            f"{size / 1e9:.1f} GB; {len(held)} held back by the retry policy"
        )
        if skipped:
            print(f"no download root set for: {', '.join(skipped)} (skipped)")
        return 0

    try:
        with worker_lock(settings.db_path.parent / "download.lock"):
            # Without --run, follow the latest finished run batch by batch.
            report = run_worker(
                engine,
                run if args.run is not None else None,
                roots,
                max_hours=args.max_hours,
                max_workers=args.workers,
                per_data_node=args.per_node,
            )
    except WorkerBusyError as error:
        print(f"{error}: not starting a second worker")
        return 0

    print(
        f"run {report.run_id or run.id}: {report.fetched} fetched "
        f"({report.bytes_fetched / 1e9:.1f} GB), "
        f"{report.failed} failed, {report.held} held back"
        + (" -- stopped for time" if report.stopped_for_time else "")
    )
    if report.skipped_projects:
        print(f"no download root set for: {', '.join(report.skipped_projects)}")
    return 0


def cmd_download_retry(args: argparse.Namespace) -> int:
    """Clear the retry policy so the next worker tries files again"""
    from local.database import open_engine  # noqa: PLC0415
    from local.downloading import retry_now  # noqa: PLC0415
    from local.snapshots import create_tables  # noqa: PLC0415

    engine = open_engine(Settings.from_env().db_path)
    create_tables(engine)
    n = retry_now(engine, args.file or None)
    print(f"{n} file(s) will be tried again by the next download worker")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    """Show recent runs, download progress and disk space (read-only, never blocks)"""
    from local.status import status_lines  # noqa: PLC0415

    settings = Settings.from_env()
    print("\n".join(status_lines(settings.db_path, settings.download_roots)))
    return 0


def cmd_watch_search(args: argparse.Namespace) -> int:
    """Watch a search live: stage, step, progress. Ctrl+C leaves; nothing stops"""
    from local.watch import live, search_view  # noqa: PLC0415

    settings = Settings.from_env()
    return live(
        lambda: search_view(settings.db_path), interval=args.interval, once=args.once
    )


def cmd_watch_downloads(args: argparse.Namespace) -> int:
    """Watch the downloads live: the queue, and each dataset under way. Ctrl+C leaves"""
    from local.watch import DownloadWatcher, live  # noqa: PLC0415

    settings = Settings.from_env()
    watcher = DownloadWatcher(settings.db_path, dict(settings.download_roots))
    return live(watcher, interval=args.interval, once=args.once)


def _add_watch_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--interval", type=float, default=3.0, help="seconds between refreshes"
    )
    parser.add_argument("--once", action="store_true", help="show it once and exit")


def _add_send_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--send", action="store_true", help="email the report")
    parser.add_argument(
        "--all", action="store_true", help="send to every EMAIL_RECIPIENTS address"
    )
    parser.add_argument("--to", action="append", help="send to this address instead")
    parser.add_argument("--html", type=Path, help="also save the HTML here")


def build_parser() -> argparse.ArgumentParser:
    """Build the argument parser"""
    parser = argparse.ArgumentParser(prog="scm-data", description=__doc__)
    parser.add_argument("-v", "--verbose", action="store_true")
    commands = parser.add_subparsers(dest="command", required=True)

    use_cases = commands.add_parser("use-cases", help=cmd_use_cases.__doc__)
    use_cases.set_defaults(func=cmd_use_cases)

    init_db = commands.add_parser("init-db", help=cmd_init_db.__doc__)
    init_db.set_defaults(func=cmd_init_db)

    test_email = commands.add_parser("test-email", help=cmd_test_email.__doc__)
    test_email.add_argument(
        "--to", action="append", help="send to this address instead (repeatable)"
    )
    test_email.add_argument(
        "--all", action="store_true", help="send to every EMAIL_RECIPIENTS address"
    )
    test_email.add_argument(
        "--dry-run", action="store_true", help="print the email instead of sending"
    )
    test_email.set_defaults(func=cmd_test_email)

    search_ = commands.add_parser("search", help=cmd_search.__doc__)
    search_.add_argument("--use-case", action="append", choices=list(all_use_cases()))
    search_.add_argument("--model", action="append", help="only this model")
    search_.add_argument(
        "--project", action="append", choices=["CMIP5", "CMIP6", "CMIP7"]
    )
    search_.add_argument(
        "--no-search",
        action="store_true",
        help="re-solve what the database holds, without searching ESGF",
    )
    search_.add_argument(
        "--search-only",
        action="append",
        choices=list(all_use_cases()),
        help=(
            "search ESGF for this use case only; the others given by --use-case are "
            "solved from what the database already holds (for staged runs)"
        ),
    )
    search_.add_argument(
        "--first-index-only",
        action="store_true",
        help="stop at the first index to answer (faster, may miss replicas)",
    )
    search_.add_argument("--workers", type=int, default=4)
    _add_send_options(search_)
    search_.set_defaults(func=cmd_search)

    download = commands.add_parser("download", help=cmd_download.__doc__)
    download.add_argument("--run", type=int, help="the run (default: the latest)")
    download.add_argument(
        "--max-hours", type=float, help="stop starting new batches after this long"
    )
    download.add_argument("--workers", type=int, default=8, help="files at once")
    download.add_argument(
        "--per-node", type=int, default=4, help="most files at once per data node"
    )
    download.add_argument(
        "--dry-run",
        action="store_true",
        help="say what would be fetched, fetch nothing",
    )
    download.set_defaults(func=cmd_download)

    retry = commands.add_parser("download-retry", help=cmd_download_retry.__doc__)
    retry.add_argument(
        "--file", type=int, action="append", help="only this file id (default: all)"
    )
    retry.set_defaults(func=cmd_download_retry)

    status = commands.add_parser("status", help=cmd_status.__doc__)
    status.set_defaults(func=cmd_status)

    watch_search = commands.add_parser("watch-search", help=cmd_watch_search.__doc__)
    _add_watch_options(watch_search)
    watch_search.set_defaults(func=cmd_watch_search)

    watch_downloads = commands.add_parser(
        "watch-downloads", help=cmd_watch_downloads.__doc__
    )
    _add_watch_options(watch_downloads)
    watch_downloads.set_defaults(func=cmd_watch_downloads)

    report = commands.add_parser("report", help=cmd_report.__doc__)
    report.add_argument("--run", type=int, help="the run (default: the latest)")
    _add_send_options(report)
    report.set_defaults(func=cmd_report)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run a command"""
    load_env()
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    # esmporium.db.results_to_database logs, at INFO, every dataset whose search record
    # repeats what an earlier one said (esmporium-11 in docs/esmporium-fixes.md).
    for noisy in ("httpx", "httpcore", "alembic", "esmporium.db.results_to_database"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
