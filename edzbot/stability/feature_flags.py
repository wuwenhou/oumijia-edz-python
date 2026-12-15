"""Persistent hot-reload feature flags with an append-only audit trail.

The runtime polls these flags from the shared SQLite database, so a flag can be
toggled without restarting the process. Defaults are OFF.

Disabling a flag stops *new* claims immediately (``ClaimGate.allow_claim``), but
never aborts in-flight work: ``DrainTracker`` keeps those claims until they
complete or are explicitly released, and the publication state is never
destroyed by a disable.

Prototype only: not wired into the production runtime in this branch.
"""
from __future__ import annotations

import json
import sqlite3
import time

FLAG_QUEUE_ISOLATION = "EDZ_QUEUE_ISOLATION_V1"
FLAG_QUEUE_ISOLATION_MODE = "EDZ_QUEUE_ISOLATION_MODE"  # off | shadow | lanes
DEFAULTS = ((FLAG_QUEUE_ISOLATION, "0"), (FLAG_QUEUE_ISOLATION_MODE, "off"))
MODES = ("off", "shadow", "lanes")

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS feature_flags(
        name TEXT PRIMARY KEY,
        value TEXT NOT NULL,
        version INTEGER NOT NULL DEFAULT 1 CHECK(version>0),
        updated_at REAL NOT NULL,
        updated_by TEXT NOT NULL DEFAULT 'system',
        reason TEXT)""",
    """CREATE TABLE IF NOT EXISTS feature_flag_audit(
        seq INTEGER PRIMARY KEY,
        name TEXT NOT NULL,
        old_value TEXT,
        new_value TEXT NOT NULL,
        version INTEGER NOT NULL,
        actor TEXT NOT NULL,
        reason TEXT,
        at REAL NOT NULL)""",
)


class FlagError(Exception):
    def __init__(self, code, detail=None):
        self.code = code
        self.detail = detail
        super().__init__(code)


class FeatureFlags:
    def __init__(self, path, *, poll_seconds=5.0, clock=time.time):
        self.db = sqlite3.connect(path, isolation_level=None, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA busy_timeout=30000")
        self.clock = clock
        self.poll_seconds = poll_seconds
        self._cache = {}
        self._last_poll = 0.0
        with self._tx() as db:
            for statement in SCHEMA:
                db.execute(statement)
            for name, value in DEFAULTS:
                db.execute("INSERT OR IGNORE INTO feature_flags(name,value,updated_at,updated_by) VALUES(?,?,?, 'system')",
                           (name, value, self.clock()))
        self.refresh(force=True)

    class _Tx:
        def __init__(self, db):
            self.db = db

        def __enter__(self):
            self.db.execute("BEGIN IMMEDIATE")
            return self.db

        def __exit__(self, exc_type, exc, tb):
            self.db.execute("ROLLBACK" if exc_type else "COMMIT")
            return False

    def _tx(self):
        return FeatureFlags._Tx(self.db)

    def close(self):
        self.db.close()

    # ------------------------------------------------------------- reads
    def refresh(self, *, force=False) -> list:
        """Poll the database; returns the names whose value changed."""
        now = self.clock()
        if not force and now - self._last_poll < self.poll_seconds:
            return []
        self._last_poll = now
        changed = []
        for row in self.db.execute("SELECT name,value,version FROM feature_flags"):
            previous = self._cache.get(row["name"])
            if previous is None or previous[0] != row["value"]:
                changed.append(row["name"])
            self._cache[row["name"]] = (row["value"], row["version"])
        return changed

    def get(self, name) -> str:
        self.refresh()
        if name not in self._cache:
            raise FlagError("UNKNOWN_FLAG", name)
        return self._cache[name][0]

    def enabled(self, name) -> bool:
        return self.get(name) == "1"

    def mode(self) -> str:
        return self.get(FLAG_QUEUE_ISOLATION_MODE)

    def snapshot(self) -> dict:
        self.refresh(force=True)
        return {name: value for name, (value, _version) in self._cache.items()}

    # ------------------------------------------------------------- writes
    def set(self, name, value, *, actor, reason=None) -> int:
        if not isinstance(actor, str) or not actor:
            raise FlagError("ACTOR_REQUIRED")
        if name == FLAG_QUEUE_ISOLATION_MODE and value not in MODES:
            raise FlagError("INVALID_MODE", value)
        if name != FLAG_QUEUE_ISOLATION_MODE and value not in ("0", "1"):
            raise FlagError("INVALID_VALUE", value)
        with self._tx() as db:
            row = db.execute("SELECT value,version FROM feature_flags WHERE name=?", (name,)).fetchone()
            if row is None:
                raise FlagError("UNKNOWN_FLAG", name)
            version = row["version"] + 1
            db.execute("UPDATE feature_flags SET value=?, version=?, updated_at=?, updated_by=?, reason=? WHERE name=?",
                       (value, version, self.clock(), actor, reason, name))
            db.execute("INSERT INTO feature_flag_audit(name,old_value,new_value,version,actor,reason,at) VALUES(?,?,?,?,?,?,?)",
                       (name, row["value"], value, version, actor, reason, self.clock()))
        self.refresh(force=True)
        return version

    def audit(self, limit=50):
        return [dict(r) for r in self.db.execute("SELECT * FROM feature_flag_audit ORDER BY seq DESC LIMIT ?", (limit,))]


class ClaimGate:
    """Stops new claims immediately when the flag is off; never aborts in-flight work."""

    def __init__(self, flags: FeatureFlags, name: str = FLAG_QUEUE_ISOLATION, drain: "DrainTracker | None" = None):
        self.flags = flags
        self.name = name
        self.drain = drain

    def allow_claim(self) -> bool:
        return self.flags.enabled(self.name)


class DrainTracker:
    """Tracks in-flight claims during a flag change (in-memory per process)."""

    def __init__(self):
        self._inflight = {}

    def start(self, publication_id, owner):
        self._inflight[publication_id] = owner

    def finish(self, publication_id):
        self._inflight.pop(publication_id, None)

    def release(self, publication_id):
        return self._inflight.pop(publication_id, None)

    def inflight(self):
        return dict(self._inflight)
