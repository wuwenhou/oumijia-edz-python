# M3 Direct-R2 download lifecycle candidate

Status: **local candidate / NOT wired into src/index.ts / no customer traffic**.

This implements the API DTO v0.3 §6 lifecycle as a testable Worker-side adapter while retaining the owner-approved architecture: Worker authorizes and signs a short-lived private R2 GET URL; Windows downloads EDZ bytes directly from R2. Worker and Ubuntu never proxy large EDZ payloads.

## Candidate routes

- POST /api/v1/downloads with Idempotency-Key + {version_id}.
- GET /api/v1/downloads/{download_id} refreshes a URL under the same License Server reservation.
- POST /api/v1/downloads/{download_id}/commit with {sha256,size_bytes}.
- DELETE /api/v1/downloads/{download_id} releases the reservation.

The customer ID is the opaque server-issued License Server reservation ID; Worker maps it in D1 to license/device/version/idempotency metadata. Signed URLs are NEVER persisted. The D1 record also contains no raw License Key, session token, HMAC secret or R2 object key.

## Trust and state authority

- The session token is locally verified cryptographically (HMAC-SHA256, aud=edz-catalog, exp <= 1 hour) to bind the D1 mapping to license_ref/device_hash. Every reserve/commit/release still calls the License Server; local verification is never enough to authorize a quota change.
- Before reservation, Worker resolves version_id through v_catalog_downloadable and verifies that the D1 blob state is AVAILABLE with exact expected SHA/size and a canonical SHA-addressed key.
- License Server is the only quota authority. POST /internal/v1/reservations uses the exact Backend HTTP API path and request fields. The same idempotency key is reused for GET refresh; Backend reserve replay returns the current state and cannot double-charge.
- A URL is signed only after a successful live RESERVED state. TTL is `min(300 s, floor(remaining reservation seconds) - 1 s)` and is never issued when fewer than 30 seconds remain. The URL must be HTTPS and match the exact configured R2 account host, bucket, and SHA-addressed object path. Only an explicit `null` from the URL signer means `202 RESERVED`; signer/configuration, URL-policy, and D1-write errors remain errors.
- Client commit is an assertion; License Server checks exact SHA/size. Worker maps quota exhaustion to HTTP 429 LIMIT_REACHED and reservation expiry to HTTP 410 RESERVATION_EXPIRED.
- Range/resume occurs in the Windows → R2 direct transfer. URL refresh uses GET under the same download_id/reservation; signed URLs are re-minted, never stored.
- The active supported-client matrix remains default-deny; the handler requires canonical X-OUMIJIA-Catalog-Client-Version and accepts an injected compatibility policy. It is not reachable through src/index.ts.

## Local evidence

The candidate test uses Miniflare D1 for the download mapping and mocks only the License Server authority and R2 URL signer. It verifies create → idempotent replay → GET refresh → commit, shortens URL TTL to remain strictly inside reservation expiry, rejects short-lived reservations and foreign R2 account hosts, distinguishes explicit deferred URL issuance (202) from signer errors (503), and rejects reusing an idempotency key for another version. It does NOT prove a real Ubuntu server, actual SigV4 URL retrieval, Cloudflare production, a populated catalogue, or EPLAN host operation.

## Remaining gates

1. AGENT-02 must publish the cross-agent HMAC/License Server route settings and the backend endpoint must be tested against the actual Worker adapter using the exact body bytes.
2. Owner/AGENT-01 must reconcile the client-version required header with the client implementation and activate a supported-client matrix only after review.
3. Device DPAPI key/rebind/offline grace and signed revocation v2 remain separate owner decisions.
4. Test actual signed R2 host/Range behavior with disposable local credentials before any release review.
5. Add lifecycle failure injection for ambiguous network timeouts, backend terminal state conflicts, object disappearance and cleanup/reconciliation.
6. Keep customer API routes fail-closed until the owner approves API DTO and an actual License Server endpoint is configured.

No main merge, Cloudflare deploy/resource/secret, Tool runtime/MSI/EPLAN change or production use is included.
