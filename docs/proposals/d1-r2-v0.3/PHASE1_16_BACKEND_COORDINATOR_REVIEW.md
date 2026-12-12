# PHASE 1.16 — Backend Coordinator Review

**Verdict: PARTIALLY ACCEPTED — BUILDING-only shard DML guards pass at SQLite prototype level; READY publication still permits an empty shard inventory with non-zero manifest totals.**

## 1. Scope and provenance

- Agent branch: `agent/phase1-16-shard-immutability`
- Agent commit: `d17c47869db8ac7587f735f9c053a4757973096d`
- Exact base: `73906318f45cc343658e17c7d6be9785b5e2eea5` (Phase 1.15)
- GitHub compare: **1 commit ahead / 0 behind**, exactly 4 changed files:
  1. `docs/proposals/d1-r2-v0.3/D1_TECHNICAL_DESIGN_v0.3.1.md`
  2. `docs/proposals/d1-r2-v0.3/d1/0002_catalog_schema_v0.3.sql`
  3. `tests/test_catalog_contract_v03.py`
  4. `docs/proposals/d1-r2-v0.3/AGENT02_PHASE1_16_REPORT.md`
- Agent reports **39/39 SQLite prototype tests PASS**, with a SHA-256 manifest in Issue #3. Coordinator inspected the commit diff, SQL, design, report and T39 statically; tests were **not independently rerun**.
- SQLite prototype PASS is **not Cloudflare D1 evidence**.

## 2. Accepted improvements

### P1 — BUILDING-only shard DML

Accepted at SQLite-prototype level:
- `trg_shard_insert_building` permits INSERT only when the new parent snapshot is BUILDING.
- `trg_shard_update_building` requires both old and new parent snapshots to be BUILDING, preventing a shard from being moved into or out of a published snapshot.
- `trg_shard_delete_building` permits DELETE only while the old parent snapshot is BUILDING.
- READY, RETIRED and FAILED parents reject the guarded shard DML operations.
- T39 demonstrates INSERT/UPDATE/DELETE while BUILDING, rejection of all three operations under READY, rejection of DELETE under FAILED and RETIRED, rejection of a move from BUILDING into READY, and an allowed move between two BUILDING snapshots.

This closes the principal post-publication shard mutation route found in Phase 1.15.

## 3. Remaining findings

### P1 — READY transition skips totals validation when the shard inventory is empty

**SQL evidence:**
- `trg_snapshot_ready_requires_shard_totals` performs the aggregate comparison only when this predicate is true:
  `EXISTS(SELECT 1 FROM catalog_snapshot_shards WHERE snapshot_id=NEW.snapshot_id)`.
- If there are zero shard rows, the trigger condition is false and no comparison is performed.
- The `catalog_snapshots` table independently permits non-zero `record_count` and `total_bytes`.

**Failure scenario:**
1. Insert a snapshot in BUILDING with `record_count > 0` and/or `total_bytes > 0`.
2. Register no shard rows.
3. Transition the snapshot to READY.
4. The shard-total trigger does not reject it because `EXISTS(...)` is false.

The result is a READY manifest claiming records/bytes for which no shard inventory exists. The claim that snapshot totals always equal shard sums is therefore not universally enforced.

**Required resolution — PHASE 1.17:**
- Compare manifest totals against `COALESCE(SUM(size_bytes),0)` and `COALESCE(SUM(row_count),0)` for every BUILDING → READY transition, without gating the comparison on EXISTS.
- This permits a truly empty snapshot only when `record_count=0` and `total_bytes=0`; non-zero totals with no shard rows must fail.
- Add a negative test for zero shards + non-zero manifest totals.
- Add a positive test for zero shards + zero totals if empty snapshots are a supported case; otherwise enforce at least one shard explicitly.
- Retain the multi-shard aggregate mismatch test and post-READY immutability checks.

This is P1 because READY is the publication/trust boundary and the manifest must never claim content absent from its shard inventory.

### P2 — Shard SHA-256 format is weaker than canonical blob SHA-256 format

**SQL evidence:**
- `blob_objects.sha256` requires exactly 64 lowercase hexadecimal characters.
- `catalog_snapshot_shards.sha256` currently checks only `length(sha256)=64`.

A 64-character non-hex string, or uppercase digest, can therefore satisfy the shard column CHECK even though it is not the same canonical lowercase SHA-256 representation used for blob identities.

**Required resolution:**
- Use the same strict lowercase hexadecimal constraint for `catalog_snapshot_shards.sha256` as for canonical blob hashes.
- Add negative tests for non-hex and uppercase 64-character values, plus a positive lowercase-hex test.

### P2 — T39 state coverage can be more exhaustive

T39 exercises all three operations under READY, but tests only DELETE under FAILED and RETIRED. The triggers appear to apply the same state predicate to INSERT/UPDATE/DELETE, but add the remaining negative assertions for INSERT and UPDATE under both FAILED and RETIRED. Keep a cross-snapshot test for both directions: BUILDING → published and published → BUILDING must both be rejected.

This is a test-completeness finding, not evidence that the current trigger condition is bypassed.

## 4. Status matrix

| Area | Coordinator status | Evidence / next action |
|---|---|---|
| Shard INSERT only under BUILDING | PASS (SQLite prototype) | T39 |
| Shard UPDATE requires both parents BUILDING | PASS (SQLite prototype) | T39; add reverse move negative assertion |
| Shard DELETE only under BUILDING | PASS (SQLite prototype) | T39 |
| Post-READY shard inventory immutability | PASS for tested operations | T39 |
| Empty shard inventory with non-zero manifest totals | P1 GAP | Remove EXISTS gate; add negative/positive empty-inventory tests |
| Shard SHA-256 canonical format | P2 GAP | Enforce lowercase hex; add format tests |
| FAILED/RETIRED INSERT/UPDATE negative coverage | P2 GAP | Extend T39 |
| Minimum-client-version compatibility | GAP | Equality-only |
| Retention duration / supported-client list | GAP | Policy configuration |
| F1 private source verifier | BLOCKED | Requires actual private source database integration |
| Cloudflare D1 semantics | BLOCKED | Requires separately authorized disposable D1 |
| 3M benchmark / snapshot concurrency | BLOCKED | Not run |
| R2 / Windows / License Server / image provenance | BLOCKED | Not implemented or integrated |

## 5. Governance

- Phase 1.16 is accepted as a useful design/prototype deliverable, **not as final snapshot-manifest integrity approval**.
- API DTO and SQL schema remain proposals; neither is frozen.
- No Cloudflare resource creation, D1/Workers/R2 deployment, production migration, Telegram/session/secret changes, Ubuntu changes or main-branch merge is authorized.
- All D1-specific semantics remain BLOCKED until a disposable D1 test is separately authorized and executed.

## 6. Recommended next task — PHASE 1.17

Create Agent-02's next branch from exact Phase 1.16 commit `d17c47869db8ac7587f735f9c053a4757973096d`.

Close the P1 empty-inventory publication gap by validating shard aggregates on every BUILDING → READY transition, including the zero-shard case. Close the P2 shard SHA-256 format gap using canonical lowercase hexadecimal validation and extend T39 to cover INSERT/UPDATE under FAILED and RETIRED plus reverse cross-snapshot movement. Update design, SQL, tests and traceability together.

Keep version compatibility equality-only and retention duration/supported-client list as explicit policy GAPs. Keep F1 source verifier and all D1-specific behavior BLOCKED. Strict holds remain unchanged: no Cloudflare resources, D1 deployment, production migration, Workers/R2 implementation, Telegram/session/secrets/Ubuntu changes, API/SQL freeze or merge to main.
