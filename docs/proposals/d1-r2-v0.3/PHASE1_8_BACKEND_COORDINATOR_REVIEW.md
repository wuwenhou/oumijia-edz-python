# PHASE 1.8 Backend — Coordinator Review

**Date:** 2026-12-12  
**Repository:** `wuwenhou/oumijia-edz-python`  
**Reviewed branch:** `agent/phase1-8-backend-reconciliation`  
**Reviewed commit:** `2f0754d9492c23abadd0ab3f265cdf960cd27b79`  
**Base:** `coord/phase-1-6-reconciliation` @ `2e57272260669c7733d464153990aaa5f577b088`  
**Review mode:** Remote GitHub diff + static document/SQL review. No disposable Cloudflare D1 test, deployment, production access or live data access was performed.

## 1. Coordinator verdict

- **Phase 1.9A publish/handoff: ACCEPTED.** Remote branch HEAD matches the requested commit exactly.
- **Phase 1.8 Backend deliverables: ACCEPTED as review artifacts.** Compare against the stated base is one commit ahead and contains exactly three added documents; no runtime/source or production changes are in this commit.
- **D1/R2 logical design v0.3.1: CONDITIONALLY ACCEPTED for another design iteration.**
- **API DTO v0.3: NOT FROZEN.**
- **D1 SQL v0.3: NOT ACCEPTED as a final physical schema/migration.**
- **Implementation, Cloudflare resources, production and merge to main: NOT APPROVED.**

The documents improve substantially on v0.3 and address most C1-C10 at the design level. However, several design guarantees are not enforced by the proposed SQL views/constraints, and there are inconsistencies between the technical design, SQL and DTO.

## 2. GitHub verification

Compare: `2e57272260669c7733d464153990aaa5f577b088...2f0754d9492c23abadd0ab3f265cdf960cd27b79`

- Status: `ahead`
- Ahead: 1 commit
- Behind: 0
- Files: exactly 3 added documents:
  1. `docs/proposals/d1-r2-v0.3/D1_TECHNICAL_DESIGN_v0.3.1.md`
  2. `docs/proposals/d1-r2-v0.3/API_DTO_CONTRACT_v0.3.md`
  3. `docs/proposals/d1-r2-v0.3/d1/0002_catalog_schema_v0.3.sql`

Fetched Git blob identifiers (not SHA-256):
- Technical design: `8d16af072355cbf874444c127a5301851e4abe3e`
- API DTO: `8eba0e4ac6957af0418c7602b931cf8553a188f9`
- SQL: `047525b89b21adfba55ce101e6aef853e3801f81`

## 3. Accepted improvements (PASS)

1. **Opaque identifiers:** customer-facing artifact/publication/version/product IDs are independent opaque identifiers; Telegram natural identity is kept in private publication data.
2. **Identity separation:** part key, publication, filename, content hash and validation evidence are modelled as distinct concerns.
3. **Release-1 cardinality:** one artifact to one publication sidecar, with explicit versioning rules and product relations.
4. **Evidence taxonomy:** publication proof is separated from structural/EPLAN validation; SOURCE_INVENTORY is not accepted as publication proof.
5. **Product-level current selection:** D-04 is described at the exact product level rather than treating every publication as independently current.
6. **Searchability vs downloadability:** the design correctly allows a valid catalog record to be searchable while R2 bytes are still pending; download capability requires verified bytes.
7. **Fail-closed intent:** conflicting/incomplete evidence and blocking quarantine are intended to prevent eligibility.
8. **External dependency honesty:** License Server existence is explicitly unverified, and real D1/3M/snapshot tests remain blocked rather than being represented as complete.

## 4. Required reconciliation gaps

### P0 — Publication proof is not yet bound tightly enough to the publication row

The SQL `publication_evidence` table stores observed destination, message, part key, SHA and size, but the proof-status view aggregates by `version_id` only. It does not join the evidence back to the version's `catalog_publications` row and compare the exact private tuple and PRIMARY product part key.

