# PHASE 1.10 — Backend Coordinator Review

**Date:** 2026-12-12  
**Repository:** `wuwenhou/oumijia-edz-python`  
**Reviewed branch:** `agent/phase1-10-backend-hardening`  
**Reviewed commit:** `4ee1fafeee1f7cf998978ece2406d3f2b611b082`  
**Base:** `agent/phase1-9-backend-reconciliation` @ `fed0af096eeb1350868ba4b6280e7edd7a2f1519`  
**Review method:** GitHub compare + static review of four changed files, SQL, tests, DTO and issue handoff. Coordinator did not independently execute the Python tests and did not test Cloudflare D1.

## 1. Coordinator verdict

- **PHASE 1.10 handoff: ACCEPTED as a design/hardening deliverable.**
- **The 27/27 SQLite prototype result: recorded as Agent-reported prototype evidence only.** It is not Cloudflare D1 evidence.
- **F1-F4 and F2/F3/F4 changes: materially improved, but residual gaps remain as listed below.**
- **F5-F8: not fully closed by the current SQL/test evidence.**
- **F9: traceability was improved, but several PASS labels still overstate the exercised assertions.**
- **API DTO: NOT FROZEN.**
- **D1 SQL: NOT ACCEPTED as final physical schema/migration.**
- **Cloudflare resources, production, merge to main and implementation: NOT APPROVED.**

## 2. GitHub verification

Compare:
`fed0af096eeb1350868ba4b6280e7edd7a2f1519...4ee1fafeee1f7cf998978ece2406d3f2b611b082`

- Status: `ahead`
- Ahead: 1
- Behind: 0
- Exactly four changed files:
  1. `docs/proposals/d1-r2-v0.3/D1_TECHNICAL_DESIGN_v0.3.1.md`
  2. `docs/proposals/d1-r2-v0.3/API_DTO_CONTRACT_v0.3.md`
  3. `docs/proposals/d1-r2-v0.3/d1/0002_catalog_schema_v0.3.sql`
  4. `tests/test_catalog_contract_v03.py`

Issue #3 comment `7643554362` contains ACK, RESULT, COMMIT and DONE and reports `git ls-remote` matched the expected commit. The GitHub compare confirms the commit and exact four-file diff. Remote HEAD verification is Agent-reported; Coordinator did not run `git ls-remote` independently.

## 3. Accepted improvements

1. **Evidence mirror typing:** insert triggers reject wrong-kind and dual mirrors; rows without a matching mirror fail closed in the proof view.
2. **Validation provenance:** PASS requires a non-empty evidence reference; EPLAN evidence includes a composite target tuple for version/build/environment matching.
3. **Quarantine domain:** the searchable view now checks IDs from publication, validation and source-origin evidence tables.
4. **Version format:** the revised SQL pattern restricts the value to digits and dots, requires digit boundaries, prohibits adjacent dots and requires exactly three dots. The new negative cases test SQL CHECK behavior in SQLite.
5. **Download eligibility distinction:** the DTO now separates searchable eligibility from blob availability, allowing PENDING_CACHE to be represented as a distinct state in principle.
6. **Test scope honesty:** the report and SQL continue to distinguish SQLite prototype behavior from D1-specific behavior.

## 4. Remaining Coordinator findings

### P0 F1 — Legacy mirror still lacks an explicit output linkage

The ACK mirror contains `ack_output_id` and `source_publish_output_id`, with a CHECK that they agree. The LEGACY mirror contains receipt tuple, proof SHA/size, publish/attempt states, candidate message and receipt origin, but no output identity field or equivalent explicit binding to the source output row.

The prior rc27 reconciliation requirement includes the output relation: the proof SHA/size must be tied to the exact output associated with the posted publish. The legacy evidence view currently compares receipt tuple, PRIMARY part key, version SHA and version size, but does not demonstrate that the legacy proof is bound to the exact source output identity.

Also, T22 currently exercises ACK mirror source predicates only; it does not exercise the legacy branch's posted/origin/output linkage.

**Required:** add the legacy output identity/source-output binding (or a documented immutable verifier record proving the exact receipt → publish → attempt → output → upload_proof join). Add missing/mismatched legacy output-link tests and test every legacy predicate, not only ACK.

### P1 F5 — Event sequence can still be reused after deleting the newest event

The SQL has:
- an AFTER INSERT trigger that advances `high_watermark_seq` to `MAX(old, NEW.event_seq)`;
- a BEFORE INSERT guard that rejects positive sequence values at or below `pruned_through_seq`;
- a monotonic state trigger.

However:
- `trg_sync_event_no_reuse` checks against `pruned_through_seq`, not against `high_watermark_seq`;
- `event_seq` has no explicit positive CHECK (the guard excludes zero/negative values because of `NEW.event_seq > 0`);
- no trigger prevents deleting the newest event or changing an existing event's sequence;
- T25 deletes the older sequence, advances `pruned_through_seq`, and verifies reuse below the prune watermark. It does not delete/reinsert the current maximum sequence.

Counterexample: insert events 1 and 2; delete event 2 without advancing the prune watermark; SQLite can assign 2 again as the next rowid, and the current no-reuse guard permits it because 2 is greater than `pruned_through_seq=0`. Thus the no-reuse guarantee is not enforced.

**Required:** reject zero/negative event IDs, prevent event sequence mutation and deletion outside an explicit low-end pruning operation, and reject any insert whose sequence is not strictly above the prior high watermark. Define the atomic writer/allocation contract so automatic rowid reuse cannot occur after deletion. Add a regression test that deletes the newest event and attempts both implicit and explicit sequence reuse.

