# M3 Edge Integration Contract — Draft for cross-agent review

**Status:** DRAFT / PARTIALLY OWNER-DECIDED — release-after-COMMITTED row 5 approved 2026-12-16; remaining shared contract NOT FROZEN  
**Owner:** ChatGPT (D1 + Cloudflare Workers + R2)  
**Related issues:** Backend #5 (ChatGPT), Backend #6 (AGENT-02), Windows #9 (AGENT-01)  
**Baseline:** M1 owner decisions D-01..D-10 approved; M2 final local validation. No production API/resource is deployed.

This document remains a coordination proposal. The Owner has approved the specific release-after-COMMITTED behavior recorded in §3; that approval does not freeze the full API/SQL contract. AGENT-01 must complete its client-side ACK and all three agents must consume the same golden fixtures before the shared contract is frozen or any customer integration ships.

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
4. License Server returns an opaque license reference and a signed session token bound to the license reference, device, audience and expiry.
5. AGENT-02's current proposal is token format `oumj1.<base64url(payload)>.<base64url(HMAC-SHA256(secret[kid], "oumj1."+payload))>`, 1-hour TTL, a key identifier (`kid`) and overlapping signing keys during rotation. This is a review proposal, not yet a frozen wire contract.
6. Worker returns the session token to Windows. Windows stores it in the OS-protected credential store and refreshes by re-activating with the original License Key only when necessary.

The raw key is transient input only: never persist it in D1, snapshots or R2; never log request bodies, headers or activation errors containing it. Worker must not echo the raw key in any response.

The current AGENT-02 proposal uses the License Server activation endpoint `POST /internal/v1/licenses/activate`; the customer-facing Worker endpoint remains `POST /api/v1/session/activate`. License Key normalization/hashing uses a server-side HMAC pepper; raw keys are transient and never stored or logged.

**Open for owner review:** License Key issuance/format, device ID semantics (stable installation ID versus hardware-derived identity), lost-device re-binding, token revocation policy and the exact commercial tier/quota window. Do not ship the prototype's quota defaults as approved commercial rules.

### Authenticated customer API

After activation, Windows sends the short-lived session token as a bearer credential. This is a transport token, not a second credential the customer must enter. Worker validates issuer/audience/expiry/device binding and the current supported-client policy. Never place the token in URLs, logs, crash reports or catalogue files.

## 3. Worker ↔ License Server — proposed internal API

All calls are server-to-server over HTTPS. The preferred proposal is HMAC-SHA256 request signing with a dedicated secret configured separately on Worker and License Server:
- `X-OUMIJIA-Timestamp`
- `X-OUMIJIA-Nonce`
- `X-OUMIJIA-Signature`

Use the canonical signing input proposed by AGENT-02:

```text
METHOD + "\\n" + path + "\\n" + timestamp + "\\n" + nonce + "\\n" + hex(SHA-256(exact_request_body))
```

The current proposal uses a ±300-second timestamp window, an 8..64-character single-use nonce and key-rotation overlap. Reject stale timestamps and nonce replay with stable error codes. mTLS remains an alternative only if a certificate lifecycle is feasible. Do not put secrets in GitHub or source code.

### Reservation

`POST /internal/v1/reservations`

Request fields (draft):
- `license_ref` — opaque reference from the validated session, never the raw License Key;
- `device_id`;
- `version_id`;
- `idempotency_key`;
- `expected_sha256` and `expected_size_bytes`, obtained from the Worker's verified D1 catalogue/blob record (never supplied by the customer).

Response fields (draft):
- `reservation_id`;
- `state` (`RESERVED`);
- `expires_at`.

Worker MUST NOT issue a signed R2 URL before a successful reservation. Same `(license_ref, idempotency_key)` + same payload returns the original reservation; same key + different payload returns `IDEMPOTENCY_CONFLICT`. Quota admission counts committed charges in the configured plan window plus live RESERVED rows; this must be concurrency-safe. The exact plan limits and rolling window remain an owner decision.

