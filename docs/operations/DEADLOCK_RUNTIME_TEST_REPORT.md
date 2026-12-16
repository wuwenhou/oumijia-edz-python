# Deadlock runtime test report

Evidence class: SQLite prototype in the production image. No production database was modified by these tests.

Command:
`docker run --rm --network none --user 1000:1000 -v <repo>:/src -w /src oumijia/edz-production-v2:rc27-fixes-20261210 python -m unittest discover -s tests -p 'test_reservation.py'`

Result: **12/12 PASS** (`test_reservation.py`):
held member does not deadlock other groups; five deadlocked groups un-admitted; active partial counted once; multipart keeps required capacity; completed group releases; negative available is safe; held/partially-held state machine; re-admission checks capacity; state survives restart; repeated recovery is idempotent; concurrent workers cannot oversubscribe; journal records changes.

Production safety checks performed: container status and restart count unchanged (no restart), no migration, no held/source deletion, no second publisher, heal timer kept active.

Network tests (Internet/DNS/Telegram/Docker loss simulation inside the runtime): **NOT RUN** - they require changing production networking, which the zero-downtime rule forbids. Host-level connectivity was verified separately.
