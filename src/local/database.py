"""
Opening the database

One SQLite file, shared by the daily search and the download worker. esmporium's
schema is created and migrated by esmporium itself; tables of our own (solve
snapshots, the download policy) will be added alongside.
"""

from __future__ import annotations

from pathlib import Path

from esmporium.db import configure_sqlite_for_concurrency
from esmporium.db.migrate import upgrade_to_head
from sqlalchemy import Engine
from sqlmodel import create_engine

BUSY_TIMEOUT_MS = 60 * 60 * 1000
"""
How long a connection waits for SQLite's write lock before failing: one hour

esmporium's default is five minutes. Too short here: a parent walk or a page of search
results holds the write lock while it makes its HTTP requests, and the first full
searches (2026-12-21) died with "database is locked" waiting on one.
"""


def open_engine(db_path: Path) -> Engine:
    """
    Open the database, creating and migrating it if needed

    WAL mode and a busy timeout (`configure_sqlite_for_concurrency`) are what let the
    search and the download worker write to it at the same time, taking turns.

    Parameters
    ----------
    db_path
        The SQLite file

    Returns
    -------
    :
        The engine, at esmporium's latest schema
    """
    db_path.parent.mkdir(parents=True, exist_ok=True)
    engine = configure_sqlite_for_concurrency(
        create_engine(f"sqlite:///{db_path}"), busy_timeout_ms=BUSY_TIMEOUT_MS
    )
    upgrade_to_head(engine)
    return engine