The proposed view also accepts one VERIFIED evidence kind by itself. When both ACK_V24 and LEGACY_UPLOAD_PROOF exist, it compares distinct SHA/size counts but does not ensure that both branches refer to the same destination, message and part key. In addition, the evidence's verified size is not FK-bound to `artifact_versions.size_bytes`; the current composite FK checks only `version_id + sha256`.

**Required:** define branch-specific evidence records/columns or immutable source references that can be independently reconciled to exact rc27 writer fields. The canonical proof projection must verify tuple, part key, SHA and size against the private publication/version row; if both branches exist, all identity and content fields must agree. Bind evidence size to the version size. Do not rely on a free-form `source_ref` alone.

### P0 — SOURCE_ORIGINAL eligibility is not represented by the SQL

The design requires SOURCE_ORIGINAL to prove `generated = 0` and a matching output-validation hash (or a proven v2 equivalent). The SQL has no generated/source-origin field or dedicated source-original provenance mapping. The `v_validation_visible` view currently admits a SOURCE_ORIGINAL row when it is simply a PASS in `validation_evidence`; that does not prove the required source-origin condition.

**Required:** add a verifiable, append-only source-origin evidence path and make SOURCE_ORIGINAL visibility depend on the exact output/version SHA and publication proof. A generic PASS validation row must not grant this level.

### P0 — Quarantine enforcement is incomplete in the canonical searchable view

`catalog_quarantine.entity_type` allows artifact, publication, version, evidence, product and metadata. However, `v_catalog_searchable` only checks unresolved quarantine for artifact, publication and version. A blocking quarantine attached to the evidence or product can therefore be ignored by the canonical eligibility projection; metadata quarantine is also not handled.

**Required:** define which quarantine entity types block which catalog records and enforce all of those relationships in the canonical eligibility view. Add tests for each entity type. Do not let any separate mutable searchable/downloadable flag override quarantine.

### P1 — Product-current selection can point to an ineligible or unrelated version

`product_current_selection` has a foreign key to `artifact_versions`, but it does not prove that the selected version belongs to an artifact whose PRIMARY product is that exact `product_id`, nor that the version is searchable/eligible/current. `v_product_current_selection` simply exposes the stored pointer.

**Required:** enforce selection through a canonical candidate projection or a transactional service operation with explicit validation; the read view must not return SELECTED for a wrong-product, withdrawn, quarantined or otherwise ineligible version.

### P1 — D-04 timestamp source is inconsistent

The SQL enum permits `published_at_source='OPERATOR_RECORDED'`, while the design's current-selection section says ACK_V24 `ack_at` is the trusted source and LEGACY_UPLOAD_PROOF has no trustworthy timestamp and must lead to REVIEW_REQUIRED. No operator timestamp approval/provenance semantics are defined.

**Required:** either remove OPERATOR_RECORDED from automatic ordering, or define a separately approved, auditable source and its trust rules. An operator-entered timestamp must not silently become equivalent to ACK_V24 time.

### P1 — Validation evidence constraints conflict with retaining failures

The SQL CHECK constraints require `result='PASS'` whenever `validation_level='STRUCTURAL_ONLY'` or `EPLAN_APPROVED'`. This makes it impossible to store a failed/inconclusive attempt under the corresponding level, while the design expects append-only evidence history and a latest failure to supersede an earlier pass.

**Required:** separate the evidence type/attempt from the derived customer-visible validation level. Preserve PASS, FAIL and INCONCLUSIVE attempts append-only; derive the visible level from the latest acceptable evidence and active policy. Add a regression test where PASS is followed by FAIL.

### P1 — Versioned validation-label policy is not actually versioned

`validation_label_policy.validation_level` is the primary key, so only one row per level can exist. A new policy version must overwrite the previous row, losing the history implied by `policy_version`, `approved_by` and `approved_at`.

**Required:** preserve policy history with a stable policy ID/version key and enforce at most one active policy per level. Retirement/replacement must be auditable.

### P1 — Snapshot DTO exposes an object key without a retrieval contract

The snapshot manifest DTO includes `shards[].object_key`, while the DTO's public-field allow-list does not define that field and no explicit snapshot-shard authorization/download endpoint or short-lived URL is specified. A raw object key does not let a client safely retrieve a private R2 object.

