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


## Local route integration — 2026-12-15

**Candidate route wiring is now present on the branch** (not deployed):
- `POST /internal/v1/offline-lease/device-keys`: Backend-to-Worker device-key registration, guarded by the internal HMAC verifier and D1 one-time nonce.
- `POST /api/v1/offline/download`: client submits only `version_id` and stable `download_id`; Worker resolves the active/recorded/available version and canonical SHA-addressed object key from D1. Client-supplied R2 keys are rejected. Worker verifies Lease + Device Proof, reserves credit in D1 and proxies the private R2 stream.
- Catalog search/snapshot routes remain fail-closed. No customer session route was enabled by this change.

**Miniflare integration evidence** — GitHub Actions run [49531070314](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49531070314), exact branch head `b379585962943ac3b25684a4564d934c67ba77c5`:
- TypeScript, migration check and Vitest: 26 files / 211 tests passed.
- The new E2E test used local Miniflare D1 and R2, applied migrations 0003 and 0004, seeded a private R2 object, sent a valid signed Lease and Device Proof, registered the device key over HMAC, completed 30 distinct downloads and verified returned bytes, denied same-`download_id` replay, then raced two operations for the last credit and asserted exactly one winner.
- Full local migration application and the existing local D1 snapshot-barrier/internal-nonce conformance check passed.
- The E2E fixture creates the minimal catalogue table shape needed for server-side version-to-object resolution; it is not a full production dataset or deployed catalogue.

### Explicit remaining gates

1. Backend outbound HMAC sender/outbox is not implemented; the Worker accepts authenticated key sync, but Backend enrollment does not yet push to it automatically.
2. Revocation ingress/ACK remains disabled pending owner approval of the signed revocation `kid` rule and coordinated new golden vector.
3. Range/resume is not implemented; Range requests return 416. Interrupted STREAMING reservations fail closed and require a future audited recovery action.
4. Windows AGENT-01 commit `aa59cf6` is still local/unpushed and therefore not independently inspectable; no cross-language Windows E2E can be claimed.
5. No Cloudflare production account resources, D1/R2 bindings, production secrets or customer route deployment were touched. No merge or release is authorized.
