"""SQLite access shared by the stores: every store keeps its tables in the accounts database file."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from typing import Iterator


@contextmanager
def transaction(path: str) -> Iterator[sqlite3.Connection]:
    """A connection that commits when the block succeeds, rolls back when it raises, and is always closed."""
    conn = sqlite3.connect(path)
    try:
        with conn:
            yield conn
    finally:
        conn.close()
