# AGENT-02 — Phase 1.15 Backend Report (snapshot initialization & publication guard)

- **Issue:** #3
- **Branch:** `agent/phase1-15-snapshot-initialization`
- **Base:** `13ceef1fa670041522bc2da9e61cfacc80d778fc` (Phase 1.14)
- **Source facts:** rc27 `1b15b116f604977885cbec968de84f1f20be7899`; reported image base `3d3c630` (provenance NOT VERIFIED)

## Closed in this phase

- **P1**: snapshot INSERT bypass closed. Rows must be created `BUILDING`; `READY`, `RETIRED`, `FAILED` inserts are rejected. `BUILDING -> READY` requires a valid watermark and consistent shard totals when shards exist. Post-READY immutability and the state machine (including terminal states) are retained.
- Fixtures updated to the default flow: INSERT BUILDING -> set fields/shards -> UPDATE READY. Affected tests: T11, T12, T29, T31, T33, T34, T35, T36.

## Regression tests (SQLite prototype only, NOT D1 evidence)

| Test | Result |
|---|---|
| T01-T31, T33-T36 (existing suite, fixtures updated) | PASS |
| T37 (INSERT READY/RETIRED/FAILED rejected; BUILDING accepted) | PASS |
| T38 (shard-total mismatch rejected at READY; manifest hash, watermark, client version, record count, previous snapshot, total bytes immutable) | PASS |

## Remaining GAP / BLOCKED

- GAP: minimum-client-version comparison is equality-only.
- GAP: retention duration and supported-client list are policy configuration.
- BLOCKED: F1 private source database verifier; Cloudflare D1 semantics and disposable D1; 3M benchmark; snapshot concurrency; R2 lifecycle/signed URL; Windows Zstandard/.NET provider; License Server; image-to-source provenance.

No Cloudflare resource was created, no production migration was run, no Telegram session or secret was touched, and nothing was merged to main.
