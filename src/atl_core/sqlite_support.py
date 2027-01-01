"""SQLite durability and synchronization helpers for the local shared-store backend."""
from __future__ import annotations

from functools import wraps
from threading import RLock
from typing import Any, Callable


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
    return connection


def new_lock() -> RLock:
    return RLock()
