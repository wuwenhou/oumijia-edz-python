# M3 Offline Lease — local integration runbook

This runbook exercises only local Miniflare resources. It does not deploy to Cloudflare and uses no production account, D1, R2, license key or secret.

## Prerequisites

- Node.js 22.19 or later
- npm
- Internet access to install the pinned development dependencies

## Run checks and the integrated test

From this directory:

```sh
npm install --no-audit --no-fund
npm run check
npm run db:migrate:local
npm run test:snapshot-lock:local
```

`npm run check` runs migration-copy validation, TypeScript typechecking and all Vitest suites. The Offline Lease E2E test provisions a local Miniflare D1 database and R2 bucket, generates ephemeral Ed25519 keys, registers a test device key through the HMAC-protected internal route, signs a test Lease and Device Proof, transfers a seeded private object through the Worker download handler, and validates D1 quota/idempotency behavior.

Expected E2E evidence is printed with the `OFFLINE_LEASE_E2E_PASS` prefix. The test asserts 30 committed downloads with byte-for-byte response equality, same-operation replay denial, HMAC nonce replay denial, and one winner/one denial for two concurrent requests competing for the last credit.

## Local HTTP development

`npm run dev` starts the Worker with Wrangler's local bindings. The checked-in `wrangler.toml` uses local placeholder bindings only. To exercise the download route manually, provide local-only `OFFLINE_LEASE_PUBLIC_KEYS_JSON` and `INTERNAL_HMAC_SECRET` in an ignored `.dev.vars` file and seed the local D1/R2 resources using test-only material. Never copy production private signing keys or customer License Keys into the Worker.

The Backend must still implement the outbound HMAC sender/outbox. Device-key sync is not automatic merely because the Worker route exists.

## Routes and boundaries

- `POST /internal/v1/offline-lease/device-keys`: HMAC-authenticated internal device-key registration.
- `POST /api/v1/offline/download`: Offline Lease download; body accepts only `version_id` and `download_id`. The Worker resolves the R2 object key from D1.
- Catalogue and snapshot customer routes remain fail-closed.
- Range/resume and revocation ingress/ACK are not enabled.
- Do not run `wrangler deploy`; no production deployment or release is authorized by this runbook.
