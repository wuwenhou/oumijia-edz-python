# PHASE 1.7 — Coordinator Cross-Agent Review

**Status:** Coordinator review complete. The v0.3 logical design is conditionally acceptable as a review baseline, but is **not ready for physical SQL/API freeze or implementation**.  
**Backend baseline:** wuwenhou/oumijia-edz-python, branch coord/phase-1-6-reconciliation, HEAD 9cd43bf0faeea95197e2a272a166f3c051ff26e1.  
**AGENT-02 review:** Issue #3 comments 7642293943, 7642331312, 7642338368; reported **22 PASS / 23 GAP / 4 BLOCKED**.  
**AGENT-01 review:** Tool branch agent/phase1-7-windows-compat-review, commit e96e7b55aa4c7194d35df12b5bf57230789b007c; Issue #7 comment 7642464093; reported **7 PASS / 1 GAP / 1 BLOCKED**.  
**Scope:** Read-only integration review. No source, SQL, installer, MSI, Cloudflare resource, production service or live data changed.

## 1. Verification of AGENT-01 handoff

The Tool repository comparison from base 18af5be25e0724ddab45f3cdb48e9d80ee4e179f to e96e7b55aa4c7194d35df12b5bf57230789b007c is **2 commits ahead, 0 behind** and contains exactly two added review documents:
- artifacts/v2-phase1/PHASE1_5_COMPATIBILITY_REVIEW.md
- artifacts/v2-phase1/PHASE1_7_WINDOWS_COMPAT_D1R2_V0.3_REVIEW.md

No Tool source, installer or MSI changes are present in that comparison.

The Phase 1.7 report states that local prototype schema/harness/log/result files produced **36/36 PASS** on SQLite 3.45.3. This is useful prototype evidence, but those four files (local_catalog_schema_v2.sql, validate_schema_v2.py, validation-v2.log, validation-v2-result.json) are not present at the reported paths on the review branch. The coordinator therefore cannot independently reproduce or inspect the 36 tests from the remote handoff yet. The report records hashes, but hashes alone do not provide the test artifacts.

The file-lock test described in the report is a Python/Windows os.replace test. It does not prove the actual Tool .NET SQLite provider's connection lifecycle, WAL behavior, process-kill recovery or atomic swap implementation. Those remain release gates.

## 2. Cross-agent outcome

The two reviews are directionally consistent:
- Both preserve exact part_key and separate product, publication, version, filename and SHA/blob identities.
- Both preserve multi-product PRIMARY/RELATED relationships.
- Both keep product-level D-04 selection server-owned; Windows consumes the result and does not recompute private destination/message tie-breaks.
- Both separate searchability from R2 availability/download capability and keep license authorization at runtime.
- Both distinguish publication provenance from structural/EPLAN validation.
- Both require filename conflicts to retain history and remain hidden until reviewed.
- Both require opaque snapshot cursors, watermarks, tombstones and recovery to a full snapshot when a delta cursor expires.
- Both leave wire DTO/API fields and physical D1 schema unresolved.

The Agent verdict totals use different checklists and must not be added together. AGENT-01's headline “1 BLOCKED” is a cross-cutting DTO/API category; its detailed dependency section lists multiple dependent wire-contract items that remain TBD. Keep the detailed dependency list visible rather than interpreting it as only one unresolved field.

## 3. Coordinator findings that must be corrected before SQL/API freeze

### C1 — Opaque public identifiers; private publication tuple (HIGH, privacy)

D1 v0.3 §3.2 retains a readable publication:{destination}:{message}:{part-key} form, only percent-encoded, while also saying destination/message identifiers must not reach customer DTOs or Windows snapshots. Percent-encoding is not anonymization and does not satisfy the privacy boundary.

**Required correction:** keep (destination_id, destination_message_id, exact part_key) as a private unique natural key in the operator/provenance layer. Generate a stable opaque public publication_id/catalog_artifact_id (random stable ID or keyed opaque derivation) and explicitly enumerate which identifiers may appear in customer DTOs and snapshots. No Telegram destination/message/source IDs or readable tuple may leave the trusted backend. Windows' local catalog_record_id = version_id + ':' + product_id is acceptable only when both component IDs are opaque and contain no source identifiers.

