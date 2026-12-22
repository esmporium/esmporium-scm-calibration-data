"""
The daily email, built from the database alone

Reading only the database (no network) is the point: the layout can be iterated on,
and an email re-sent, without searching again.

The email, top to bottom:

1. what the run was: when, how narrowed, and whether every search answered;
2. what changed since the previous run of the same scope, on the use cases both
   checked: new model-variants, lost ones (and why: retracted, now failing a check,
   or could not be checked today), and ones satisfied by newer dataset versions; use
   cases checked for the first time are named, not listed;
3. one table per [TableGroup][local.use_cases.TableGroup]: a row per model (`Total`
   first, then CMIP7, CMIP6, CMIP5, models alphabetical), a column per use case or
   experiment (every one, even at zero, except in the scenario tables), and in each
   cell the number of variants satisfying it (after search, not after download); a
   use case this run did not check shows `-`;
4. the groups we could not check (e.g. no node would serve a header);
5. downloads: one summary line, then the model-variants that failed to download and
   need a person to look at them (step 4; a placeholder until then).
"""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from html import escape

from sqlalchemy import Engine

from local.downloading import DownloadStatusReport, FailingVersion, download_status
from local.snapshots import (
    Change,
    ChangeKind,
    DailyRun,
    GroupResult,
    GroupStatus,
    compare_runs,
    get_results,
    previous_run,
)
from local.use_cases import PROJECTS, TABLE_GROUPS, TableGroup, all_use_cases

MAX_LISTED = 60

MAX_URLS = 6
"""Most file URLs listed per failing dataset in the could-not-download table"""

URL_LINE = ("http://", "https://", "... and ")
"""Lines of a cell which the text email puts under the row (URLs, and their count)"""
"""Most items listed in any one section, so a first run does not send a novel"""


@dataclass
class Table:
    """One table's numbers"""

    group: TableGroup
    columns: list[str]
    rows: list[tuple[str, str]]
    """(project, model), in display order"""

    counts: dict[tuple[str, str], dict[str, int]]
    """(project, model) -> column -> number of satisfied variants"""

    totals: dict[str, int] = field(default_factory=dict)

    project_totals: dict[str, dict[str, int]] = field(default_factory=dict)
    """project -> column -> satisfied variants, for every project (zeros included)"""

    not_run: frozenset[str] = frozenset()
    """Columns whose use case this run did not check, shown as `-`"""

    n_hidden: int = 0
    """Columns left out because nothing satisfies them (`hide_empty_columns`)"""

    @property
    def checked(self) -> bool:
        """Whether this run checked any of the table's use cases"""
        return bool(self.columns) and len(self.not_run) < len(self.columns)


@dataclass
class Report:
    """Everything the email says"""

    run: DailyRun
    previous: DailyRun | None
    changes: list[Change]
    tables: list[Table]
    couldnt_check: list[GroupResult]
    downloads: DownloadStatusReport | None = None
    first_checked: list[str] = field(default_factory=list)
    """Use cases this run checked and the previous one did not, by key"""


def _model_order(key: tuple[str, str]) -> tuple[int, str]:
    project, model = key
    era = PROJECTS.index(project) if project in PROJECTS else len(PROJECTS)
    return era, model.lower()


