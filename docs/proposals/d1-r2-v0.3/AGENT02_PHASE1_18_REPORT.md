# AGENT-02 — Phase 1.18 Backend Report (manifest hash integrity)

- **Issue:** #3
- **Branch:** `agent/phase1-18-manifest-hash-integrity`
- **Base:** `3447840fc15b34a10d197e805d04f643deb90813` (Phase 1.17)

## Closed in this phase

- **Manifest SHA-256 canonical format** applied to `catalog_snapshots.manifest_sha256` and `catalog_delta_batches.manifest_sha256`: NOT NULL, exactly 64 lowercase hexadecimal characters, same rule as `blob_objects.sha256` and `catalog_snapshot_shards.sha256`. This closes the P2-R GAP reported in Phase 1.17.
- **T39 completion:** shard INSERT/UPDATE/DELETE rejected under READY, RETIRED and FAILED parents; moves from published snapshots to BUILDING and from BUILDING into published snapshots rejected; moves between BUILDING snapshots and BUILDING mutations remain allowed; published inventory/aggregate consistency asserted.

## Regression tests (SQLite prototype only, NOT D1 evidence)

| Test | Result |
|---|---|
| T01-T38 (existing suite) | PASS |
| T39 (completed) | PASS |
| T40, T41 (existing) | PASS |
| T42 (manifest SHA for both columns: lowercase OK; uppercase, non-hex, 63/65 chars rejected) | PASS |

## Remaining GAP / BLOCKED

- GAP: minimum client version comparison equality-only.
- GAP: retention duration and supported-client list are policy configuration.
- BLOCKED: F1 private source DB verifier; Cloudflare D1 semantics and disposable D1; 3M benchmark; snapshot concurrency; R2 lifecycle/signed URL; Windows Zstandard/.NET provider; License Server; image-to-source provenance.

No Cloudflare resource was created, no production migration was run, no Telegram session or secret was touched, and nothing was merged to main.
