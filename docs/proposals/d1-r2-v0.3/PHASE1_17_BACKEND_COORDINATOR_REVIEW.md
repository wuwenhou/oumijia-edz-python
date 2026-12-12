# PHASE 1.17 — Backend Coordinator Review

**Verdict: ACCEPTED FOR P1 SCOPE — shard aggregate and canonical shard SHA-256 guards are present; T39 has a small P2 coverage gap and manifest hashes remain an explicit GAP.**

## 1. Scope and provenance

- Agent branch: `agent/phase1-17-shard-validation`
- Agent commit: `3447840fc15b34a10d197e805d04f643deb90813`
- Exact base: `d17c47869db8ac7587f735f9c053a4757973096d` (Phase 1.16)
- GitHub compare: **1 commit ahead / 0 behind**, exactly 4 changed files:
  1. `docs/proposals/d1-r2-v0.3/D1_TECHNICAL_DESIGN_v0.3.1.md`
  2. `docs/proposals/d1-r2-v0.3/d1/0002_catalog_schema_v0.3.sql`
  3. `tests/test_catalog_contract_v03.py`
  4. `docs/proposals/d1-r2-v0.3/AGENT02_PHASE1_17_REPORT.md`
- Agent reports **41/41 SQLite prototype tests PASS**, with a SHA-256 manifest in Issue #3. Coordinator inspected the commit diff, SQL, design, report, T39, T40 and T41 statically; tests were **not independently rerun**.
- SQLite prototype PASS is **not Cloudflare D1 evidence**.

## 2. Accepted improvements

### P1 — shard aggregate validation on every READY transition

Accepted at SQLite-prototype level:
- `trg_snapshot_ready_requires_shard_totals` now performs the aggregate comparisons on every BUILDING → READY transition.
- The previous `EXISTS(shard rows)` condition is removed.
- Both sums use `COALESCE(...,0)`, so an empty shard inventory is treated as zero bytes and zero rows.
- A zero-shard snapshot with non-zero `record_count` or `total_bytes` is rejected; an empty snapshot is accepted only when both manifest totals are zero.
- T40 covers both zero-shard negative cases, the zero/zero positive case, matching multi-shard totals, incorrect byte totals and incorrect row totals.

### P2 — canonical shard SHA-256

Accepted at SQLite-prototype level:
- `catalog_snapshot_shards.sha256` now requires exactly 64 lowercase hexadecimal characters using the same character-set rule as canonical blob hashes.
- T41 checks valid lowercase hex and rejects uppercase, non-hex, 63-character and 65-character values.

### T39 shard immutability extension

The SQL guards remain materially correct:
- INSERT and DELETE require the parent snapshot to be BUILDING.
- UPDATE requires both old and new parent snapshots to be BUILDING.
- This prevents shard mutation under non-BUILDING parent states and prevents moves into/out of published snapshots.
- T39 now tests all three operations under RETIRED and FAILED, INSERT under READY, BUILDING positive operations, and cross-snapshot movement constraints.

## 3. Remaining findings

### P2 — T39 no longer explicitly tests UPDATE and DELETE under READY

The current T39 fixture transitions snapshot `s2` to READY, then later transitions it to RETIRED before the loop that tests INSERT/UPDATE/DELETE under `s2` and FAILED `s3`. As a result:
- READY: INSERT rejection is tested against `s4`, but UPDATE and DELETE rejection under a READY parent are not explicitly tested in the current T39.
- RETIRED and FAILED: the loop does exercise INSERT/UPDATE/DELETE.
- Published → BUILDING is attempted using the now-RETIRED `s2`; a direct READY → BUILDING move is not separately tested.

The current trigger predicate applies to all three DML operations and appears to cover READY correctly; this is a regression-test completeness issue, not an identified SQL bypass.

**Required follow-up:**
- Before retiring `s2`, assert UPDATE and DELETE of its shard row both fail.
- Also keep a distinct assertion that UPDATE cannot move a shard from a READY parent into a BUILDING parent.
- Retain the existing INSERT/UPDATE/DELETE assertions for RETIRED and FAILED.

