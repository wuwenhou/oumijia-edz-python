# M3 download architecture decision — direct private R2 delivery

Status: **candidate alignment with the owner-approved R2 Object Contract v0.3; no production activation**.

## Decision

Keep Windows-to-R2 binary transfer direct. Worker authorizes the download and issues a short-lived SigV4 presigned GET URL only after an idempotent reservation succeeds. Neither Worker nor Ubuntu License Server proxies EDZ bytes.

The current Worker `POST /api/v1/offline/download` stream proxy is retained only as an isolated local experiment; it is not the release architecture and must not be wired into the customer catalogue entrypoint.

## Why

The R2 Object Contract v0.3 explicitly states that Windows downloads directly from private R2, and neither Workers nor Ubuntu proxies EDZ binaries. The catalogue DTO v0.3 §6 describes `POST /api/v1/downloads`, `GET /api/v1/downloads/{id}`, commit and release, with URL renewal under the same reservation. The Windows candidate at `c34fc35` consumes that DTO.

A direct signed GET URL is a bearer credential and can be replayed during its short TTL. It therefore does not by itself prove a single transfer. Credit accounting remains tied to one idempotent `download_id` reservation at the License Server/Worker boundary; a URL refresh reuses the same reservation. The client writes to `.part`, resumes via HTTP Range where the signed origin supports it, verifies exact SHA-256 and byte size, atomically renames, then submits commit evidence. Interruption or integrity failure leads to release/expiry according to the License Server's authoritative state machine. Do not promise byte-level one-time access from a presigned URL.

## Authorization and outage boundary

- Customer enters one OUMIJIA License Key at activation. The resulting short-lived catalogue session is a derived bearer credential, not a second customer-entered key.
- Catalogue reads may use the signed session token within its protocol TTL and audience.
- Reservation, commit and release remain License Server-authoritative; the Worker cannot fabricate quota approval from a local client counter.
- Offline Lease v2/device proof remains a separate, explicitly versioned capability. Its §14.4 statement (a valid unexpired grant may continue within remaining credits while Ubuntu is unavailable) must be reconciled with the older IA-02 fail-closed text by the owner before it is used to bypass a License Server reservation.
- No implicit offline grace is enabled by this decision. Worker/D1/R2 or customer Internet outages do not grant access to uncached R2 data.

## Required API/implementation gates

1. Implement DTO §6 lifecycle routes with strict session validation and License Server reservation/commit/release adapters. Until adapters are available, keep customer routes fail-closed.
2. Resolve version/publication/blob eligibility and verified immutable object metadata server-side; never accept R2 key from client.
3. Mint GET URL from R2 S3-compatible SigV4 signer with 30–300 second TTL, HTTPS exact R2 host, GET only; do not persist or log URL.
4. GET by same server-issued `download_id` may mint a fresh URL only while the same reservation is active. No second credit reservation.
5. Commit only after client reports exact SHA-256 and size. Treat assertion as client-reported evidence, not proof of EPLAN import or retained bytes.
6. Release is idempotent and cannot undo a committed reservation. Reservation expiry is terminal.
7. Validate Range/resume behavior with the actual signed R2 URL, including 206 append, 200 restart, 416 handling, URL refresh with same reservation, host/redirect policy, and SHA/size mismatch.
8. Keep offline-lease stream-proxy endpoint isolated or remove it after the direct-R2 flow has its own local integration evidence.

No Worker deployment, R2 bucket, paid resource, real License Server secret, main merge or Tool runtime/MSI/EPLAN change is authorized by this ADR.
\n\n## Legacy Offline Lease stream-proxy gate\n\nThe older `/api/v1/offline/download` Miniflare E2E route is explicitly gated by `APP_ENV=local` AND `OFFLINE_LEASE_LOCAL_ENABLED=true`. The Wrangler local config does not set the feature flag. Outside explicit local mode the route returns `503 CANDIDATE_ROUTE_DISABLED`. This proxy is an experiment only; it is not the approved direct-R2 release path.\n