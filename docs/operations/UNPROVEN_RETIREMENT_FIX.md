# Recurring stall: unproven ambiguous ACK queue (fixed 2026-12-16)

## Symptom
Every few hours the pipeline stopped publishing. `publisher_v4_queue` sat at its
cap (256), `AckQueue.can_claim()` returned `False`, and no new send could start
even though the disk had tens of GiB free and Telegram was reachable. The only
recovery was a manual archive run - which the operator had to repeat regularly.

## Root cause
A send that fails with `ConnectionError` *before* Telegram acknowledges it is
stored as:

```
publish_attempts.stage = 'ambiguous'
publish_attempts.candidate_message_id = NULL
publisher_v4_queue.ack_at = NULL
no receipts row, no upload_proofs row
```

`AckQueue.reconcile()` can never confirm such a token: with no candidate id it
calls `adapter.find(dest, token)`, which returns nothing, and the token returns
to `ambiguous` forever. `defer()` only pushes `next_verify_at` further back.
The token is never removed by `finish()` (that only runs after positive proof),
so it occupies a queue slot permanently. After enough network events the queue
reaches 256 and `can_claim()` is permanently `False`.

Live evidence at diagnosis: 235 of 246 queued tokens were exactly this shape
(`ConnectionError`, no ACK, no candidate id, no evidence, 1-3 h old).

## Fix (runtime v21)
`edzbot/retire_unproven_v1.py` adds a **reversible marker** table
`retired_unproven` and a bounded worker that runs every 60 s:

* eligibility is narrow: stage `ambiguous`, `publish.state='ambiguous'`,
  never ACKed, `candidate_message_id IS NULL`, at least 1800 s old, no
  `receipts`/`upload_proofs` evidence, not a FloodWait/ack-mismatch token;
* the decision is journalled (`retired-unproven.jsonl`, fsync) **before** the
  marker is written;
* **no claim/output/source/partial row is deleted**; the token is excluded from
  `AckQueue._usage()`, `due()`, `due_unknown()`, `recovery_due()` and the legacy
  reconcile query. Capacity is reclaimed; retry workers stop spinning;
* because the `publish` row is kept, `Publisher.candidates()` still fences the
  output - the retired upload can **never be sent a second time**;
* deleting the marker fully restores the token (reversible).

This is the runtime equivalent of the owner-approved D-09 archive policy, but
reversible and with zero durable-data deletion.

## Secondary fixes
* `disk_admission_v18.snapshot()` used the old full-size formula and reported
  `download_available_bytes < 0` (false exhaustion) while `claim()` used the
  corrected one. It now uses the live reservation (`active_download_bytes`
  = SUM of active `download_state.reserved_bytes`), so telemetry matches the
  admission decision.
* `DownloadManager.claim()` no longer reserves the full remaining bytes of
  every queued member of every admitted group on top of the active member's
  `reserved_bytes`. An admitted group is paced one member at a time; the active
  member's `reserved_bytes` already equals `max(0, size - durable)` and shrinks
  as bytes are written. Whole-group fit is still checked at admission time.
* `Processor._download_reserved()` had the same full-size group formula a third
  time, producing `DISK_ADMISSION_V18_BLOCKED stage=process available~5.8 GiB
  required=8 GiB` and stalling the processor. It now uses only the live active
  `reserved_bytes` (v23), so processing resumes whenever the real headroom fits.
* `DownloadManager._fail()` clears only `document_id` on
  `FileReferenceExpiredError`, so the retry re-resolves a fresh Telegram file
  reference while keeping `durable_bytes`/`prefix_sha` (partial data preserved).
  The heal script requeues those held downloads with the same guard.

## Verification
* 12/12 unit tests (synthetic schema, fault injection with 250 stranded tokens,
  idempotency, concurrency, evidence/ACK/FloodWait guards, no-delete invariant,
  reversibility) - `tests/test_retire_unproven_v1.py`.
* 13/13 reservation regression tests still pass.
* Real DB copy: 235 tokens retired, queue usage **246 -> 11 slots**,
  `AckQueue.can_claim()` **False -> True**, `pressure` **True -> False**,
  and every claim/data table count unchanged.
* `DownloadManager.claim()` on a real DB copy with active jobs reset:
  claims at 61.5 GiB free; refuses at 10 GiB free.
