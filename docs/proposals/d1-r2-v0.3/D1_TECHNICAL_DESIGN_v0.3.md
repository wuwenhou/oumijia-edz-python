# OUMIJIA EDZ Library v2 — D1 Technical Design v0.3

**Status:** PROPOSED DESIGN — owner decisions D-01 through D-10 approved; engineering design is not yet implementation-approved.  
**Branch:** `coord/phase-1-6-reconciliation`  
**Baseline:** Data Contract v1.1, Phase 1.6 reconciliation, owner-approved decision record, D1/R2 candidate v0.2, and both Agent compatibility audits.  
**Deployment status:** No D1 database, Worker, R2 bucket, paid Cloudflare resource, production service, or live data has been created or changed.

## 1. Design objective

D1 is the central relational catalog and synchronization control plane for a target of approximately three million EDZ catalog entries. It stores product identity, publication history, evidence, validation, metadata, cache availability, and snapshot/delta control data. It does not store EDZ binary payloads.

The design keeps five identities separate:

1. **Product identity:** exact EPLAN `part_key`, preserving case and punctuation.
2. **Catalog/publication identity:** one destination publication for one exact `part_key`.
3. **Filename identity:** frozen `filename_key_v1 = "@edz-file:" + NFC(basename).lower()`.
4. **Content identity:** lowercase SHA-256 of the actual EDZ bytes; this identifies a blob, not a catalog row.
5. **Validation identity:** evidence tied to one exact version and SHA-256.

A Telegram publication is not a product, SHA-256 is not a catalog primary key, and a matching filename does not establish byte identity.

## 2. Architecture boundary

| Component | Responsibility | Explicit non-responsibility |
|---|---|---|
| D1 | Catalog metadata, identity, publication/validation evidence, cache state, sync journal/manifests | EDZ bytes, Telegram sessions, license secrets |
| R2 | Private on-demand EDZ binary cache; immutable snapshot/delta assets | Authoritative catalog or original source archive |
| Cloudflare Workers | Public catalog API, search/filter, authorization orchestration, short-lived R2 URL signing, snapshot/delta endpoints | Telethon/MTProto, proxying EDZ bytes |
| Telegram Sync Agent | Private Telegram reads, provenance verification, cache fill from source | Public customer search traffic |
| Ubuntu OUMIJIA License Server | License/device authorization and quota reservation/commit; server-to-server interface from Workers | EDZ byte transfer or R2 proxy |
| Windows Tool | Local SQLite/FTS5, snapshot/delta apply, direct R2 download, SHA/size verification, EPLAN handoff | Telegram login or direct private source access |

The Windows client continues to own local dual-FTS5 search. D1 initially uses relational/B-tree indexes; do not copy the Windows trigram/unicode61 design into D1 without a measured remote-search requirement.

## 3. Logical D1 entities

The following is the v0.3 logical model. It intentionally supersedes the v0.2 skeleton where the previous model conflated publication and current-version selection. Exact SQL, D1-specific constraints, and migration order remain a separate review artifact.

### 3.1 Product and metadata

| Entity | Required design |
|---|---|
| `products` | Add `eplan_part_key` as the exact canonical key, UNIQUE with binary/case-sensitive comparison. Preserve manufacturer MPN as a separate field; it is not a substitute for `part_key`. |
| `manufacturers`, `product_groups` | Canonical reference data; normalized manufacturer name may be unique, but never normalize or rewrite the exact EPLAN key. |
| `artifact_metadata` | Nullable values plus `metadata_state`, source, parser name/version, parsed timestamp and bounded raw metadata. Missing data remains NULL. Contradictory data becomes REVIEW_REQUIRED/quarantined; never choose silently. |
| EAN | Store as text. Validate accepted GTIN lengths and check digit in the ingestion layer; SQL constraints should at least reject non-digit/invalid-length values where practical. |

### 3.2 Catalog artifact and publication identity

- One `catalog_artifact` represents one published EDZ output for one exact `part_key`, consistent with Contract v1.1 §4.1.
- Its immutable natural identity tuple is `(destination_id, destination_message_id, exact part_key)`.
- Enforce that tuple with a UNIQUE constraint even when a stable `catalog_artifact_id` is also stored.
- Preserve the contract's readable `publication:{destination}:{message}:{part-key}` form, but percent-encode each UTF-8 component using RFC 3986 before joining with literal colons. This removes delimiter ambiguity and avoids naïve string concatenation. Keep the tuple UNIQUE as the authoritative identity.
- Keep destination IDs and message IDs in an operator/private publication table or private projection. They must not leak into customer DTOs or Windows snapshots.
- `catalog_artifacts` stores the immutable catalog-facing identity, exact product relationship, filename, frozen filename key, lifecycle, and timestamps.
- `catalog_publications` stores destination/message provenance, trusted publication time and its source, publication state, and the operator archive fields. Do not use `publish.part_key` as the catalog history key.