def build_table(
    group: TableGroup,
    rows: Sequence[GroupResult],
    checked: frozenset[str] | None = None,
) -> Table:
    """
    Count the satisfied variants of one table

    Every column is shown, even at zero, so a use case nothing satisfies yet is
    visible, except in tables with `hide_empty_columns` (the scenario tables, too
    wide otherwise), which show only what something satisfies.

    Parameters
    ----------
    group
        The table

    rows
        The run's results

    checked
        The use cases the run checked; the columns of others show `-`. `None`: all.
    """
    keys = {uc.key for uc in group.use_cases}
    variants: dict[tuple[str, str], dict[str, set[str]]] = defaultdict(
        lambda: defaultdict(set)
    )
    for row in rows:
        if row.use_case in keys and row.status == GroupStatus.SATISFIED:
            variants[(row.project, row.model)][row.column].add(row.variant_label)

    counts = {
        model: {column: len(vs) for column, vs in by_column.items()}
        for model, by_column in variants.items()
    }
    present = {column for by_column in counts.values() for column in by_column}
    every = list(group.column_order)
    for use_case in group.use_cases:
        every += [c for c in use_case.columns if c not in every]
    every += sorted(present - set(every))
    columns = [c for c in every if c in present] if group.hide_empty_columns else every
    totals = {c: sum(by.get(c, 0) for by in counts.values()) for c in columns}
    project_totals = {
        project: {
            c: sum(by.get(c, 0) for (p, _), by in counts.items() if p == project)
            for c in columns
        }
        for project in PROJECTS
    }

    not_run = frozenset()
    if checked is not None:
        not_run = frozenset(
            c
            for c in columns
            if (uc := group.use_case_of(c)) is not None and uc.key not in checked
        )
    if (
        group.hide_empty_columns
        and checked is not None
        and not any(uc.key in checked for uc in group.use_cases)
    ):
        # Nothing to count, and nothing to say which columns would have been empty.
        columns, totals, not_run = [], {}, frozenset()

    return Table(
        group=group,
        columns=columns,
        rows=sorted(counts, key=_model_order),
        counts=counts,
        totals=totals,
        project_totals=project_totals,
        not_run=not_run,
        n_hidden=len(every) - len(columns) if columns else 0,
    )


def build_report(engine: Engine, run: DailyRun) -> Report:
    """Gather everything the email says about one run"""
    rows = get_results(engine, run.id)  # type: ignore[arg-type]
    before = previous_run(engine, run)
    changes: list[Change] = []
    first_checked = sorted(run.use_case_keys)
    if before is not None:
        shared = run.use_case_keys & before.use_case_keys
        changes = compare_runs(
            engine,
            [r for r in rows if r.use_case in shared],
            [r for r in get_results(engine, before.id) if r.use_case in shared],  # type: ignore[arg-type]
        )
        first_checked = sorted(run.use_case_keys - before.use_case_keys)
    couldnt = sorted(
        (r for r in rows if r.status == GroupStatus.COULDNT_ANSWER),
        key=lambda r: (
            r.use_case,
            *_model_order((r.project, r.model)),
            r.variant_label,
        ),
    )
    return Report(
        run=run,
        previous=before,
        changes=changes,
        tables=[
            build_table(group, rows, checked=run.use_case_keys)
            for group in TABLE_GROUPS
        ],
        couldnt_check=couldnt,
        downloads=download_status(engine, run),
        first_checked=first_checked,
    )


# --------------------------------------------------------------------- rendering


def subject(report: Report) -> str:
    """Get the email's subject (after the stem)"""
    n = _count_changes(report.changes)
    date = report.run.started_at.strftime("%Y-%m-%d")
    parts = [f"{n[k]} {k.value}" for k in ChangeKind if n[k]]
    scope = "" if report.run.scope == "full" else f" [{report.run.scope}]"
    return f"{date}{scope}: " + (", ".join(parts) if parts else "no changes")


def _count_changes(changes: Sequence[Change]) -> dict[ChangeKind, int]:
    """Count changes by kind"""
    out = dict.fromkeys(ChangeKind, 0)
    for change in changes:
        out[change.kind] += 1
    return out


REASON_LENGTH = 200
"""Longest reason shown in the email; the full one is in the run's explanation files"""


def _short(reason: str, limit: int = REASON_LENGTH) -> str:
    """Cut a reason to each part's first sentence, and to `limit` characters"""
    parts = []
    for part in reason.split("; "):
        first = part.split(". ")[0].rstrip(".")
        if first not in parts:
            parts.append(first)
    text = "; ".join(parts)
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "\u2026"


def _who(row: GroupResult, group_label: str) -> str:
    exp = (
        f" {row.experiment}" if row.experiment and row.experiment != row.column else ""
    )
    return f"{group_label}: {row.model} {row.variant_label}{exp} ({row.project})"


