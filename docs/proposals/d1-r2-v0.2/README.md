# OUMIJIA EDZ Library v2 — D1/R2 Design v0.2

**Status:** candidate design only; not approved for production and not deployed. No Cloudflare resource or OUMIJIA production system has been changed.

## Purpose
Reconcile the D1/R2 proposal with the Backend Agent's Data Contract v1.1 review summary and the Windows Tool architecture report. This proposal is provided as a review baseline, not as a final physical schema.

## What changed from Draft 0.1
1. Separate publication/source evidence from technical validation evidence. `ACK_V24` and `LEGACY_UPLOAD_PROOF` are provenance, not EPLAN validation.
2. Add immutable `catalog_publications` identity; Telegram `publish.part_key` is not a catalog history key.
3. Bind validation evidence to the exact artifact version SHA-256.
4. Fail closed: `is_searchable=0` and `is_downloadable=0` by default.
5. Preserve missing metadata as missing; do not invent Description/EAN.
6. Add private source locators and quarantine reason codes.
7. Add snapshot/shard manifests and an opaque API delta cursor boundary.
8. Keep Windows dual-FTS5 in the local SQLite tier. D1 initially uses relational/B-tree indexes unless remote full-text search is explicitly required.
9. D1 Worker code uses `env.DB.batch([...])`, not local SQLite `BEGIN IMMEDIATE` / `COMMIT`.
10. Clarify R2 multipart/resume, per-SHA concurrency, ETag-vs-SHA256 and SigV4 presigned URL requirements.

## Files
- `d1/0001_catalog_schema.sql`: proposed D1 schema candidate.
- `r2/R2_OBJECT_CONTRACT_v0.2.md`: object identity, upload/download and cache eviction.
- `decisions/OPEN_DECISIONS.md`: known open decisions.

## Architecture boundary
- D1: catalog metadata, immutable identities, evidence references and sync control data.
- R2: private on-demand binary cache plus catalog snapshot shard objects.
- Telegram: private source of truth for EDZ binaries.
- Workers: license/quota authorization and API orchestration; returns a short-lived R2 URL.
- Ubuntu License Server: server-to-server authorization only; never proxies EDZ bytes.
- Windows Tool: local SQLite and dual FTS5; downloads directly from R2, verifies size + SHA-256, then hands verified file to existing EPLAN import flow.

## Mandatory gates
- Read full Backend Data Contract v1.1 including Section 15.
- Inspect Windows `DESIGN.md` and `local_catalog_schema.sql`.
- Resolve owner decisions before defining exact eligibility rules.
- Validate SQL and transaction behavior on disposable D1.
- Benchmark 3M rows with all indexes and write/read workloads; do not infer D1 capacity from Windows size estimates.
- Test R2 multipart interruption, checksum verification, duplicate-SHA fill races and eviction leases.
- Freeze API DTOs and snapshot/delta formats before implementation.
- No Cloudflare resource creation or deployment without explicit Owner approval.