Publication states: `RECORDED`, `RECONCILE_REQUIRED`, `WITHDRAWN`, and `UNPROVEN_ARCHIVED`. The last state is operator-only, requires actor/time/reason, preserves all evidence, and is excluded from customer eligibility and active unresolved-capacity counts only after the explicit audited action.

### 3.3 Artifact versions and blob objects

- `artifact_versions` links one catalog artifact to a content blob and stores version state, positive byte size, exact SHA-256, origin classification, and timestamps.
- `blob_objects` is deduplicated by SHA-256. Require exactly 64 lowercase hexadecimal characters and `size_bytes > 0`.
- A blob may be shared by many catalog artifacts, including different part keys or filenames. Catalog rows remain separate.
- The object key is deterministic from SHA-256 and source filename is never part of the key.
- The database may retain a blob metadata row while the R2 object is ABSENT; cache eviction does not delete catalog history.

### 3.4 Multi-product links

Retain `artifact_product_links` and `relation_type`. Keep the publication's exact part-key mapping as PRIMARY; other extracted/associated products are RELATED. Enforce at most one PRIMARY link per artifact and preserve every relationship in the Windows local catalog. Do not flatten an artifact that contains multiple products into a single-product-only local row.

### 3.5 Current/default selection — D-04

Do **not** put the global current/default rule on `artifact_versions.is_current` per publication. A single part key may have multiple publication identities.

Add `product_current_selection` keyed by exact product (or `product_id`) and referencing the selected publication/version. Its state is `SELECTED` or `REVIEW_REQUIRED`; include policy version, selection timestamp, and reason.

Selection algorithm:
1. Consider only publication/version candidates that pass the complete publication-proof, identity, conflict, lifecycle, and validation visibility gates.
2. Every candidate in the selection set must have a trusted, non-null publication timestamp. Do not use `publish.updated_at` unless its semantics are independently established.
3. Select latest trusted `published_at`; tie-break deterministically by canonical destination ID, then destination message ID (binary lexical order of their canonical decimal string representation).
4. If any candidate cannot be safely ordered because its time is unknown/untrusted, or if the candidate set is ambiguous, set REVIEW_REQUIRED and do not auto-select.
5. Never delete or overwrite older publications. A historical version can remain explicitly selectable when policy permits, even when it is not the default.

### 3.6 Publication evidence — D-08

Keep publication evidence separate from validation evidence. Accepted provenance branches are:

- `LEGACY_UPLOAD_PROOF`: complete legacy receipt + upload proof.
- `ACK_V24`: complete ACK v2.4 proof for its exact destination/message/part identity.

Rules:
- Either one complete, verified branch is sufficient.
- `SOURCE_INVENTORY` is observation only and never qualifies a publication.
- A VERIFIED evidence row must have exact observed destination ID, message ID, part key, lowercase SHA-256, positive size, and source reference; the observed identity/hash/size must match the publication and linked version.
- If both LEGACY and ACK branches exist for one publication, every branch must be complete and they must agree on identity, SHA-256 and size. Any incomplete, conflicting, or mismatched branch makes the publication ineligible and creates a quarantine record.
- Do not implement winner-takes-all precedence. Keep both proof records for audit.
- Neither proof branch establishes package structure or EPLAN import success.

Recommended evidence columns: `evidence_id`, `catalog_artifact_id`, `evidence_kind`, `evidence_state`, `observed_destination_id`, `observed_message_id`, `observed_part_key`, `verified_sha256`, `verified_size_bytes`, `source_ref`, `verified_at`, `created_at`. Do not store raw session/token secrets.

### 3.7 Validation evidence — D-01, D-02, D-03, D-10

Keep validation records append-only and SHA-256-bound to one artifact version.

Required fields:
- exact `version_id` and `sha256`;
- validation type: `STRUCTURAL` or `EPLAN_IMPORT`;
- result: `PASS`, `FAIL`, or `INCONCLUSIVE`;
- validator/test name and exact version/build;
- environment/runner identity;
- evidence reference, performer, timestamp.