def _column_label(row: GroupResult) -> str:
    for group in TABLE_GROUPS:
        if any(uc.key == row.use_case for uc in group.use_cases):
            return group.label(row.column)
    return row.column  # pragma: no cover


def _run_line(report: Report) -> str:
    run = report.run
    when = run.started_at.strftime("%Y-%m-%d %H:%M UTC")
    took = ""
    if run.finished_at is not None:
        minutes = (run.finished_at - run.started_at).total_seconds() / 60
        took = f", took {minutes:.0f} min"
    commit = (run.esmporium_commit or "unknown")[:7]
    return (
        f"Run {run.id}, started {when}{took}. Scope: {run.scope}. esmporium {commit}."
    )


def _completeness(report: Report) -> list[str]:
    unanswered = json.loads(report.run.unanswered)
    if report.run.complete:
        return ["Every search was answered."]
    if not unanswered:
        return ["No search was made this run (re-solved from the database)."]
    lines = [
        f"{len(unanswered)} search(es) got no answer from any index, so anything "
        "'lost' below may only be missing today:"
    ]
    return lines + unanswered[:MAX_LISTED]


USE_CASE_NAMES = {
    "zec-1pct": "ZEC 1pct",
    "zec-bell": "ZEC bell",
    "erf-transient": "ERF transient",
    "erf-timeslice": "ERF timeslice",
    "tas-scenario-anomalies": "tas scenarios",
    "energy-balance-scenario-anomalies": "energy balance",
    "carbon-closure": "carbon closure",
}
"""How a use case without a column of its own is named in a sentence"""


def _use_case_name(key: str) -> str:
    use_case = all_use_cases().get(key)
    if use_case is not None and use_case.column is not None:
        return use_case.column
    return USE_CASE_NAMES.get(key, key)


def _first_checked_line(report: Report) -> list[str]:
    if not report.first_checked:
        return []
    names = ", ".join(_use_case_name(k) for k in report.first_checked)
    against = (
        f"not in run {report.previous.id}" if report.previous is not None else "so far"
    )
    return [
        f"Checked for the first time ({against}): {names}. "
        "What satisfies them is counted in the tables, not listed here."
    ]


def _change_lines(report: Report) -> list[str]:
    first = _first_checked_line(report)
    if report.previous is None:
        return first or ["First run of this scope: nothing to compare against yet."]
    since = report.previous.started_at.strftime("%Y-%m-%d %H:%M UTC")
    if not report.changes:
        return [f"No changes since run {report.previous.id} ({since}).", *first]
    lines = [*first, f"Since run {report.previous.id} ({since}):"]
    for change in report.changes[:MAX_LISTED]:
        row = change.now if change.kind != ChangeKind.LOST else change.before
        assert row is not None  # noqa: S101
        who = _who(row, _column_label(row))
        if change.kind == ChangeKind.NEW:
            lines.append(f"+ {who}")
        elif change.kind == ChangeKind.LOST:
            lines.append(f"- {who}: {_short(change.why)}")
        else:
            lines.append(f"~ {who}: now satisfied by different dataset versions")
    if len(report.changes) > MAX_LISTED:
        lines.append(f"... and {len(report.changes) - MAX_LISTED} more")
    return lines


@dataclass
class Listing:
    """
    A table of model-variants: one row each

    A cell may hold several lines, separated by newlines.
    """

    headers: list[str]
    rows: list[list[str]]
    n_more: int = 0
    """Rows left out after MAX_LISTED"""


SHORT_NAMES = {
    "erf-transient": "ERF",
    "erf-timeslice": "ERF",
    "tas-scenario-anomalies": "tas scenarios",
    "energy-balance-scenario-anomalies": "energy balance",
    "carbon-closure": "carbon closure",
}
"""How a use case whose columns are experiments is named in a 'use cases' cell"""

COULDNT_REASONS = {
    "needs_find_parents": "parent (control) not found",
    "needs_enrichment": "time information not yet recorded",
    "needs_find_aux": "cell areas / fractions not linked",
    "node_not_serving": "data node not serving the file",
    "header_too_large": "file header too large to read",
    "cmip5_branch_units": "CMIP5 branch time has no units (needs fix)",
}
"""Short forms of why a group could not be checked, by esmporium's status"""


