#!/usr/bin/env python3
"""Reversible retirement of unproven ambiguous publish claims (runtime v21).

Problem this fixes
------------------
A send that dies with ConnectionError before Telegram acknowledges it is stored
as `stage='ambiguous'`, `candidate_message_id=NULL`, `ack_at=NULL`, with no
destination evidence. `AckQueue.reconcile()` can never confirm such a token
(`find()` returns nothing), so it stays in `publisher_v4_queue` forever. Once
the queue reaches `max_files`, `AckQueue.can_claim()` returns False and ALL
publishing stops, even though the disk and the network are healthy. That is the
recurring stall the operator has to clear by hand.

What this module does
---------------------
Retirement is a MARKER in `retired_unproven`, not a deletion:

  * the `publish`, `publish_attempts`, `publisher_v4_queue`, outputs and source
    rows are ALL preserved -- nothing is deleted, nothing is marked 'posted';
  * the `publish` row keeps fencing `PublisherV2.candidates()`, so the retired
    output can NEVER be claimed and sent a second time (no duplicate send);
  * `AckQueue._usage()` / `due()` / `due_unknown()` / `recovery_due()` ignore
    retired tokens, so queue capacity is reclaimed and retry workers stop
    spinning on a token that can never be confirmed;
  * the decision is journalled (fsync) BEFORE the marker is written;
  * removing the marker fully restores the token (reversible).

Eligibility is deliberately narrow: stage/reason checks, never ACKed, no
candidate id, min age, no receipts/upload_proof evidence, not a FloodWait or
ack-mismatch token. This is the runtime equivalent of the owner-approved D-09
archive policy, but reversible and without any durable-data deletion.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import sqlite3
import time


SCHEMA = """CREATE TABLE IF NOT EXISTS retired_unproven(
    token TEXT PRIMARY KEY,
    retired_at REAL NOT NULL,
    reason TEXT,
    journal_sha TEXT NOT NULL)"""


def _conn(db):
    return db.conn if hasattr(db, "conn") else db


def _tx(db):
    """Works with StateV2 (.tx()) and with a raw sqlite3 connection."""
    if hasattr(db, "tx"):
        return db.tx()
    conn = _conn(db)

    class _Ctx:
        def __enter__(self):
            conn.execute("BEGIN IMMEDIATE")
            return self

        def __exit__(self, et, ev, tb):
            conn.rollback() if et else conn.commit()

    return _Ctx()


def ensure_schema(db):
    """Create the marker table inside the caller's transaction."""
    _conn(db).execute(SCHEMA)


def _has_evidence(db, row):
    """Positive destination proof only -- never treat an empty lookup as proof."""
    conn = _conn(db)
    if conn.execute(
        "SELECT 1 FROM receipts WHERE destination_id=? AND part_key=? LIMIT 1",
        (row["destination_id"], row["part_key"]),
    ).fetchone():
        return True
    if conn.execute(
        "SELECT 1 FROM upload_proofs WHERE sha256=? LIMIT 1",
        (row["sha256"],),
    ).fetchone():
        return True
    return False


def retire_once(db, *, min_age=1800, max_per_tick=32, clock=time.time,
                journal_path=None):
    """Retire up to `max_per_tick` provably unproven ambiguous tokens.

    Returns the number newly retired. Safe to call repeatedly (idempotent) and
    safe to call while the runtime owns the database (WAL + busy_timeout).
    """
    now = clock()
    cutoff = now - min_age
    # Only sends that failed before any Telegram acknowledgement. FloodWait
    # and ack-mismatch tokens are actively retried by the runtime and excluded.
    rows = _conn(db).execute(
        """SELECT a.token, a.reason, a.started_at, p.part_key, p.state,
                  p.output_id, p.destination_id, o.sha256, q.ack_at,
                  q.next_verify_at, q.failures
           FROM publish_attempts a
           JOIN publish p USING(token)
           JOIN outputs o ON o.id=p.output_id
           LEFT JOIN publisher_v4_queue q ON q.token=a.token
           LEFT JOIN retired_unproven r ON r.token=a.token
           WHERE a.stage='ambiguous' AND p.state='ambiguous'
             AND r.token IS NULL
             AND (q.token IS NULL OR q.ack_at IS NULL)
             AND a.candidate_message_id IS NULL
             AND a.started_at<=?
             AND COALESCE(a.reason,'') NOT LIKE 'Flood%'
             AND COALESCE(a.reason,'') NOT LIKE '%acknowledgement mismatch%'
           ORDER BY a.started_at
           LIMIT ?""",
        (cutoff, max_per_tick),
    ).fetchall()

    journal = None
    if journal_path:
        jp = pathlib.Path(journal_path)
        jp.parent.mkdir(parents=True, exist_ok=True)
        journal = open(jp, "a", encoding="utf-8")

    retired = 0
    try:
        for row in rows:
            try:
                with _tx(db):
                    conn = _conn(db)
                    # Re-check every gate inside the write transaction so a
                    # concurrent reconcile/receipt cannot be overtaken.
                    att = conn.execute(
                        "SELECT stage,reason,candidate_message_id,started_at "
                        "FROM publish_attempts WHERE token=?", (row["token"],)
                    ).fetchone()
                    pub = conn.execute(
                        "SELECT state FROM publish WHERE token=?", (row["token"],)
                    ).fetchone()
                    if (att is None or pub is None or att["stage"] != "ambiguous"
                            or pub["state"] != "ambiguous"
                            or att["candidate_message_id"] is not None
                            or att["started_at"] > cutoff):
                        continue
                    if _has_evidence(db, row):
                        continue
                    if conn.execute(
                        "SELECT 1 FROM retired_unproven WHERE token=?", (row["token"],)
                    ).fetchone():
                        continue
                    payload = json.dumps({
                        "ts": now,
                        "action": "UNPROVEN_RETIRED",
                        "reason": "no ACK, no candidate id, no destination evidence, min_age=%ds" % min_age,
                        "token": row["token"],
                        "slot": row["destination_id"],
                        "attempt": dict(att),
                        "publish": {"part_key": row["part_key"], "state": pub["state"],
                                    "output_id": row["output_id"],
                                    "destination_id": row["destination_id"]},
                        "sha256": row["sha256"],
                    }, ensure_ascii=False, sort_keys=True)
                    sha = hashlib.sha256(payload.encode("utf-8")).hexdigest()
                    if journal is not None:
                        journal.write(payload + "\n")
                        journal.flush()
                        os.fsync(journal.fileno())
                    conn.execute(
                        "INSERT OR IGNORE INTO retired_unproven VALUES(?,?,?,?)",
                        (row["token"], now, "no-evidence", sha),
                    )
                    retired += 1
            except sqlite3.Error:
                # A transient lock must not abort the whole pass; the next tick
                # (or heal run) retries. Never mark a token retired on failure.
                continue
    finally:
        if journal is not None:
            journal.close()
    return retired


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--journal", default=None)
    ap.add_argument("--min-age-seconds", type=int, default=1800)
    ap.add_argument("--max", type=int, default=256)
    args = ap.parse_args()
    path = pathlib.Path(args.db).resolve()
    db = sqlite3.connect("file:%s?mode=rw" % path, uri=True, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA busy_timeout=30000")
    with db:
        ensure_schema(db)
    n = retire_once(db, min_age=args.min_age_seconds, max_per_tick=args.max,
                    journal_path=args.journal)
    print(json.dumps({"retired": n}))
    db.close()


if __name__ == "__main__":
    main()
