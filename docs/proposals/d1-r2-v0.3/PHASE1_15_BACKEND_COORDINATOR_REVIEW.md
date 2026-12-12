# PHASE 1.15 — Backend Coordinator Review

**Verdict: PARTIALLY ACCEPTED — snapshot INSERT and BUILDING→READY checks improved; post-READY shard mutation remains P1.**

## 1. Scope and provenance

- Agent branch: `agent/phase1-15-snapshot-initialization`
- Agent commit: `73906318f45cc343658e17c7d6be9785b5e2eea5`
- Exact base: `13ceef1fa670041522bc2da9e61cfacc80d778fc` (Phase 1.14)
- GitHub compare: **1 commit ahead / 0 behind**, exactly 4 changed files:
  1. `docs/proposals/d1-r2-v0.3/D1_TECHNICAL_DESIGN_v0.3.1.md`
  2. `docs/proposals/d1-r2-v0.3/d1/0002_catalog_schema_v0.3.sql`
  3. `tests/test_catalog_contract_v03.py`
  4. `docs/proposals/d1-r2-v0.3/AGENT02_PHASE1_15_REPORT.md`
- Agent reports **38/38 SQLite prototype tests PASS**, and supplied a SHA-256 manifest in Issue #3. Coordinator inspected the commit diff, SQL, design, report and relevant tests statically; tests were **not independently rerun**.
- SQLite prototype PASS is **not Cloudflare D1 evidence**.

## 2. Accepted improvements

### P1 — snapshot initial INSERT guard

Accepted at SQLite-prototype level:
- `trg_snapshot_insert_building` rejects INSERT unless `snapshot_state='BUILDING'`.
- Direct INSERT as READY, RETIRED or FAILED is rejected by T37.
- Existing fixtures have been migrated to the default BUILDING → READY flow.

### BUILDING → READY publication checks

Accepted in part:
- `trg_snapshot_ready_requires_shard_totals` rejects transition to READY when shard rows exist but aggregate size/row count differ from the snapshot manifest.
- Existing watermark trigger rejects a READY snapshot whose watermark exceeds the committed high watermark.
- T38 covers shard-total mismatch and immutability of snapshot-level manifest fields including SHA-256, watermark, minimum client version, record count, previous snapshot and total bytes.

### Existing state machine and regression continuity

The Phase 1.14 transition/serving guards remain in place:
- BUILDING → READY/FAILED.
- READY → RETIRED only with covering READY snapshot.
- READY → FAILED rejected.
- RETIRED/FAILED terminal.
- T11/T12/T29/T31/T33/T34/T35/T36 fixtures now use the BUILDING-first flow.

## 3. Remaining finding

### P1 — Snapshot shard rows are not immutable after READY

**SQL evidence:**
- `catalog_snapshot_shards` contains each snapshot's `shard_number`, `object_key`, `sha256`, `size_bytes` and `row_count`.
- `trg_snapshot_ready_requires_shard_totals` checks aggregate shard size/row count only at the BUILDING → READY transition.
- `trg_snapshot_immutable_after_ready` protects columns on `catalog_snapshots`, but it does not apply to `catalog_snapshot_shards`.
- The reviewed SQL contains no INSERT/UPDATE/DELETE triggers on `catalog_snapshot_shards` that restrict mutations according to the parent snapshot state.
- T38 tests snapshot-level immutable columns but does not test shard-row mutation after READY.

**Failure scenario:**
1. A snapshot is created as BUILDING and populated with shard rows.
2. Aggregate shard size/row count match the manifest, so it becomes READY.
3. After READY, a writer can still INSERT another shard row, UPDATE an existing shard's object key/SHA/size/row count, or DELETE a registered shard row.
4. The snapshot-level manifest SHA and total fields remain unchanged, but its actual shard inventory no longer matches the content the manifest was supposed to identify.

This bypasses the snapshot publication boundary even though the snapshot row itself is immutable. A changed shard SHA/object key could cause clients to fetch different bytes from those covered by the originally published manifest.

**Required resolution — PHASE 1.16:**
- Add guards for INSERT/UPDATE/DELETE on `catalog_snapshot_shards`.
- Permit shard DML only while the parent snapshot is BUILDING.
- Reject adding, modifying, moving or deleting shard rows when the parent snapshot is READY, RETIRED or FAILED.
- For UPDATE that changes `snapshot_id`, require both old and new parent snapshots to be BUILDING.
- Add positive tests for shard INSERT/UPDATE/DELETE while BUILDING.
- Add negative tests for shard INSERT/UPDATE/DELETE after READY and after terminal states.
- Keep T38 aggregate tests and verify the completed shard set remains unchanged after READY.
- Update design, SQL, tests and traceability together.

This is P1 because shard object keys and checksums are part of the published snapshot payload, and the READY state is the trust boundary for client download and delta bootstrap.

## 4. Test/evidence notes

- T37 closes the direct INSERT-as-READY/RETIRED/FAILED gap at SQLite prototype level.
- T38 closes the tested aggregate and snapshot-column mutation cases at SQLite prototype level.
- T38 does **not** prove shard rows themselves are frozen after READY.
- No independent test execution was performed by the coordinator in this review.
- Reported SHA-256 manifest is retained in the Agent's Issue #3 result; no hash recomputation was performed by the coordinator.

## 5. GAP and BLOCKED items retained

### GAP
- Minimum-client-version compatibility comparison remains equality-only.
- Exact retention duration and supported-client list remain policy configuration; not yet owner-approved production policy.

### BLOCKED
- F1 private source verifier integration requires a test against the actual private source database.
- Cloudflare D1 trigger/CHECK/partial-index/composite-FK/transaction semantics remain BLOCKED.
- Disposable D1 execution, 3M catalog benchmark and snapshot concurrency remain BLOCKED.
- R2 lifecycle/signed URL, Windows Zstandard/.NET provider, License Server and image-to-source provenance remain BLOCKED.

## 6. Governance

- Phase 1.15 is accepted as a useful design/prototype deliverable, **not as final snapshot immutability approval**.
- API DTO and SQL schema remain proposals; neither is frozen.
- No Cloudflare resource creation, D1/Workers/R2 deployment, production migration, Telegram/session/secret changes, Ubuntu server changes or main-branch merge is authorized.
- All D1-specific behavior remains BLOCKED until disposable D1 testing is separately authorized and executed.

## 7. Recommended next task — PHASE 1.16

Create Agent-02's next branch from the exact Phase 1.15 commit `73906318f45cc343658e17c7d6be9785b5e2eea5`.

Close the shard-mutation gap by enforcing BUILDING-only shard INSERT/UPDATE/DELETE, including protection against UPDATE moving a shard between snapshots. Extend tests for allowed DML during BUILDING and rejected DML after READY/RETIRED/FAILED. Keep the version-compatibility and retention-policy GAPs explicit. Keep F1 source verifier and all D1-specific behavior BLOCKED.

Strict holds remain unchanged: no Cloudflare resources, D1 deployment, production migration, Workers/R2 implementation, Telegram/session/secrets/Ubuntu changes, API/SQL freeze or merge to main.
