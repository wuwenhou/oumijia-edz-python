# PHASE 1.13 — Backend Coordinator Review

**Verdict: PARTIALLY ACCEPTED — retention history/prune lifecycle improved; snapshot serving-state invariants retain P1 gaps.**

## 1. Scope and provenance

- Agent branch: `agent/phase1-13-delta-retention`
- Agent commit: `5aba0775dee6addb126f924dc6e7f51358bfbf65`
- Exact base: `002da36845826f64bc0f084140f0fe3eda1fed41` (Phase 1.12)
- GitHub compare: **1 commit ahead / 0 behind**, exactly 4 changed files:
  1. `docs/proposals/d1-r2-v0.3/D1_TECHNICAL_DESIGN_v0.3.1.md`
  2. `docs/proposals/d1-r2-v0.3/d1/0002_catalog_schema_v0.3.sql`
  3. `tests/test_catalog_contract_v03.py`
  4. `docs/proposals/d1-r2-v0.3/AGENT02_PHASE1_13_REPORT.md`
- Agent reports **33/33 SQLite prototype tests PASS**, with a SHA-256 manifest in Issue #3. Coordinator inspected the SQL, design, report and relevant tests statically; tests were **not independently rerun**.
- SQLite prototype PASS is **not Cloudflare D1 evidence**.

## 2. Accepted improvements

### F5-R1-Retention — append-only expiry and prune-aware serving

Accepted in part at SQLite-prototype/design level:
- `delta_batch_retirement` preserves an append-only audit row with actor, timestamp, reason and policy version.
- `v_delta_batch_serving` centralizes the derived serving state used by replay/prune guards.
- The prune and sealed-range guards no longer consider expired batches as ACTIVE, so historical batch rows do not permanently cap pruning.
- Snapshot retirement requires another READY snapshot with a covering watermark and matching minimum client version.
- The batch metadata and manifest remain preserved after expiry.

### T29 — transaction and prefix checks

The revised T29 now demonstrates:
- a failed delete rolls back both marker and event changes;
- a successful marker+delete path;
- reuse of a pruned sequence is rejected;
- delta creation after prune is exercised.

**T29 is improved, but the claimed reverse-order multi-row deletion is not fully demonstrated** (see P2).

### T34 — retention lifecycle prototype

T34 exercises:
- ACTIVE batch protection;
- rejection of retirement while its base snapshot is still serving;
- requirement for a covering READY replacement before snapshot retirement;
- expired batch no longer blocking prune;
- append-only retirement and retained manifest;
- presence of the `410 SNAPSHOT_REQUIRED` contract text;
- a second ACTIVE batch continuing to protect its range.

The test checks the 410 contract by searching DTO text; it does not execute a live API response path.

## 3. Remaining findings

### P1-A — BUILDING snapshot is incorrectly treated as ACTIVE

**SQL evidence:**
- `v_delta_batch_serving` currently returns EXPIRED only when a retirement row exists or base snapshot state is `RETIRED` / `FAILED`.
- Therefore a base snapshot in state `BUILDING` falls through to `ACTIVE`.
- `trg_delta_batch_valid` verifies range, watermark, prune marker and event count, but does not require the base snapshot to be `READY`.

**Failure scenario:**
1. Insert a snapshot in `BUILDING`.
2. Insert a delta batch referencing that snapshot with otherwise valid range/watermark values.
3. `v_delta_batch_serving` classifies the batch as ACTIVE even though its base snapshot is not published/READY.
4. Replay and prune guards can consequently treat a batch based on an incomplete snapshot as valid.

**Required resolution:**
- Require `base_snapshot.snapshot_state = 'READY'` when a delta batch is created.
- Define serving state positively: ACTIVE only when base snapshot is READY and no valid retirement record exists. All other states must be non-servable.
- Add negative tests: create a batch against BUILDING (must fail); verify BUILDING/FAILED/RETIRED base snapshots cannot be served; READY + no retirement row remains ACTIVE.

### P1-B — READY snapshot can be changed to FAILED without a covering replacement

**SQL evidence:**
- `v_delta_batch_serving` treats a base snapshot in `FAILED` as EXPIRED.
- `trg_snapshot_retire_requires_replacement` only guards transition to `RETIRED`; there is no equivalent guard preventing a READY snapshot from being changed directly to FAILED.
- The current state column CHECK validates allowed labels, not legal transitions.

