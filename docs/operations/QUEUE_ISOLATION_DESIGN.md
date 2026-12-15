# Queue Isolation Design

- **Status:** PROPOSED + SQLite prototype implemented (`edzbot/stability/queues.py`, `tests/test_queue_isolation.py`).
- **Constraint:** no production change. The production runtime is untouched.
- **Evidence boundary:** SQLite prototype only; the production runtime is the RC27 Python service.

## 1. Problem

In the production database, ambiguous publications (unknown send outcome) share the bounded ACK queue with sendable work. Once the queue is full, publishers stop claiming new work even though most queued records are unverifiable historical attempts. Recovery is slow (one token per 300 s) and mostly cannot find the message remotely.

## 2. States

| State | Meaning | Consumes READY capacity |
|---|---|---|
| READY | never claimed / safely sendable | yes |
| RETRY | reconciliation proved NOT_SENT | yes (after backoff) |
| AMBIGUOUS | send outcome unknown | **no** |
| POSTED | positive delivery evidence | no |
| HELD | blocked by an operator or a permanent source problem | no |
| FAILED | permanent failure | no |

`AMBIGUOUS` rows are separate rows in a separate claim path: `ready_capacity()` counts only claimable READY/RETRY rows.

## 3. Invariants

1. A publication has one persistent `publication_id` created before the first send.
2. A claim is a lease `(publication_id -> owner, lease_expires_at)` with PRIMARY KEY on the publication, so two publishers can never own the same publication.
3. An expired lease is recovered as **AMBIGUOUS**, never blindly READY.
4. `POSTED` requires a positive `evidence_ref`.
5. `RETRY` is only produced by reconciliation with a `NOT_SENT` verdict.
6. `UNKNOWN` stays AMBIGUOUS with exponential backoff; it is never resent blindly.
7. Every transition is appended to `publication_events` (audit history is never rewritten).

## 4. Reconciliation worker

`Reconciler(store, classifier)` runs independently with its own batch/backoff limits:
- `CONFIRMED` + evidence -> POSTED;
- `NOT_SENT` -> RETRY;
- `UNKNOWN` -> AMBIGUOUS with `delay = min(86400, 300 * 2^attempts)`.
Classifier evidence sources (production adoption): destination filename inventory, upload proof SHA, ACK receipt, or MTProto request identity. A negative search alone is never `NOT_SENT`.

## 5. MTProto random_id

Telethon can attach a `random_id` to an upload so that a retried *same* request is deduplicated by Telegram. This is a mitigation for retry of one request, not an absolute guarantee for every new send; the queue therefore still never retries an ambiguous publication without a `NOT_SENT` verdict.

## 6. Compatibility and adoption

- The prototype schema is additive: legacy rows inserted with fewer columns receive defaults (`state='READY'`, `version=1`), and old readers can still select their known columns.
- Adoption plan (NOT EXECUTED in production): map each `publish` row to a `publication_id`, backfill state from `publish.state` (`posted -> POSTED`, `ambiguous -> AMBIGUOUS`, `claimed -> claim/READY`), keep `publish_attempts` as evidence, and run the reconciler in shadow mode before enabling it.
- Rollback: the old tables remain authoritative until the runtime switch; dropping the new tables is additive-safe.

## 7. Not done

- Runtime integration and rolling deployment (see `ROLLING_DEPLOYMENT_DESIGN.md`).
- Production migration (requires a backward-compatible plan and a handover point).
