"""SQLite durability and synchronization helpers for the local shared-store backend."""
from __future__ import annotations

from functools import wraps
from threading import RLock
from typing import Callable


def serialized(method: Callable) -> Callable:
    """Serialize use of an object's SQLite connection across local threads."""
    @wraps(method)
    def wrapper(self, *args, **kwargs):
        lock = getattr(self, "_lock", None)
        if lock is None:
            return method(self, *args, **kwargs)
        with lock:
            return method(self, *args, **kwargs)
    return wrapper


def open_sqlite(database: str):
    """Open a thread-shareable SQLite connection with durable local-file settings."""
    import sqlite3

    connection = sqlite3.connect(str(database), timeout=30, check_same_thread=False)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 30000")
    if str(database) != ":memory:":
        connection.execute("PRAGMA journal_mode = WAL")
        connection.execute("PRAGMA synchronous = FULL")
    connection.executescript("""
        CREATE TABLE IF NOT EXISTS atl_schema_migrations(
            component TEXT NOT NULL,
            version INTEGER NOT NULL,
            description TEXT NOT NULL,
            applied_at_utc TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(component,version)
        );
        CREATE TRIGGER IF NOT EXISTS atl_schema_migrations_no_update
            BEFORE UPDATE ON atl_schema_migrations
            BEGIN SELECT RAISE(ABORT,'schema migration history is append-only'); END;
        CREATE TRIGGER IF NOT EXISTS atl_schema_migrations_no_delete
            BEFORE DELETE ON atl_schema_migrations
            BEGIN SELECT RAISE(ABORT,'schema migration history is append-only'); END;
    """)
    connection.commit()
    return connection


def record_schema_version(connection, *, component: str, version: int, description: str) -> None:
    """Append a component schema version after its DDL/backfill has succeeded."""
    if not component or not description or not isinstance(version, int) or version < 1:
        raise ValueError("component, positive version and description are required")
    with connection:
        connection.execute("BEGIN IMMEDIATE")
        latest = connection.execute(
            "SELECT MAX(version) FROM atl_schema_migrations WHERE component=?", (component,)
        ).fetchone()[0]
        if latest is not None and version < latest:
            raise ValueError("schema version cannot move backwards")
        if latest == version:
            return
        connection.execute("""
            INSERT INTO atl_schema_migrations(component,version,description)
            VALUES(?,?,?)
        """, (component, version, description))


def new_lock() -> RLock:
    return RLock()