**Failure scenario:**
1. A READY snapshot backs one or more ACTIVE delta batches.
2. An UPDATE changes that snapshot directly from READY to FAILED, without a covering READY replacement.
3. The view immediately classifies those batches as EXPIRED.
4. Pruning can pass their event ranges even though no replacement snapshot was required and no retirement audit row is required.

This bypasses the intended coverage/retention invariant and may strand clients without a valid bootstrap snapshot.

**Required resolution:**
- Define an explicit snapshot state machine. At minimum: BUILDING → READY or FAILED; READY → RETIRED only with a covering READY replacement; RETIRED and FAILED terminal unless a separately designed recovery transition exists.
- If a READY snapshot must be revoked/failed, require an appropriate covering READY replacement before it stops protecting its batches.
- Ensure serving state and prune eligibility cannot be changed through an unguarded snapshot-state update.
- Add tests for READY→FAILED with no replacement (reject), READY→FAILED/RETIRED with replacement (only if explicitly allowed), and attempts to resurrect a terminal snapshot.

### P2 — T29 reverse-order deletion test is only a single-row case

T29 deletes `seq1` in the first successful prune, then advances the marker to `seq2` and deletes only `seq2`. It does not test deleting two or more rows within the same authorized prefix in descending order.

Add a separate fixture with at least three retained rows, set one prune marker over at least two rows, delete the highest row in that prefix first and then the lower row, and verify both succeed while a row above the marker remains protected.

### GAP — version compatibility rule remains equality-only

The retirement/covering rules require exact equality of `minimum_client_version`. The Agent correctly documents that a newer compatible snapshot whose minimum client version is lower may also serve older clients, but the schema does not compare versions numerically. Keep this GAP explicit until a canonical numeric version key or an application-enforced, tested compatibility policy exists.

Exact retention durations and the supported-client set also remain policy configuration, not measured/approved production policy.

### BLOCKED — source verifier integration

F1 private source verifier integration remains BLOCKED until the typed publication proof is tested against the actual private source database. SQLite contract tests do not close this requirement.

## 4. Status matrix

| Area | Coordinator status | Next evidence |
|---|---|---|
| Append-only delta retirement record | PASS (SQLite prototype) | D1 behavior still BLOCKED |
| ACTIVE batch blocks prune; expired batch stops blocking | PARTIAL PASS | Fix snapshot state eligibility/transition bypass |
| Snapshot retirement requires covering READY replacement | PASS for RETIRED transition | Guard FAILED transition and full state machine |
| Delta batch creation requires READY base snapshot | P1 GAP | Add SQL guard + negative tests |
| T29 transaction rollback | PASS (SQLite prototype) | D1 transaction semantics BLOCKED |
| T29 reverse-order multi-row prefix deletion | P2 GAP | Add multi-row reverse-order fixture |
| Version compatibility ordering | GAP | Canonical numeric version key or tested application policy |
| F1 source verifier integration | BLOCKED | Actual private source DB integration test |
| Cloudflare D1 execution/trigger behavior | BLOCKED | Disposable D1 after owner authorization |
| 3M benchmark / snapshot concurrency | BLOCKED | Controlled scale and concurrency tests |
| R2 lifecycle / signed URLs | BLOCKED | Integration test |
| Windows Zstandard/.NET provider | BLOCKED | Windows runtime/provider test |
| License Server | BLOCKED | Service existence and side-effect test |
| Image-to-source provenance | BLOCKED | Source provenance implementation/test |

## 5. Governance

- Phase 1.13 is accepted as a useful retention design/prototype deliverable, **not as final snapshot-retention approval**.
- API DTO and SQL schema remain proposals; neither is frozen.
- No Cloudflare resources, D1 deployment, Workers/R2 implementation, production migration, Telegram/session/secret changes or main-branch merge are authorized by this review.
- All D1-specific semantics must remain BLOCKED until a disposable D1 test is separately authorized and executed.

## 6. Recommended next task — PHASE 1.14

Create Agent-02's next branch from exact Phase 1.13 commit `5aba0775dee6addb126f924dc6e7f51358bfbf65`.

Resolve P1-A and P1-B by enforcing READY-only batch creation/serving and a valid snapshot state machine that prevents READY→FAILED from bypassing replacement coverage. Add the P2 multi-row reverse-order T29 test. Preserve the version compatibility and retention-duration GAPs explicitly; do not claim them closed without an agreed rule and tests.

Keep F1 source verifier and all D1-specific behavior BLOCKED. Strict holds remain: no Cloudflare resources, D1 deploy, production migration, Workers/R2 implementation, Telegram/session/secrets changes, API/SQL freeze or merge to main.
