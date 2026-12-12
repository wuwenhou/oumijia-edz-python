# AGENT-02 — Phase 1.16 Backend Report (snapshot shard immutability)

- **Issue:** #3
- **Branch:** `agent/phase1-16-shard-immutability`
- **Base:** `73906318f45cc343658e17c7d6be9785b5e2eea5` (Phase 1.15)

## Closed in this phase

- **P1**: `catalog_snapshot_shards` is mutable only while the parent snapshot is `BUILDING`.
  - INSERT/DELETE require a BUILDING parent.
  - UPDATE requires both the old and the new parent to be BUILDING.
  - `READY`, `RETIRED`, `FAILED` reject all shard mutations, so SHA-256, object key, size and row count are frozen after publication.
  - A shard cannot move out of (or into) a published snapshot; moving between two BUILDING snapshots is allowed.
  - Snapshot totals remain equal to shard size/row sums.

## Regression tests (SQLite prototype only, NOT D1 evidence)

| Test | Result |
|---|---|
| T01-T38 (existing suite) | PASS |
| T39 (shard INSERT/UPDATE/DELETE under BUILDING; rejected under READY/RETIRED/FAILED; cross-snapshot move rules; post-READY inventory and totals) | PASS |

## Remaining GAP / BLOCKED

- GAP: minimum client version compatibility is equality-only.
- GAP: retention duration and supported-client list are policy configuration.
- BLOCKED: F1 private source DB verifier; Cloudflare D1 semantics and disposable D1; 3M benchmark; snapshot concurrency; R2 lifecycle/signed URL; Windows Zstandard/.NET provider; License Server; image-to-source provenance.

No Cloudflare resource was created, no production migration was run, no Telegram session or secret was touched, and nothing was merged to main.