### GAP — snapshot and delta manifest SHA-256 checks remain length-only

The Agent correctly reported this without changing it in Phase 1.17:
- `catalog_snapshots.manifest_sha256` currently checks length 64 only.
- `catalog_delta_batches.manifest_sha256` currently checks length 64 only.
- Neither currently enforces lowercase hexadecimal characters.

This is distinct from the shard SHA-256 gap, which Phase 1.17 closes. A malformed or uppercase value can still pass the two manifest columns' current CHECKs.

**Recommended controlled follow-up:**
- Apply the canonical 64-character lowercase hexadecimal constraint to both manifest columns.
- Add positive lowercase-hex and negative uppercase, non-hex, 63-character and 65-character tests for both columns.
- Update design, SQL and traceability together.
- Do not rewrite historical commits; use a new branch.

### GAP retained
- Minimum-client-version compatibility remains equality-only.
- Retention duration and supported-client list remain policy configuration.

### BLOCKED retained
- F1 private source verifier requires a test against the actual private source database.
- Cloudflare D1 trigger/CHECK/partial-index/composite-FK/transaction semantics remain BLOCKED.
- Disposable D1 execution, 3M catalog benchmark and snapshot concurrency remain BLOCKED.
- R2 lifecycle/signed URL, Windows Zstandard/.NET provider, License Server and image-to-source provenance remain BLOCKED.

## 4. Status matrix

| Area | Coordinator status | Evidence |
|---|---|---|
| Empty shard inventory with non-zero manifest rejected | PASS (SQLite prototype) | T40 |
| Empty snapshot with zero/zero totals accepted | PASS (SQLite prototype) | T40 |
| Multi-shard byte and row totals checked | PASS (SQLite prototype) | T40 |
| Shard SHA-256 canonical lowercase hex | PASS (SQLite prototype) | T41 |
| Shard DML state guards | PASS at SQL/prototype level | T39; add READY UPDATE/DELETE assertions |
| Snapshot manifest SHA-256 canonical format | GAP | Length-only CHECK remains |
| Delta manifest SHA-256 canonical format | GAP | Length-only CHECK remains |
| Minimum client version ordering | GAP | Equality-only |
| Retention duration / supported-client list | GAP | Policy configuration |
| F1 private source verifier | BLOCKED | Requires actual private source DB integration |
| Cloudflare D1 semantics | BLOCKED | Requires separately authorized disposable D1 |
| 3M benchmark / snapshot concurrency | BLOCKED | Not run |
| R2 / Windows / License Server / provenance | BLOCKED | Not implemented or integrated |

## 5. Governance

- Phase 1.17 is accepted for its P1 scope: aggregate validation and canonical shard SHA-256.
- The P2 T39 assertions and manifest SHA-256 format remain explicit follow-ups.
- API DTO and SQL schema remain proposals; neither is frozen.
- No Cloudflare resource creation, D1/Workers/R2 deployment, production migration, Telegram/session/secret changes, Ubuntu changes or main-branch merge is authorized.
- All D1-specific behavior remains BLOCKED until disposable D1 testing is separately authorized and executed.

## 6. Recommended next task — PHASE 1.18

Create Agent-02's next branch from exact Phase 1.17 commit `3447840fc15b34a10d197e805d04f643deb90813`.

1. Enforce canonical 64-character lowercase hexadecimal SHA-256 CHECKs on both `catalog_snapshots.manifest_sha256` and `catalog_delta_batches.manifest_sha256`.
2. Add positive and negative format tests for both columns: lowercase hex accepted; uppercase, non-hex, 63 characters and 65 characters rejected.
3. Complete T39 READY-parent UPDATE/DELETE rejection and READY → BUILDING move rejection assertions.
4. Update design, SQL, tests, traceability and Phase 1.18 report together.
5. Preserve the minimum-client-version equality-only GAP and the retention-policy GAP.
6. Keep F1 source verifier and all D1-specific behavior BLOCKED.

Strict holds remain unchanged: no Cloudflare resources, D1 deployment, production migration, Workers/R2 implementation, Telegram/session/secrets/Ubuntu changes, API/SQL freeze or merge to main.
