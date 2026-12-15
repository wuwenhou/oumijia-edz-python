# M3 Customer Snapshot Resolver — Local Service Candidate

**Status: PURE SERVICE IMPLEMENTED / SYNTHETICALLY TESTED / NOT REGISTERED AS A WORKER ROUTE.**

This module prepares the logic needed by the future customer snapshot endpoints after the License-Key-backed session verifier and D1 registry schema are approved. It is deliberately separated from `src/index.ts`: the catalogue route prefix remains fail-closed and returns `SESSION_AUTH_NOT_CONFIGURED`.

## Candidate operations

### Latest manifest

`resolveLatestSnapshotManifest(authContext, readySnapshot, shardRows)`:
- requires an auth context produced only after the upstream License-Key session verifier succeeds;
- validates canonical client version and enforces `minimum_client_version`;
- requires an immutable `READY` snapshot;
- invokes the pure registry→wire adapter, validating every shard descriptor and canonical schema-v3 manifest;
- returns base64 exact manifest bytes and an out-of-band SHA-256 over those exact bytes.

### Shard resolver

`resolveSnapshotShard(authContext, snapshots, shards, payload_ref, signer, options)`:
- validates a versioned `pr1_` 128-bit payload reference;
- fails on missing or ambiguous references, duplicate snapshot IDs, BUILDING/FAILED/RETIRED parents, and below-minimum clients;
- rebuilds/validates the complete parent wire manifest before signing any object URL;
- confirms per-shard SHA-256 and size metadata are valid;
- requires an explicit exact storage-host allow-list;
- bounds requested URL TTL to 30–900 seconds and rejects signer URLs that are expired or exceed the request plus 30 seconds;
- requires HTTPS, no URL credentials/fragments, exact allow-listed hostname and default/443 port;
- rejects unsafe headers (Authorization, cookies, hop-by-hop headers, CR/LF injection, duplicates after case-fold, prototype keys, excessive count/size);
- returns only the short-lived URL, expiry, SHA, size and validated required headers. It does not return `object_key` or any API session bearer.

## Isolated HTTP route handler candidate

`src/snapshot/route-candidate.ts` exposes `createSnapshotRouteCandidate()` as a dependency-injected handler factory. It handles only the two Windows candidate GET paths and emits the exact `{ api_version, request_id, data, error }` response envelope. It obtains a bearer token and client-version header, delegates session validation to an injected authenticator, and delegates registry reads/object URL signing to injected ports. Eight tests exercise latest-manifest success, shard URL resolution, authorization/client-version handling, common error envelope, non-GET rejection, unrelated path pass-through and path traversal rejection. A separate Worker foundation test verifies that the production entrypoint still rejects both candidate snapshot paths with `503 SESSION_AUTH_NOT_CONFIGURED`.

The factory is intentionally not imported into `src/index.ts`; the Worker customer route still returns `SESSION_AUTH_NOT_CONFIGURED`. No License Server session verifier, D1 reader, R2 signer/secret or production route is provided by the candidate.

## Intended HTTP envelope (still a candidate)

The eventual Worker handler would wrap the resolver results in the existing v1 API envelope:

```json
{ "api_version": 1, "request_id": "<opaque>", "data": { "manifest_bytes_base64": "...", "manifest_sha256": "..." }, "error": null }
```

The shard-resolution `data` object contains `url`, `url_expires_at`, `sha256`, `size_bytes`, `required_headers`. The subsequent object download is a separate HTTPS GET and must not receive the Worker API bearer token.

## Test evidence

`tests/snapshot-resolver.test.ts` covers authentication, minimum client version, READY-only behavior, exact manifest digest, payload-ref lookup/ambiguity, cross-snapshot collisions, signer TTL, URL scheme/host allow-list, missing signer/object key, reserved headers, CR/LF injection, prototype keys and case-insensitive duplicate header names.

Latest Cloudflare Actions run [49303954040](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49303954040) passed **22/22 Vitest files, 186/186 tests**, TypeScript typecheck, local Miniflare migrations, the M1 `generation`/`payload_ref` absence probe, and snapshot write-barrier/internal nonce conformance. The full synthetic E2E verifies `oumj1` session authentication → bounded fake-D1 repository (`payload_ref LIMIT 2`, parent shards `LIMIT 2049`) → HMAC `w1_` manifest and exact SHA → `pr1_` shard resolver → HTTPS signer mock. A new negative test proves wrong-version `pr2_` refs and encoded-slash path values are rejected before the D1 repository is called. The CI local-D1 script separately confirms the existing M1 schema still lacks `generation` and `payload_ref`. Worker entrypoint tests still assert both production snapshot paths return `503 SESSION_AUTH_NOT_CONFIGURED`.

The branch now includes `snapshot/d1-resolver-source-candidate.ts`, a D1 repository adapter candidate with fake-D1 tests. It issues a global indexed `payload_ref` lookup with `LIMIT 2`, then loads only the matched parent snapshot and that parent's shard set with `LIMIT 2049`; it does not scan the full shard registry. The route candidate now validates the exact `pr1_` version/length before invoking this repository, so malformed or path-traversal references cause no D1 lookup. It derives the public HMAC watermark from the D1 sequence and accepts ZIP only when every private object key exactly matches the canonical `snapshotShardObjectKey()` pattern. Tests use a fake D1 implementation and synthetic rows; the current M1 schema lacks generation/payload_ref, so these SQL queries cannot run on M1 yet.

The new `tests/snapshot-d1-http-e2e-candidate.test.ts` composes a valid test-only `oumj1` session, authenticated HTTP handler, bounded fake-D1 source, `w1_` watermark derivation, exact manifest SHA, `pr1_` shard resolution and mock HTTPS signer in one end-to-end test. It asserts the v1 envelope and verifies that bearer token and private object key are not returned. Run [49295904358](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49295904358) passed 22/22 files, 185/185 tests. This is still entirely synthetic and does not exercise real D1/R2 or Worker entrypoint routing.

The implementation does not call R2 or create a real signed URL, configure a production HMAC/session key, authenticate a real License Key, or register an API route. The customer route prefix in `src/index.ts` must remain fail-closed until the session DTO is accepted and the approved D1 migration supplies generation, opaque watermark and payload_ref. No deployment or remote resource operation is part of this candidate.