### P1 F6 — Delta count/range is checked only at INSERT time

`trg_delta_batch_valid` is BEFORE INSERT on `catalog_delta_batches`. There are no guards preventing:
- UPDATE/DELETE of an event after a batch has been created;
- inserting a later event with an explicit sequence inside an existing batch range where that sequence is vacant;
- UPDATE of `from_seq`, `to_seq`, `event_count` or `base_snapshot_id` after initial validation.

Therefore a batch can become inconsistent after passing its INSERT trigger. `v_delta_batch_events` dynamically reads the event table, so the set of rows returned can change while the stored count/manifest remains unchanged.

The current T12 test validates a mismatched count at initial INSERT but does not test post-creation mutation of the event set or batch metadata.

**Required:** make sync events immutable except through a controlled retention operation; make delta batch identity/range/count immutable once published, or revalidate all changes; and ensure post-publication event insertion cannot enter an already sealed range. Add update/delete/post-insert mutation tests.

### P1 F7 — License Server reserve still occurs before availability check

DTO §6.1 now checks `v_catalog_searchable` first, which correctly separates eligibility from downloadability. However, its numbered sequence is still:

4. eligibility check  
5. License Server reserve  
6. availability check (PENDING_CACHE / UNAVAILABLE)

This means a PENDING_CACHE request can reserve/hold quota before returning CACHE_PENDING. It also means a license denial can take precedence over CACHE_PENDING. That contradicts the required behavior for the client contract: first reject ineligible records, then return CACHE_PENDING/NOT_DOWNLOADABLE for unavailable bytes, and only when bytes are AVAILABLE and verified proceed to License Server reservation and URL issuance.

T18 only tests view membership and quarantine, while T17 checks that step text exists; neither proves exact order or reservation side effects.

**Required:** order as eligibility → availability → License Server reserve → quota/URL. Add assertions for exact step order and explicit outcomes for ineligible, PENDING_CACHE, UNAVAILABLE and AVAILABLE+verified. Verify no license reservation is created for cache-pending or unavailable records.

### P2 F8 — Publication evidence state transitions are not constrained to one-way transitions

The append-only guards block identity changes and DELETE, and the mirror, validation and source-origin tables reject UPDATE/DELETE. However, `trg_publication_evidence_identity` intentionally permits changes to `evidence_state`, `verified_sha256`, `verified_size_bytes` and `verified_at`, but there is no trigger restricting the transition to exactly `UNVERIFIED → VERIFIED | INCOMPLETE | CONFLICT` or freezing terminal evidence fields after that transition.

The test explicitly permits changing evidence_state to INCOMPLETE, but does not test terminal-state regression, changing verified timestamps, or changing verified fields after acceptance.

**Required:** enforce the allowed one-time state transition and freeze verified fields once the row reaches a terminal state. Corrections should create a new evidence/reconciliation row. If D1 cannot enforce the trigger, keep this item BLOCKED/GAP and rely on a restricted append-only writer boundary only after it is specified and audited.

### P2 F9 — Traceability still labels incomplete test coverage as PASS

The revised matrix is more honest than Phase 1.9C, but:
- F1 is marked PASS although the legacy output binding and legacy predicate tests are missing.
- F5 is marked PASS although newest-event reuse, non-positive sequence and event deletion are not tested/enforced.
- F6 is marked PASS although post-insert mutation of events/batches can invalidate the range.
- F7 is marked PASS although the DTO still reserves License before availability.
- F8 is marked PASS although publication evidence terminal-state transition rules are not enforced.
- F1's T22 covers ACK source predicates only.

**Required:** after corrections, make each matrix row reference the exact test assertions and classify partial work as GAP or BLOCKED.

## 5. Test result and blocked gates

AGENT-02 reports:
`python -m unittest discover -s tests -p 'test_catalog_contract_v03.py' -v` → **27/27 OK**.

Coordinator reviewed the test code and SQL statically but did not independently run the suite. This remains SQLite prototype evidence only.

Keep these items BLOCKED:
- Cloudflare D1 trigger support/semantics and D1 CHECK/partial-index/composite-FK behavior.
- Disposable D1 execution and query plans.
- 3-million-record benchmark and concurrent snapshot consistency.
- R2 lifecycle, cache fill/recovery, presigned URL and redirect security.
- Windows Zstandard and actual Tool/.NET provider integration.
- License Server existence and implementation/interface.
- Image-to-source provenance `3d3c630b092958cb692578ce82c59fbb7b753fc0` vs `1b15b116f604977885cbec968de84f1f20be7899`.

No D1 test or Cloudflare resource was used in this review.

## 6. Required next step

Create a focused follow-up branch from `4ee1fafeee1f7cf998978ece2406d3f2b611b082`:

`agent/phase1-11-backend-invariant-fixes`

Address F1 and F5-F9. Update the design, DTO, SQL candidate and regression tests together. At minimum add:
- Legacy proof → exact source output linkage and legacy-branch predicate tests.
- Newest-event deletion/reuse and non-positive event sequence tests.
- Event/batch post-insert mutation tests and immutable published-batch behavior.
- Download flow test proving cache availability is checked before License Server reserve.
- Terminal publication-evidence transition tests.

Keep actual D1 behavior BLOCKED. Do not create Cloudflare resources, run production migration, freeze API/SQL, modify production, touch Telegram sessions or merge main.

## 7. Final disposition

Phase 1.10 is accepted as a completed hardening deliverable, but **F1 and F5-F9 are not fully closed**. Logical design remains conditional; API DTO remains unfrozen; SQL remains a proposal. A further invariant-fix iteration is required before Coordinator can consider the design ready for a separate D1 compatibility gate.
