# PHASE 1.14 — Backend Coordinator Review

**Verdict: PARTIALLY ACCEPTED — update-time state machine and READY-only delta guards are present; snapshot INSERT bypass remains P1.**

## 1. Scope and provenance

- Agent branch: `agent/phase1-14-snapshot-state-machine`
- Agent commit: `13ceef1fa670041522bc2da9e61cfacc80d778fc`
- Exact base: `5aba0775dee6addb126f924dc6e7f51358bfbf65` (Phase 1.13)
- GitHub compare: **1 commit ahead / 0 behind**, exactly 3 modified files:
  1. `docs/proposals/d1-r2-v0.3/D1_TECHNICAL_DESIGN_v0.3.1.md`
  2. `docs/proposals/d1-r2-v0.3/d1/0002_catalog_schema_v0.3.sql`
  3. `tests/test_catalog_contract_v03.py`
- Agent reports **36/36 SQLite prototype tests PASS**, with SHA-256 manifest in Issue #3. Coordinator inspected the commit diff, SQL, design and relevant tests statically; the suite was **not independently rerun**.
- SQLite prototype PASS is **not Cloudflare D1 evidence**.

## 2. Accepted improvements

### P1-A — READY-only delta creation and serving

Accepted at SQLite-prototype level:
- `trg_delta_batch_valid` requires the base snapshot state to be `READY` at delta batch insertion.
- `v_delta_batch_serving` now returns `ACTIVE` only when the base snapshot is `READY` and no retirement record exists.
- `BUILDING`, `FAILED` and `RETIRED` base snapshots do not serve through the view.
- T36 exercises rejection of delta creation against BUILDING and FAILED snapshots, creation against READY, and expiration after the base snapshot is retired.

### P1-B — UPDATE-time snapshot state machine and immutability

Accepted in part:
- `trg_snapshot_state_transition` permits only BUILDING → READY/FAILED and READY → RETIRED.
- READY → FAILED is rejected.
- RETIRED and FAILED cannot transition to another state.
- `trg_snapshot_retire_requires_replacement` requires a covering READY snapshot.
- `trg_snapshot_immutable_after_ready` freezes snapshot identity, manifest hash, watermark, version and related manifest fields after READY.
- T35 tests the principal legal and illegal UPDATE transitions, replacement requirement, and immutable-field updates.

### P2 — T29b reverse-order prefix deletion

Accepted:
- T29b creates at least three events.
- A prefix of two events is marked.
- The higher sequence is deleted first, then the lower sequence.
- An event above the marker remains protected.

## 3. Remaining findings

### P1 — Snapshot INSERT bypasses the declared state machine

**SQL evidence:**
- `trg_snapshot_state_transition` is defined as `BEFORE UPDATE OF snapshot_state`.
- No corresponding `BEFORE INSERT` guard requires a new snapshot row to start in `BUILDING`.
- The table CHECK permits all four states: BUILDING, READY, RETIRED and FAILED.
- Tests T31 and T35/T36 use direct INSERTs with `snapshot_state='READY'` for fixture snapshots; the schema therefore explicitly accepts READY rows created without a BUILDING → READY transition.

**Why this matters:**
The documented state machine says a snapshot is built in BUILDING and becomes READY only after it is complete. A direct INSERT as READY bypasses that transition boundary. Since a READY snapshot is immediately eligible to back new delta batches and can replace/retire another snapshot, a writer can publish a snapshot as READY at insertion time without the SQL state machine proving that its build/manifest/shard-finalization path was completed.

The current immutability trigger protects subsequent UPDATEs but does not establish that a row entered READY through the intended lifecycle.

**Required resolution:**
1. Add an INSERT guard requiring newly inserted snapshots to start in BUILDING (or formally document and separately validate an atomic-ready creation protocol; do not leave the current implicit bypass).
2. Keep BUILDING → READY as the only publication transition.
3. Update T31, T34, T35 and T36 fixtures that directly INSERT READY snapshots: insert BUILDING first, then perform the READY transition after required fields/manifest/shard state are established.
4. Add negative tests proving direct INSERT as READY, RETIRED or FAILED is rejected.
5. Add a positive test proving BUILDING → READY succeeds and the resulting row becomes immutable.