def _use_cases(rows: Iterable[GroupResult]) -> str:
    """Name the use cases (and experiments) some rows are about, e.g. `ECS, TCR`"""
    plain: list[str] = []
    grouped: dict[str, list[str]] = {}
    for row in rows:
        label = _column_label(row)
        short = SHORT_NAMES.get(row.use_case)
        if short is None:
            if label not in plain:
                plain.append(label)
        elif label not in grouped.setdefault(short, []):
            grouped[short].append(label)
    parts = [", ".join(plain)] if plain else []
    parts += [f"{short}: {', '.join(labels)}" for short, labels in grouped.items()]
    return "; ".join(parts)


def _by_model_variant(
    rows: Iterable[GroupResult],
) -> dict[tuple[str, str, str], list[GroupResult]]:
    """Gather rows by (project, model, variant), in the tables' order"""
    out: dict[tuple[str, str, str], list[GroupResult]] = {}
    for row in rows:
        out.setdefault((row.project, row.model, row.variant_label), []).append(row)
    return dict(
        sorted(out.items(), key=lambda kv: (*_model_order(kv[0][:2]), kv[0][2]))
    )


def _couldnt_listing(report: Report) -> Listing | None:
    """List the model-variants found but not checked, and why"""
    if not report.couldnt_check:
        return None
    rows = []
    for (project, model, variant), group in _by_model_variant(
        report.couldnt_check
    ).items():
        reasons: list[str] = []
        for row in group:
            status = row.reason.split(";")[0].strip()
            reason = COULDNT_REASONS.get(status) or _short(row.reason, 80)
            if reason not in reasons:
                reasons.append(reason)
        rows.append([model, variant, project, _use_cases(group), "; ".join(reasons)])
    return Listing(
        headers=["model", "variant", "era", "use cases", "reason"],
        rows=rows[:MAX_LISTED],
        n_more=max(0, len(rows) - MAX_LISTED),
    )


def _size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1000 or unit == "TB":  # noqa: PLR2004
            return f"{n:.1f} {unit}" if unit != "B" else f"{n:.0f} B"
        n /= 1000
    raise AssertionError  # pragma: no cover


def _download_summary(report: Report) -> str:
    """Say in one line how far the downloads have got"""
    status = report.downloads
    if status is None or status.n_files == 0:
        return "Nothing chosen to download yet."
    return (
        f"{status.n_done:,} of {status.n_files:,} files downloaded "
        f"({_size(status.bytes_done)} of {_size(status.bytes_total)}); "
        f"{status.n_waiting:,} waiting to retry, "
        f"{status.n_attention:,} need attention."
    )


def _paths(version: FailingVersion) -> list[str]:
    """
    Get the full path of what failed, to paste into the ESGF Slack and ask

    Each failing file's URL, or the dataset id (with its version) when the search
    recorded no URL at all.
    """
    if version.no_files:
        return [version.full_id]
    more = len(version.urls) - MAX_URLS
    extra = [f"... and {more} more URL(s)"] if more > 0 else []
    return version.urls[:MAX_URLS] + extra


def _download_listing(report: Report) -> Listing | None:
    """List the model-variants satisfied but not downloadable"""
    status = report.downloads
    if status is None or not status.attention:
        return None
    by_key: dict[tuple[str, str, str], list] = {}
    for each in status.attention:
        row = each.group
        by_key.setdefault((row.project, row.model, row.variant_label), []).append(each)

    rows = []
    for key in sorted(by_key, key=lambda k: (*_model_order(k[:2]), k[2])):
        project, model, variant = key
        groups = by_key[key]
        failing: dict[str, object] = {}
        for each in groups:
            for version in each.failing:
                failing.setdefault(version.dataset_id, version)
        what, reasons, nodes = [], [], []
        since = None
        for version in failing.values():
            if version.no_files:
                what.append(f"{version.experiment} {version.variable}: no file URLs")
            else:
                what.append(
                    f"{version.experiment} {version.variable}: "
                    f"{version.n_failing} of {version.n_files} files"
                )
            for reason in version.reasons:
                if (short := _short(reason, 100)) not in reasons:
                    reasons.append(short)
            reasons += _paths(version)
            nodes += [n for n in version.data_nodes if n not in nodes]
            if version.since is not None and (since is None or version.since < since):
                since = version.since
        rows.append(
            [
                model,
                variant,
                project,
                _use_cases(each.group for each in groups),
                "\n".join(what),
                "\n".join(reasons),
                ", ".join(nodes),
                since.strftime("%Y-%m-%d") if since else "",
            ]
        )
    return Listing(
        headers=[
            "model",
            "variant",
            "era",
            "use cases",
            "failing",
            "reason",
            "node",
            "since",
        ],
        rows=rows[:MAX_LISTED],
        n_more=max(0, len(rows) - MAX_LISTED),
    )


