# M3 — License Server & Telegram Sync Agent Protocol (AGENT-02 proposal)

- **Status:** DRAFT for cross-agent review (Issue #5 / Issue #6). Not frozen.
- **Owner of this document:** AGENT-02 (Backend / Ubuntu integration).
- **Related:** Issue #6 (AGENT-02), Issue #5 (ChatGPT), Windows Issue #9 (AGENT-01),
  `M3_EDGE_INTEGRATION_CONTRACT_DRAFT.md` (ChatGPT), `API_DTO_CONTRACT_v0.3.md`, `D1_TECHNICAL_DESIGN_v0.3.1.md`.
- **Implementation in this branch:** License Server prototype (`edzbot/license/`) and Sync Agent outbox
  (`edzbot/sync_agent/`) with local tests only. No production service, Cloudflare resource or Telegram
  session is used.

## 1. Trust boundary

| Party | Responsibility |
|---|---|
| Windows Tool | Enters **one License Key**, stores it in the OS credential store, downloads EDZ from R2, verifies SHA/size. |
| Cloudflare Worker | Public API, catalogue eligibility, calls the License Server server-to-server, signs R2 URLs. |
| License Server (Ubuntu) | License/device authority, quota reservation/commit/release. Never handles EDZ bytes. |
| Telegram Sync Agent (Ubuntu) | Private Telegram access, metadata events, R2 cache-fill transfers through a Worker-issued adapter. |
| D1 / R2 (Cloudflare) | Catalogue metadata / private binary cache. Owned by ChatGPT workstream. |

The customer never authenticates to Telegram and never needs a second API key.

## 2. Customer activation and session

### 2.1 Activation (Worker → License Server)

`POST /internal/v1/licenses/activate`

```json
{ "license_key": "<customer key, transient>", "device_id": "<stable installation id>", "client_version": "0.8.0.8" }
```

Response `200`:

```json
{ "license_ref": "lic_<opaque>", "session_token": "oumj1.<payload>.<sig>",
  "expires_at": "2026-12-12T10:00:00Z", "plan": "basic",
  "quota_limit": 3, "quota_window_seconds": 86400 }
```

Rules:
- The License Key is normalized (uppercase, spaces stripped) and hashed with HMAC-SHA256 under a server pepper. The raw key is never stored, logged, echoed or put in D1/R2/snapshots.
- `device_id` is hashed with a different HMAC domain. One license binds exactly one device hash; a different device returns `DEVICE_MISMATCH`; re-activation from the same device is idempotent.
- Errors: `INVALID_LICENSE_KEY` (unknown or malformed), `LICENSE_EXPIRED`, `LICENSE_REVOKED`, `DEVICE_MISMATCH`, `INVALID_CLIENT_VERSION`, `UNKNOWN_PLAN`.

### 2.2 Session token

Format: `oumj1.<base64url(payload)>.<base64url(HMAC-SHA256(secret[kid], "oumj1."+payload))>`

Payload claims: `sub` (license_ref), `dev` (device hash), `aud` ("edz-catalog"), `iat`, `exp`, `jti`, `plan`, `kid`.

- TTL 1 hour; the Windows client refreshes by re-running activation with the stored License Key (no second credential).
- The License Server keeps a `sessions` row for revocation; the Worker may validate the signature locally and must call the License Server on revocation-sensitive operations (activation, reservation).
- Key rotation: multiple `kid` secrets may be configured simultaneously; verification accepts any configured `kid`, issuance uses the active one.
- The token is a transport credential: never placed in URLs, logs, crash reports or catalogue files.

## 3. Worker ↔ License Server authentication

HMAC-SHA256 request signing with a dedicated shared secret (configured separately on both sides, never in Git):

```
X-OUMIJIA-Timestamp: <unix seconds>
X-OUMIJIA-Nonce: <8..64 chars, single use>
X-OUMIJIA-Signature: hex(HMAC-SHA256(secret,
    METHOD + "\n" + path + "\n" + timestamp + "\n" + nonce + "\n" + hex(SHA-256(body))))
```

- Reject timestamps outside ±300 s and replayed nonces (`UNAUTHORIZED_STALE`, `UNAUTHORIZED_REPLAY`).
- Secret rotation: accept the previous secret for a bounded overlap window; document the switch date.
- mTLS is an alternative if AGENT-02 can operate a certificate lifecycle; HMAC is the default because it needs no CA.

## 4. Reservation API

### 4.1 Reserve

`POST /internal/v1/reservations`

```json
{ "session_token": "oumj1...", "version_id": "<opaque>", "idempotency_key": "<8..128 chars>",
  "expected_sha256": "<64 lowercase hex>", "expected_size_bytes": 123456 }
```

Response `200`:

```json
{ "reservation_id": "res_<opaque>", "state": "RESERVED", "expires_at": "...",
  "expected_sha256": "...", "expected_size_bytes": 123456, "created_at": "...", "committed_at": null }
```

- `expected_sha256`/`expected_size_bytes` come from the Worker's verified catalogue record. This is what makes a later commit check meaningful; without them the server could not verify the client report.
- The Worker must not issue an R2 URL before a successful reserve.
- Same `(license, idempotency_key)` + same payload returns the stored reservation (any state). Same key + different payload → `IDEMPOTENCY_CONFLICT`.
- Quota check counts committed charges in the plan's rolling window plus live `RESERVED` rows.

### 4.2 Commit

`POST /internal/v1/reservations/{reservation_id}/commit`

```json
{ "session_token": "oumj1...", "sha256": "<client-reported>", "size_bytes": 123456 }
```

- Only a live reservation may commit; exact match with the reservation's expected SHA/size is required (`HASH_MISMATCH` otherwise, no charge).
- Replaying the same values is idempotent; different values after commit → `COMMIT_CONFLICT`.
- Expired reservation → state `EXPIRED`, `RESERVATION_EXPIRED`.
- The client SHA/size report is an **assertion**: it does not prove EPLAN import or long-term retention.

### 4.3 Release

`POST /internal/v1/reservations/{reservation_id}/release` `{ "session_token": "oumj1...", "reason": "<1..64 chars>" }`

- `RESERVED → RELEASED`; replay returns the same row; committed reservations cannot be released (`CANNOT_RELEASE_COMMITTED`).

### 4.4 State machine

```
RESERVED ──commit──▶ COMMITTED
   │  │
   │  └──release──▶ RELEASED
   └──expiry──▶ EXPIRED
COMMITTED / RELEASED / EXPIRED are terminal.
```

A sweeper expires stale reservations; there is no charging before `COMMITTED`.

## 5. Quota policy

- `plans(plan, quota_limit, quota_window_seconds, max_devices=1)`.
- **AMBIGUOUS (owner decision required):** the exact rolling window and tier definitions are not specified in the approved material. The prototype uses a configurable rolling window and must not be read as an approved commercial rule.
- Concurrency: reservations are serialized by SQLite `BEGIN IMMEDIATE` plus unique constraints; concurrent reserves never exceed the limit (tested).

## 6. Sync Agent ↔ Worker ingestion (proposed; mock in this branch)

### 6.1 Metadata events

`POST /internal/v1/catalog/events` (idempotent, versioned):

```json
{ "schema_version": 3, "events": [ { "event_id": "ev_<hash>", "entity_type": "catalog_artifact",
  "entity_id": "<opaque>", "entity_revision": 1, "operation": "UPSERT|TOMBSTONE",
  "payload": { "availability": "AVAILABLE|UNAVAILABLE", "sha256": "<64 hex>", "size_bytes": 1,
               "part_key": "...", "reason": "SOURCE_FILE_MISSING" } } ] }
```

- `event_id` is derived from `(entity_type, entity_id, entity_revision, canonical payload)`, so a replayed event is deduplicated server-side.
- The outbox checkpoint advances only over a contiguous SENT prefix; retries keep the same `event_id`.
- Transient failures use bounded exponential backoff; permanent 4xx failures stop (`FAILED`), never a blind retry; Telegram FloodWait is never retried by the outbox itself.
- The private provenance fields are accepted only on this authenticated endpoint and never copied into customer DTOs.

### 6.2 Cache-fill jobs

- `POST /internal/v1/cache-jobs/claim` → one job with lease `{job_id, object_key, expected_sha256, expected_size, upload_url, lease_expires_at}`.
- `POST /internal/v1/cache-jobs/{job_id}/complete` → `{sha256, size_bytes, verification_evidence}`.
- `POST /internal/v1/cache-jobs/{job_id}/fail` → `{reason, retryable}`.

The Agent implements only a **pluggable transfer adapter** (`edzbot/sync_agent/transfer.py`): claim, upload, complete, fail. The Worker owns the signed upload URL and R2 state; the Agent never stores Cloudflare S3 credentials and never mutates R2 outside the adapter.

## 7. Error codes

| Code | HTTP | Meaning |
|---|---|---|
| `INVALID_LICENSE_KEY` | 401 | malformed or unknown key |
| `LICENSE_EXPIRED` / `LICENSE_REVOKED` | 403 | license not usable |
| `DEVICE_MISMATCH` | 403 | different device bound |
| `INVALID_CLIENT_VERSION` | 400 | not canonical 4-part |
| `UNKNOWN_PLAN` | 409 | plan missing |
| `UNAUTHORIZED*` | 401 | bad/expired/revoked session or signature |
| `UNAUTHORIZED_STALE` / `UNAUTHORIZED_REPLAY` | 401 | clock window / nonce replay |
| `INVALID_*` | 400 | request field invalid |
| `UNKNOWN_RESERVATION` | 404 | not found |
| `IDEMPOTENCY_CONFLICT` | 409 | same key, different payload |
| `COMMIT_CONFLICT` | 409 | different values after commit |
| `RESERVATION_NOT_ACTIVE` / `RESERVATION_EXPIRED` | 409 | not live |
| `CANNOT_RELEASE_COMMITTED` | 409 | committed reservation |
| `HASH_MISMATCH` | 422 | client SHA/size differs from expected |
| `QUOTA_EXHAUSTED` | 429 | window limit reached |

## 8. Points to correct in the ChatGPT draft (Issue #5)

1. The draft's `Authorization: Bearer <api-key>` wording must stay a **session token**, never a second customer credential.
2. `reserve` must carry `expected_sha256`/`expected_size_bytes` from the verified catalogue record, otherwise `commit` cannot check the client report.
5. `POST /internal/v1/catalog/events` must be explicitly idempotent on `event_id` and `(entity_type, entity_id, entity_revision)`.
6. The download sequence should check eligibility (searchable) before availability, then License reserve, then URL (see §4 / DTO §6.4).
7. The draft should state that the sync agent's cache-fill authorization is a scoped one-object URL, never bucket credentials.

## 10. IA alignment (M3_INTEGRATION_ALIGNMENT.md)

The shared cross-language vectors are consumed directly from `contracts/m3/m3_cross_language_vectors.v1.json` (the same file is mirrored in the Windows and Cloudflare repositories; no private copy is kept).

- **IA-01 License Key refresh:** OWNER DECISION. Either the customer re-enters the key explicitly, or the owner approves OS-vault persistence. The prototype never persists the raw key; no silent persistence.
- **IA-02 Session revocation:** activation, reservation, commit and release always call the License Server. Read-only catalogue requests may verify the token locally until expiry (cache TTL = token lifetime, max 1 h). Revocation is authoritative at the next server call. Outage: downloads fail closed (no reserve, `503`), local catalogue reads may continue with an unexpired token. Offline grace: OWNER DECISION (default 0).
- **IA-03 Quota:** the `3 / 86400` example is ILLUSTRATIVE ONLY, not approved policy. Owner decides tiers and the rolling window.
- **IA-04 Device ID:** OWNER DECISION (installation id vs hardware-derived, reinstall/restore, owner-controlled rebind). The prototype hashes the stable id the client supplies and binds one device per license.
- **IA-05 Reservation:** terminal-state replay returns the terminal row (`RELEASED`/`EXPIRED`) and never re-reserves; a commit replay with identical SHA/size is idempotent; an ambiguous commit is retried with the same reservation id and values. A signed URL TTL must be shorter than the reservation's remaining lifetime; if the reservation expires, the Worker must re-reserve.
- **IA-06 Event identity v2:** canonical payload is UTF-8 JSON with sorted keys, no whitespace, `ensure_ascii=false`, integers only. Identity = SHA-256 over the length-prefixed tuple `(oumj-event-v2, entity_type, entity_id, revision, operation, payload_sha256)`; `event_id = "ev2_" + hex`. Tuple conflict (same entity/revision, different operation or payload) is rejected, never merged. Payload limit 64 KiB, batch limit 500 events.
- **IA-07 Cache fill:** the Agent never receives a raw R2 `object_key`. It receives an opaque `job_handle` and a one-object scoped `upload_authorization`; the Worker keeps the object key and verifies completion.
- **IA-08 Snapshot barrier:** on `503 SNAPSHOT_BUILD_IN_PROGRESS` the outbox keeps the event `PENDING`, does not advance the contiguous SENT checkpoint, honors `Retry-After`, and retries the same `event_id` with identical payload bytes.
- **Snapshot builder (Ubuntu):** restartable through Worker export pages and scoped upload URLs only (no D1/R2 credentials). Pages and shards are checkpointed; a lost lease/fence aborts the build and `READY` is never finalized without a live fence (the Worker verifies the fence at publication).


## 9. Open questions (owner / cross-agent)

- Exact rolling quota window and plan tiers (commercial rule).
- License Key format and issuance process; who operates the License Server database backups.
- Whether the Worker validates the session token locally (signature only) or calls the License Server on every request.
- Device ID semantics (install id vs hardware-derived); re-binding / lost-device policy.
- Secret rotation schedule for the Worker↔License Server HMAC and the session signing keys.
- Whether the sync agent events include private provenance directly or only opaque references.
