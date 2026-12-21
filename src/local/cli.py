"""
The command line: `uv run scm-data <command>`

Commands so far:

- `use-cases`: list every table, use case and the searches each requirement compiles
  to. Offline.
- `init-db`: create the database (if new) and migrate it to esmporium's schema.
- `test-email`: send a sample email, to check the mail path end to end. By default
  only to the first recipient, so testing does not fill everybody's inbox.

The daily search, report and download commands join this as they are built.
"""

from __future__ import annotations

import argparse
import datetime
import logging
import sys
from collections.abc import Sequence
from html import escape

from local.emailing import EmailSettings, build_message, send_message
from local.settings import Settings, load_env
from local.use_cases import TABLE_GROUPS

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
    recipients = tuple(args.to) if args.to else settings.require_recipients()
    if not args.to and not args.all:
        recipients = recipients[:1]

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

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Run a command"""
    load_env()
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    for noisy in ("httpx", "httpcore", "alembic"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
