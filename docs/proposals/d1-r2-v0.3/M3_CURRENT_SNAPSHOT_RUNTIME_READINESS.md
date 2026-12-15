# M3 Current Snapshot Runtime Readiness

**Date:** 2026-12-14 UTC  
**Overall status:** Candidate E2E path is implemented and mock-tested. **Not ready for real customer use.** API/DTO acceptance, current D1 schema extension, production signing keys, actual storage signing and product runtime integration are still missing.

## Verified branch and CI baselines

| Workstream | Branch tip | Latest verified run | Evidence |
|---|---|---|---|
| Cloudflare | `agent/m3-cloudflare-d1-workers-r2`; route/test tip `6bdc7ceeac7b68d91b2ebc10b12c68f77b71e464`; CI schema-probe tip `2844e02ffbc6228112e0ee0c5e4ddcef68c483af` | [49303954040](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49303954040) — SUCCESS | **22/22 Vitest files, 186/186 tests**; TypeScript typecheck; local Miniflare migrations; local snapshot write-barrier and nonce uniqueness/expiry. Includes signed-session HTTP → bounded fake-D1 → manifest/HMAC → shard resolver → signer mock E2E, malformed `pr1_` rejection before repository lookup, and a real local-M1 schema probe that confirms `generation`/`payload_ref` are absent (`M1 schema gate: PASS`). |
| Backend | `agent/m3-license-server-telegram-sync`; verified test/code tip `917d978b9b03d2b86ece045c9f9cb26635b4763e` | [49292641179](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49292641179) — SUCCESS | **98 passed + 71 subtests** on CPython 3.13.18 / Unicode 15.1.0. Includes read-only historical-key audit, IA-09/C8 projection tests, local snapshot builder, random `pr1_` refs, strict `w1_` watermark shape, deterministic rebuild and shared golden vectors. |
| Windows | `agent/m3-windows-catalog-client`; verified test tip `e53573ecd345e57471146dd1c5dce30f8957236c` | [49285417971](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/actions/runs/49285417971) — SUCCESS | .NET Framework 4.8 x64 **136/136 PASS**. Includes strict `pr1_` / `w1_` parser rules, shared manifest SHA/parser vector, independent HMAC known-answer verification and authenticated HTTP snapshot/mock activation/download harness. |

## What now runs in the isolated candidate path

1. `src/auth/session.ts` verifies the proposed `oumj1.<payload>.<signature>` HMAC-SHA-256 session token, canonical base64url, `kid`, required claims, `aud=edz-catalog`, `iat/exp`, maximum one-hour lifetime and future-iat skew.
2. `src/auth/catalog-session-authenticator.ts` composes the verifier with an injected signing-key resolver. It supports read-only catalogue authentication only; it does not poll current License Key state or revocation on each request.
3. `src/snapshot/authenticated-route-candidate.ts` and `src/snapshot/route-candidate.ts` implement the two Windows-compatible GET response paths as a dependency-injected candidate: latest manifest and shard URL resolution. They emit `{ api_version, request_id, data, error }` envelopes.
4. `src/snapshot/d1-resolver-source-candidate.ts` defines bounded reads: latest READY snapshot, global `payload_ref` lookup with `LIMIT 2`, one parent snapshot, and at most 2049 parent-shard rows (2048 accepted + overflow detection). The resolver derives `w1_` watermark tokens and verifies compression by exact private object-key mapping.
5. `src/snapshot/resolver.ts` verifies minimum client version, READY state, complete manifest, shard identity/SHA/size, unique opaque reference, HTTPS exact-host allow-list, bounded URL TTL and required-header safety.
6. `tests/snapshot-d1-http-e2e-candidate.test.ts` exercises a signed synthetic `oumj1` request through fake D1, exact manifest bytes/SHA, HMAC watermark, `pr1_` shard lookup and injected HTTPS signer. It verifies the token and private object key are not returned.

Shared wire formats are fixed by conformance tests: `payload_ref` is `pr1_` + 22 base64url characters (128 random bits); `data_watermark` is `w1_` + 43 base64url characters (HMAC-SHA-256 output without padding). The shared manifest fixture is 505 UTF-8 bytes with SHA-256 `55b9c827a824c01a0fbeb4c3014def2447ce8d3ef1c8acf599c213509f2e6ce7`.

## Why the Tool still cannot use the real service

- **The Worker production entrypoint is deliberately not wired:** `src/index.ts` does not import the candidate route/authenticator/repository. Both customer snapshot paths still return `503 SESSION_AUTH_NOT_CONFIGURED`; `tests/worker.test.ts` asserts this fail-closed behavior.
- **The current M1 D1 migration is insufficient:** `catalog_snapshots` has no approved `generation` field and `catalog_snapshot_shards` has no persisted `payload_ref`. The candidate D1 SQL expects those columns and therefore cannot serve the existing schema. A fake-D1 regression test deliberately throws `no such column` for the M1 shape and confirms the repository maps it to `SNAPSHOT_REGISTRY_QUERY_FAILED` without exposing SQL details. A separate Miniflare local-D1 script now runs actual `SELECT generation FROM catalog_snapshots` and `SELECT payload_ref FROM catalog_snapshot_shards` probes and requires both to fail with `no such column`; CI prints `M1 schema gate: PASS`. This verifies the blocker on the current migrated local database without changing its schema. The migration extension is proposal-only; no migration was added or applied.
- **No production secrets are configured:** the License Server session `kid` resolver and snapshot watermark HMAC key are injected test seams. The public HMAC test key is test-only and must never be reused in production.
- **No real R2 signing or storage fetch is tested:** the signer is injected and mocked. Allowed storage hosts, URL TTL and required headers have unit coverage but no real bucket binding/object is used.
- **No product runtime integration:** the Windows CatalogClient remains isolated from the main Tool runtime; EPLAN add-in lifecycle, installer/upgrade and a real Worker/License Server end-to-end path are not qualified.
- **No cross-workstream acceptance:** Backend API DTO §8, session-token claims/revocation policy, registry migration fields, manifest template and `pr1_` / `w1_` semantics still need explicit ACCEPT / CHANGE REQUIRED from Backend, Cloudflare and Windows. Passing tests are not sign-off.

## Safe next implementation sequence

1. Obtain explicit ACCEPT / CHANGE REQUIRED on the wire manifest, `oumj1` read-only session semantics, `pr1_` and `w1_` formats, client-version policy and URL DTO.
2. Approve a migration design for `generation` and unique immutable `payload_ref`; test forward migration and old-row fail-closed behavior in local Miniflare only.
3. Connect a real D1 query adapter only after the migration contract is accepted; cross-test exact bytes against Windows parser and Backend builder.
4. Provision real signing keys through an explicitly approved secret-management change, add key rotation/revocation tests, and connect an R2 signer under an exact hostname allow-list.
5. Register the route in `src/index.ts` only after all prior gates and a separate explicit production authorization. Then integrate Windows CatalogClient into Tool runtime and qualify EPLAN/MSI lifecycle.

## Change boundary

This work has only changed existing M3 branches, source/tests and documentation. No merge to `main`, release, production Tool runtime/MSI edit, Worker route, domain, secret, billing, remote D1/R2 operation, deployment, real License Key, Telegram live read or customer request has been performed.
