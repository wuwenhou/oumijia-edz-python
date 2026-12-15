# AGENT-02 — Milestone M1 Report (cross-platform client version compatibility)

- **Issue:** #3
- **Branch:** `agent/m1-cross-platform-version-compatibility`
- **Base:** `c3fa7e7ccf1257d13bc7306187ea9e63484507da` (Backend PHASE 1.20)
- **Status:** design + prototype deliverable. No Cloudflare resource, Worker, production runtime or Windows client was changed.

## Deliverables

1. **Shared fixture** `tests/fixtures/catalog_client_version_fixtures.v1.json` with the exact owner-specified content (UTF-8 no BOM, LF, one trailing newline). Ready for AGENT-01 to mirror byte-for-byte.
2. **Reference parser** `edzbot/version_policy.py`: strict canonical parse (4 ASCII components, `0..2147483647`, no leading zeros), numeric tuple comparison, matrix evaluation with default DENY. Not wired into the Telegram runtime.
3. **Compatibility manifest** `docs/proposals/d1-r2-v0.3/version_policy/SUPPORTED_CLIENT_MATRIX_v1.json`: DRAFT, default DENY, active list empty, explicit schema/format association, documented owner approval.
4. **SQLite prototype**: `client_versions` canonical registry (text must equal the canonical rendering of four bounded integers), foreign keys from snapshot/delta minimum versions, numeric ordering view, delta-minimum >= snapshot-minimum, numeric coverage for snapshot retirement and delta retirement with schema-cohort checks.
5. **API DTO proposal**: `X-OUMIJIA-Catalog-Client-Version` header, error codes `INVALID_CLIENT_VERSION`, `CLIENT_VERSION_REQUIRED`, `CLIENT_VERSION_TOO_OLD`, `CLIENT_VERSION_UNSUPPORTED` (HTTP 400, never 426), Worker validation sequence.
6. **Policy document** `docs/proposals/d1-r2-v0.3/VERSION_POLICY_v1.md`.
7. Design §17.11 + traceability rows; DTO §1/§6.4/§11.

## Evidence boundary

| Layer | Status |
|---|---|
| Python parser + shared fixtures | Implemented and tested (SQLite/Python prototype) |
| SQLite schema/trigger logic | Implemented and tested (SQLite prototype) |
| Worker HTTP validation | PROPOSED only; no Worker exists |
| Cloudflare D1 semantics | BLOCKED |
| Windows client parser | AGENT-01 scope, not in this repository |
| Production runtime | NOT INTEGRATED |

## Results

Full suite result and per-test IDs are reported in the Issue #3 comment. SQLite prototype PASS is not D1 evidence.

## Consolidated review corrections (M1-R1..M1-R6)

| Finding | Correction | Test |
|---|---|---|
| M1-R1 SQL integer semantics | `typeof(component)='integer'` on all four `client_versions` components plus bounds and canonical text | T43 |
| M1-R2 Delta retirement bypass | A RETIRED base snapshot never authorizes retirement; a different READY snapshot must cover the delta's own cohort, minimum and watermark | T48 |
| M1-R3 DRAFT matrix | Authorization requires matrix status `APPROVED` and an `ACTIVE` entry; repository manifest stays DRAFT/empty | MatrixTests |
| M1-R4 Cohort identity | Option A: one immutable `catalog_schema_cohorts` row per schema version; snapshots reference it by `schema_version` | T47 |
| M1-R5 Large components | Length/lexical Int32 check before `int()`; oversized values raise `COMPONENT_OVERFLOW` | FixtureTests |
| M1-R6 Stale comments | Trigger comments updated to describe numeric coverage and cohort rules | static |
| M1-R7 Delta schema cohort FK | `catalog_delta_batches.schema_version` references the immutable cohort registry | T48 |
| M1-R8 Cohort range numeric ordering | Insert trigger rejects equal/reversed `[min,max)` ranges using numeric order | T47 |

## Remaining GAP / BLOCKED

- GAP: the matrix has no active entry; no real Tool release is supported until the owner approves one.
- GAP: SQLite version comparison uses a pair view; D1 query behaviour is unverified.
- BLOCKED: F1 private source DB verifier; Cloudflare D1 semantics and disposable D1; 3M benchmark; snapshot concurrency; R2 lifecycle/signed URL; Windows Zstandard/.NET provider; License Server; image-to-source provenance.
