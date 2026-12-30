"""Per-user SQLite state."""

from __future__ import annotations

import contextlib
import json
import os
import sqlite3
import threading
import time

from .util import dumps, iso

MIGRATIONS = [
    """
    CREATE TABLE projects(id TEXT PRIMARY KEY, root TEXT NOT NULL, inode TEXT NOT NULL DEFAULT '');
    CREATE TABLE kv(key TEXT PRIMARY KEY, value TEXT NOT NULL);
    CREATE TABLE events(seq INTEGER PRIMARY KEY AUTOINCREMENT, type TEXT NOT NULL, time REAL NOT NULL, data TEXT NOT NULL);
    """,
    """
    CREATE TABLE runs(id TEXT PRIMARY KEY, project_id TEXT NOT NULL, workflow_id TEXT NOT NULL,
        state TEXT NOT NULL, created REAL NOT NULL, updated REAL NOT NULL, data TEXT NOT NULL);
    CREATE INDEX runs_project ON runs(project_id, created);
    CREATE INDEX runs_state ON runs(state);
    CREATE TABLE logs(seq INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL, time REAL NOT NULL,
        step TEXT NOT NULL, level TEXT NOT NULL, message TEXT NOT NULL);
    CREATE INDEX logs_run ON logs(run_id, seq);
    CREATE TABLE jobs(key TEXT PRIMARY KEY, created REAL NOT NULL, data TEXT NOT NULL);
    CREATE TABLE approvals(scope TEXT NOT NULL, workflow_id TEXT NOT NULL, hash TEXT NOT NULL,
        PRIMARY KEY(scope, workflow_id));
    """,
    """
    CREATE TABLE triggers(id TEXT PRIMARY KEY, project_id TEXT NOT NULL, data TEXT NOT NULL);
    CREATE TABLE drafts(id TEXT PRIMARY KEY, project_id TEXT NOT NULL, created REAL NOT NULL, data TEXT NOT NULL);
    """,
]


class DB:
    def __init__(self, path: str):
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        self.path = path
        self.lock = threading.RLock()
        self.cond = threading.Condition(self.lock)
        self.closed = False
        try:
            self._open()
        except sqlite3.DatabaseError as exc:
            if "locked" in str(exc):
                raise
            # Keep the damaged file and start over; the index is rebuilt from manifests.
            with contextlib.suppress(Exception):
                self.conn.close()
            stamp = int(time.time())
            for suffix in ("", "-wal", "-shm"):
                if os.path.exists(path + suffix):
                    os.replace(path + suffix, f"{path}.damaged-{stamp}{suffix}")
            self._open()

    def _open(self):
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        os.close(fd)
        self.conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA synchronous=NORMAL")
        version = self.conn.execute("PRAGMA user_version").fetchone()[0]
        if version > len(MIGRATIONS):
            self.conn.close()
            raise SystemExit("The MarvinOS Projects state was written by a newer version.")
        if 0 < version < len(MIGRATIONS):
            # Keep a copy so the previous release can still be used.
            bak = f"{self.path}.v{version}"
            os.close(os.open(bak, os.O_RDWR | os.O_CREAT, 0o600))
            dst = sqlite3.connect(bak)
            try:
                self.conn.backup(dst)
            finally:
                dst.close()
        for i in range(version, len(MIGRATIONS)):
            try:
                self.conn.executescript(f"BEGIN; {MIGRATIONS[i]} PRAGMA user_version={i + 1}; COMMIT;")
            except sqlite3.Error as exc:
                self.conn.close()
                raise SystemExit(f"Could not upgrade the MarvinOS Projects state: {exc}") from None

    def close(self):
        with self.cond:
            self.closed = True
            self.cond.notify_all()
            self.conn.close()

    def q(self, sql, *args):
        with self.lock:
            return self.conn.execute(sql, args).fetchall()

    def one(self, sql, *args):
        rows = self.q(sql, *args)
        return rows[0] if rows else None

    def x(self, sql, *args):
        with self.lock:
            return self.conn.execute(sql, args)

    @contextlib.contextmanager
    def tx(self):
        with self.lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield self.conn
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
            self.conn.execute("COMMIT")

    def get(self, key, default=None):
        row = self.one("SELECT value FROM kv WHERE key=?", key)
        return json.loads(row[0]) if row else default

    def put(self, key, value):
        self.x("INSERT INTO kv VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value", key, dumps(value))

    # events
    def emit(self, type_, **data):
        with self.cond:
            if self.closed:
                return
            cur = self.conn.execute("INSERT INTO events(type,time,data) VALUES(?,?,?)", (type_, time.time(), dumps(data)))
            if cur.lastrowid % 200 == 0:
                self.conn.execute("DELETE FROM events WHERE seq < ?", (cur.lastrowid - 2000,))
            self.cond.notify_all()

    def wake(self):
        with self.cond:
            self.stopping = True
            self.cond.notify_all()

    def events(self, after=None, wait=0.0):
        deadline = time.monotonic() + wait
        with self.cond:
            while True:
                if self.closed:
                    return {"events": [], "next": after or 0, "reset": True}
                last = self.conn.execute("SELECT COALESCE(MAX(seq),0) FROM events").fetchone()[0]
                if after is None:
                    return {"events": [], "next": last, "reset": False}
                if after > last:
                    return {"events": [], "next": last, "reset": True}
                first = self.conn.execute("SELECT COALESCE(MIN(seq),0) FROM events").fetchone()[0]
                if first and after < first - 1:
                    return {"events": [], "next": last, "reset": True}
                rows = self.conn.execute("SELECT * FROM events WHERE seq>? ORDER BY seq LIMIT 200", (after,)).fetchall()
                left = deadline - time.monotonic()
                if rows or left <= 0 or getattr(self, "stopping", False):
                    evs = [{"seq": r["seq"], "type": r["type"], "time": iso(r["time"]), "data": json.loads(r["data"])}
                           for r in rows]
                    return {"events": evs, "next": evs[-1]["seq"] if evs else after, "reset": False}
                self.cond.wait(left)
