# Owner-Approved Decisions — OUMIJIA EDZ Library v2

**Status:** OWNER APPROVED  
**Approval source:** Explicit owner instruction in the project coordination conversation: `Đồng ý 10 đề xuất`.  
**Scope:** Decisions D-01 through D-10 from the Phase 1.6 owner-decision proposal.  
**Recorded on branch:** `coord/phase-1-6-reconciliation`  
**Important boundary:** This approval freezes the product/architecture decisions below. It does not approve a production deployment, Cloudflare resource creation, paid usage, merging to `main`, or changes to the live Telegram/Ubuntu environment.

## Decision register

| ID | Topic | Owner-approved decision |
|---|---|---|
| D-01 | SOURCE_ORIGINAL visibility | **Visible and searchable** when catalog identity and publication-provenance gates pass. Display the explicit label: **“Original source file — EPLAN import not independently verified.”** Do not imply EPLAN compatibility or successful import. |
| D-02 | STRUCTURAL_ONLY visibility | **Hidden from normal customer search/download** until a structured, SHA-256-bound structural validation result with status PASS is persisted and the label is approved. Once eligible, display: **“Package structure checked — EPLAN import not confirmed.”** Structural validation must never be presented as EPLAN approval. |
| D-03 | EPLAN_APPROVED scope | Use an **EPLAN supported-version matrix**, not a single global EPLAN version. Evidence must record the exact EPLAN version/build and relevant test environment. Mark an artifact EPLAN_APPROVED only when a successful, accepted import/open test exists for a version/environment covered by that matrix. |
| D-04 | Current/default publication | Preserve publication history. Choose the default/current output **at the exact part/product level across all qualifying publications**, not merely per publication row. Prefer the latest trusted confirmed publication time; apply a deterministic tie-break using destination ID then destination message ID. If a trustworthy time is unavailable or candidates cannot be safely ordered, do not auto-select; require review. Never delete prior versions to make one current. |
| D-05 | Same normalized filename, different content | Preserve each candidate as a separate record/blob reference. **Do not overwrite.** Quarantine or hide conflicting candidates from normal customer download until reviewed; retain conflict evidence and history. |
| D-06 | Initial synchronization | Architect and support **full snapshot plus incremental deltas**. For the first release, use a full snapshot as the bootstrap path. Enable/ship delta synchronization only after consistency, recovery, and performance tests pass. Deltas must be bound to a consistent snapshot/data watermark and include explicit upserts and tombstones. |
| D-07 | Quota charging point | Reserve quota idempotently before issuing a download URL. Commit quota only after the client reports a matching SHA-256 and size; treat this client report as an **assertion, not independent proof of transfer**. Failed, expired, or unverified attempts must release/expire the reservation according to a deterministic policy. Keep idempotency across retries. |
| D-08 | Multiple publication evidence types | Either a complete, valid `LEGACY_UPLOAD_PROOF` path or a complete, valid `ACK_V24` path may satisfy publication-provenance eligibility. If both exist for the same publication, require them to agree on the identity/hash/size fields used for eligibility. Missing, incomplete, or conflicting evidence means quarantine/ineligible; do not silently prefer one branch. Neither evidence type proves structural validation or EPLAN import success. |
| D-09 | Unprovable ambiguous publications | Provide an **operator-only** retirement/archive state such as `UNPROVEN_ARCHIVED`. Preserve the publication history and any retained files/evidence. Exclude an item from active capacity/eligibility only after an explicit operator action with an auditable reason. Never relabel it as successfully sent, uploaded, validated, or proven. |
| D-10 | Structured validation writers | Add an append-only runtime writer for structured, SHA-256-bound structural validation evidence. EPLAN approval evidence may be written only by an authorized operator or controlled EPLAN validation runner. Evidence must record validator/test identity, version/build, result, timestamp, tested hash, and evidence reference. Existing free-text approval strings do not qualify. |

## Cross-cutting implementation constraints

1. **Identity layers remain separate.** Exact EPLAN `part_key` is product identity; publication identity identifies a Telegram publication; SHA-256 identifies blob content; normalized filename is a separate search/conflict key. SHA-256 must not be used as the catalog-row identity.
2. **Publication history is immutable/auditable.** A current/default choice is a derived selection at part/product level. It must not erase earlier publication or validation history.
3. **Searchability and downloadability are independent.** A catalog item may be searchable while its binary is pending in R2. Downloadability additionally requires current eligibility, cache availability, authorization, and a valid download flow.
4. **Validation is evidence-driven.** `UNKNOWN` means no accepted evidence is available; it is a derived projection, not a fabricated/persisted validation result. Upload receipts/ACKs prove provenance only.
5. **Snapshot consistency is mandatory.** Snapshot and delta cursors must be opaque and bound to a consistent data cut. Do not expose internal D1 sequence values as public cursors.
6. **Filename normalization is frozen for v1.** Keep the existing `filename_key_v1` algorithm (NFC + `.lower()`) unchanged. Do not silently switch it to casefold or another normalization version.
7. **R2 remains a cache, not the source of truth.** Telegram remains the authoritative source. R2 cache eviction must not remove catalog history or make an unrecoverable source appear recoverable.
8. **Signed download URLs are bearer secrets.** Do not persist or log signed URL values; enforce host/redirect policy and redaction in the Windows client.
9. **No premature production changes.** D1 schema, Worker API, R2 buckets, paid Cloudflare resources, Ubuntu services, Telegram accounts/channels, and the Windows installer remain unchanged until their separate implementation/release gates are reviewed and explicitly authorized.

## Required follow-through before implementation is considered complete

- Translate these decisions into a reviewed D1 physical schema and migration set; the current v0.2 schema audit gaps remain open until individually resolved and tested.
- Resolve the D1 database-size and query/index assumptions with a disposable D1 benchmark before choosing the final database/sharding layout.
- Prove snapshot bootstrap, delta consistency, tombstones, interrupted sync recovery, and atomic local SQLite replacement.
- Test the actual Windows/.NET SQLite provider and FTS5 tokenizer/runtime behavior; Python-only tests are not a release gate substitute.
- Implement and test the quota reservation/commit/release state machine, including idempotent retries and client-assertion limitations.
- Implement auditable operator tooling for quarantine/conflict review and `UNPROVEN_ARCHIVED`.
- Implement evidence writers and enforce hash-bound validation rules; do not infer STRUCTURAL_ONLY or EPLAN_APPROVED from publication receipts.
- Run a security review of signed URLs, redirect handling, logging, R2 object authorization, and license enforcement.
- Keep all work on review/feature branches. Do not merge to `main` or deploy/change production without separate owner approval.

## Acceptance note

All ten owner decisions are now **APPROVED**. The implementation details and release gates remain subject to engineering review and test evidence. Where the current runtime cannot satisfy a decision, record the gap and implement the required migration/tooling; do not weaken the decision to fit legacy behavior.
