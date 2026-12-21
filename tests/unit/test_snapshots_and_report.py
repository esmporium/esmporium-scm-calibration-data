"""
Tests of comparing runs and of building the report, against a temporary database
"""

import json

import pytest
from sqlmodel import Session

from local.database import open_engine
from local.report import build_report, build_table, render_html, render_text, subject
from local.snapshots import (
    ChangeKind,
    DailyRun,
    GroupResult,
    GroupStatus,
    compare_runs,
    create_tables,
    get_results,
    previous_run,
)
from local.use_cases import TABLE_GROUPS


@pytest.fixture
def engine(tmp_path):
    engine = open_engine(tmp_path / "test.sqlite")
    create_tables(engine)
    return engine


def row(  # noqa: PLR0913
    use_case="tcr",
    column="TCR",
    project="CMIP6",
    model="MIROC6",
    variant="r1i1p1f1",
    experiment=None,
    status=GroupStatus.SATISFIED,
    ids=(1, 2),
    reason="",
):
    return GroupResult(
        run_id=0,
        use_case=use_case,
        requirement_hash="h",
        column=column,
        project=project,
        model=model,
        variant_label=variant,
        experiment=experiment,
        status=status,
        reason=reason,
        version_ids=json.dumps(list(ids)),
    )


def store(engine, scope, rows, complete=True):
    with Session(engine) as session:
        run = DailyRun(scope=scope, use_cases="tcr", complete=complete)
        session.add(run)
        session.commit()
        session.refresh(run)
        for each in rows:
            each.run_id = run.id
            session.add(each)
        run.finished_at = run.started_at
        session.add(run)
        session.commit()
        session.refresh(run)
    return run


def test_compare_runs(engine):
    before = [
        row(model="KEPT"),
        row(model="LOST"),
        row(model="UNCHECKED"),
        row(model="UPDATED", ids=(1,)),
        row(model="GONE"),
    ]
    now = [
        row(model="KEPT"),
        row(model="NEW"),
        row(model="LOST", status=GroupStatus.UNSATISFIED, reason="no control"),
        row(model="UNCHECKED", status=GroupStatus.COULDNT_ANSWER, reason="headers"),
        row(model="UPDATED", ids=(1, 3)),
    ]
    changes = compare_runs(engine, now, before)
    by_model = {(c.now or c.before).model: c for c in changes}

    assert set(by_model) == {"NEW", "LOST", "UNCHECKED", "UPDATED", "GONE"}
    assert by_model["NEW"].kind == ChangeKind.NEW
    assert by_model["UPDATED"].kind == ChangeKind.UPDATED
    assert by_model["LOST"].why == "unsatisfied: no control"
    assert by_model["UNCHECKED"].why.startswith("could not be checked today")
    assert by_model["GONE"].why == "no longer found by the search"
    # New first, then lost, then updated.
    assert changes[0].kind == ChangeKind.NEW
    assert changes[-1].kind == ChangeKind.UPDATED


def test_previous_run_only_matches_scope_and_prefers_complete(engine):
    first = store(engine, "full", [row()])
    store(engine, "models=MIROC6", [row()])
    store(engine, "full", [row()], complete=False)
    latest = store(engine, "full", [row()])

    assert previous_run(engine, latest).id == first.id
    assert previous_run(engine, first) is None


def test_build_table_counts_variants_and_orders_rows():
    group = TABLE_GROUPS[0]
    rows = [
        row(model="MIROC6", variant="r1i1p1f1"),
        row(model="MIROC6", variant="r2i1p1f1"),
        row(model="MIROC6", variant="r2i1p1f1"),  # same variant twice counts once
        row(use_case="ecs", column="ECS", model="MIROC6"),
        row(project="CMIP7", model="ZZ-ESM"),
        row(project="CMIP5", model="AA-ESM"),
        row(model="NOPE", status=GroupStatus.UNSATISFIED),
        row(
            use_case="zec-bell",
            column="esm-bell-750PgC",
            experiment="esm-bell-750PgC",
        ),
        row(use_case="erf-timeslice", column="piClim-4xCO2"),  # another table
    ]
    table = build_table(group, rows)

    # CMIP7 first, then CMIP6, then CMIP5; unsatisfied models are not rows.
    assert table.rows == [("CMIP7", "ZZ-ESM"), ("CMIP6", "MIROC6"), ("CMIP5", "AA-ESM")]
    # In the group's order; empty columns dropped; other tables' columns ignored.
    assert table.columns == ["ECS", "TCR", "esm-bell-750PgC"]
    assert table.counts[("CMIP6", "MIROC6")] == {
        "TCR": 2,
        "ECS": 1,
        "esm-bell-750PgC": 1,
    }
    assert table.totals == {"ECS": 1, "TCR": 4, "esm-bell-750PgC": 1}


def test_report_renders(engine):
    store(engine, "full", [row(model="MIROC6")])
    run = store(
        engine,
        "full",
        [
            row(model="MIROC6"),
            row(model="ACCESS-CM2"),
            row(
                model="X",
                status=GroupStatus.COULDNT_ANSWER,
                reason="needs_enrichment; tas: #3 ('CMIP6.a.b', v20190101) needs it",
            ),
        ],
    )
    report = build_report(engine, run)

    assert [c.kind for c in report.changes] == [ChangeKind.NEW]
    assert subject(report).endswith(": 1 new")

    text = render_text(report)
    assert "+ TCR: ACCESS-CM2 r1i1p1f1 (CMIP6)" in text
    lines = text.splitlines()
    total = lines.index("CLIMATE RESPONSE: ECS, TCR, TCRE AND ZEC") + 2
    assert lines[total].startswith("Total")
    assert "X | r1i1p1f1 | CMIP6 | TCR | time information unreadable | " in text

    assert text.splitlines()[text.splitlines().index("COULD NOT CHECK") + 2].endswith(
        "| CMIP6.a.b"
    )
    html = render_html(report)
    assert html.index("Total") < html.index("ACCESS-CM2 <span")
    assert get_results(engine, run.id)


def test_plan_does_not_lock_itself(engine, tmp_path):
    # esmporium's SQLite setup makes every session take the write lock, so a session
    # opened inside another deadlocks until the busy timeout ("database is locked").
    from local.downloading import download_status, plan  # noqa: PLC0415

    run = store(engine, "full", [row(ids=(12345,))])
    to_fetch, held, skipped = plan(engine, run, {"CMIP6": tmp_path / "cmip6"})
    assert (to_fetch, held, skipped) == ([], [], [])
    assert download_status(engine, run).n_files == 0


def test_status_reads_without_locking(engine, tmp_path):
    from local.status import status_lines  # noqa: PLC0415

    store(engine, "full", [row(model="MIROC6")])
    text = "\n".join(status_lines(tmp_path / "test.sqlite", {}))

    assert "run 1: full" in text
    assert "tcr" in text
    assert "1 satisfied" in text
    assert "worker: not running" in text
    assert "no DOWNLOAD_ROOT_CMIPx set" in text


def test_waits_an_hour_for_the_write_lock(engine):
    # esmporium's default of five minutes killed the first full searches.
    from sqlalchemy import text  # noqa: PLC0415

    from local.database import BUSY_TIMEOUT_MS  # noqa: PLC0415

    with engine.connect() as connection:
        assert connection.execute(text("PRAGMA busy_timeout")).scalar() == (
            BUSY_TIMEOUT_MS
        )
