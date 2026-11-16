"""Connections for W6's own tables (access, audit, Inbox collaboration, notifications,
privacy, platform). The evidence store (store.py) stays the source of truth for
releases; these tables sit next to it in the same Postgres database.

Each module declares its tables as one SQL string and registers it here; the
tables are created once per database the first time any of them is used.
"""

from contextlib import contextmanager

import psycopg

from evalgo import store

_SCHEMAS: list[str] = []
_READY: set[str] = set()


def register(schema: str) -> None:
    if schema not in _SCHEMAS:
        _SCHEMAS.append(schema)
        _READY.clear()


def ensure(conn) -> None:
    """Create the store's tables and every registered one in this database, once per process."""
    dsn = store.DSN
    if dsn in _READY:
        return
    conn.execute(store.SCHEMA)
    for schema in _SCHEMAS:
        conn.execute(schema)
    _READY.add(dsn)


@contextmanager
def connect():
    """A connection without re-running the store's DDL on every request (it runs once per process)."""
    with psycopg.connect(store.DSN, autocommit=True) as conn:
        ensure(conn)
        yield conn
