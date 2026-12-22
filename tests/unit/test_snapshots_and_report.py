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


def store(engine, scope, rows, complete=True, use_cases="tcr"):
    with Session(engine) as session:
        run = DailyRun(scope=scope, use_cases=use_cases, complete=complete)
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
    # Every column, in the group's order, even at zero; other tables' ignored.
    assert table.columns == list(group.column_order)
    assert "piClim-4xCO2" not in table.columns
    assert table.counts[("CMIP6", "MIROC6")] == {
        "TCR": 2,
        "ECS": 1,
        "esm-bell-750PgC": 1,
    }
    assert table.totals["TCR"] == 4
    assert table.totals["TCRE flat10"] == 0
    # A total per era under the Total, every era, zeros included.
    assert list(table.project_totals) == ["CMIP7", "CMIP6", "CMIP5"]
    assert {p: t["TCR"] for p, t in table.project_totals.items()} == {
        "CMIP7": 1,
        "CMIP6": 2,
        "CMIP5": 1,
    }
    assert table.project_totals["CMIP7"]["ECS"] == 0
    assert table.not_run == frozenset()


def test_scenario_tables_hide_empty_columns():
    group = next(g for g in TABLE_GROUPS if g.key == "tas-scenarios")
    rows = [
        row(use_case="tas-scenario-anomalies", column="ssp245", experiment="ssp245")
    ]

    table = build_table(group, rows, checked=frozenset({"tas-scenario-anomalies"}))
    assert table.columns == ["ssp245"]
    assert table.n_hidden == len(group.column_order) - 1

    not_checked = build_table(group, rows, checked=frozenset({"ecs"}))
    assert not not_checked.checked


def test_unchecked_use_cases_show_a_dash(engine):
    run = store(
        engine,
        "full;use_cases=ecs",
        [row(use_case="ecs", column="ECS")],
        use_cases="ecs",
    )
    text = render_text(build_report(engine, run))
    lines = text.splitlines()
    header = lines.index("CLIMATE RESPONSE: ECS, TCR, TCRE AND ZEC") + 1
    total = lines[header + 1].split()
    assert lines[header].split()[1:3] == ["ECS", "TCR"]
    assert total[1:3] == ["1", "-"]
    assert "- : not checked in this run." in text
    assert "Not checked in this run." in text


def test_stages_compare_on_shared_use_cases(engine):
    ecs = row(use_case="ecs", column="ECS")
    first = store(engine, "full;use_cases=ecs", [ecs], use_cases="ecs")
    second = store(
        engine,
        "full;use_cases=ecs+tcr",
        [row(use_case="ecs", column="ECS"), row(model="NEWTCR")],
        use_cases="ecs,tcr",
    )
    store(engine, "models=MIROC6", [row()], use_cases="ecs,tcr")

    assert previous_run(engine, second).id == first.id
    report = build_report(engine, second)
    # TCR is new to the comparison: named once, not listed model by model.
    assert report.changes == []
    assert report.first_checked == ["tcr"]
    text = render_text(report)
    assert "Checked for the first time (not in run 1): TCR." in text
    assert "NEWTCR" not in text.split("CLIMATE RESPONSE")[0]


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
    assert [line.split()[0] for line in lines[total + 1 : total + 4]] == [
        "CMIP7",
        "CMIP6",
        "CMIP5",
    ]
    couldnt = text.splitlines()[text.splitlines().index("COULD NOT CHECK") + 2]
    assert couldnt == "X | r1i1p1f1 | CMIP6 | TCR | time information not yet recorded"
    assert "CMIP6.a.b" not in text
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


def test_could_not_download_gives_the_full_paths(engine):
    from local.downloading import (  # noqa: PLC0415
        DownloadStatusReport,
        FailingVersion,
        GroupDownload,
    )
    from local.report import Report, _download_listing, _text_listing  # noqa: PLC0415

    url = "https://node.example/thredds/fileServer/CMIP6/a/b/v20190101/tas_x.nc"
    failing = [
        FailingVersion(
            dataset_id="CMIP6.CMIP.X.X-ESM.piControl.r1i1p1f1.Amon.tas.gn",
            version="20190101",
            experiment="piControl",
            variable="tas",
            n_files=2,
            n_failing=1,
            reasons=["HTTP 404 from every mirror"],
            urls=[url],
        ),
        FailingVersion(
            dataset_id="CMIP6.CMIP.X.X-ESM.piControl.r1i1p1f1.fx.areacella.gn",
            version="20190202",
            experiment="piControl",
            variable="areacella",
            n_files=0,
            n_failing=0,
            reasons=["the search recorded no file URLs for it"],
        ),
    ]
    group = GroupDownload(group=row(model="X-ESM"), n_files=2, failing=failing)
    group.n_attention = 1
    downloads = DownloadStatusReport(
        groups=[group],
        n_files=2,
        n_done=0,
        bytes_total=0,
        bytes_done=0,
        n_waiting=0,
        n_attention=1,
    )
    report = Report(
        run=DailyRun(scope="full", use_cases="tcr"),
        previous=None,
        changes=[],
        tables=[],
        couldnt_check=[],
        downloads=downloads,
    )
    listing = _download_listing(report)
    assert listing is not None
    reason = listing.rows[0][5].split("\n")
    assert url in reason
    # No URL at all: the dataset id, with its version, as ESGF writes it.
    assert "CMIP6.CMIP.X.X-ESM.piControl.r1i1p1f1.fx.areacella.gn.v20190202" in reason

    text = _text_listing(listing, "None.")
    assert f"    {url}" in text  # whole, on a line of its own
