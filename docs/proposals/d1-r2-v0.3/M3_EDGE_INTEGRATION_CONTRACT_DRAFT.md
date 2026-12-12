# M3 Edge Integration Contract — Draft for cross-agent review

**Status:** DRAFT / NOT FROZEN  
**Owner:** ChatGPT (D1 + Cloudflare Workers + R2)  
**Related issues:** Backend #5 (ChatGPT), Backend #6 (AGENT-02), Windows #9 (AGENT-01)  
**Baseline:** M1 owner decisions D-01..D-10 approved; M2 final local validation. No production API/resource is deployed.

This document is a coordination proposal. AGENT-02 and AGENT-01 must review it and propose corrections before either side freezes DTOs or ships an integration.

## 1. Product and trust boundaries

- Customer enters one OUMIJIA License Key. The customer must not be asked for a second API key and must not authenticate to Telegram.
- Telegram session/source identifiers remain private to the Sync Agent and backend database. They never appear in customer DTOs, logs or Windows catalog files.
- D1 is the catalogue/control plane. R2 is a private binary and snapshot/delta cache. Telegram remains the authoritative EDZ source.
- Workers authorizes catalogue and download requests. Large EDZ bytes travel directly between Windows and R2, or between the Sync Agent and R2; they are not proxied through Workers or the License Server.
- D1's canonical views `v_catalog_searchable` and `v_catalog_downloadable` remain the authority for publication/evidence/quarantine eligibility. Worker code must not reimplement those predicates.
- Compatibility remains DRAFT / default-DENY / empty until an explicit owner release approval.

## 2. Customer activation and session — proposal

### Activation

`POST /api/v1/session/activate`

Request:
```json
{
  "license_key": "<customer-entered-key>",
  "device_id": "<stable-installation-device-id>",
  "client_version": "MAJOR.MINOR.PATCH.BUILD"
}
```

Proposed behavior:
1. Worker validates request size, syntax and canonical client version.
2. Worker forwards the license key over HTTPS to the License Server's private activation endpoint using service-to-service authentication.
3. License Server validates the key, expiry/revocation, one-license/one-device binding and the owner-approved quota/tier policy.
4. License Server returns a short-lived session credential bound to an opaque license reference, device ID, audience and expiry. Prefer a signed, verifiable token so normal catalogue requests do not need a synchronous License Server round trip; AGENT-02 must recommend the signing format/key rotation strategy.
5. Worker returns the session credential to Windows. Windows stores it in the OS-protected credential store and refreshes/re-activates using the original License Key only when necessary.

The raw key is transient input only: never persist it in D1, snapshots or R2; never log request bodies, headers or activation errors containing it. Worker must not echo the raw key in any response.

**Open for AGENT-02:** token issuer/format, activation endpoint path, device ID semantics, token lifetime/refresh/revocation, and exact license policy. Do not implement a second customer API key.

### Authenticated customer API

After activation, Windows sends the short-lived session token as a bearer credential. This is a transport token, not a second credential the customer must enter. Worker validates issuer/audience/expiry/device binding and the current supported-client policy. Never place the token in URLs, logs, crash reports or catalogue files.

## 3. Worker ↔ License Server — proposed internal API

All calls are server-to-server over HTTPS. The preferred proposal is HMAC-SHA256 request signing with a dedicated secret configured separately on Worker and License Server:
- `X-OUMIJIA-Timestamp`
- `X-OUMIJIA-Nonce`
- `X-OUMIJIA-Signature`

Signature input must canonically bind method, path, timestamp, nonce and SHA-256 of the exact request body. Enforce a short timestamp window and one-time nonce/replay detection. mTLS is an alternative if AGENT-02 has a feasible certificate lifecycle. Do not put secrets in GitHub or source code.

### Reservation

`POST /internal/v1/reservations`

Request fields (draft):
- `license_ref` — opaque reference from the validated session, never the raw License Key;
- `device_id`;
- `version_id`;
- `idempotency_key`.

Response fields (draft):
- `reservation_id`;
- `state` (`RESERVED`);
- `expires_at`.

Worker MUST NOT issue a signed R2 URL before a successful reservation. Same idempotency key + same payload returns the original reservation; same key + different payload returns an idempotency conflict.

### Commit and release

- `POST /internal/v1/reservations/{reservation_id}/commit` with client-reported `sha256` and `size_bytes`.
- `POST /internal/v1/reservations/{reservation_id}/release` with a bounded reason code.

The License Server commits quota only for a live reservation and an exact expected SHA/size match. Client SHA/size is an assertion from the client; it does not prove EPLAN import or long-term retention. Define reservation expiry, duplicate commit, commit-vs-release races and timeout recovery in AGENT-02's tests.

