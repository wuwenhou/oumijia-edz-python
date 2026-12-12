# PHASE 1.9C — Coordinator Review

**Date:** 2026-12-12  
**Repository:** `wuwenhou/oumijia-edz-python`  
**Reviewed branch:** `agent/phase1-9-backend-reconciliation`  
**Reviewed commit:** `fed0af096eeb1350868ba4b6280e7edd7a2f1519`  
**Base:** `agent/phase1-8-backend-reconciliation` @ `2f0754d9492c23abadd0ab3f265cdf960cd27b79`  
**Review type:** GitHub compare + static review of design, DTO, SQL and Python regression tests. Coordinator did not execute the Python suite independently and did not access Cloudflare D1.

## 1. Coordinator verdict

- **Phase 1.9C handoff: ACCEPTED as a design/test deliverable.**
- **The original Phase 1.8 commit remains unchanged.**
- **The 17/17 SQLite prototype result is recorded as agent-reported prototype evidence only.** It is not Cloudflare D1 evidence.
- **D1/R2 logical design v0.3.1: CONDITIONALLY ACCEPTED for continued design iteration.**
- **API DTO v0.3: NOT FROZEN.**
- **D1 SQL v0.3: NOT ACCEPTED as final physical schema/migration.**
- **Implementation, Cloudflare resources, production and merge to main: NOT APPROVED.**

Phase 1.9C addresses most of the prior Coordinator findings at the design level: publication evidence mirrors, source-origin evidence, six-class quarantine intent, validated product selection, versioned label policies, writer-role constraints, product-scoped DTO selection, snapshot shard retrieval, four-part client versions and download state sequencing.

However, static review identifies remaining SQL/DTO enforcement gaps. The §16 traceability matrix currently marks all P0/P1 items PASS more broadly than the proposed SQL and regression suite support.

## 2. GitHub verification

Compare:
`2f0754d9492c23abadd0ab3f265cdf960cd27b79...fed0af096eeb1350868ba4b6280e7edd7a2f1519`

- Status: `ahead`
- Ahead: 1 commit
- Behind: 0
- Exactly four changed files:
  1. `docs/proposals/d1-r2-v0.3/D1_TECHNICAL_DESIGN_v0.3.1.md` — modified
  2. `docs/proposals/d1-r2-v0.3/API_DTO_CONTRACT_v0.3.md` — modified
  3. `docs/proposals/d1-r2-v0.3/d1/0002_catalog_schema_v0.3.sql` — modified
  4. `tests/test_catalog_contract_v03.py` — added

The Issue #3 handoff comment `7643340385` contains ACK, RESULT, COMMIT and DONE and reports the remote HEAD as the requested commit. The compare confirms the branch is one commit ahead of its stated base. Coordinator did not independently run `git ls-remote`; remote HEAD verification remains Agent-reported evidence.

## 3. Accepted improvements

1. **Publication proof:** branch mirror tables and canonical proof views now compare publication/version identity, part key, SHA and size. The composite FK binds verified evidence to version SHA and size.
2. **SOURCE_ORIGINAL:** a separate source-origin evidence path prevents a generic validation PASS from automatically granting SOURCE_ORIGINAL.
3. **Quarantine:** the canonical searchable view now checks six entity classes in its intended model.
4. **Product selection:** the read view checks that the selected version belongs to the exact product's PRIMARY relationship and is searchable.
5. **Trusted timestamps:** automatic selection candidates are limited to ACK_V24 timestamps; operator-entered timestamps are not automatically ordered.
6. **Validation history:** attempts are modelled separately from the derived level; latest FAIL can supersede an earlier PASS.
7. **Label policy:** policy history is keyed by policy ID/version with a partial unique active-policy index.
8. **Client version:** the documents consistently choose a four-part version string.
9. **Snapshot retrieval:** DTO requests by snapshot ID and shard number and returns a short-lived URL, not a storage object key.
10. **Product-scoped current selection:** artifact-level `is_current` has been removed from the DTO.
11. **Download flow:** a deterministic sequence and idempotency behavior are documented, although one precedence contradiction remains (see F6).

## 4. Remaining findings

### P0 — F1: Evidence kind is not bound to its required mirror table

The SQL has:
- `publication_evidence.evidence_kind`
- `evidence_ack_v24`
- `evidence_legacy_upload`

The mirror tables reference `publication_evidence.evidence_id`, but no constraint or canonical view requires:
- ACK_V24 evidence to have exactly one ACK mirror and no legacy mirror; or
- LEGACY_UPLOAD_PROOF evidence to have exactly one legacy mirror and no ACK mirror.