Rules:
- `SOURCE_ORIGINAL`: origin classification must be backed by `generated = 0` and matching output-validation SHA; visibility is allowed after identity and publication-proof gates pass. Display: **“Original source file — EPLAN import not independently verified.”**
- `GENERATED_UNVERIFIED`: generated output without accepted structural/EPLAN PASS; not advertised as validated.
- `STRUCTURAL_ONLY`: requires a persisted STRUCTURAL PASS bound to the exact SHA-256 with validator/version/evidence/performer. It becomes searchable only after this evidence exists. Display: **“Package structure checked — EPLAN import not confirmed.”**
- `EPLAN_APPROVED`: requires an EPLAN_IMPORT PASS bound to the exact SHA-256 and an exact version/build/environment present in the supported-version matrix. Display the tested EPLAN version/build; never a generic unqualified approval.
- Maintain an explicit `eplan_supported_targets` matrix. An evidence record outside the active matrix does not qualify for EPLAN_APPROVED.
- For each version and validation type, the latest record by `validated_at`, then stable evidence ID, is authoritative. A later FAIL/INCONCLUSIVE supersedes an earlier PASS for projection purposes; retain all rows.
- `output_validation.approval` free text, receipts, ACKs, and upload proofs are never validation evidence.

### 3.8 Quarantine and operator audit

Use stable reason codes, not free-form reason strings as the primary state. At minimum include the Contract v1.1 §5.1 codes plus:
`PUBLICATION_EVIDENCE_INCOMPLETE`, `PUBLICATION_EVIDENCE_CONFLICT`, `FILENAME_HASH_CONFLICT`, `PART_KEY_UNRESOLVED`, `METADATA_CONFLICT`, `VALIDATION_EVIDENCE_INVALID`, `UNPROVEN_ARCHIVE_REVIEW`.

Quarantine records need entity type/id, reason code, details/evidence ref, created/resolved timestamps, resolver and resolution code. Keep an append-only `operator_actions` audit for conflict resolution, withdrawal, and `UNPROVEN_ARCHIVED`.

Same `filename_key_v1` with different SHA-256:
- preserve every candidate and blob association;
- never overwrite;
- quarantine/hide every conflicting candidate from ordinary customer search/download pending review;
- record manual resolution; do not silently merge different content.

### 3.9 Source recovery and R2 cache state

Private `source_locations` store Telegram source locators and confirmed recoverability. Never expose these locators to clients.

`blob_objects` carries cache state, expected SHA/size, verified SHA/size, verified time, R2 object key, last access time and access count. `AVAILABLE` is valid only when actual object bytes have been verified to match the catalog SHA and size.

Add:
- `r2_fill_jobs`: idempotent per-SHA fill jobs with lease owner/expiry, state, attempt count and multipart upload reference.
- `blob_leases`: active download/upload/verification/pin leases with expiry; eviction must exclude live leases.
- Reconciliation state for failed/abandoned multipart uploads and deletes.

Availability projection:
- `AVAILABLE`: R2 object exists and SHA/size are verified.
- `PENDING_CACHE`: no verified R2 object yet, but a recoverable source is confirmed or a fill is in progress.
- `UNAVAILABLE`: neither a verified cache object nor a confirmed recoverable source exists.

### 3.10 Searchable vs downloadable

Do not persist independently mutable `is_searchable` and `is_downloadable` booleans as truth. Derive them in a canonical SQL view/API projection to prevent stale flags.

**Searchable** requires: active catalog/publication lifecycle; exact part identity resolved; at least one complete accepted publication-proof path; no blocking quarantine/conflict; and validation level permitted by D-01/D-02/D-03.

**Searchable does not require an AVAILABLE R2 object.** A valid catalog record may be returned as PENDING_CACHE.

**Download-capable** requires searchable eligibility plus an AVAILABLE hash-verified blob. Final download authorization additionally requires License Server approval and a successful idempotent quota reservation. The catalog view must not imply that license authorization has already occurred.

### 3.11 Snapshot and delta model — D-06

First release bootstrap is a full snapshot. Design and retain the delta model, but enable incremental delta delivery only after consistency, interrupted-update recovery, and performance tests pass.

D1 sync journal:
- monotonically increasing internal `event_seq` (never exposed directly);
- unique idempotent `event_id`;
- `entity_type`, `entity_id`, `entity_revision`;
- operation `UPSERT` or `TOMBSTONE`;
- compact **public DTO payload** for UPSERT, bounded in size and containing no private source IDs/secrets;
- timestamp and schema version.
- Unique `(entity_type, entity_id, entity_revision)`.

Snapshot manifest must include `catalog_schema_version`, `snapshot_id`, `generated_at`, `record_count`, `previous_snapshot_id`, byte size, SHA-256, `minimum_client_version`, and `data_watermark_seq`.

The snapshot builder must produce an exact, repeatable view as of its watermark. Retain the immutable event payloads/revisions needed to build that cut and deltas. If a client cursor is older than the retained delta window, require a new full snapshot.

Delta manifest must bind:
- base snapshot ID;
- from/to event watermarks;
- schema version and minimum client version;
- event count, byte size and SHA-256;
- explicit UPSERT and TOMBSTONE semantics.