**Open for AGENT-02:** exact route/body/error DTOs, signing and key rotation, idempotency persistence, reservation TTL, quota-window semantics and concurrent reservation rules. Existing commercial quota values must be read from approved owner decisions; do not infer an unspecified rolling interval.

## 4. Telegram Sync Agent ↔ Worker internal ingestion — proposal

AGENT-02 owns the Sync Agent; ChatGPT owns the Worker/D1 side. The Agent must not connect directly to a production D1 database.

Proposed internal interface groups:
- `POST /internal/v1/catalog/events`: idempotent, versioned metadata/publication/evidence events. Event identity and entity revision must match the D1 sync invariants. Private provenance is accepted only on this authenticated internal endpoint and is never copied into customer DTOs.
- `POST /internal/v1/cache-jobs/claim`: claim one eligible R2 fill job under a lease.
- `POST /internal/v1/cache-jobs/{job_id}/complete`: report verified object SHA-256, size and transfer/read-back verification evidence.
- `POST /internal/v1/cache-jobs/{job_id}/fail`: report retryable/permanent failure and safe reason code.

The final contract must define schemas, maximum request sizes, event batches, lease expiry/renewal, idempotency, replay protection, retry/backoff and reconciliation before implementation.

## 5. Direct R2 transfer — proposal

1. Worker creates/claims a fill job from D1 using the canonical SHA/size/object key.
2. Worker returns a short-lived upload authorization to the private Sync Agent. The authorization is scoped to exactly one deterministic object key and operation; it is not a bucket credential.
3. Agent downloads the private Telegram source, confirms source byte size and SHA-256, and streams bytes directly to R2. Large files use multipart/resumable upload where justified.
4. Agent verifies the stored object end-to-end (including read-back SHA/size) or supplies evidence from a separately verified provider checksum mechanism. R2 ETag alone is never treated as SHA-256.
5. Worker verifies job/lease/current D1 blob state and confirms object size/metadata before transitioning the D1 blob to AVAILABLE. A stale lease holder must not complete a job.
6. Windows receives a short-lived signed GET URL only after eligibility, availability and License Server reservation pass. Windows downloads directly from R2 to a temporary file, verifies expected SHA/size and atomically renames it.

Never proxy EDZ binary payloads through Workers or Ubuntu. Do not expose internal object keys or signed URLs in search results or persistent DTOs. Signed URL query material is never logged.

**Open for AGENT-02:** how the Sync Agent receives the scoped upload URL, its transfer/retry capability and its preferred streaming/multipart implementation.  
**Open for ChatGPT:** choose and test the exact SigV4 signing path and R2 object verification implementation in local mocks before live bucket use.

## 6. Customer download sequence

1. Validate session and canonical client version.
2. Resolve requested opaque `version_id`.
3. Check `v_catalog_searchable`, validation visibility and quarantine.
4. Check blob availability and exact verified SHA/size. `PENDING_CACHE` and `UNAVAILABLE` must fail before quota reservation.
5. Create idempotent License Server reservation.
6. Only after reserve succeeds, issue a short-lived signed R2 GET URL.
7. Windows downloads to `.part`, verifies bytes and SHA-256, atomically renames, then posts completion assertion.
8. License Server commits or releases/expires the reservation according to the agreed state machine.

Same idempotency key returns the same download reservation; it must never double-charge. A refreshed URL uses the same reservation.

## 7. Snapshot and delta boundary

- First release bootstraps from a full immutable snapshot: manifest + deterministic shards, size/row-count/SHA checks, consistent data watermark, READY publication guard.
- Windows verifies every shard, validates the staged SQLite database and atomically swaps it into place. Interrupted updates leave the prior catalogue usable.
- Delta serving remains disabled until watermark consistency, tombstone handling, replay/idempotency and interrupted recovery all pass end-to-end.
- Never expose D1 raw `event_seq`; client cursor remains opaque and bound to snapshot, watermark, schema and expiry.

## 8. Security and operational rules

- No license keys, session tokens, HMAC secrets, Telegram credentials or signed URLs in GitHub, logs, metrics, snapshots or crash reports.
- No arbitrary object keys from the customer. Customer downloads reference opaque `version_id` only.
- D1 stores metadata and opaque object references, not EDZ binaries.
- R2 stays private; no public ACL/custom domain.
- No API/SQL contract is frozen by this draft.
- No Cloudflare resource creation, bucket activation, remote D1, Worker deployment, Paid plan change or billing operation is authorized by this document.
- No production Ubuntu service, database or Telegram source/channel operation is authorized.