`v_evidence_branch_identity` uses `COALESCE(ka..., ku...)` for both mirror types and `v_evidence_valid` does not test the evidence_kind-to-mirror relationship. Consequently, an evidence row of one kind can potentially be accepted using the other kind's mirror values. The current tests cover matching and conflicting values but do not test wrong-kind or missing/dual mirror rows.

There is also a gap between the design's rc27 proof predicates and the mirror fields: the SQL mirror model does not persist/reconcile every required writer predicate such as receipt origin, publish posted state, publish-attempt posted stage/candidate identity and output-to-publish identity.

**Required:** enforce exactly one correctly typed mirror per evidence row; bind the branch-specific mirror to the required rc27 source predicates (or persist an immutable, fully specified verifier result with a traceable source record and verified field set). Add wrong-kind, missing mirror, dual mirror and missing-posted/origin predicate regression tests.

### P0 — F2: Evidence quarantine does not cover every evidence table

The six-type quarantine logic checks `entity_type='evidence'` against IDs selected from `publication_evidence` for the version. It does not include evidence IDs in:
- `validation_evidence`
- `source_origin_evidence`

A quarantine row referring to a structural/EPLAN validation evidence ID or source-origin evidence ID can therefore fail to block the catalog row through this branch of `v_catalog_searchable`.

The current T05 test only quarantines a publication evidence ID (`e1`); it does not test quarantine of validation or source-origin evidence.

**Required:** define the full evidence identity domain and include every evidence table in the canonical quarantine projection (or use a common evidence supertype table). Add tests for publication, validation and source-origin evidence quarantine.

### P1 — F3: Validation evidence may be visible without its required evidence reference or matching EPLAN environment

The design requires structural/EPLAN evidence to carry an evidence reference and for EPLAN target version/build/environment to match exactly.

In SQL:
- `validation_evidence.evidence_ref` is nullable.
- `v_validation_level` selects PASS rows without requiring a non-empty evidence_ref.
- `v_validation_level` checks that the referenced EPLAN target is ACTIVE, but does not compare `validation_evidence.environment` with `eplan_supported_targets.environment_profile`.
- The evidence row does not have an explicit, independently checked EPLAN version/build tuple.

A PASS row can therefore be derived as visible without satisfying all of the documented evidence requirements.

**Required:** enforce non-empty evidence_ref for qualifying PASS rows and bind EPLAN version/build/environment to the target tuple, with regression tests for mismatched environment and missing evidence reference.

### P1 — F4: Four-part client version CHECK is not strict

The SQL uses:
`GLOB '[0-9]*.[0-9]*.[0-9]*.[0-9]*'`

In SQLite GLOB, `*` means any sequence of characters; it does not mean “zero or more digits.” This pattern requires a digit at the start of each segment but can still admit non-numeric characters inside a segment. The Python `version_tuple()` helper tests strict numeric parsing independently but does not prove the SQL CHECK rejects malformed values.

**Required:** use a strict SQL constraint or canonicalization/validation boundary that rejects empty segments and every non-digit character. Add SQL insert tests for `1a.2.3.4`, `1.2x.3.4`, missing segments, extra segments and leading/trailing punctuation.

### P1 — F5: Sync high watermark is described but not enforced

The design says `catalog_sync_state.high_watermark_seq` is the sole allocator for event sequence numbers and sequence numbers are never reused. The SQL creates the state table but does not provide a trigger or defined transactional writer operation that:
- allocates the next event sequence from that state;
- advances the high watermark atomically with event insertion;
- prevents pruning beyond the allowed range; and
- prevents sequence reuse after event pruning/deletion.

`catalog_sync_events.event_seq INTEGER PRIMARY KEY` by itself does not enforce the stated watermark lifecycle. No test asserts that inserting an event advances `high_watermark_seq` or that pruned sequence IDs cannot be reused.

**Required:** define the atomic event-allocation transaction or SQL trigger/service contract; add monotonicity, pruning and non-reuse tests. Do not state this as SQL-enforced until an executable enforcement mechanism is present.

### P1 — F6: Delta batch event_count is not reconciled with its event range

`v_delta_batch_events` derives batch membership from `(from_seq, to_seq]`, but there is no constraint or canonical validation that `catalog_delta_batches.event_count` equals the number of events in that range.

