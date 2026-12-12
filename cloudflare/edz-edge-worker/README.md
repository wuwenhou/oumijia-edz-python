# OUMIJIA EDZ Edge Worker

**Status:** M3 foundation scaffold. Catalogue/download routes are intentionally not enabled yet.

This project is the Cloudflare-side workstream for OUMIJIA EDZ Library v2:
- D1 is the metadata/catalogue and sync control plane; it does not store EDZ binary payloads.
- Workers authenticates the client, reads D1 projections and coordinates the Ubuntu License Server.
- R2 is a private, content-addressed cache and snapshot/delta asset store.
- Windows downloads EDZ bytes directly from R2 through a short-lived URL. Workers and Ubuntu do not proxy large EDZ files.
- Telegram remains the authoritative source from which the Sync Agent can refill recoverable cache objects.

## Local-only configuration

`wrangler.toml` contains placeholder local D1/R2 bindings only. It has no `account_id`, production database ID, route, custom domain or secret. Do not run `wrangler deploy`; there is deliberately no deploy script in `package.json`.

The root D1 migration directory contains a second benchmark-only FTS5 migration. To avoid accidentally treating benchmark indexes as a production migration, this Worker project has its own `migrations/0001_catalog_m1.sql` copy. Verify that it remains byte-identical to the accepted M2 D1-safe migration:

```bash
npm run verify:migration
```

Start local D1 and R2 emulation:

```bash
npm install
npm run db:migrate:local
npm run dev
```

Run the source checks:

```bash
npm run check
```

`npm run db:migrate:local` always includes `--local`. The project has no `--remote` or deployment command in its scripts. Do not put tokens, license keys or signed URLs in `.dev.vars`, logs or Git.

## Endpoints in this scaffold

- `GET /healthz`: Worker process health only.
- `GET /readyz`: read-only D1 readiness probe (`SELECT 1`).
- `/api/v1/*`: returns `501 NOT_IMPLEMENTED` until the API routes, client-version policy, D1 queries and License Server boundary are implemented and tested.

CORS is deny-by-default. Set `ALLOWED_ORIGIN` in local-only `.dev.vars` if a browser-based local test requires a specific origin. Do not use wildcard CORS.

## M3 implementation gates

1. Reconcile the stale M2 compatibility matrix with the final local Wrangler/Miniflare evidence.
2. Implement the customer License-Key-only activation/token flow with AGENT-02. The customer must not have to manage a second API key.
3. Implement D1 read projections and query-plan/performance tests; do not use unbounded scans or deep OFFSET pagination.
4. Implement full snapshot generation, immutable shards and integrity checks. Keep delta serving disabled until consistency and interrupted-sync recovery pass.
5. Implement R2 upload/read-back verification, multipart reconciliation, per-SHA leases and deletion/eviction guards.
6. Implement signed GET URLs only after a successful idempotent License Server reservation; redact signed URLs from all logs.
7. Keep all client compatibility entries DRAFT/default-DENY/empty until a separate owner release approval.