### C2 — Define catalog/publication/version cardinality (HIGH, data model)

D1 v0.3 currently says one catalog_artifact represents one published EDZ output and also introduces catalog_publications, but does not define their cardinality. This leaves duplicate identity and history semantics open.

**Required correction:** align explicitly with Contract v1.1 §4.1: one catalog record represents one immutable published output for one exact part_key; a distinct Telegram destination-message publication is a distinct catalog record. If catalog_publications is retained as a separate privacy/provenance sidecar, define its relation as exactly 1:1 with that catalog record and make the private tuple UNIQUE there. Define whether artifact_versions is 1:1 with the publication record in release 1 or can be 1:N, and explain what event creates another version. Do not create a second competing identity for the same publication.

### C3 — Bind evidence to the actual rc27 writer fields (HIGH, eligibility)

D1 v0.3's general proof rules are correct but still need field-level, branch-specific checks:
- **ACK_V24:** bind token, destination_id, message_id, output_id, part_key, name_key, local_sha256, size_bytes, filename, and ack_at from publish_ack_v24 to the exact output/attempt. Require publish.state='posted' and publish_attempts.candidate_message_id = message_id.
- **LEGACY_UPLOAD_PROOF:** bind the exact receipt tuple with origin='upload'; match upload_proofs.sha256 to outputs.sha256; match proof size to the actual byte size and verified blob size.
- If both branches exist for the same publication, compare the common identity/hash/size fields and quarantine any incomplete or conflicting branch. Do not use winner-takes-all.
- Define evidence immutability: accepted source evidence is append-only; corrections are new evidence/reconciliation events, not edits that erase history.

### C4 — D-02 label approval is a real eligibility gate (HIGH, policy)

The design says STRUCTURAL_ONLY is hidden until its label is approved, but the projection currently reads as searchable as soon as the structural PASS exists.

**Required correction:** add an explicit validation/label policy record containing validation level, exact customer label, policy version, approval actor, approved timestamp and active state. STRUCTURAL_ONLY becomes searchable only when both the SHA-bound structural PASS and active approved label policy exist. Keep EPLAN evidence writer authorization explicit: runtime structural validator identity may write STRUCTURAL evidence; EPLAN_IMPORT evidence may be written only by an authorized operator or controlled EPLAN runner. Audit the writer identity; do not expose private operator identities in customer DTOs.

### C5 — Define EPLAN target matrix schema (HIGH)

Specify eplan_supported_targets fields and lifecycle: exact EPLAN version/build, environment/profile, active/retired state, approval actor/time, and a stable target ID. Define normalization and exact comparison rules. Only authorized operators may add/retire supported targets. An EPLAN evidence record qualifies only against an active target matching the tested version/build/environment.

### C6 — D-04 trusted publication time and numeric tie-break (HIGH, determinism)

The current design does not specify a trustworthy published_at source for each evidence branch. ACK_V24 supplies ack_at; LEGACY_UPLOAD_PROOF does not necessarily supply a publication timestamp. Do not substitute publish.updated_at without independently verified semantics.

**Required correction:** document timestamp provenance per branch. If a legacy-only record has no trustworthy publication timestamp, mark the product selection REVIEW_REQUIRED; do not guess. Compare numeric destination/message IDs numerically (or define a canonical numeric ordering), not lexicographically as decimal strings, where "10" would sort before "9". Windows must continue consuming the server's selection, not recomputing it.

### C7 — Define canonical eligibility projections and quarantine enforcement (HIGH)

The design describes searchable/download-capable views but does not provide their SQL definition or enforcement. A blocking quarantine must make the candidate ineligible in one authoritative projection; stale mutable booleans must not override it.

**Required correction:** provide exact view/query definitions for publication-proof status, latest validation, conflict/quarantine state, product current selection, searchable catalog and download-capable catalog. State clearly that SEARCHABLE may be true when R2 is PENDING_CACHE; DOWNLOAD_CAPABLE requires AVAILABLE plus verified SHA/size. Final authorization remains a separate License Server decision.