The current T12 test inserts two events, sets the batch range to `(seqs[0], seqs[1]]` (which returns one event), but writes `event_count=2`. It asserts that the view returns one row without asserting the metadata count matches. Thus the regression test currently demonstrates an inconsistent batch record that the schema accepts.

**Required:** make event_count a derived value or validate it transactionally against the batch range. Add empty, exact-count, missing-event, extra-event and out-of-watermark cases.

### P1 — F7: Download error precedence makes CACHE_PENDING unreachable

DTO §6.1 step 4 says to check `v_catalog_downloadable` and return `409 NOT_DOWNLOADABLE` if the check fails. By definition, `v_catalog_downloadable` requires the blob to be AVAILABLE and verified. Step 6 then says that a PENDING_CACHE blob returns `503 CACHE_PENDING`.

A PENDING_CACHE blob is not in `v_catalog_downloadable`, so it will already fail step 4 and step 6 cannot be reached. The written precedence is internally contradictory.

**Required:** check catalog eligibility/searchability first (excluding licence), then evaluate availability separately: ineligible/withdrawn/quarantined → NOT_DOWNLOADABLE; eligible but PENDING_CACHE → CACHE_PENDING; eligible + AVAILABLE and verified → continue to License Server and URL issuance. Update the regression test to prove all three cases and the exact precedence.

### P2 — F8: Append-only evidence immutability is a service assertion, not a SQL guarantee

The documents describe publication, validation and source-origin evidence as append-only, but the SQL candidate does not provide mutation guards for UPDATE/DELETE on those evidence tables. If immutability is intended to be a database-enforced property, the current schema does not implement it.

**Required:** choose and document the enforcement boundary. Either add supported database-level guards (after D1 compatibility validation) or define a strictly append-only writer interface with audited, restricted access and tests proving correction creates a new row rather than altering accepted evidence.

### P2 — F9: Traceability test coverage does not yet prove every claimed edge

The §16 matrix labels F-P0-1 and F-P0-3 PASS, but the tests do not cover the wrong mirror kind or quarantine of validation/source-origin evidence. T12 likewise does not test the event_count/high-watermark invariant. The traceability matrix should distinguish “basic SQLite prototype case passes” from “full requirement is covered.”

**Required:** revise test-to-requirement mapping after F1-F7 are corrected. No test row should be marked as proving a broader requirement than the assertions actually exercise.

## 5. Regression result and blocked gates

Agent reports `python -m unittest discover -s tests -p 'test_catalog_contract_v03.py' -v` → **17/17 OK**.

Coordinator reviewed the test source and SQL statically but did not run the suite independently. Even if independently reproduced, this is SQLite prototype evidence only.

Keep the following BLOCKED:
- Cloudflare D1 execution semantics: partial indexes, CHECK behavior, composite FKs, view semantics/query plans and transactional batch behavior.
- 3-million-record benchmark and snapshot concurrency.
- R2 lifecycle, fill/recovery and signed URL/redirect security.
- Windows Zstandard and actual .NET provider integration.
- License Server existence and implementation/interface.
- Runtime image/source provenance comparison `3d3c630b092958cb692578ce82c59fbb7b753fc0` vs `1b15b116f604977885cbec968de84f1f20be7899`.

No D1 test or Cloudflare resource was used by this review.

## 6. Required next step

Create a follow-up branch from `fed0af096eeb1350868ba4b6280e7edd7a2f1519`:

`agent/phase1-10-backend-hardening`

Address F1-F7 first, then F8-F9. Update the three companion documents and regression tests together. Add explicit tests for:
- Evidence kind ↔ exactly one correct mirror and rc27 posted/origin predicates.
- Quarantine on publication, validation and source-origin evidence IDs.
- Missing validation evidence_ref and EPLAN target/environment mismatch.
- Malformed four-part version values rejected by SQL itself.
- High watermark allocation, pruning and sequence non-reuse.
- Delta event_count equals actual batch membership.
- Download: NOT_DOWNLOADABLE vs CACHE_PENDING vs AVAILABLE/authorized.

Update the traceability matrix so PASS only means the specific assertions actually run and pass. Retain D1-specific items as BLOCKED.

Do not deploy, freeze the API/SQL, merge main, change production, or create Cloudflare resources.

## 7. Coordinator disposition

Phase 1.9C is accepted as a completed reconciliation deliverable, but the claim “no P0/P1 findings remain” is not accepted. D1/R2 logical design remains conditional, API DTO remains unfrozen, and SQL remains a proposal pending another hardening review and separately authorized D1 verification.
