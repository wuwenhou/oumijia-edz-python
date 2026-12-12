# M3 — Cloudflare D1 / Workers / R2 implementation plan

**Owner:** ChatGPT / Coordinator (Cloudflare dashboard access linked read-only)
**Issue:** https://github.com/wuwenhou/oumijia-edz-python/issues/5
**Branch:** `agent/m3-cloudflare-d1-workers-r2`
**Base:** M2 final `1ee0ce8d6bbff3ff50742d8ed0f36a3a0976ca1d`
**Status:** implementation scaffold started; no API or cloud resource is deployed.

## 1. Responsibilities and data path

- D1 stores the relational catalogue, publication/evidence projections, blob metadata, cache-fill leases and snapshot/delta control records. It never stores EDZ binary content.
- Workers is the customer API and authorization orchestrator. It reads catalogue eligibility from the D1 canonical views and calls the Ubuntu License Server for reservation/commit/release.
- R2 is a private cache keyed by verified content SHA-256 and stores immutable snapshot/delta assets. Telegram remains the authoritative origin.
- The Windows client downloads large EDZ objects directly from R2. Neither Workers nor Ubuntu proxies the binary payload.
- AGENT-02 owns the License Server and Telegram Sync Agent. AGENT-01 owns Windows Tool and local catalogue integration.

## 2. Authentication boundary

The agreed product UX is **License Key only**. The current draft DTO's generic `Authorization: Bearer <api-key>` must not be interpreted as requiring customers to enter a second API key. M3 must agree with AGENT-02 on a License Server-backed activation/session exchange, token lifetime, device binding, revocation and refresh behavior. License keys and session secrets must never be stored in D1 catalogue rows, snapshots, R2 object keys or logs.

## 3. D1 scope

Use the accepted M1 schema and the M2 D1-safe migration as the physical baseline. Do not replace the accepted M1 SQL or use the benchmark-only FTS migration as a production migration.

Implement parameterized, bounded catalogue queries for:
- exact EPLAN part key;
- filename prefix under the frozen `filename_key_v1` normalization;
- exact/normalized manufacturer filter;
- only measured text-search strategies (avoid `LIKE '%term%'` full scans).

Read eligibility and downloadability from `v_catalog_searchable` and `v_catalog_downloadable`; do not duplicate the evidence/quarantine business rules in Worker code. Exclude private Telegram provenance fields from all customer DTOs.

Use keyset pagination with an authenticated opaque cursor. A cursor must be bound to its filter set, schema/client compatibility and a consistent snapshot/watermark; never expose raw `event_seq`.

Generate a full snapshot through a consistent data watermark, split into deterministic bounded shards, verify each shard's count/size/SHA-256, publish an immutable manifest and only then mark the D1 snapshot READY. Delta serving remains disabled until watermark, tombstone, replay and interrupted-sync recovery tests pass.

## 4. Workers API

Implement the v0.3 envelope and error model with:
- unique request ID;
- strict input validation and canonical four-part client-version parser;
- security headers, exact-origin CORS and no wildcard credentials;
- structured errors that never reveal SQL errors, secrets or private fields;
- catalogue search/detail and snapshot manifest/shard routes;
- download reservation, signed URL issuance and commit/release routes in the required order.

The download sequence is:
1. authenticate the client/session and validate the canonical client version;
2. verify catalog evidence, validation and quarantine eligibility;
3. resolve blob availability and verified SHA-256/size;
4. reserve quota idempotently with the Ubuntu License Server;
5. only after reservation success, issue a short-lived signed R2 GET URL.

PENDING_CACHE must not reserve quota. Client SHA/size confirmation is an assertion, not proof of EPLAN import or long-term retention.

## 5. R2 object contract

- Private bucket; no public bucket ACL or custom domain.
- EDZ key: `edz/sha256/{first_two_hex}/{sha256}.edz`.
- Snapshot and delta namespaces follow `R2_OBJECT_CONTRACT_v0.3.md`.
- ETag is not SHA-256. Verify source bytes before upload and verify the stored object end-to-end before D1 changes blob state to AVAILABLE.
- Use multipart/resumable upload for large objects; lease per SHA; reconcile crashes and stale lease holders.
- Signed URLs are bearer secrets, short-lived and never logged/persisted.
- Eviction must protect active download/upload/verify leases, pinned objects and unrecoverable sources. D1 catalog history is never deleted by cache eviction.

## 6. Cloudflare account inventory (observed 2026-12-12)

The linked dashboard was inspected in read-only mode:
- Workers and Pages: no deployed scripts/projects/routes.
- D1: zero databases, zero usage; account display showed 5 GB total storage allowance on Free.
- R2: subscription not active; no buckets.
- `oumijia.eu.org` exists on Free Plan.

The owner clarified that 3 million EDZ is an upper planning scenario, not an observed catalogue count. Do not size production or select a plan from that number. The M2 SQLite 3M prototype measured 6.56 GiB for its normalized synthetic schema; this is stress evidence, not a D1 forecast.

Current documented Free limit is 500 MB per D1 database and 5 GB total account storage. Workers Paid documents a 10 GB max per D1 database and up to 1 TB total account storage (first 5 GB included). Measure a privacy-reviewed real metadata sample and project 1x/2x/5x before choosing a plan. The D1 docs explain that each database is single-threaded, so query duration and concurrency are also sizing factors. Source: https://developers.cloudflare.com/d1/platform/limits/ and https://developers.cloudflare.com/d1/platform/pricing/.

## 7. Safety and deployment gates

This branch and Issue #5 authorize code, local emulators and synthetic tests only. They do not authorize:
- D1 database creation or remote migration;
- R2 subscription activation, bucket creation or object operations;
- Worker production deployment, routes, custom domains or production bindings;
- plan upgrades, paid overage, subscriptions, API tokens or secrets;
- changes to Ubuntu services, Telegram sessions/source channels or production databases;
- merging to `main` or enabling any supported client.

Before each live Cloudflare action, provide an exact resource/usage/cost plan and obtain separate explicit owner approval. Keep the supported-client matrix DRAFT/default-DENY/empty.