### C8 — Unify D1 and R2 blob state machines (MEDIUM)

D1 technical design does not enumerate a complete blob-state enum, while R2 v0.3 lists ABSENT, UPLOAD_PENDING, UPLOADING, VERIFYING, AVAILABLE, VERIFY_FAILED, DELETE_PENDING.

**Required correction:** choose one canonical enum and use the same values in D1 SQL, Worker DTO mapping and R2 contract, or provide a complete normative mapping table. In particular, do not let a blob be DOWNLOAD_CAPABLE before full object SHA/size verification.

### C9 — Snapshot/delta retention and compression/client compatibility (MEDIUM)

Specify a retention policy for delta batches/events, the cursor expiry semantics, and the exact reset response requiring a new snapshot. Do not choose arbitrary retention values without a measured storage/cost rationale. R2 snapshots currently use .sqlite.zst; define the Windows-supported Zstandard implementation/runtime, packaging and verification, or select a format already supported by the product. Process-kill recovery and atomic swap must be tested with the actual .NET provider.

### C10 — License Server is a dependency, not an assumed running service (HIGH, integration)

The architecture assigns license/device/quota authority to Ubuntu OUMIJIA, but the reviews found no verified running service or frozen interface. Keep this component as a future dependency until its status is verified. Specify the server-to-server API contract (authentication, reserve/commit/release operations, idempotency key, state transitions, expiry, error codes, timeout/retry) before freezing download DTOs. No EDZ bytes pass through Ubuntu.

## 4. Concrete Windows follow-up

AGENT-01's direct-R2 item 8 remains a real product GAP:
1. Change the client request key from SHA/artifact lookup to the selected version_id.
2. Enforce an expected HTTPS R2 host allow-list.
3. Define and implement redirect behavior; never forward a signed URL across an unapproved cross-origin redirect.
4. Redact query strings and signed URL material in request logs, errors, telemetry and crash reports.
5. Keep the passing .part size/SHA verification and atomic-rename mechanics, but re-test them through the actual .NET SQLite/download implementation after DTOs are frozen.

Do not begin this product-code change until Backend publishes the agreed API contract. The client cannot safely invent presigned URL or license/quota DTO shapes.

## 5. Required next deliverables

**Backend / AGENT-02**
- Produce D1 logical design v0.3.1 resolving C1-C10 where applicable.
- Publish API DTO contract and explicit state/enum mapping for search, version selection, download authorization, presigned URL, snapshot and delta.
- Produce a separate physical D1 SQL v0.3 candidate after design reconciliation; include all unresolved v0.2 audit gaps, exact keys/FKs/checks/partial indexes/views and migration order.
- Keep D1-specific behavior, 3M-row capacity, snapshot concurrency and batch semantics as BLOCKED until tested on an explicitly authorized disposable database.

**Windows / AGENT-01**
- Upload the prototype schema, validation harness, log and result JSON to the review branch (not Tool source/runtime) so the 36/36 result is independently reproducible.
- Keep direct-R2 code change and DTO-dependent implementation blocked until the Backend API contract is frozen.
- Define an executable test plan for actual .NET SQLite provider, process-kill recovery, WAL/checkpoint behavior, locked-file snapshot swap and download redirect/redaction.

**Coordinator**
- Reconcile the v0.3.1 design and API contract against both reviews.
- Re-run cross-agent review before accepting a physical SQL baseline.
- Do not merge to main, create Cloudflare resources, incur paid usage, deploy Workers, change the Ubuntu server, touch Telegram sessions, or release a Tool installer without separate explicit Owner approval.

## 6. Final coordinator verdict

- AGENT-01 Phase 1.7 review: **accepted as a completed review deliverable**; no application changes.
- AGENT-02 Phase 1.7 review: **accepted as a completed review deliverable**; no SQL/source changes.
- D1/R2 v0.3 logical design: **conditionally accepted for further design iteration only**.
- Physical D1 SQL/API freeze: **NOT APPROVED**.
- Production deployment / Cloudflare resource creation: **NOT AUTHORIZED**.
- Prototype 36/36: **reported PASS, not independently reproducible from the remote branch yet**.
