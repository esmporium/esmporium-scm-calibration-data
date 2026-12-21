"""
The daily email, built from the database alone

Reading only the database (no network) is the point: the layout can be iterated on,
and an email re-sent, without searching again.

The email, top to bottom:

1. what the run was: when, how narrowed, and whether every search answered;
2. what changed since the previous run of the same scope: new model-variants, lost
   ones (and why: retracted, now failing a check, or could not be checked today), and
   ones satisfied by newer dataset versions;
3. one table per [TableGroup][local.use_cases.TableGroup]: a row per model (`Total`
   first, then CMIP7, CMIP6, CMIP5, models alphabetical), a column per use case or
   experiment, and in each cell the number of variants satisfying it (after search,
   not after download);
4. the groups we could not check (e.g. no node would serve a header);
5. downloads: one summary line, then the model-variants that failed to download and
   need a person to look at them (step 4; a placeholder until then).
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from html import escape

from sqlalchemy import Engine

from local.downloading import DownloadStatusReport, download_status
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
from local.use_cases import PROJECTS, TABLE_GROUPS, TableGroup

MAX_LISTED = 60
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


@dataclass
class Report:
    """Everything the email says"""

    run: DailyRun
    previous: DailyRun | None
    changes: list[Change]
    tables: list[Table]
    couldnt_check: list[GroupResult]
    downloads: DownloadStatusReport | None = None


def _model_order(key: tuple[str, str]) -> tuple[int, str]:
    project, model = key
    era = PROJECTS.index(project) if project in PROJECTS else len(PROJECTS)
    return era, model.lower()


def build_table(group: TableGroup, rows: Sequence[GroupResult]) -> Table:
    """
    Count the satisfied variants of one table

    Columns with nothing in them are left out, so the ERF and scenario tables show
    the experiments somebody ran rather than every name we search for.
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
    columns = [c for c in group.column_order if c in present]
    columns += sorted(present - set(columns))
    totals = {c: sum(by.get(c, 0) for by in counts.values()) for c in columns}

    return Table(
        group=group,
        columns=columns,
        rows=sorted(counts, key=_model_order),
        counts=counts,
        totals=totals,
    )


def build_report(engine: Engine, run: DailyRun) -> Report:
    """Gather everything the email says about one run"""
    rows = get_results(engine, run.id)  # type: ignore[arg-type]
    before = previous_run(engine, run)
    changes = (
        compare_runs(engine, rows, get_results(engine, before.id))  # type: ignore[arg-type]
        if before is not None
        else []
    )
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
        tables=[build_table(group, rows) for group in TABLE_GROUPS],
        couldnt_check=couldnt,
        downloads=download_status(engine, run),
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


def _change_lines(report: Report) -> list[str]:
    if report.previous is None:
        return ["First run of this scope: nothing to compare against yet."]
    since = report.previous.started_at.strftime("%Y-%m-%d %H:%M UTC")
    if not report.changes:
        return [f"No changes since run {report.previous.id} ({since})."]
    lines = [f"Since run {report.previous.id} ({since}):"]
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
    A table of model-variants: one row each, the dataset ids in the last column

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
    "needs_enrichment": "time information unreadable",
    "needs_find_aux": "cell areas / fractions not linked",
}
"""Short forms of why a group could not be checked, by esmporium's status"""

_DATASET_ID = re.compile(r"\('([^']+)', v[0-9]+\)")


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
        ids: list[str] = []
        for row in group:
            status = row.reason.split(";")[0].strip()
            reason = COULDNT_REASONS.get(status) or _short(row.reason, 80)
            if reason not in reasons:
                reasons.append(reason)
            for each in _DATASET_ID.findall(row.reason):
                if each not in ids:
                    ids.append(each)
        rows.append(
            [
                model,
                variant,
                project,
                _use_cases(group),
                "; ".join(reasons),
                "\n".join(ids),
            ]
        )
    return Listing(
        headers=["model", "variant", "era", "use cases", "reason", "dataset id"],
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
        what, reasons, nodes, ids = [], [], [], []
        since = None
        for dataset_id, version in failing.items():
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
            nodes += [n for n in version.data_nodes if n not in nodes]
            if version.since is not None and (since is None or version.since < since):
                since = version.since
            ids.append(dataset_id)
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
                "\n".join(ids),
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
            "dataset id",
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
    """Render a listing; the last column (dataset ids) small and grey"""
    if listing is None:
        return f"<p>{escape(empty)}</p>"
    last = len(listing.headers) - 1
    head = "".join(
        f'<th style="{HEAD}text-align:left">{escape(h)}</th>' for h in listing.headers
    )

    def cell(i: int, value: str) -> str:
        extra = "font-size:11px;color:#777;font-family:monospace;" if i == last else ""
        text = "<br>".join(escape(line) for line in value.split("\n"))
        return f'<td style="{CELL}{extra}vertical-align:top">{text}</td>'

    rows = "".join(
        "<tr>" + "".join(cell(i, v) for i, v in enumerate(row)) + "</tr>"
        for row in listing.rows
    )
    more = f"<p>... and {listing.n_more} more</p>" if listing.n_more else ""
    return (
        '<table style="border-collapse:collapse;font-size:13px">'
        f"<tr>{head}</tr>{rows}</table>{more}"
    )


def _html_table(table: Table) -> str:
    if not table.rows:
        return "<p><i>No model satisfies any of these yet.</i></p>"

    head = f'<th style="{HEAD}text-align:left">model</th>' + "".join(
        f'<th style="{HEAD}">{escape(table.group.label(c))}</th>' for c in table.columns
    )

    def cells(values: dict[str, int]) -> str:
        return "".join(
            f'<td style="{CELL}text-align:right">{values.get(c) or ""}</td>'
            for c in table.columns
        )

    rows = [
        f'<tr style="font-weight:700;background:#f4f4f4">'
        f'<td style="{CELL}">Total</td>{cells(table.totals)}</tr>'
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

    return (
        '<table style="border-collapse:collapse;font-size:13px">'
        f"<tr>{head}</tr>{''.join(rows)}</table>"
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
    if not table.rows:
        return ["No model satisfies any of these yet."]
    labels = [table.group.label(c) for c in table.columns]
    names = ["Total"] + [f"{m} ({p})" for p, m in table.rows]
    width = max(len(n) for n in names)
    widths = [max(len(label), 3) for label in labels]

    def line(name: str, values: dict[str, int]) -> str:
        cells = (f"{values.get(c) or '':>{w}}" for c, w in zip(table.columns, widths))
        return f"{name:<{width}}  " + "  ".join(cells)

    out = [
        f"{'model':<{width}}  "
        + "  ".join(f"{lab:>{w}}" for lab, w in zip(labels, widths))
    ]
    out.append(line("Total", table.totals))
    out += [line(f"{m} ({p})", table.counts[(p, m)]) for p, m in table.rows]
    return out


def _text_listing(listing: Listing | None, empty: str) -> list[str]:
    """Render a listing as plain text, one model-variant per line"""
    if listing is None:
        return [empty]
    out = [" | ".join(listing.headers)]
    out += [" | ".join(v.replace("\n", ", ") for v in row) for row in listing.rows]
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
