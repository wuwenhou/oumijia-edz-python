# AGENT-03 — Cloudflare Worker / D1 / R2 Change Ledger

**Workstream:** `oumijia-edz-python` / Cloudflare Worker, D1 migrations, R2 snapshots and customer API  
**Agent:** AGENT-03 (ChatGPT)  
**Current known branch:** `agent/m3-cloudflare-d1-workers-r2`  
**Current known HEAD at ledger creation:** `9f175b3ac217c492c9748d3118feedf8309fe427`  
**Last verified CI:** [49575861365 SUCCESS](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49575861365) — 242 PASS / 1 SKIP

## Current position

Worker activation and download lifecycle candidates pass local HTTP integration against the Python SQLite LicenseService. Request-body limits and D1 migrations 0001–0006 are tested locally.

Snapshot v3 is not yet reachable through the Worker entrypoint. The D1 resolver expects `catalog_snapshots.generation` and `catalog_snapshot_shards.payload_ref`; accepted migration 0001 does not contain them. The snapshot handler, D1 resolver and signer are currently candidate components, not production routes. Real non-production R2 PUT/GET/Range/SHA/cleanup verification remains unrun.

## AGENT-03 next implementation

1. Add an additive D1 migration; never rewrite accepted migrations 0001–0006.
2. Allocate positive monotonic snapshot generations transactionally and opaque unique `pr1_` payload references using cryptographically secure random values. Never derive public references from private R2 object keys.
3. Make pre-v3 READY rows ineligible for customer serving; build a fresh v3 snapshot rather than fabricating or backfilling unverifiable generation/payload references.
4. Extend READY immutability, snapshot build lock, insert/update/delete and validation guards to cover the new fields.
5. Integrate the existing v3 HTTP snapshot route candidate with local session-token verification, D1 resolver and a fail-closed R2 signer. Route enablement must require explicit local-only flags and must remain disabled in production.
6. Add Miniflare/D1 and Worker entrypoint integration tests for manifest bytes/digest, payload_ref resolution, URL host allow-list, expiry, unauthorized access, missing fields, stale legacy rows and production fail-closed behavior.
7. Keep all Cloudflare resources, secrets, production D1/R2 and deploy paths untouched. The real R2 non-production test stays opt-in until Owner provisions a dedicated non-production bucket/credentials.
8. Append a dated entry after each implementation/verification milestone and post the same record to the shared coordination Issue.

## Change entries

### 2026-12-16 — Baseline imported

- Status: `CI_PASS` for isolated Worker tests; snapshot customer route `BLOCKED`.
- Branch/HEAD: `agent/m3-cloudflare-d1-workers-r2` @ `9f175b3ac217c492c9748d3118feedf8309fe427`
- CI: [49575861365 SUCCESS](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49575861365)
- Evidence: 242 passed, 1 skipped; local Miniflare D1 0001–0006, activation/download HTTP integration and Offline Lease E2E pass.
- Limitation: no real R2 test, no customer route registration, no production deploy.
