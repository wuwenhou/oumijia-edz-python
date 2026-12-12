# PHASE 1.12 — Backend Coordinator Review

**Verdict: PARTIALLY ACCEPTED — core watermark guards improved; retention lifecycle remains P1.**

## 1. Scope and provenance

- Agent branch: `agent/phase1-12-backend-sync-invariants`
- Agent commit: `002da36845826f64bc0f084140f0fe3eda1fed41`
- Exact base: `c2c9224381af5f8440fcc05310bd679ba1e21d23` (Phase 1.11)
- GitHub compare: **1 commit ahead / 0 behind**, exactly 3 modified files:
  - `docs/proposals/d1-r2-v0.3/D1_TECHNICAL_DESIGN_v0.3.1.md`
  - `docs/proposals/d1-r2-v0.3/d1/0002_catalog_schema_v0.3.sql`
  - `tests/test_catalog_contract_v03.py`
- Agent reports **32/32 SQLite prototype tests PASS** and provides a SHA-256 manifest in Issue #3. The coordinator reviewed the SQL, design and test source statically; the 32 tests were **not independently rerun** in this review.
- SQLite prototype evidence is **not Cloudflare D1 evidence**. No claim is made about D1 trigger, CHECK, partial-index, FK or concurrency semantics.

## 2. Accepted improvements

### F5-R2 — high watermark integrity

Accepted at SQLite-prototype level:
- Event insertion advances `high_watermark_seq` in the same SQLite statement/transaction.
- The event insert guard rejects a sequence not greater than the current high watermark.
- `trg_sync_state_high_integrity` rejects an independent watermark update unless it equals `MAX(event_seq)`.
- T30 checks stored watermark equality and rejects direct forward jump and regression; T26 exercises two concurrent writers.

### F6-R1 — snapshot and delta watermark bounds

Accepted at SQLite-prototype level:
- READY snapshot insert/update is rejected when `data_watermark_seq > high_watermark_seq`.
- Delta creation is bounded by both the base snapshot watermark and the committed event high watermark.
- T31 checks invalid READY watermark and BUILDING-to-READY transition; T33 now uses a valid high watermark and keeps a vacant sequence in the valid delta range.

### F5-R1 — marked-prefix pruning (partial acceptance)

The core guards are present:
- Prune intent must identify an existing sequence and cannot move backwards.
- Deletion is blocked outside the marked prefix.
- The newest event and events inside sealed delta ranges cannot be deleted.
- Delta creation below `pruned_through_seq` is rejected.
- Prune intent cannot advance beyond the `from_seq` of a recorded delta batch.

T29 exercises middle deletion before a prune marker, deletion of the marked prefix row, low-sequence reuse rejection, a delta starting below the marker, and a prune attempt crossing a sealed delta range.

**However, the retention lifecycle has a P1 defect described below. F5-R1 is not fully closed.**

## 3. Remaining findings

### P1 — F5-R1-Retention: an old delta batch permanently caps pruning

**Evidence in the current proposal:**
- `trg_sync_state_prune_intent` checks every row in `catalog_delta_batches` and rejects a new prune marker when it is greater than any batch's `from_seq`.
- `trg_delta_batch_immutable_update` and `trg_delta_batch_immutable_delete` make every published batch permanently immutable.
- `catalog_snapshots` has a `RETIRED` state, and the design says a delta expires when its base snapshot is retired, but the prune trigger does not consider the base snapshot state or any delta-expiry/servable state.
- There is no supported way in this schema to retire/expire a delta batch for retention purposes while preserving its audit record.

**Failure scenario:**
1. A delta batch is recorded with `from_seq = 1`.
2. The base snapshot is later retired and the delta is no longer intended to be served.
3. A later prune tries to advance `pruned_through_seq` to 2 or higher.
4. The trigger still finds the historical batch and rejects the prune because the marker is greater than 1.

