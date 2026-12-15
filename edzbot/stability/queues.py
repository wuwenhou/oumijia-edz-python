"""Queue isolation and evidence-based reconciliation for EDZ publications.

Runtime-agnostic prototype (SQLite) for the production stability repair:

- six independent logical states: READY, RETRY, AMBIGUOUS, POSTED, HELD, FAILED;
- AMBIGUOUS never consumes READY capacity (separate rows and separate claim path);
- a publication is claimed by exactly one owner through a lease;
- an expired lease is recovered as AMBIGUOUS, never blindly READY;
- RETRY only after reconciliation proves NOT_SENT;
- POSTED only with positive evidence;
- append-only event history is kept for every transition.

This module does not talk to Telegram and does not touch the production runtime.
"""
from __future__ import annotations

import json
import sqlite3
import time

STATES = ("READY", "RETRY", "AMBIGUOUS", "POSTED", "HELD", "FAILED")
TERMINAL = ("POSTED", "FAILED")

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS publications(
        publication_id TEXT PRIMARY KEY,
        part_key TEXT NOT NULL,
        name_key TEXT NOT NULL,
        source_ref TEXT NOT NULL,
        legacy_ref TEXT,
        state TEXT NOT NULL DEFAULT 'READY' CHECK(state IN ('READY','RETRY','AMBIGUOUS','POSTED','HELD','FAILED')),
        attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts>=0),
        next_attempt_at REAL NOT NULL DEFAULT 0,
        last_failure TEXT,
        evidence_ref TEXT,
        created_at REAL NOT NULL,
        updated_at REAL NOT NULL,
        version INTEGER NOT NULL DEFAULT 1)""",
    """CREATE TABLE IF NOT EXISTS publication_claims(
        publication_id TEXT PRIMARY KEY REFERENCES publications(publication_id),
        owner TEXT NOT NULL,
        claimed_at REAL NOT NULL,
        lease_expires_at REAL NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS publication_events(
        seq INTEGER PRIMARY KEY,
        publication_id TEXT NOT NULL,
        at REAL NOT NULL,
        event TEXT NOT NULL,
        from_state TEXT,
        to_state TEXT,
        owner TEXT,
        evidence_ref TEXT,
        detail_json TEXT NOT NULL DEFAULT '{}' CHECK(length(detail_json)<=4096))""",
    "CREATE INDEX IF NOT EXISTS idx_pub_state ON publications(state, next_attempt_at)",
    "CREATE INDEX IF NOT EXISTS idx_pub_events ON publication_events(publication_id, seq)",
)


class QueueError(Exception):
    def __init__(self, code, detail=None):
        self.code = code
        self.detail = detail
        super().__init__(code)


class QueueStore:
    def __init__(self, path, *, clock=time.time):
        self.db = sqlite3.connect(path, isolation_level=None, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA busy_timeout=30000")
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
        return QueueStore._Tx(self.db)

    def close(self):
        self.db.close()

    # --------------------------------------------------------------- writes
    def _event(self, publication_id, event, from_state=None, to_state=None, owner=None, evidence_ref=None, detail=None):
        self.db.execute("""INSERT INTO publication_events(publication_id,at,event,from_state,to_state,owner,evidence_ref,detail_json)
            VALUES(?,?,?,?,?,?,?,?)""",
            (publication_id, self.clock(), event, from_state, to_state, owner, evidence_ref,
             json.dumps(detail or {}, sort_keys=True)[:4096]))

    def enqueue(self, publication_id, part_key, name_key, source_ref, *, legacy_ref=None):
        """Idempotent by publication_id (persistent publication identity)."""
        now = self.clock()
        with self._tx() as db:
            inserted = db.execute("""INSERT OR IGNORE INTO publications
                (publication_id,part_key,name_key,source_ref,legacy_ref,state,created_at,updated_at)
                VALUES(?,?,?,?,?,'READY',?,?)""",
                (publication_id, part_key, name_key, source_ref, legacy_ref, now, now)).rowcount
            if inserted:
                self._event(publication_id, "ENQUEUED", to_state="READY", detail={"legacy_ref": legacy_ref})
        return inserted == 1

    def claim(self, owner, lease_seconds=300):
        """Claim one READY/RETRY publication atomically; AMBIGUOUS is never eligible."""
        if lease_seconds <= 0:
            raise QueueError("INVALID_LEASE")
        now = self.clock()
        with self._tx() as db:
            row = db.execute("""SELECT p.* FROM publications p
                LEFT JOIN publication_claims c USING(publication_id)
                WHERE p.state IN ('READY','RETRY') AND p.next_attempt_at<=? AND c.publication_id IS NULL
                ORDER BY p.created_at, p.publication_id LIMIT 1""", (now,)).fetchone()
            if row is None:
                return None
            db.execute("INSERT INTO publication_claims VALUES(?,?,?,?)",
                       (row["publication_id"], owner, now, now + lease_seconds))
            self._event(row["publication_id"], "CLAIMED", from_state=row["state"], owner=owner)
            return dict(row, owner=owner, lease_expires_at=now + lease_seconds)

    def renew(self, publication_id, owner, lease_seconds=300):
        with self._tx() as db:
            changed = db.execute("UPDATE publication_claims SET lease_expires_at=? WHERE publication_id=? AND owner=?",
                                 (self.clock() + lease_seconds, publication_id, owner)).rowcount
        if not changed:
            raise QueueError("CLAIM_NOT_OWNED")

    def finish(self, publication_id, owner, outcome, *, evidence_ref=None, failure_class=None, detail=None):
        """Complete a claim. Outcomes: posted, ambiguous, retryable, held, failed."""
        if outcome not in ("posted", "ambiguous", "retryable", "held", "failed"):
            raise QueueError("INVALID_OUTCOME")
        if outcome == "posted" and not evidence_ref:
            raise QueueError("EVIDENCE_REQUIRED")
        state = {"posted": "POSTED", "ambiguous": "AMBIGUOUS", "retryable": "RETRY",
                 "held": "HELD", "failed": "FAILED"}[outcome]
        now = self.clock()
        with self._tx() as db:
            claim = db.execute("SELECT * FROM publication_claims WHERE publication_id=?", (publication_id,)).fetchone()
            if claim is None or claim["owner"] != owner:
                raise QueueError("CLAIM_NOT_OWNED")
            row = db.execute("SELECT * FROM publications WHERE publication_id=?", (publication_id,)).fetchone()
            if row["state"] in TERMINAL:
                raise QueueError("TERMINAL_STATE")
            db.execute("DELETE FROM publication_claims WHERE publication_id=?", (publication_id,))
            attempts = row["attempts"] + (1 if outcome in ("posted", "ambiguous", "retryable", "failed") else 0)
            next_attempt = 0
            if outcome == "ambiguous":
                next_attempt = now + min(86400, 300 * 2 ** min(attempts, 8))
            elif outcome == "retryable":
                next_attempt = now + min(3600, 30 * 2 ** min(attempts, 7))
            db.execute("""UPDATE publications SET state=?, attempts=?, next_attempt_at=?, last_failure=?,
                evidence_ref=COALESCE(?, evidence_ref), updated_at=? WHERE publication_id=?""",
                (state, attempts, next_attempt, failure_class, evidence_ref, now, publication_id))
            self._event(publication_id, "FINISHED_" + outcome.upper(), from_state=row["state"], to_state=state,
                        owner=owner, evidence_ref=evidence_ref,
                        detail={"failure_class": failure_class, **(detail or {})})
            return dict(db.execute("SELECT * FROM publications WHERE publication_id=?", (publication_id,)).fetchone())

    def recover_expired(self, limit=100):
        """Interrupted in-flight publications become AMBIGUOUS, never blindly READY."""
        now = self.clock()
        recovered = []
        with self._tx() as db:
            rows = db.execute("SELECT publication_id, owner FROM publication_claims WHERE lease_expires_at<=? LIMIT ?",
                              (now, limit)).fetchall()
            for row in rows:
                pub = db.execute("SELECT state FROM publications WHERE publication_id=?", (row["publication_id"],)).fetchone()
                db.execute("DELETE FROM publication_claims WHERE publication_id=?", (row["publication_id"],))
                if pub["state"] not in TERMINAL:
                    db.execute("""UPDATE publications SET state='AMBIGUOUS', attempts=attempts+1,
                        next_attempt_at=?, last_failure='LEASE_EXPIRED', updated_at=? WHERE publication_id=?""",
                        (now + 300, now, row["publication_id"]))
                self._event(row["publication_id"], "LEASE_EXPIRED_RECOVERED", from_state=pub["state"],
                            to_state="AMBIGUOUS", owner=row["owner"])
                recovered.append(row["publication_id"])
        return recovered

    # --------------------------------------------------------------- reads
    def counts(self):
        return {row[0]: row[1] for row in self.db.execute("SELECT state,count(*) FROM publications GROUP BY state")}

    def ready_capacity(self):
        """Claimable READY/RETRY rows only; AMBIGUOUS is excluded by construction."""
        return self.db.execute("""SELECT count(*) FROM publications p LEFT JOIN publication_claims c USING(publication_id)
            WHERE p.state IN ('READY','RETRY') AND p.next_attempt_at<=? AND c.publication_id IS NULL""",
            (self.clock(),)).fetchone()[0]

    def get(self, publication_id):
        return dict(self.db.execute("SELECT * FROM publications WHERE publication_id=?", (publication_id,)).fetchone())

    def events(self, publication_id):
        return [dict(r) for r in self.db.execute("SELECT * FROM publication_events WHERE publication_id=? ORDER BY seq", (publication_id,))]

    def ambiguous_due(self, limit=10):
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM publications WHERE state='AMBIGUOUS' AND next_attempt_at<=? ORDER BY next_attempt_at LIMIT ?",
            (self.clock(), limit))]


class Reconciler:
    """Independent reconciliation worker: CONFIRMED / NOT_SENT / UNKNOWN."""

    VERDICTS = ("CONFIRMED", "NOT_SENT", "UNKNOWN")

    def __init__(self, store, classifier, *, base_backoff=300, max_backoff=86400, batch=10):
        self.store = store
        self.classifier = classifier
        self.base_backoff = base_backoff
        self.max_backoff = max_backoff
        self.batch = batch

    def run_once(self):
        summary = {"CONFIRMED": 0, "NOT_SENT": 0, "UNKNOWN": 0, "checked": 0}
        for record in self.store.ambiguous_due(self.batch):
            summary["checked"] += 1
            verdict, evidence_ref = self.classifier(record)
            if verdict not in self.VERDICTS:
                raise QueueError("INVALID_VERDICT", verdict)
            if verdict == "CONFIRMED":
                self._apply(record, "POSTED", evidence_ref, "RECONCILED_CONFIRMED")
            elif verdict == "NOT_SENT":
                self._apply(record, "RETRY", evidence_ref, "RECONCILED_NOT_SENT")
            else:
                delay = min(self.max_backoff, self.base_backoff * 2 ** min(record["attempts"], 8))
                with self.store._tx() as db:
                    db.execute("UPDATE publications SET next_attempt_at=?, updated_at=? WHERE publication_id=? AND state='AMBIGUOUS'",
                               (self.store.clock() + delay, self.store.clock(), record["publication_id"]))
                    self.store._event(record["publication_id"], "RECONCILE_UNKNOWN", from_state="AMBIGUOUS",
                                      to_state="AMBIGUOUS", detail={"delay_seconds": delay})
            summary[verdict] += 1
        return summary

    def _apply(self, record, state, evidence_ref, event):
        with self.store._tx() as db:
            row = db.execute("SELECT state FROM publications WHERE publication_id=?", (record["publication_id"],)).fetchone()
            if row["state"] != "AMBIGUOUS":
                return
            db.execute("UPDATE publications SET state=?, evidence_ref=COALESCE(?,evidence_ref), next_attempt_at=0, updated_at=? WHERE publication_id=?",
                       (state, evidence_ref, self.store.clock(), record["publication_id"]))
            self.store._event(record["publication_id"], event, from_state="AMBIGUOUS", to_state=state, evidence_ref=evidence_ref)
