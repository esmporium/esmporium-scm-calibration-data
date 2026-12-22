"""The search's progress file, and the watch views that read it and the database"""

from __future__ import annotations

import json
import os

from rich.console import Console
from sqlmodel import Session

from local.database import open_engine
from local.progress import (
    MILESTONES_KEPT,
    SearchProgress,
    process_alive,
    progress_path,
    read_progress,
)
from local.snapshots import DailyRun, GroupResult, GroupStatus, create_tables
from local.watch import DownloadWatcher, download_snapshot, search_view


def render(renderable) -> str:
    console = Console(width=120, record=True)
    console.print(renderable)
    return console.export_text()


def test_progress_round_trip(tmp_path):
    path = progress_path(tmp_path / "db.sqlite")
    progress = SearchProgress(path, stage="2 of 8: tcr")
    progress.update(use_cases=["ecs", "tcr"], to_search=1)
    progress.start_step("parents", 100)
    progress.advance(30)
    progress.advance()

    state = read_progress(path)
    assert state is not None
    assert state.stage == "2 of 8: tcr"
    assert state.pid == os.getpid()
    assert state.step is not None
    assert (state.step.name, state.step.done, state.step.total) == ("parents", 31, 100)

    progress.finish()
    state = read_progress(path)
    assert state is not None
    assert state.finished_at is not None
    assert state.step is None


def test_milestones_keep_only_the_latest(tmp_path):
    progress = SearchProgress(tmp_path / "p.json")
    for i in range(MILESTONES_KEPT + 5):
        progress.milestone(f"m{i}")
    state = read_progress(tmp_path / "p.json")
    assert state is not None
    assert len(state.milestones) == MILESTONES_KEPT
    assert state.milestones[-1].endswith(f"m{MILESTONES_KEPT + 4}")


def test_no_path_writes_nothing(tmp_path):
    progress = SearchProgress(None)
    progress.update(round=3)
    progress.milestone("x")
    assert not list(tmp_path.iterdir())


def test_unreadable_progress_is_none(tmp_path):
    path = tmp_path / "p.json"
    assert read_progress(path) is None
    path.write_text("{not json")
    assert read_progress(path) is None
    path.write_text(json.dumps({"something": "else"}))
    assert read_progress(path) is None


def test_process_alive():
    assert process_alive(os.getpid())
    assert not process_alive(2**22 + 12345)


def test_search_view(tmp_path):
    db_path = tmp_path / "db.sqlite"
    assert "No search has written progress yet" in render(search_view(db_path))

    progress = SearchProgress(progress_path(db_path), stage="1 of 8: ecs")
    progress.update(use_cases=["ecs"], to_search=1, searched=1, round=2)
    progress.start_step("file headers", 896)
    progress.advance(300)
    text = render(search_view(db_path))
    assert "stage 1 of 8: ecs: running" in text
    assert "file headers: 300 of 896" in text

    progress.finish(failed=True)
    assert "FAILED" in render(search_view(db_path))


def test_downloads_before_any_run(tmp_path):
    db_path = tmp_path / "db.sqlite"
    assert download_snapshot(db_path, {}).run_id is None
    engine = open_engine(db_path)
    create_tables(engine)
    text = render(DownloadWatcher(db_path, {})())
    assert "No finished run yet" in text


def test_downloads_count_a_finished_runs_choice(tmp_path):
    db_path = tmp_path / "db.sqlite"
    engine = open_engine(db_path)
    create_tables(engine)
    with Session(engine) as session:
        run = DailyRun(scope="full", use_cases="ecs", complete=True)
        session.add(run)
        session.commit()
        session.refresh(run)
        run.finished_at = run.started_at
        session.add(
            GroupResult(
                run_id=run.id,
                use_case="ecs",
                requirement_hash="h",
                column="ECS",
                project="CMIP6",
                model="MIROC6",
                variant_label="r1i1p1f1",
                status=GroupStatus.SATISFIED,
                version_ids="[]",
            )
        )
        session.add(run)
        session.commit()
        run_id = run.id

    snap = download_snapshot(db_path, {})
    assert snap.run_id == run_id
    assert snap.files == 0
    text = render(DownloadWatcher(db_path, {})())
    assert f"run {run_id}" in text
    assert "Nothing downloading now" in text
