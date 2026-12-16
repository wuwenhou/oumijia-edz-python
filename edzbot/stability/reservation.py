"""Reservation accounting state machine for multipart volume groups.

Invariant (the fix for the admitted-group deadlock):

    physical_used(G)   = SUM(durable_bytes of every member)
    reservation(G)     = SUM over RUNNABLE members of max(0, size - durable)
    accounted(G)       = physical_used(G) + reservation(G)  <= SUM(size)

`durable_bytes` are already on disk and therefore already excluded from
`free_bytes`; only the *remaining* bytes of runnable members are reserved.
A HELD member reserves nothing more (its partial bytes still count as used),
so it can never block unrelated runnable groups.

Group states: UNADMITTED, ADMITTED, ACTIVE, PARTIALLY_HELD, HELD, COMPLETED,
RELEASED.
"""
from __future__ import annotations

import sqlite3
import time

UNADMITTED, ADMITTED, ACTIVE, PARTIALLY_HELD, HELD, COMPLETED, RELEASED = (
    "UNADMITTED", "ADMITTED", "ACTIVE", "PARTIALLY_HELD", "HELD", "COMPLETED", "RELEASED")
RUNNABLE = ("queued", "active")
TERMINAL = ("done",)

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS reservation_groups(
        group_id TEXT PRIMARY KEY,
        state TEXT NOT NULL DEFAULT 'UNADMITTED'
            CHECK(state IN ('UNADMITTED','ADMITTED','ACTIVE','PARTIALLY_HELD','HELD','COMPLETED','RELEASED')),
        admitted_at REAL,
        updated_at REAL NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS reservation_members(
        group_id TEXT NOT NULL REFERENCES reservation_groups(group_id),
        member_id TEXT NOT NULL,
        size_bytes INTEGER NOT NULL CHECK(size_bytes>0),
        durable_bytes INTEGER NOT NULL DEFAULT 0 CHECK(durable_bytes>=0 AND durable_bytes<=size_bytes),
        job_state TEXT NOT NULL DEFAULT 'queued'
            CHECK(job_state IN ('queued','active','held','done')),
        PRIMARY KEY(group_id, member_id))""",
    """CREATE TABLE IF NOT EXISTS reservation_journal(
        seq INTEGER PRIMARY KEY,
        at REAL NOT NULL,
        group_id TEXT NOT NULL,
        action TEXT NOT NULL,
        detail_json TEXT NOT NULL DEFAULT '{}' CHECK(length(detail_json)<=4096))""",
)


class ReservationError(Exception):
    def __init__(self, code, detail=None):
        self.code = code
        self.detail = detail
        super().__init__(code)


def _member_dicts(members):
    return [dict(m) for m in members]


def physical_used(members) -> int:
    return sum(int(m["durable_bytes"]) for m in _member_dicts(members))


def group_reservation(members) -> int:
    """Remaining bytes of runnable members only; held members reserve nothing extra."""
    return sum(max(0, int(m["size_bytes"]) - int(m["durable_bytes"]))
               for m in _member_dicts(members) if m["job_state"] in RUNNABLE)


def accounted(members) -> int:
    return physical_used(members) + group_reservation(members)


def evaluate_state(members, current="UNADMITTED") -> str:
    states = [m["job_state"] for m in _member_dicts(members)]
    if not states:
        return current
    if all(s in TERMINAL for s in states):
        return COMPLETED
    if current == RELEASED:
        return RELEASED
    held = [s for s in states if s == "held"]
    runnable = [s for s in states if s in RUNNABLE]
    if held and runnable:
        return PARTIALLY_HELD
    if held and not runnable:
        return HELD
    if current in (ADMITTED, ACTIVE):
        return ACTIVE if "active" in states else current
    return current


def available(free_bytes: int, floor_bytes: int, groups) -> int:
    """Global capacity left after every group's justified reservation.

    ``groups`` is an iterable of member lists. The result may be negative when
    physical usage alone already exceeds the floor; callers must treat a
    negative value as "no admission" (never as a huge unsigned number).
    """
    reserved = sum(group_reservation(members) for members in groups)
    return int(free_bytes) - int(floor_bytes) - reserved


def plan_admission(groups, free_bytes, floor_bytes, *, max_admit=None):
    """Deterministic admission plan: admit the smallest runnable groups first.

    ``groups`` maps group_id -> member list. Held-only groups are never admitted.
    The budget is ``free_bytes - floor_bytes`` minus nothing else: each admitted
    group's need is subtracted from the running budget, never from the input.
    """
    budget = int(free_bytes) - int(floor_bytes)
    admitted, skipped = [], []
    candidates = []
    for group_id, members in groups.items():
        need = group_reservation(members)
        runnable = any(m["job_state"] in RUNNABLE for m in _member_dicts(members))
        if need and runnable:
            candidates.append((need, group_id))
        else:
            skipped.append(group_id)
    for need, group_id in sorted(candidates):
        if max_admit is not None and len(admitted) >= max_admit:
            skipped.append(group_id)
            continue
        if need <= budget:
            admitted.append(group_id)
            budget -= need
        else:
            skipped.append(group_id)
    return admitted, skipped


class ReservationLedger:
    """SQLite-backed, idempotent, single-writer recovery of group admissions."""

    def __init__(self, path, *, floor_bytes, clock=time.time):
        self.db = sqlite3.connect(path, isolation_level=None, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=30000")
        self.floor = int(floor_bytes)
        self.clock = clock
        with self._tx() as db:
            for statement in SCHEMA:
                db.execute(statement)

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
        return ReservationLedger._Tx(self.db)

    def close(self):
        self.db.close()

    def add_group(self, group_id, members):
        with self._tx() as db:
            db.execute("INSERT OR IGNORE INTO reservation_groups(group_id,state,updated_at) VALUES(?,'UNADMITTED',?)",
                       (group_id, self.clock()))
            for m in members:
                db.execute("INSERT OR REPLACE INTO reservation_members VALUES(?,?,?,?,?)",
                           (group_id, m["member_id"], m["size_bytes"], m.get("durable_bytes", 0), m.get("job_state", "queued")))

    def groups(self):
        result = {}
        for row in self.db.execute("SELECT * FROM reservation_groups ORDER BY group_id"):
            members = [dict(m) for m in self.db.execute("SELECT * FROM reservation_members WHERE group_id=?", (row["group_id"],))]
            result[row["group_id"]] = {"state": row["state"], "members": members}
        return result

    def reserved_total(self):
        return sum(group_reservation(g["members"]) for g in self.groups().values() if g["state"] in (ADMITTED, ACTIVE, PARTIALLY_HELD))

    def recover(self, free_bytes):
        """Idempotent pass: release unjustified admissions, re-admit runnable groups.

        Returns a summary; every state change is journaled.
        """
        summary = {"released": [], "admitted": [], "states": {}}
        with self._tx() as db:
            groups = self.groups()
            # 1. release admissions whose members cannot run any more
            for group_id, group in groups.items():
                current = group["state"]
                natural = evaluate_state(group["members"], current)
                runnable = any(m["job_state"] in RUNNABLE for m in group["members"])
                if current == rs.UNADMITTED:
                    # Never mark a never-admitted group as partially held: it must
                    # remain admissible.
                    state = rs.COMPLETED if natural == rs.COMPLETED else rs.UNADMITTED
                elif current in (rs.ADMITTED, rs.ACTIVE, rs.PARTIALLY_HELD, rs.HELD):
                    state = rs.HELD if (not runnable and natural != rs.COMPLETED) else natural
                else:
                    state = natural
                if state != current:
                    db.execute("UPDATE reservation_groups SET state=?,updated_at=? WHERE group_id=?",
                               (state, self.clock(), group_id))
                    db.execute("INSERT INTO reservation_journal(at,group_id,action,detail_json) VALUES(?,?,?,?)",
                               (self.clock(), group_id, "STATE", '{"from":"%s","to":"%s"}' % (group["state"], state)))
                    summary["states"][group_id] = state
            # 2. admit runnable groups within remaining capacity
            groups = self.groups()
            held_reserved = sum(group_reservation(g["members"]) for gid, g in groups.items()
                                if g["state"] in (ADMITTED, ACTIVE, PARTIALLY_HELD))
            candidates = {gid: g["members"] for gid, g in groups.items()
                          if g["state"] in (UNADMITTED, HELD, RELEASED)}
            admitted, _skipped = plan_admission(candidates, int(free_bytes) - held_reserved, self.floor)
            for group_id in admitted:
                db.execute("UPDATE reservation_groups SET state='ADMITTED',admitted_at=?,updated_at=? WHERE group_id=?",
                           (self.clock(), self.clock(), group_id))
                db.execute("INSERT INTO reservation_journal(at,group_id,action,detail_json) VALUES(?,?,?,?)",
                           (self.clock(), group_id, "ADMIT", "{}"))
                summary["admitted"].append(group_id)
        return summary

    def audit(self, limit=50):
        return [dict(r) for r in self.db.execute("SELECT * FROM reservation_journal ORDER BY seq DESC LIMIT ?", (limit,))]
