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
from collections import defaultdict
from collections.abc import Sequence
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


def _couldnt_lines(report: Report) -> list[str]:
    if not report.couldnt_check:
        return ["None."]
    lines = []
    for row in report.couldnt_check[:MAX_LISTED]:
        lines.append(f"{_who(row, _column_label(row))}: {_short(row.reason)}")
    if len(report.couldnt_check) > MAX_LISTED:
        lines.append(f"... and {len(report.couldnt_check) - MAX_LISTED} more")
    return lines


def _size(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1000 or unit == "TB":  # noqa: PLR2004
            return f"{n:.1f} {unit}" if unit != "B" else f"{n:.0f} B"
        n /= 1000
    raise AssertionError  # pragma: no cover


def _download_lines(report: Report) -> list[str]:
    status = report.downloads
    if status is None or status.n_files == 0:
        return ["Nothing chosen to download yet."]
    lines = [
        f"{status.n_done:,} of {status.n_files:,} files downloaded "
        f"({_size(status.bytes_done)} of {_size(status.bytes_total)}); "
        f"{status.n_waiting:,} waiting to retry, "
        f"{status.n_attention:,} need attention."
    ]
    attention = status.attention
    if not attention:
        return lines
    lines.append("")
    lines.append(
        f"{len(attention)} model-variant(s) satisfy the requirements but could not "
        "be downloaded, and need looking at:"
    )
    for each in attention[:MAX_LISTED]:
        row = each.group
        bits = []
        if each.n_attention:
            bits.append(f"{each.n_attention} of {each.n_files} file(s) failing")
        if each.versions_without_files:
            bits.append(
                f"{each.versions_without_files} dataset version(s) with no file "
                "URLs recorded"
            )
        if each.reasons:
            bits.append("; ".join(each.reasons[:2]))
        if each.data_nodes:
            bits.append("tried " + ", ".join(each.data_nodes))
        lines.append(f"{_who(row, _column_label(row))}: {'. '.join(bits)}")
    if len(attention) > MAX_LISTED:
        lines.append(f"... and {len(attention) - MAX_LISTED} more")
    return lines


# HTML ---------------------------------------------------------------------------

CELL = "border:1px solid #bbb;padding:3px 7px;"
HEAD = CELL + "background:#e8e8e8;font-weight:600;"


def _html_list(lines: Sequence[str]) -> str:
    return "".join(f"<div>{escape(line)}</div>" for line in lines)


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
        _html_list(_couldnt_lines(report)),
        f"<h2 {h2}>Downloads</h2>",
        _html_list(_download_lines(report)),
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


def render_text(report: Report) -> str:
    """Render the email as plain text"""
    out = [_run_line(report), *_completeness(report), "", "WHAT CHANGED"]
    out += _change_lines(report)
    for table in report.tables:
        out += ["", table.group.title.upper(), *_text_table(table)]
    out += ["", "COULD NOT CHECK", *_couldnt_lines(report)]
    out += ["", "DOWNLOADS", *_download_lines(report)]
    return "\n".join(out) + "\n"