For deferred authorization polling and reconciliation, Worker uses the Backend's read-only `GET /internal/v1/reservations/{download_id}` endpoint. It signs the exact GET path with an empty request body using the internal HMAC headers and sends the customer session token only in `X-OUMIJIA-Session-Token`; the session token MUST NOT appear in the URL or query string. The `download_id` is the Backend's `reservation_id` alias. Worker must reconcile the Backend terminal DTO before relying on a possibly stale D1 state/expiry mirror; an authoritative COMMITTED state remains COMMITTED even if the Worker lost the original commit response.

### Commit and release

- `POST /internal/v1/reservations/{reservation_id}/commit` with client-reported `sha256` and `size_bytes`.
- `POST /internal/v1/reservations/{reservation_id}/release` with a bounded reason code.

The License Server commits quota only for a live reservation and an exact expected SHA/size match. Client SHA/size is an assertion from the client; it does not prove EPLAN import or long-term retention. Define reservation expiry, duplicate commit, commit-vs-release races and timeout recovery in AGENT-02's tests.

**Open for AGENT-02:** exact route/body/error DTOs, signing and key rotation, idempotency persistence, reservation TTL, quota-window semantics and concurrent reservation rules. Existing commercial quota values must be read from approved owner decisions; do not infer an unspecified rolling interval.


### Reservation terminal-state contract — Owner decision recorded 2026-12-16

The Owner explicitly approved **Option A** for release after a reservation has already reached COMMITTED:

- A release request for COMMITTED returns **HTTP 200** with the existing persisted `COMMITTED` DTO and the same `download_id`.
- It is an idempotent no-op. It MUST NOT undo the commit, transition the reservation to RELEASED, refund/decrement quota, create a compensating quota event, or charge again.
- Repeated release calls after COMMITTED continue to return the same COMMITTED result.
- If a commit/release race resolves to COMMITTED, COMMITTED remains terminal and authoritative.

The cross-agent lifecycle mapping is:

| Case | Public HTTP | Public code/state | Required semantics |
|---|---:|---|---|
| Quota exhausted | 429 | `LIMIT_REACHED` | Distinct from invalid license; `details.retry_after` may be seconds until the current entitlement period ends when Backend can calculate it. |
| Exact commit replay | 200 | `COMMITTED` | Return the stored result; no second quota charge. |
| Changed SHA-256 or size after commit | 409 | `COMMIT_CONFLICT` | Never charge again or overwrite the committed evidence. |
| Commit after RELEASED | 409 | `RESERVATION_NOT_ACTIVE` | Terminal; no charge. |
| Commit after EXPIRED | 410 | `RESERVATION_EXPIRED` | Terminal; no charge. Backend HTTP adapter must map the service error to 410. |
| Release after COMMITTED | 200 | `COMMITTED` | **Owner-approved idempotent no-op; no refund or state transition.** |
| Repeated release after RELEASED/EXPIRED | 200 | Same terminal state | Idempotent replay of the persisted terminal DTO. |
| Commit vs release race | One terminal result | `COMMITTED` or `RELEASED` | Exactly one winner; quota is charged iff COMMITTED wins. |
| Signed URL deferred | 202 | `RESERVED`, `url:null` | Worker returns only when explicitly deferred; Windows polls GET for the same `download_id`, never creates a replacement reservation. |

This is an approved row-level decision, **not** a full API freeze. Numeric FREE/VIP tier quotas, any quota-window length not already settled by prior Owner decisions, device policy and the remaining customer DTO details are not changed by this decision. Backend may compute `retry_after` from the current entitlement-period end, but must not invent plan limits. The overall public API remains DRAFT until AGENT-01 ACKs the client mapping and the three agents validate the same golden fixtures.

## 4. Telegram Sync Agent ↔ Worker internal ingestion — proposal

AGENT-02 owns the Sync Agent; ChatGPT owns the Worker/D1 side. The Agent must not connect directly to a production D1 database.