This is a P1 because READY is the trust boundary used by delta serving, snapshot replacement and pruning eligibility.

### P2 — State-machine edge coverage

T35 verifies key transitions, but should also explicitly test:
- BUILDING → RETIRED is rejected.
- FAILED → RETIRED is rejected.
- READY → READY is a no-op only when no fields change; immutable-field changes remain rejected.
- Updates to all snapshot manifest fields after READY are blocked (the current test checks only manifest hash and watermark directly).

The SQL transition guard appears to reject the illegal state changes; these are test-completeness requests, not separate evidence of a current bypass beyond the INSERT issue above.

### GAP — version compatibility and retention policy

The prior gaps remain correctly disclosed:
- Replacement compatibility is equality-only on `minimum_client_version`; numeric ordering / lower-minimum compatibility is not implemented.
- Exact retention durations and the supported-client set remain policy configuration.
- No policy should be treated as production-approved until owner review.

### BLOCKED

- F1 source verifier integration remains BLOCKED until evidence is tested against the actual private source database.
- Cloudflare D1 trigger/CHECK/partial-index/composite-FK/transaction semantics remain BLOCKED.
- Disposable D1 execution, 3M catalog benchmark and snapshot concurrency remain BLOCKED.
- R2 lifecycle/signed URL, Windows Zstandard/.NET provider, License Server and image-to-source provenance remain BLOCKED.
- No Cloudflare resources/deployment, production migration, Telegram/session/secret changes, API/SQL freeze or main merge.

## 4. Status matrix

| Area | Coordinator status | Evidence |
|---|---|---|
| READY-only delta batch creation | PASS (SQLite prototype) | T36; base snapshot must be READY |
| READY-only delta serving view | PASS (SQLite prototype) | `v_delta_batch_serving`; T36 |
| UPDATE-time snapshot state transitions | PASS (SQLite prototype) | T35 |
| Snapshot immutability after READY | PASS (SQLite prototype) | Trigger + T35 partial field assertions |
| Snapshot initial state on INSERT | P1 GAP | No INSERT guard; table accepts READY/RETIRED/FAILED |
| T29b multi-row reverse-order prune | PASS (SQLite prototype) | T29b |
| Version compatibility comparison | GAP | Equality-only |
| Retention duration / supported clients | GAP | Policy configuration |
| F1 private source verifier | BLOCKED | Requires private source DB integration |
| Cloudflare D1 behavior | BLOCKED | Requires separately authorized disposable D1 |
| 3M benchmark / snapshot concurrency | BLOCKED | Not run |
| R2 / Windows / License Server / provenance | BLOCKED | Not implemented or integrated |

## 5. Governance

- Phase 1.14 is accepted as a useful design/prototype deliverable, **not as a fully closed snapshot state machine**.
- API DTO and SQL schema remain proposals; neither is frozen.
- No Cloudflare resource creation, D1/Workers/R2 deployment, production migration, Telegram/session/secret change, Ubuntu server change or main-branch merge is authorized.
- All D1-specific semantics remain BLOCKED until a disposable D1 test is separately authorized and executed.

## 6. Recommended next task — PHASE 1.15

Create Agent-02's next branch from exact Phase 1.14 commit `13ceef1fa670041522bc2da9e61cfacc80d778fc`.

Resolve the initial-state bypass by requiring new snapshot records to start in BUILDING, or submit a formally justified alternative creation protocol with equivalent guards. Update existing fixtures to follow the declared lifecycle and add negative direct-INSERT tests for READY/RETIRED/FAILED. Expand T35 state-transition coverage.

Preserve the version-compatibility and retention-policy GAPs explicitly. Keep F1 source verifier and all D1-specific behavior BLOCKED. Strict holds remain unchanged: no Cloudflare resources, D1 deployment, production migration, Workers/R2 implementation, Telegram/session/secrets, Ubuntu changes, API/SQL freeze or merge to main.