**Required:** define the snapshot retrieval flow (for example, authenticated manifest plus short-lived shard URL or a documented public object policy). Keep private storage location details out of the customer DTO unless deliberately approved.

### P1 — Snapshot/client version representation is inconsistent

The D1 SQL and API DTO use integer `minimum_client_version`, while the Windows prototype/catalog contract has represented client versions as strings such as `0.8.0.8`. A plain integer does not define ordering for a semantic version.

**Required:** choose a single cross-platform representation (for example normalized SemVer string with specified comparison rules, or explicit major/minor/patch/build integer fields) and align Backend, API, snapshot manifest and Windows client.

### P1 — Current-version flag is ambiguous in the artifact DTO

The detail DTO places `is_current` under each artifact version, but D-04 selection is per product. An artifact may have RELATED product links, so current status is not inherently a property of a version without a product context.

**Required:** return selection in product context (for example selected product IDs or a separate product-selection object) and define how related-product results are labelled. Do not imply a global artifact-level current flag.

### P2 — Delta/event persistence and retention need a complete mapping

The SQL has `catalog_delta_batches` and `catalog_sync_events`, but no explicit relation/table mapping a batch to its event set. The contract's from/to watermark semantics need to be bound to a consistent snapshot/event range. Also define a monotonic, never-reused event watermark strategy if old events are pruned; `INTEGER PRIMARY KEY` rowid behavior alone is not a retention policy.

**Required:** define batch membership/range invariants, snapshot watermark consistency, replay semantics, compaction and cursor expiry. Numeric retention values can remain measured/configurable, but the logical retention contract must be testable.

### P2 — Download reservation response/state contract needs one deterministic sequence

The DTO allows the create call to return `RESERVED` with a null URL and later return `DOWNLOADING` with a URL from the same call or a GET. Define the exact transition, polling/retry behavior, URL issuance idempotency, expiry, and precedence between `NOT_DOWNLOADABLE` and `CACHE_PENDING`. The License Server is still unverified, so this remains a proposed boundary.

## 5. Blocked verification gates

These are not design failures; they remain unverified and must not be marked PASS without evidence:

1. Cloudflare D1 execution semantics: partial indexes, CHECK constraints, composite foreign keys, view behavior/query plans and batch transaction behavior.
2. 3-million-record benchmark, snapshot generation under concurrent ingestion, and watermark consistency.
3. R2 object lifecycle, read-back SHA/size verification, signed URL/redirect behavior and cache recovery.
4. Windows Zstandard runtime compatibility; the DTO currently shows `.sqlite.zst` while design keeps codec selection conditional.
5. License Server actual existence, authentication and reserve/commit/release implementation.
6. Runtime-image/source provenance: reported image commit `3d3c630b092958cb692578ce82c59fbb7b753fc0` versus rc27 source commit `1b15b116f604977885cbec968de84f1f20be7899` remains unverified.

No disposable D1 test was run for this review. These gates require separate owner authorization before any Cloudflare resource is created.

## 6. AGENT-02 next task

Create a follow-up branch from the Phase 1.8 commit:

`agent/phase1-9-backend-reconciliation`

Do not alter the Phase 1.8 commit. Reconcile the P0 and P1 items in §4 first, then address the P2 items where they affect DTO consistency. Update the three companion documents together and add a traceability matrix mapping each finding to exact document section, SQL object and regression test.

Do not freeze the SQL/API yet. Do not create Cloudflare resources, run production migrations, touch Telegram sessions or license secrets, merge to main, or implement Worker/R2 production code. Any D1-specific behavior remains BLOCKED pending explicit owner authorization for a disposable D1 environment.

## 7. AGENT-01 coordination

AGENT-01 Phase 1.9B may continue the actual Windows/.NET SQLite test plan independently. It must use the real Tool provider if one exists; any candidate harness must be labelled separately. No client implementation against DTO v0.3 is authorized while the API contract remains unfrozen.

---
**Coordinator disposition:** Phase 1.8 Backend publication and document handoff accepted; technical design conditionally accepted; SQL/API freeze and implementation not approved.
