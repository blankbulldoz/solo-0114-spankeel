"""In-memory SQLite shim that mimics the tiny slice of psycopg used by keel.

It lets the business logic (lease/extent_store/booking_store/geometry/journal)
run locally where neither PostgreSQL nor the third-party packages exist.
Only the SQL shapes present in the keel sources are translated.
"""
import json
import re
import sqlite3
from contextlib import contextmanager

from psycopg import sql as _real_sql  # type: ignore  # provided by stub package


class DictRow(dict):
    def __getattr__(self, name):
        try:
            return self[name]
        except KeyError as exc:
            raise AttributeError(name) from exc


def _plain(value):
    """Drop psycopg wrappers (rows and nested Jsonb payloads) for stdlib JSON."""
    if value.__class__.__name__ == 'Jsonb' and hasattr(value, 'value'):
        return _plain(value.value)
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(item) for item in value]
    return value


def _translate(statement):
    # psycopg sql.Identifier / SQL composition happens in our stub module,
    # which renders _SQL wrappers carrying plain text.
    if hasattr(statement, 'text'):
        statement = statement.text
    # Only placeholders and row locks need translating for SQLite.
    return statement.replace('%s', '?').replace(' FOR UPDATE', '')


class Cursor:
    def __init__(self, conn):
        self.conn = conn
        self.cursor = conn.db.cursor()
        self._rows = []

    def execute(self, query, params=None):
        sql_text = _translate(query)
        if params:
            params = tuple(json.dumps(_plain(p.value), sort_keys=True)
                           if p.__class__.__name__ == 'Jsonb' and hasattr(p, 'value') else p
                           for p in params)
        self.cursor.execute(sql_text, params or ())
        cols = [d[0] for d in self.cursor.description] if self.cursor.description else []
        rows = []
        for row in self.cursor.fetchall():
            values = []
            for col, value in zip(cols, row):
                if col == 'body' and isinstance(value, str):
                    value = json.loads(value)
                values.append(value)
            rows.append(DictRow(zip(cols, values)))
        self._rows = rows
        return self

    def executemany(self, query, seq):
        self.cursor.executemany(_translate(query), list(seq))

    def fetchone(self):
        return self._rows[0] if self._rows else None

    def fetchall(self):
        return self._rows

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.cursor.close()


class FakeConn:
    def __init__(self, db):
        self.db = db

    def execute(self, query, params=None):
        cur = Cursor(self)
        cur.execute(query, params)
        return cur

    def cursor(self):
        return Cursor(self)

    def commit(self):
        self.db.commit()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        if exc[0] is None:
            self.db.commit()
        else:
            self.db.rollback()
        return False


SCHEMA = """
CREATE TABLE tips (
    pool TEXT PRIMARY KEY,
    sequence INTEGER NOT NULL DEFAULT 0,
    digest TEXT NOT NULL DEFAULT '',
    replays INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE extents (
    pool TEXT NOT NULL REFERENCES tips(pool),
    grip TEXT NOT NULL,
    owner TEXT NOT NULL,
    lo INTEGER NOT NULL,
    hi INTEGER NOT NULL CHECK (hi > lo AND lo >= 0),
    alignment INTEGER NOT NULL CHECK (alignment > 0 AND lo % alignment = 0),
    deadline INTEGER NOT NULL,
    phase TEXT NOT NULL CHECK (phase IN ('held','committed','released','expired')),
    PRIMARY KEY (pool, grip)
);
CREATE INDEX extents_live ON extents(pool, lo, hi);
CREATE INDEX extents_deadline ON extents(pool, deadline, grip);
CREATE TABLE bookings (
    pool TEXT NOT NULL REFERENCES tips(pool),
    booking_id TEXT NOT NULL,
    request TEXT NOT NULL,
    owner TEXT NOT NULL,
    lo INTEGER NOT NULL,
    hi INTEGER NOT NULL CHECK (hi > lo AND lo >= 0),
    alignment INTEGER NOT NULL CHECK (alignment > 0 AND lo % alignment = 0),
    deadline INTEGER NOT NULL,
    phase TEXT NOT NULL CHECK (phase IN ('booked','claimed','voided')),
    grip TEXT,
    PRIMARY KEY (pool, booking_id),
    UNIQUE (pool, request)
);
CREATE INDEX bookings_live ON bookings(pool, lo, hi);
CREATE INDEX bookings_deadline ON bookings(pool, deadline, booking_id);
CREATE TABLE journal (
    pool TEXT NOT NULL REFERENCES tips(pool),
    sequence INTEGER NOT NULL,
    request TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    digest TEXT NOT NULL,
    body TEXT NOT NULL,
    origin TEXT NOT NULL,
    sent INTEGER NOT NULL,
    PRIMARY KEY (pool, sequence),
    UNIQUE (pool, request)
);
CREATE TABLE pools (
    pool TEXT PRIMARY KEY,
    capacity INTEGER NOT NULL,
    active TEXT NOT NULL,
    epoch INTEGER NOT NULL DEFAULT 1,
    policy TEXT NOT NULL DEFAULT 'address',
    settings_revision INTEGER NOT NULL DEFAULT 1,
    paused INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE operations (
    number INTEGER PRIMARY KEY AUTOINCREMENT,
    pool TEXT NOT NULL,
    action TEXT NOT NULL,
    details TEXT NOT NULL,
    occurred TEXT NOT NULL DEFAULT ''
);
INSERT INTO tips(pool) VALUES ('shelf'), ('deep');
INSERT INTO pools(pool, capacity, active) VALUES ('shelf',4096,'flint'), ('deep',8192,'mica');
"""

# Postgres-specific syntax pieces used in the sources that SQLite cannot parse.
SCHEMA = (SCHEMA
          .replace('lo % alignment = 0', 'lo % alignment = 0')
          .replace('GENERATED ALWAYS AS IDENTITY PRIMARY KEY', 'INTEGER PRIMARY KEY AUTOINCREMENT'))


class FakeDatabases:
    def __init__(self):
        self.shared = sqlite3.connect(':memory:', check_same_thread=False)
        self.shared.executescript(SCHEMA)
        self.shared.commit()
        self.pools = {}

    def reset(self):
        for table in ('journal', 'bookings', 'extents', 'operations'):
            self.shared.execute(f'DELETE FROM {table}')
        self.shared.execute("UPDATE tips SET sequence=0, digest='', replays=0")
        self.shared.commit()

    def open(self, initialize=False):
        self.reset()
        self.pools = {name: None for name in ('control', 'flint', 'mica')}

    def close(self):
        self.shared.close()

    @contextmanager
    def connection(self, name, *, snapshot=False):
        yield FakeConn(self.shared)