Consequently, the earliest recorded delta batch can permanently cap the prune watermark. At scale, the event log cannot follow the intended retention policy and may grow without bound. T29 currently demonstrates rejection when crossing a sealed batch, but does not demonstrate a lifecycle path that eventually permits pruning after that batch expires.

**Required resolution:**
- Preserve immutable batch audit data, but add an explicit, auditable lifecycle/expiry signal (for example a separate append-only retirement record or an immutable batch plus a separately controlled serving/retention state).
- Make the prune guard protect only batches that are still within their supported retention/serving window, consistent with the documented snapshot-retirement and client-support policy.
- Define what happens to a delta whose base snapshot becomes RETIRED, including API behavior (`410 SNAPSHOT_REQUIRED`) and retention eligibility.
- Add tests proving both sides: a live retained batch blocks pruning across its range; after a valid retirement/expiry transition, that same historical batch no longer blocks a safe prefix prune; audit metadata remains preserved.
- Keep the decision explicit about supported clients and cursor expiry. Do not simply remove the sealed-range guard.

### P2 — F5-R1 test coverage: boundary and transaction assertions are incomplete

T29 does not currently test:
- After setting `pruned_through_seq = seq1`, deleting `seq2` (an event above the authorized prefix) is rejected.
- Out-of-order deletion of multiple events that are both inside the authorized prefix.
- Atomic rollback of the documented marker-plus-delete prune transaction (for example, deliberately fail the delete phase and verify that the prune marker has also rolled back).

The SQL trigger for deletion above the marker is present, but the missing negative assertion should be added. The design explicitly calls pruning one transaction; the test currently executes the marker update and delete as separate autocommit statements, so it does not prove the documented atomic workflow.

### BLOCKED — F1 source verifier integration

The Phase 1.12 report correctly retains this item as BLOCKED. The typed mirror/source output links still require a verifier test against the actual private source database. Do not mark this PASS based only on the SQLite contract prototype.

## 4. Status matrix

| Finding | Coordinator status | Evidence / next action |
|---|---|---|
| F5-R1 marked prefix mechanics | PARTIAL PASS | Guards exist; retention lifecycle is P1; add boundary and transaction tests |
| F5-R2 high watermark equality | PASS (SQLite prototype) | T30, T26; D1 semantics remain BLOCKED |
| F6-R1 snapshot/delta watermark bounds | PASS (SQLite prototype) | T31, T33; D1 semantics remain BLOCKED |
| F1 source verifier integration | BLOCKED | Requires actual private source DB integration test |
| Cloudflare D1 execution | BLOCKED | Requires separately authorized disposable D1 test |
| 3M catalog benchmark | BLOCKED | Requires D1-scale dataset and measured query plans/latency |
| Snapshot concurrency / recovery | BLOCKED | Requires controlled integration testing |
| R2 lifecycle / signed URL | BLOCKED | Not implemented or tested |
| License Server integration | BLOCKED | Service existence and side effects remain unverified |

## 5. Deployment and governance

- Phase 1.12 is accepted as a useful design/prototype deliverable, **not as final retention approval**.
- API DTO and SQL schema remain proposals; neither is frozen.
- No Cloudflare resource creation, D1 deployment, Worker/R2 deployment, production migration, Telegram/session/secret changes, or main-branch merge is authorized by this review.
- All future D1-specific behavior must be tested against a disposable Cloudflare D1 database after explicit owner approval.

## 6. Recommended next task — PHASE 1.13

Create the next Agent-02 branch from the exact Phase 1.12 commit `002da36845826f64bc0f084140f0fe3eda1fed41`. Resolve P1 retention lifecycle first, then add the missing T29 boundary and transaction tests. Update the D1 design, SQL proposal, tests and traceability matrix together. Keep source verifier integration and all D1-specific checks explicitly BLOCKED.

Strict holds remain unchanged: no Cloudflare resources, D1 deployment, production migration, Workers/R2 implementation, Telegram/session/secrets changes, API/SQL freeze or merge to main.
