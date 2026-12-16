# OUMIJIA EDZ Edge Worker

Status: M3 local-first implementation in progress. No Worker, D1 database, R2 bucket or route is deployed.

## Responsibilities

- D1 is the relational catalogue and synchronization control plane; it stores metadata and provenance, not EDZ binary payloads.
- Workers authenticates the License-Key-backed customer session, reads canonical D1 eligibility views and coordinates the Ubuntu License Server.
- R2 is a private content-addressed cache plus immutable snapshot/delta asset store.
- Windows downloads large EDZ bytes directly from R2. Workers and Ubuntu do not proxy the binary.
- Telegram remains the authoritative source for cache refill.

## Local-only setup

The Wrangler file has placeholder local D1/R2 bindings only. It has no account_id, production database identifier, route, custom domain, or secret. There is intentionally no deploy script. Do not run wrangler deploy or use --remote.

The Worker migration directory preserves the accepted M1/M2 base migration and adds M3 migrations 0002–0007. Migration 0007 is additive: it introduces monotonic snapshot generations and opaque `pr1_` shard references for the customer snapshot wire contract. Legacy READY snapshots keep NULL v3 identity fields and are not customer-servable; a new v3 snapshot must be built. The benchmark-only FTS5 migration is not part of the app schema. Verify the base copy and M3 migrations:

    npm install
    npm run check
    npm run db:migrate:local
    npm run dev

Run npm run check:local to combine code checks, local D1 migrations, snapshot write-barrier enforcement, and internal nonce uniqueness/expiry checks. GitHub Actions runs these local checks on changes to the Cloudflare Worker branch.

Set CURSOR_HMAC_SECRET only in local .dev.vars for local cursor tests or authenticated local integration. It must be at least 32 characters. Do not commit .dev.vars or use a production secret in local testing.

## Implemented foundation

- GET /healthz reports Worker process health only.
- GET /readyz performs a read-only D1 SELECT 1 probe.
- Canonical M1 four-part numeric client-version parser and tests.
- Catalog repository for exact part_key, indexed filename_prefix range, normalized manufacturer and bounded keyset pagination.
- HMAC-signed opaque cursor bound to filters and page size.
- Customer result projection reads v_catalog_searchable and v_validation_visible and never selects private Telegram IDs, R2 object keys, license secrets or operator paths.
- R2 deterministic SHA-256 object keys, SigV4 presigned GET/PUT helpers, and a fail-closed stored-object size/SHA-256 verifier.
- Unbounded substring search is deliberately not enabled. The Backend M2 benchmark identified a full scan for LIKE with a leading wildcard; no production FTS migration is currently approved.
- Customer activation and download routes remain local-only/default-deny pending API contract freeze.
- Snapshot manifest/shard routes are composed in the Worker entrypoint only behind `APP_ENV=local` and `CUSTOMER_CATALOG_SNAPSHOT_LOCAL_ENABLED=true`; session keys, watermark HMAC key and an explicitly confirmed non-production R2 bucket are also required. Production remains disabled even when the local flag is set.
- Snapshot v3 generation is allocated under the active build lease; payload refs are cryptographically random, globally unique and write-once. Public refs are never derived from private R2 object keys.

## Storage integrity

A blob is downloadable only when D1 says AVAILABLE and the R2 object returns the expected size plus a provider SHA-256 checksum. ETag and custom metadata are not accepted as content proof. A missing checksum leaves the blob non-downloadable.

Presigned URLs are bearer credentials. They are short-lived, are returned only after authorization/reservation, and are never persisted or logged. PUT signing binds the request to the expected SHA-256 checksum header. The signed URL is built without a live R2 request.

## M3 gates still open

1. Finalize License-Key activation and session validation with AGENT-02; do not introduce a second customer API key.
2. Complete catalog detail and query-plan testing against the local D1 emulator.
3. Generate a fresh schema-v3 snapshot with positive monotonic generation and unique payload refs; verify counts, size and SHA-256 before READY. Old READY rows with NULL v3 identity remain unservable.
4. Keep delta serving disabled until watermark, tombstone, replay and interrupted-sync recovery pass.
5. Implement cache-fill lease and multipart reconciliation; verify the full SHA-256 before D1 changes a blob to AVAILABLE.
6. Agree Worker-to-License Server reservation/commit/release DTOs and service authentication.
7. Run local D1 emulator tests, including additive migration 0007 and Worker entrypoint snapshot route tests; record exact runtime/test results.
8. Keep supported-client entries DRAFT / default-DENY / empty.

The snapshot R2 presigner also requires `R2_NONPROD_SIGNING_ENABLED=true` and `R2_NONPROD_BUCKET_CONFIRMATION` equal to a bucket name containing local/dev/staging/sandbox/nonprod. Real R2 object/Range/SHA/cleanup is still not proven until a dedicated non-production bucket and credentials are provisioned.

No production resource, billing, account secret, or live Telegram/Ubuntu state may be changed without separate owner approval.