Proposed internal interface groups:
- `POST /internal/v1/catalog/events`: versioned event batches with two deduplication constraints: exact `event_id`, and `(entity_type, entity_id, entity_revision)`. An identical replay returns an explicit duplicate result; reuse of the same identity with a different canonical payload returns a conflict and never silently overwrites. Private provenance is accepted only on this authenticated internal endpoint and is never copied into customer DTOs.
- Proposed request limits for the current integration: total HTTP body at most 64 KiB (matching AGENT-02's current License/Sync HTTP server limit); each canonical event payload at most 48 KiB; a batch is bounded by the serialized body size rather than relying on an event count alone. The D1 payload column independently rejects payload_json over 64 KiB. The Worker must reject over-limit requests before D1 writes.
- The Sync Agent outbox advances its checkpoint only over a contiguous SENT prefix; retries preserve the same event_id.
- `POST /internal/v1/cache-jobs/claim`: claim one eligible R2 fill job under a lease and return a one-object, short-lived upload URL plus expected SHA/size.
- `POST /internal/v1/cache-jobs/{job_id}/complete`: report SHA-256, size and verification evidence. The Worker independently verifies the stored object checksum/size before D1 changes the blob to AVAILABLE.
- `POST /internal/v1/cache-jobs/{job_id}/fail`: report retryable/permanent failure and a bounded reason code.

AGENT-02's current adapter proposal is `edzbot/sync_agent/transfer.py` (claim / upload / complete / fail). It must not hold bucket credentials or mutate arbitrary R2 keys. The final contract must define exact DTOs, maximum sizes, lease expiry/renewal, replay protection, retry/backoff and reconciliation.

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

1. Validate the License-Key-backed session and canonical client version.
2. Resolve the requested opaque `version_id`.
3. Check `v_catalog_searchable` (identity, publication proof, validation visibility and quarantine).
4. Check blob availability and exact verified SHA/size. `PENDING_CACHE` and `UNAVAILABLE` must return before quota reservation.
5. Create idempotent License Server reservation including expected SHA-256 and size from the verified catalogue record.
6. Only after reserve succeeds, issue a short-lived signed R2 GET URL.
7. Windows downloads to `.part`, verifies bytes and SHA-256, then atomically renames and posts a completion assertion.
8. License Server commits only when client-reported SHA/size equal the reservation's expected SHA/size; otherwise no quota charge and a stable HASH_MISMATCH/COMMIT_CONFLICT result.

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
- The overall API/SQL contract remains DRAFT / NOT FROZEN. The release-after-COMMITTED behavior in §3 is the sole lifecycle row explicitly Owner-approved so far; other rows must follow the approved matrix and shared fixture review.
- Quota tiers/window, device re-binding and License Key issuance are owner decisions; a configurable prototype setting is not a commercial approval.
- No Cloudflare resource creation, bucket activation, remote D1, Worker deployment, Paid plan change or billing operation is authorized by this document.

## 9. AGENT-02 protocol review

AGENT-02 reviewed this draft in Backend Issue #5 and supplied the companion protocol proposal:
https://github.com/wuwenhou/oumijia-edz-python/blob/agent/m3-license-server-telegram-sync/docs/proposals/d1-r2-v0.3/M3_LICENSE_SERVER_PROTOCOL.md

The current Cloudflare draft adopts the following technical clarifications for cross-review: License-Key-only activation with a 1-hour signed session-token proposal; Worker↔License Server HMAC canonicalization with ±300-second window and one-time nonce; reservation carries expected SHA/size; event deduplication uses both event_id and entity revision; cache-fill uses a scoped one-object URL. These remain DRAFT pending AGENT-01 review and owner decisions.
- No production Ubuntu service, database or Telegram source/channel operation is authorized.


## 10. Snapshot consistency barrier — new M3 draft

A high watermark by itself is not a consistent multi-page snapshot cut if catalogue rows can be updated while the builder reads pages. The M2 schema has a sync-event watermark, but not every customer-visible row is versioned for historical reads. M3 therefore introduces a short-lived **snapshot build write barrier** rather than pretending the watermark alone provides MVCC.

Implementation in the Cloudflare branch:
- Additive D1 migration `cloudflare/edz-edge-worker/migrations/0002_snapshot_consistency_lock.sql`.
- A singleton `catalog_snapshot_build_lock` row records build ID, owner, monotonically increasing fence token, the captured internal event watermark, and expiry.
- BEFORE triggers gate INSERT/UPDATE/DELETE on catalogue, provenance, validation, availability and sync-event tables (23 tables / 69 triggers).
- D1.batch writers are atomic: if a row write is followed by an event insert and the write gate rejects either statement, the whole batch rolls back.
- When the lease expires, writes can resume. A builder with an expired/superseded fence cannot publish READY or release a successor's lock.
- The SQLite export itself runs in a bounded external process, not one Worker request. The Worker owns the D1 lock, paginated read/export API, R2 signing/verification and final READY transition.

### Proposed builder sequence

1. Authenticated snapshot builder calls `POST /internal/v1/snapshots/lock`. Worker atomically acquires the lease and captures the current `high_watermark_seq`; the raw sequence is never returned.
2. Worker returns `build_id`, `fence_token`, expiry, a signed opaque watermark token, and the compression formats currently allowed by the Windows release gate.
3. Builder renews the lease before expiry. It fetches bounded pages through an internal endpoint. Each page request is bound to build ID + fence token + opaque watermark; an expired/lost lease returns `409 SNAPSHOT_BUILD_LEASE_LOST` and export must stop.
4. AGENT-02's durable outbox retains event batches when the Worker returns `503 SNAPSHOT_BUILD_IN_PROGRESS` with `Retry-After`; it must not advance the contiguous SENT checkpoint until accepted.
5. Builder writes a staged SQLite snapshot locally, applies indexes, runs SQLite integrity_check, checks the exact record count and hashes each shard. It uploads each shard using a scoped one-object R2 URL, not bucket credentials.
6. Worker verifies each R2 object size + provider SHA-256, registers exact shard metadata as BUILDING, and transitions READY only while the same live fence token owns the lock and D1 trigger checks pass.
7. Worker releases the lease. AGENT-02 flushes queued outbox events; their event sequences are greater than the snapshot watermark and can become future delta batches.

Delta serving remains disabled until interrupted export/retry, outbox flush, tombstones, replay and atomic Windows replacement are tested end-to-end.

### Format decision still open

M2 proved the Windows search provider only at benchmark level; it did not prove a packaged Zstandard runtime inside EPLAN. The manifest supports `zstd`, `zip` or `none`, and R2 key generation matches the selected compression. Do not default a production snapshot to `.sqlite.zst` until AGENT-01 verifies it in the target EPLAN host. ZIP/deflate is a compatibility fallback only after agreement.

This barrier intentionally pauses catalogue writes during snapshot creation. It does not pause read/search requests. Snapshot build duration must be measured on a small sample first; if pauses are too long, a versioned/MVCC export model should be designed and approved instead of weakening the consistency gate.


## 11. Service-HMAC compatibility note

The current AGENT-02 implementation uses BaseHTTPRequestHandler self.path, which includes the query string, in the signed canonical input. Cloudflare must sign and verify the same path+query bytes. The service request protocol currently has no key-id header; during rotation the License Server can accept the active and previous shared secrets for a bounded overlap. This is distinct from the session-token format, whose payload includes kid.


## 11. External snapshot builder API — proposal for AGENT-02/AGENT-01 review

**Status: proposed only; no route is enabled and no endpoint path is frozen.** The Ubuntu builder is an untrusted, restartable worker. It receives bounded customer-safe pages from the Worker and never receives D1 credentials, R2 bucket credentials, raw source-chat identifiers, raw object keys, or License Server secrets.

### 11.1 Build lease lifecycle

Proposed private HMAC-authenticated operations:

- `POST /internal/v1/snapshots/builds/acquire`: request `build_id`, `lease_owner`, `lease_ttl_seconds`. Worker returns the lease's `build_id`, `fence_token`, `expires_at`, and an **opaque** `snapshot_watermark`. Raw `snapshot_watermark_seq` is internal to Worker/D1 and MUST NOT cross the API.
- `POST /internal/v1/snapshots/builds/{build_id}/renew`: requires exact `fence_token`; returns new expiry. A lost/expired/superseded lease returns 409 `SNAPSHOT_BUILD_LEASE_LOST`.
- `POST /internal/v1/snapshots/builds/{build_id}/release`: exact build id + owner + fence; idempotent only for the same completed lease. A stale builder cannot release a successor's lease.

Proposed TTL is 600 seconds, renewable within the existing 60–3600 second lock bounds. Builder renews well before expiry and aborts immediately on any renewal failure. No automatic retry may continue export after lease loss.

### 11.2 Bounded export pages

Proposed private read operation:

- `GET /internal/v1/snapshots/builds/{build_id}/pages/catalog?limit=500&cursor=<opaque>`
- `limit` defaults to 500 and is bounded to 1..500. No OFFSET and no unbounded response.
- First page is tied to the lease's captured watermark. Subsequent cursors are authenticated, opaque, bound to build id + fence + watermark + schema version, and cannot be reused by another build.
- Worker asserts the live fence before every page read. A stale lease returns 409 `SNAPSHOT_BUILD_LEASE_LOST`; a cursor/build mismatch returns 400; an expired snapshot cursor returns 410 `SNAPSHOT_CURSOR_EXPIRED`.
- Rows are selected only from the agreed customer-visible projection (derived from canonical visibility views); never export private Telegram/source IDs, internal source paths, R2 object keys, license references, device IDs, signing material, or internal operator notes.
- Response includes `schema_version`, `snapshot_watermark` (opaque), `items`, and `next_cursor`. It MUST NOT include the raw D1 event sequence or a customer-visible internal row identifier that can be used to infer private ingestion order.

The precise projection, stable ordering key, and customer SQLite table/index schema must be approved jointly with AGENT-01 before implementation. Do not export the full M1 operational schema to clients.

### 11.3 Builder and publication

1. Builder acquires the lease and records the opaque watermark.
2. Builder pages all approved projection rows to a local staging SQLite database in deterministic key order. It writes bounded batches and never accumulates the full catalogue in RAM.
3. Builder runs SQLite `PRAGMA integrity_check`, foreign-key checks where applicable, row-count reconciliation, schema-version validation and deterministic index creation.
4. Builder emits immutable shards with a manifest containing shard number, SHA-256, byte size, row count, schema version, generation time, minimum client version and opaque watermark. Manifest hashing uses canonical UTF-8 JSON rules from section 10.
5. Builder obtains one-object, short-lived R2 PUT authorization from Worker for each deterministic snapshot shard key. It uploads directly to R2 and does not receive bucket credentials.
6. Worker independently verifies provider SHA-256 and byte size for every shard; only then can the existing registry transition the snapshot to READY under the same live fence.
7. Builder releases the lease after finalization. If the lease is lost at any point, it stops, marks local output abandoned and MUST NOT publish READY.

The Windows M3 report confirms `deflate` codec verification and reports `zstd` as `ZSTD_CODEC_NOT_VERIFIED`; therefore this draft selects **ZIP/deflate as the only candidate codec** for the first snapshot integration. Zstd stays disabled unless a supported EPLAN runtime is separately proven. Windows integration is still NOT READY: add-in lifecycle, atomic swap under an open EPLAN process, MSI upgrade/rollback and full end-to-end remain untested.

### 11.4 Ingestion behavior during the write barrier

While a snapshot build lease is live, catalog-mutating ingestion requests return HTTP 503 with code `SNAPSHOT_BUILD_IN_PROGRESS` and a bounded `Retry-After`. AGENT-02 MUST retain all affected outbox events as pending, not mark them SENT, not advance its contiguous SENT checkpoint, and retry the exact same `event_id` and canonical payload after the lock clears. The Worker must preserve idempotent event acceptance.

### 11.5 Decisions required before implementation

- **AGENT-02:** confirm its outbox's contiguous checkpoint remains unchanged on 503; confirm it can host a restartable Ubuntu snapshot builder using only these Worker APIs; confirm the lease-loss abort behavior; provide the exact event ingestion retry semantics.
- **AGENT-01:** approve the exact exported SQLite projection/schema, stable sort key, manifest canonicalization and ZIP/deflate container/codec details; state the exact filename_key_v1 sentinel decision and provide shared Unicode/path vectors.
- **Owner:** approve the minimum supported client version and any customer-visible validation fields. Commercial quota/device rebinding remains a separate owner decision.

No remote Cloudflare resource, R2 object, Worker deployment, live Telegram data or production service is part of this proposal.
