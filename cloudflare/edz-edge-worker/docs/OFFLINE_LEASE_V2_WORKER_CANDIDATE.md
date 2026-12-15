# Offline Lease v2 — Worker candidate (AGENT-03)

Status: **CANDIDATE / NOT FROZEN**. This module is not imported by `src/index.ts`; customer routes remain fail-closed. Only tests and the local D1 migration are enabled.

## Worker contract review: ACCEPT for local prototype

Against Backend commit `32ac1b3797c16f874da6254e72e31979aced68a7`:

- Lease v2: `oumj-lease1.<payload-b64url>.<Ed25519-signature-b64url>`; signature input is ASCII `oumj-lease1.<payload-segment>`; sorted compact UTF-8 JSON and unpadded Base64URL; public keys only, resolved by `kid`.
- Claims: §14 v2 fields; no mutable `credits_remaining`.
- Offline request header: `X-OUMIJIA-Offline-Lease`; device proof is UTF-8/LF `oumj-device-proof1\ngrant_id\ndownload_id\nnonce\ntimestamp`, decimal timestamp and ±120-second freshness.
- Device proof nonce and conditional credit reservation are issued in one ordered D1 batch. Worker/D1 is offline download authority; Ubuntu is not called per download.
- Revocation: verify Ed25519, recompute `event_id` from six identity fields before dedupe, verify sequence which is included in signed bytes, and process a single monotonic sequence cursor. Duplicate is idempotent; a gap is held without cursor advancement.
- Revocation is not instantaneous until Worker receives the event. Residual lease validity is bounded by its remaining lifetime, at most 72 hours.
- Grant-close summary/HMAC bytes match Backend `worker_close_signature()`.

## Implemented candidate pieces

- WebCrypto Ed25519 Lease v2 and revocation-event verifiers; exact Backend golden fixtures.
- Device-proof canonical message and Ed25519 proof-of-possession verifier.
- D1 migration for grants, device keys, proof nonces, downloads, revocation events and cursor.
- First-use grant registration from a verified Lease; subsequent claims are immutable.
- Atomic D1 batch for proof nonce + conditional quota reservation; counts `RESERVED`, `STREAMING` and `COMMITTED`; an atomic RESERVED-to-STREAMING claim prevents concurrent replay of one download ID; stable download ID conflicts across different evidence.
- Idempotent commit/release, revocation sequencing, canonical close summary and HMAC request signer.
- Worker-proxied R2 streaming; verifies provider SHA-256/size and does not expose presigned URL. A single D1 RESERVED-to-STREAMING claim prevents concurrent duplicate streams; completed download IDs cannot be streamed again.

## Integration blockers — explicitly not implemented

1. Backend stores device public keys in its SQLite prototype, but no authenticated Backend→Worker key-sync endpoint exists yet. `registerOfflineDeviceKeyFromTrustedService()` is an internal adapter only; its future caller must verify service HMAC and Backend enrollment first.
2. Revocation ingress/ACK and outbound grant-close scheduler/routes are not registered.
3. Catalogue resolution of asset metadata/object key must happen server-side; never accept an R2 key directly from the client.
4. Fake-D1 tests verify SQL/batch construction; concurrent real Miniflare D1 quota-race E2E and local R2 binding E2E remain outstanding. D1 batches are ordered atomic SQLite transactions, but this candidate has not yet tested race behavior against local D1.
5. Range/resume behavior and R2 stream integration need real local binding tests before route registration. `STREAMING` rows are deliberately not auto-expired: a Worker process crash may leave a grant blocked until an audited recovery path is added; this is fail-closed and can temporarily strand credits.

## R2 choice

A presigned R2 URL is a bearer credential and can be replayed until expiry. That cannot guarantee one credit per transfer. This candidate uses Worker proxy streaming; the R2 object key remains server-side. Do not route customer traffic through this adapter until range/resume, interruption and local R2 binding tests pass.

## Local checks

Run from `cloudflare/edz-edge-worker`:

```sh
npm install
npm run check
npm run db:migrate:local
```

No account ID, production binding, secret, live D1/R2, route or deployment is configured.