# HTML ---------------------------------------------------------------------------

CELL = "border:1px solid #bbb;padding:3px 7px;"
HEAD = CELL + "background:#e8e8e8;font-weight:600;"


def _html_list(lines: Sequence[str]) -> str:
    return "".join(f"<div>{escape(line)}</div>" for line in lines)


def _html_listing(listing: Listing | None, empty: str) -> str:
    """Render a listing"""
    if listing is None:
        return f"<p>{escape(empty)}</p>"
    head = "".join(
        f'<th style="{HEAD}text-align:left">{escape(h)}</th>' for h in listing.headers
    )

    def cell(value: str) -> str:
        text = "<br>".join(escape(line) for line in value.split("\n"))
        # A URL has no spaces to wrap at: let it break anywhere rather than widen
        # the table off the screen.
        return (
            f'<td style="{CELL}vertical-align:top;overflow-wrap:anywhere;'
            f'word-break:break-word">{text}</td>'
        )

    rows = "".join(
        "<tr>" + "".join(cell(v) for v in row) + "</tr>" for row in listing.rows
    )
    more = f"<p>... and {listing.n_more} more</p>" if listing.n_more else ""
    return (
        '<table style="border-collapse:collapse;font-size:13px">'
        f"<tr>{head}</tr>{rows}</table>{more}"
    )


def _cell(table: Table, column: str, values: dict[str, int], *, total: bool) -> str:
    """One cell: `-` if not checked, the count, or (outside Total) blank for none"""
    if column in table.not_run:
        return "-"
    value = values.get(column, 0)
    return str(value) if value or total else ""


def _table_notes(table: Table) -> list[str]:
    notes = []
    if table.not_run:
        notes.append("- : not checked in this run.")
    if table.n_hidden:
        notes.append(f"{table.n_hidden} other experiment(s): none found.")
    return notes


def _html_table(table: Table) -> str:
    if not table.checked:
        return "<p><i>Not checked in this run.</i></p>"

    head = f'<th style="{HEAD}text-align:left">model</th>' + "".join(
        f'<th style="{HEAD}">{escape(table.group.label(c))}</th>' for c in table.columns
    )

    def cells(values: dict[str, int], *, total: bool = False) -> str:
        return "".join(
            f'<td style="{CELL}text-align:right">'
            f"{_cell(table, c, values, total=total)}</td>"
            for c in table.columns
        )

    rows = [
        f'<tr style="font-weight:700;background:#f4f4f4">'
        f'<td style="{CELL}">Total</td>{cells(table.totals, total=True)}</tr>'
    ] + [
        f'<tr style="background:#f4f4f4">'
        f'<td style="{CELL}">{escape(project)} total</td>'
        f"{cells(values, total=True)}</tr>"
        for project, values in table.project_totals.items()
    ]
    last_project = None
    for project, model in table.rows:
        top = "border-top:2px solid #666;" if project != last_project else ""
        last_project = project
        rows.append(
            f'<tr style="{top}"><td style="{CELL}">{escape(model)} '
            f'<span style="color:#888">({escape(project)})</span></td>'
            f"{cells(table.counts[(project, model)])}</tr>"
        )

    notes = "".join(
        f'<p style="color:#555;margin:4px 0">{escape(n)}</p>'
        for n in _table_notes(table)
    )
    return (
        '<table style="border-collapse:collapse;font-size:13px">'
        f"<tr>{head}</tr>{''.join(rows)}</table>{notes}"
    )