Public cursors are opaque, authenticated tokens bound to snapshot ID + watermark + schema version. Never expose raw D1 sequence numbers. Windows applies deltas transactionally, rejects a mismatched base, and atomically swaps a validated full snapshot; interruption must leave the previous catalog usable.

The immutable event payload/retention approach is a design candidate, not yet capacity-proven. Benchmark its D1 footprint and write amplification at three-million-row scale before freezing SQL.

## 4. D1 physical schema scope

The v0.3 SQL candidate should contain the following groups:

1. Reference/identity: `manufacturers`, `product_groups`, `products` with exact `eplan_part_key`.
2. Catalog/publication: `catalog_artifacts`, `artifact_versions`, `catalog_publications`, `artifact_product_links`.
3. Content/cache: `blob_objects`, `source_locations`, `r2_fill_jobs`, `blob_leases`.
4. Evidence: `publication_evidence`, `validation_evidence`, `eplan_supported_targets`.
5. Metadata/review: `artifact_metadata`, `catalog_quarantine`, `operator_actions`, `product_current_selection`.
6. Sync: `catalog_sync_events`, `catalog_snapshots`, `catalog_snapshot_shards`, `catalog_delta_batches`.

Required constraints/indexes include:
- lowercase-hex SHA checks; positive EDZ size;
- unique exact part key;
- unique destination/message/part-key publication tuple;
- composite FKs binding versions to blob SHA/size and validation to version SHA;
- unique event ID and unique entity revision;
- partial unique active fill lease per SHA;
- indexes for exact part key, filename key, manufacturer+MPN, product group, EAN, publication time, version/hash, proof state, quarantine state, cache state, and sync watermark;
- bounded JSON/payload fields;
- no AUTOINCREMENT or JSON/partial-index assumptions accepted without disposable D1 tests.

Create canonical views for publication-proof status, latest validation status, searchable catalog projection, download-capable projection, and product current/default selection.

## 5. License and quota ownership — D-07

The Ubuntu OUMIJIA License Server remains the authority for license/device state and quota reservations. Workers call it server-to-server; neither license secrets nor raw keys belong in D1 catalog rows or snapshots.

Reservation state machine:
`RESERVED → DOWNLOADING → VERIFIED → COMMITTED`.

- Reserve idempotently before issuing the short-lived R2 URL.
- Client reports completion only after local size/SHA verification.
- Commit quota on matching client-reported SHA/size, explicitly treated as a client assertion rather than independent proof of retention/import.
- Failed, timed-out or mismatched attempts release/expire according to deterministic policy.
- Retries with the same idempotency key cannot double-charge.
- Store the audit/reservation state in the License Server's controlled database; D1 may receive only a non-secret operational event if a measured reporting need exists.

No download gateway or byte proxy is introduced just to make quota events stronger. Revisit only if abuse/measurement demonstrates the need.

## 6. D1 capacity and performance gates

D1 per-database size is a hard design constraint, not something to infer from a Windows SQLite estimate. No one-database vs sharding choice is frozen yet.

Before schema freeze:
1. Build a disposable D1 database only after the owner separately authorizes the resource/cost.
2. Load representative synthetic data at 3M catalog artifacts, realistic product relations, evidence rows, metadata, indexes and sync events.
3. Measure database bytes, ingestion throughput, index build time, exact-part lookup, filename lookup, filtered search, current-version selection, snapshot build time, delta build time and write amplification.
4. Test query plans, foreign-key behavior, CHECK/partial-index/window-function support, `AUTOINCREMENT` if proposed, `batch()` transaction semantics, statement/response size limits and concurrency.
5. Establish a safe storage reserve and growth alert below the D1 limit. If the complete workload cannot fit with growth headroom, compare product-key sharding/partitioning before committing to production architecture.

No database sharding or additional Cloudflare resources are authorized by this document.

## 7. Outstanding engineering gates

- Translate this logical model into new v0.3 SQL; do not mutate the v0.2 SQL in place.
- Resolve the v0.2 audit GAPs and demonstrate them with constraints, views or explicit application invariants.
- Prove D1 SQL behavior on a disposable database before claiming compatibility.
- Benchmark 3M records and event journal footprint; select single DB vs sharding only from evidence.
- Prove the snapshot watermark is consistent under concurrent ingest and withdrawal.
- Prove delta tombstones, idempotency, expired-cursor recovery and atomic Windows SQLite replacement.
- Verify actual Windows/.NET SQLite provider and both FTS5 tokenizers; Python-only tests are not a release gate.
- Complete signed-URL security and R2 multipart/eviction tests.
- Do not merge to `main`, create paid resources, deploy, or modify production without separate owner approval.

## 8. Acceptance state

The ten business decisions are approved. This design remains a review proposal. A PASS requires SQL/source/test evidence; a written design recommendation is not implementation evidence.
