"""
Where a search is up to, for `scm-data watch-search`

The search runs from cron or tmux, with no terminal to draw on, so it writes where it
is up to into a small JSON file beside the database, and the watch command (any
terminal, any time) reads it. Written whole and swapped in (`os.replace`), so a
reader never sees half a file.
"""

from __future__ import annotations

import datetime
import json
import os
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

PROGRESS_FILE = "search-progress.json"
"""The file's name, in the database's directory"""

MILESTONES_KEPT = 15
"""How many recent milestones the file keeps"""


def progress_path(db_path: Path) -> Path:
    """Get where the search writes its progress, for a database"""
    return db_path.parent / PROGRESS_FILE


def _now() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds")


@dataclass
class Step:
    """One step under way, counted"""

    name: str
    """What it is, e.g. `parents` or `file headers`"""

    done: int = 0
    total: int = 0


@dataclass
class SearchState:
    """Everything the file says"""

    pid: int
    started_at: str
    updated_at: str
    stage: str = ""
    """Which stage of a staged search (`run-stages.sh` sets `SCM_STAGE`), or empty"""

    use_cases: list[str] = field(default_factory=list)
    searched: int = 0
    """How many use cases ESGF has been searched for"""

    to_search: int = 0
    """How many use cases are to be searched for (0: none, `--no-search`)"""

    searching: str = ""
    """The use case being searched for now, if any"""

    round: int = 0
    """The resolve round under way (0: not resolving yet)"""

    step: Step | None = None
    verdicts: dict[str, str] = field(default_factory=dict)
    """The latest round's counts, by use case"""

    milestones: list[str] = field(default_factory=list)
    finished_at: str | None = None
    failed: bool = False


class SearchProgress:
    """
    Keeps the progress file up to date

    Every method is safe to call from any thread. Writing is best-effort: progress is
    for people watching, and failing to write it must never stop a search.
    """

    def __init__(self, path: Path | None, *, stage: str = "") -> None:
        self.path = path
        now = _now()
        self.state = SearchState(
            pid=os.getpid(), started_at=now, updated_at=now, stage=stage
        )
        self._lock = threading.Lock()

    def _write(self) -> None:
        if self.path is None:
            return
        self.state.updated_at = _now()
        tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
        try:
            tmp.write_text(json.dumps(asdict(self.state), indent=1))
            tmp.replace(self.path)
        except OSError:
            pass

    def update(self, **fields: Any) -> None:
        """Set some fields, and write"""
        with self._lock:
            for key, value in fields.items():
                setattr(self.state, key, value)
            self._write()

    def start_step(self, name: str, total: int) -> None:
        """Begin a counted step"""
        self.update(step=Step(name=name, total=total))

    def advance(self, n: int = 1) -> None:
        """Count `n` more of the step under way done"""
        with self._lock:
            if self.state.step is not None:
                self.state.step.done += n
            self._write()

    def milestone(self, text: str) -> None:
        """Note something worth seeing in the watch view"""
        with self._lock:
            stamp = datetime.datetime.now(datetime.UTC).strftime("%H:%M")
            self.state.milestones = [
                *self.state.milestones[-(MILESTONES_KEPT - 1) :],
                f"{stamp} {text}",
            ]
            self._write()

    def finish(self, *, failed: bool = False) -> None:
        """Mark the search over"""
        self.update(finished_at=_now(), failed=failed, step=None, searching="")


def read_progress(path: Path) -> SearchState | None:
    """Read the progress file, or `None` if there is none (or it is unreadable)"""
    try:
        raw = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    step = raw.pop("step", None)
    try:
        return SearchState(**raw, step=Step(**step) if step else None)
    except TypeError:
        return None


def process_alive(pid: int) -> bool:
    """Whether a process is running (another user's counts, though we cannot signal)"""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True