def render_html(report: Report) -> str:
    """Render the email as HTML, with inline styles (mail clients drop stylesheets)"""
    h2 = 'style="font-size:16px;margin:22px 0 6px"'
    parts = [
        '<html><body style="font-family:Arial,sans-serif;font-size:14px;color:#222">',
        f'<p style="color:#555">{escape(_run_line(report))}<br>'
        f"{'<br>'.join(escape(x) for x in _completeness(report))}</p>",
        f"<h2 {h2}>What changed</h2>",
        _html_list(_change_lines(report)),
    ]
    for table in report.tables:
        parts += [f"<h2 {h2}>{escape(table.group.title)}</h2>", _html_table(table)]
    parts += [
        f"<h2 {h2}>Could not check</h2>",
        '<p style="color:#555;margin:0 0 4px">Found by the search, but a check could '
        "not be made (e.g. no node would serve a file header). Not counted above; "
        "tried again tomorrow.</p>",
        _html_listing(_couldnt_listing(report), "None."),
        f"<h2 {h2}>Downloads</h2>",
        f"<p>{escape(_download_summary(report))}</p>",
        '<p style="color:#555;margin:0 0 4px">Satisfy the requirements, but could '
        "not be downloaded and need looking at:</p>",
        _html_listing(_download_listing(report), "None."),
        "</body></html>",
    ]
    return "\n".join(parts)


# Text ---------------------------------------------------------------------------


def _text_table(table: Table) -> list[str]:
    if not table.checked:
        return ["Not checked in this run."]
    labels = [table.group.label(c) for c in table.columns]
    names = (
        ["Total"]
        + [f"{p} total" for p in table.project_totals]
        + [f"{m} ({p})" for p, m in table.rows]
    )
    width = max(len(n) for n in names)
    widths = [max(len(label), 3) for label in labels]

    def line(name: str, values: dict[str, int], *, total: bool = False) -> str:
        cells = (
            f"{_cell(table, c, values, total=total):>{w}}"
            for c, w in zip(table.columns, widths)
        )
        return f"{name:<{width}}  " + "  ".join(cells)

    out = [
        f"{'model':<{width}}  "
        + "  ".join(f"{lab:>{w}}" for lab, w in zip(labels, widths))
    ]
    out.append(line("Total", table.totals, total=True))
    out += [
        line(f"{p} total", values, total=True)
        for p, values in table.project_totals.items()
    ]
    out += [line(f"{m} ({p})", table.counts[(p, m)]) for p, m in table.rows]
    return out + _table_notes(table)


def _text_listing(listing: Listing | None, empty: str) -> list[str]:
    """Render a listing as plain text, one model-variant per line"""
    if listing is None:
        return [empty]
    out = [" | ".join(listing.headers)]
    for row in listing.rows:
        # URLs on lines of their own under the row, whole, so they copy cleanly.
        cells, urls = [], []
        for value in row:
            lines = value.split("\n")
            urls += [line for line in lines if line.startswith(URL_LINE)]
            kept = [line for line in lines if not line.startswith(URL_LINE)]
            cells.append(", ".join(kept))
        out.append(" | ".join(cells))
        out += [f"    {url}" for url in urls]
    if listing.n_more:
        out.append(f"... and {listing.n_more} more")
    return out


def render_text(report: Report) -> str:
    """Render the email as plain text"""
    out = [_run_line(report), *_completeness(report), "", "WHAT CHANGED"]
    out += _change_lines(report)
    for table in report.tables:
        out += ["", table.group.title.upper(), *_text_table(table)]
    out += ["", "COULD NOT CHECK", *_text_listing(_couldnt_listing(report), "None.")]
    out += ["", "DOWNLOADS", _download_summary(report), "", "COULD NOT DOWNLOAD"]
    out += _text_listing(_download_listing(report), "None.")
    return "\n".join(out) + "\n"
