# AGENT-02 — Phase 1.17 Backend Report (snapshot shard validation hardening)

- **Issue:** #3
- **Branch:** `agent/phase1-17-shard-validation`
- **Base:** `d17c47869db8ac7587f735f9c053a4757973096d` (Phase 1.16)

## Closed in this phase

- **P1 shard aggregate validation:** `BUILDING -> READY` now always compares manifest `total_bytes`/`record_count` with the shard sums (COALESCE to 0). Zero shards with non-zero manifest values are rejected; a truly empty snapshot (both zero) is allowed.
- **P2 canonical shard SHA-256:** `catalog_snapshot_shards.sha256` requires exactly 64 lowercase hex characters.
- **T39 extended:** non-BUILDING parents reject INSERT/UPDATE/DELETE (READY, RETIRED, FAILED); shard moves out of published snapshots and into published snapshots are blocked; moves between BUILDING snapshots remain allowed; published inventory and aggregates stay consistent.
- **Reported separately (GAP, not changed):** `catalog_snapshots.manifest_sha256` and `catalog_delta_batches.manifest_sha256` still validate length only. Proposed fix is the same canonical CHECK plus tests and traceability update, outside this phase's controlled scope.

## Regression tests (SQLite prototype only, NOT D1 evidence)

| Test | Result |
|---|---|
| T01-T38 (existing suite) | PASS |
| T39 (extended) | PASS |
| T40 (aggregate validation: empty/non-zero/multi-shard/wrong size/wrong rows) | PASS |
| T41 (shard SHA format: lowercase OK; uppercase, non-hex, 63/65 chars rejected) | PASS |

## Remaining GAP / BLOCKED

- GAP: manifest SHA-256 format for snapshots/delta batches (reported above).
- GAP: minimum client version compatibility equality-only.
- GAP: retention duration and supported-client list are policy configuration.
- BLOCKED: F1 private source DB verifier; Cloudflare D1 semantics and disposable D1; 3M benchmark; snapshot concurrency; R2 lifecycle/signed URL; Windows Zstandard/.NET provider; License Server; image-to-source provenance.

No Cloudflare resource was created, no production migration was run, no Telegram session or secret was touched, and nothing was merged to main.
