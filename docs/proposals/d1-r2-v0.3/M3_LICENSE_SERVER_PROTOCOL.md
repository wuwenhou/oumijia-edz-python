# M3 — License Server & Telegram Sync Agent Protocol (AGENT-02 proposal)

> **Status (2026-12-16):** §13 supersedes conflicting statements in §11.4 and §12 (period anchor = first successful activation, single `plans` quota source, no `credits_remaining`, expiry never returns credits, dedicated offline header + device proof). Issue #7 is the policy source of truth. D1 semantics remain unverified.
>
> **Owner-approved reservation contract (2026-12-16):** §4 and §7 were updated to the eight-row decision in [Issue #5 comment 7770508507](https://github.com/wuwenhou/oumijia-edz-python/issues/5#issuecomment-7770508507): LIMIT_REACHED/429 with `retry_after` to the period end, terminal replay rules, release-after-COMMITTED as a 200 no-op, and RESERVATION_EXPIRED/410 at the internal HTTP boundary. Shared fixtures: `contracts/m3/reservation_lifecycle_v1.json` and `contracts/m3/activation_session_v1.json`. Contract is **DRAFT / CANDIDATE** until AGENT-01 and AGENT-03 consume the same fixtures; it is NOT FROZEN.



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
| Windows Tool | Enters **one License Key**. Default behavior is transient entry/re-entry; OS-vault persistence is allowed only after an explicit owner decision. Downloads EDZ from R2 and verifies SHA/size. |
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

Illustrative response shape `200` (values and plan labels are examples only; commercial quota fields are intentionally omitted until approved):

```json
{ "license_ref": "lic_<opaque>", "session_token": "oumj1.<payload>.<sig>",
  "expires_at": "<RFC3339 UTC>", "plan": "<owner-configured plan>" }
```

The former `quota_limit=3` / `quota_window_seconds=86400` example is **illustrative only**, not an approved tier or rolling-window policy. Do not return or enforce those literal values as commercial policy unless the owner approves them.

Rules:
- The License Key is normalized (uppercase, spaces stripped) and hashed with HMAC-SHA256 under a server pepper. The raw key is never stored, logged, echoed or put in D1/R2/snapshots.
- `device_id` is hashed with a different HMAC domain. One license binds exactly one device hash; a different device returns `DEVICE_MISMATCH`; re-activation from the same device is idempotent.
- Errors: `INVALID_LICENSE_KEY` (unknown or malformed), `LICENSE_EXPIRED`, `LICENSE_REVOKED`, `DEVICE_MISMATCH`, `INVALID_CLIENT_VERSION`, `UNKNOWN_PLAN`.

### 2.2 Session token

Format: `oumj1.<payload_segment>.<signature_segment>`, where both segments are Base64URL without padding. The signing input is the exact ASCII byte sequence `oumj1.` followed by the encoded `payload_segment` (not the decoded JSON and not a reserialized payload). The signature is `Base64URLNoPadding(HMAC-SHA256(secret[kid], signing_input))`.

Payload claims: `sub` (license_ref), `dev` (device hash), `aud` (`edz-catalog`), `iat`, `exp`, `jti`, `plan`, `kid`.

- TTL is at most 1 hour. Refresh requires explicit License Key re-entry by default. OS-vault persistence is a separate OWNER DECISION; there is no silent persistence. The prototype does not persist the raw key.
- The License Server is authoritative for activation, reservation, commit and release. Those operations always call the License Server; a locally verified signature is not sufficient to authorize them. Read-only catalogue requests may validate a token locally until its expiry (maximum cache lifetime 1 hour).
- On License Server outage, downloads fail closed (no reserve/commit/release; return a retryable 503). Read-only catalogue access may continue only with an unexpired token. Offline grace remains an OWNER DECISION and defaults to zero.
- The License Server keeps a `sessions` row for revocation. Revocation is authoritative on the next server-authoritative operation.
- Key rotation: multiple `kid` secrets may be configured simultaneously; verification accepts any configured `kid`, issuance uses the active one.
- The token is a transport credential: never placed in URLs, logs, crash reports or catalogue files.

## 3. Worker ↔ License Server authentication

HMAC-SHA256 request signing with a dedicated shared secret (configured separately on both sides, never in Git). The canonical UTF-8 bytes are exactly:

```text
UPPERCASE_METHOD + LF + RAW_PATH_AND_QUERY + LF + DECIMAL_TIMESTAMP + LF + NONCE + LF + LOWERCASE_HEX_SHA256_OF_EXACT_BODY_BYTES
```

There is no trailing LF. `RAW_PATH_AND_QUERY` is the raw path and query as received by the HTTP server: preserve query order and percent-encoding exactly; do not decode, normalize, reorder or re-encode it before signature verification. `DECIMAL_TIMESTAMP` is ASCII base-10 Unix seconds without a sign or leading zeroes, with a maximum of 12 digits. `NONCE` is its exact ASCII value. The final HMAC is `hex(HMAC-SHA256(secret, canonical_bytes))`.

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
{ "reservation_id": "res_<opaque>", "download_id": "res_<opaque>", "state": "RESERVED",
  "url": null, "expires_at": "...", "expected_sha256": "...", "expected_size_bytes": 123456,
  "created_at": "...", "committed_at": null, "released_at": null }
```

`download_id` is the client-facing alias of `reservation_id`. The License Server
never issues an R2 URL (`url` is always `null` here); the Worker fills it when
ready and Windows polls `GET /internal/v1/reservations/{download_id}` with the
same session token sent in `X-OUMIJIA-Session-Token` (never a URL query value).

- `expected_sha256`/`expected_size_bytes` come from the Worker's verified catalogue record. This is what makes a later commit check meaningful; without them the server could not verify the client report. `expected_size_bytes` and the client-reported `size_bytes` must be positive integers within the JavaScript safe-integer range (≤ `9007199254740991`).
- The Worker must not issue an R2 URL before a successful reserve.
- Same `(license, idempotency_key)` + same payload returns the existing reservation record and its **current state**. Before replay lookup, stale `RESERVED` rows with `expires_at <= now` are transitioned to `EXPIRED`, so a replay cannot return a semantically expired `RESERVED` row. If it is still `RESERVED`, the active reservation may be reused; if it is `COMMITTED`, `RELEASED` or `EXPIRED`, that terminal state is returned and is never silently re-reserved. Same key + different payload → `IDEMPOTENCY_CONFLICT`.
- A new authorization after `RELEASED` or `EXPIRED` requires a fresh reserve request with a **new idempotency key**; the old terminal key must never be repurposed.
- The Worker must not issue a fresh signed URL unless the reservation is still `RESERVED` and its remaining lifetime exceeds the requested URL TTL. URL TTL must be strictly shorter than the reservation's remaining lifetime. After reservation expiry, the Worker must obtain a new reservation with a new idempotency key before issuing another URL.
- Quota check counts committed charges in the plan's rolling window plus live `RESERVED` rows.

### 4.2 Commit

`POST /internal/v1/reservations/{reservation_id}/commit`

```json
{ "session_token": "oumj1...", "sha256": "<client-reported>", "size_bytes": 123456 }
```

- Only a live `RESERVED` reservation may commit; exact match with the reservation's expected SHA/size is required (`HASH_MISMATCH` otherwise, no charge).
- Replaying the same SHA/size after `COMMITTED` is idempotent; different values after commit → `COMMIT_CONFLICT`.
- An ambiguous commit must be retried against the **same reservation ID** with the identical SHA/size. Never create a second reservation merely because the commit response was lost.
- Expired reservation → state `EXPIRED`, `RESERVATION_EXPIRED`, including when an earlier reserve replay or sweeper already marked it expired; an already `EXPIRED` row must not be reported as generic `RESERVATION_NOT_ACTIVE`. A `RELEASED` row remains `RESERVATION_NOT_ACTIVE`. An expired reservation cannot be revived by replaying the old idempotency key.
- The client SHA/size report is an **assertion**: it does not prove EPLAN import or long-term retention. Per the owner decision, `RESERVATION_EXPIRED` is `410` at the internal License Server HTTP boundary as well as at the customer-facing Worker; `RESERVATION_NOT_ACTIVE` for a `RELEASED` row remains `409` and must not be relabeled as expiry.

### 4.3 Release

`POST /internal/v1/reservations/{reservation_id}/release` `{ "session_token": "oumj1...", "reason": "<1..64 chars>" }`

- A live `RESERVED` row may transition to `RELEASED`; replay returns the same terminal row. If `expires_at <= now`, release records/returns `EXPIRED` instead and does not rewrite it to `RELEASED`.
- **Owner-approved row 5:** releasing an already `COMMITTED` reservation returns **HTTP 200** with the persisted `COMMITTED` DTO for the same `download_id`. It is an idempotent no-op: no undo, no refund, no usage decrement, no second quota event and no state change. Repeated calls keep returning the same `COMMITTED` result. `COMMITTED` remains terminal and authoritative even after a commit/release race.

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
{ "schema_version": 3, "events": [ { "event_id": "ev2_<64 lowercase hex>", "entity_type": "catalog_artifact",
  "entity_id": "<opaque>", "entity_revision": 1, "operation": "UPSERT|TOMBSTONE",
  "payload": { "availability": "AVAILABLE|UNAVAILABLE", "sha256": "<64 hex>", "size_bytes": 1,
               "part_key": "...", "reason": "SOURCE_FILE_MISSING" } } ] }
```

- Canonical payload bytes are UTF-8 JSON serialized with sorted ASCII string object keys, no insignificant whitespace, `ensure_ascii=false`, and integer-only numeric values (booleans remain booleans). Every integer, including `entity_revision`, is within the cross-language JavaScript safe-integer range (absolute value ≤ `9007199254740991`); `entity_revision` is a positive integer. Event payload is a JSON object, not an array/scalar; unsupported Python values, non-ASCII/non-string object keys are rejected. ASCII keys avoid Python-code-point versus JavaScript-UTF-16 sort-order differences; Unicode field values remain UTF-8 and are not escaped. Payload size is at most 65,536 UTF-8 bytes; batches contain at most 500 events.
- `payload_sha256` is lowercase hex SHA-256 of those exact canonical payload bytes. The identity tuple is `(oumj-event-v2, entity_type, entity_id, decimal_revision, operation, payload_sha256)`. Encode each tuple field as `uint32_be(byte_length) || UTF8(field)` and concatenate the fields in that order; `event_id = "ev2_" + lowercase_hex(SHA256(concatenated_tuple_bytes))`.
- A replay of identical event bytes and identity is deduplicated server-side. Reusing `(entity_type, entity_id, entity_revision)` with a different operation or payload is an `EVENT_CONFLICT`; never merge or silently overwrite it.
- The outbox checkpoint advances only over a contiguous SENT prefix; retries keep the same `event_id` and the exact same payload bytes.
- On HTTP `503 SNAPSHOT_BUILD_IN_PROGRESS`, keep the event `PENDING`, do not increment its ordinary retry-attempt budget or advance the contiguous SENT checkpoint, honor `Retry-After`, then retry the same event IDs and identical payload bytes.
- Transient failures use bounded exponential backoff; permanent 4xx failures stop (`FAILED`), never a blind retry; Telegram FloodWait is never retried by the outbox itself.
- The private provenance fields are accepted only on this authenticated endpoint and never copied into customer DTOs.

### 6.2 Cache-fill jobs

- `POST /internal/v1/cache-jobs/claim` → one job with lease `{job_handle, upload_authorization, expected_sha256, expected_size_bytes, lease_expires_at}`.
- `job_handle` is opaque and scoped to the claimed job. `upload_authorization` is a short-lived, one-object authorization issued by the Worker; its exact wire representation, headers and expiry binding remain a cross-agent contract item.
- `POST /internal/v1/cache-jobs/{job_handle}/complete` → `{sha256, size_bytes, verification_evidence}`.
- `POST /internal/v1/cache-jobs/{job_handle}/fail` → `{reason, retryable}`.

The Agent must never receive or persist a raw R2 `object_key`, bucket path, account credential or unrestricted upload URL. It implements only a **pluggable transfer adapter** (`edzbot/sync_agent/transfer.py`): claim, upload using the scoped authorization, complete, fail. The Worker owns the storage key and R2 state; the Agent never stores Cloudflare S3 credentials and never mutates R2 outside the adapter.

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
| `RESERVATION_NOT_ACTIVE` | 409 | commit against a RELEASED reservation |
| `RESERVATION_EXPIRED` | 410 | commit against an EXPIRED reservation (internal HTTP and customer gateway) |
| `HASH_MISMATCH` | 422 | client SHA/size differs from expected |
| `LIMIT_REACHED` | 429 | quota exhausted; `details.retry_after` = seconds to the end of the current entitlement period, plus `details.period_end`, `committed`, `live`, `limit` |
| `CANNOT_RELEASE_COMMITTED` | 409 | legacy code only; the current service returns 200 + COMMITTED DTO instead |
| `SNAPSHOT_BUILD_IN_PROGRESS` | 503 | ingestion is temporarily blocked by an active snapshot build; includes `Retry-After` |
| `SNAPSHOT_BUILD_LEASE_LOST` | 409 | snapshot builder lost its lease/fence; abort and do not publish READY |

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

**OWNER DECISIONS**
- Exact rolling quota window and plan tiers (commercial rule); the former `3 / 86400` example is not policy.
- Whether the customer may opt into OS-vault License Key persistence. Default remains transient entry and explicit re-entry.
- Device ID semantics (install ID vs hardware-derived), reinstall/restore behavior, re-binding and lost-device policy.
- Any offline grace beyond zero for revocation-sensitive/download operations.

**CROSS-AGENT / CONTRACT ITEMS — NOT FROZEN**
- IA-09 snapshot projection: review the Windows `catalog_records` field mapping against M1 source records, indexes and FTS5 requirements; no customer snapshot may export the operational M1 schema.
- IA-09 ordering: proposed client query order is `(part_key_norm, record_id)` with disjoint shard membership by `record_id`; confirm export ordering and boundary semantics in one agreed document.
- IA-09 manifest: candidate uses schema version 3, fixed ordered properties, UTF-8 without BOM, compact JSON, external SHA-256 over exact bytes, and one ZIP archive entry `shard-NNNNN.sqlite` using Deflate method 8. Backend/Windows/Cloudflare must confirm the same bytes and exact codec literal (`zip-deflate` vs legacy client names) before integration.
- Candidate parser ceilings of 2 MiB per manifest and 2,048 shard descriptors are provisional defensive limits, not approved capacity limits. Validate them against realistic full-catalogue size/build expectations.
- IA-10 filename key: proposed backward-compatible mapping is prefixless historical M1/D1 storage (`NFC(basename).lower()`) with prefixed customer wire value (`@edz-file:` + that normalized basename). No M1 rows are rewritten. Backend must explicitly approve/reject the split and the API DTO description/sample must agree.
- IA-11 download: exact URL representation, allowed host set, required headers, maximum TTL, refresh behavior, and strict coupling to remaining reservation lifetime remain pending Backend/Cloudflare/owner review. Persistent state stores opaque IDs only; URLs remain memory-only.
- Snapshot export authentication, bounded page DTO, opaque watermark binding, payload_ref resolution and one-object upload authorization endpoint details remain pending cross-agent agreement.
- Secret rotation schedule for the Worker↔License Server HMAC and session signing keys.
- Whether the Sync Agent event payload contains private provenance directly or only opaque references; customer DTOs never include private Telegram provenance.

The obsolete question “local token verification vs server call on every request” is resolved by §2.2: server-authoritative operations always call the License Server; read-only catalogue reads may use an unexpired token locally.

## 11. M3 Phase 1 contract reconciliation (AGENT-02)

Labels used: **IMPLEMENTED** (code + tests on this branch), **MOCK ONLY**, **PROPOSED**,
**OWNER DECISION**, **NOT APPROVED FOR PRODUCTION**.

### 11.1 Reservation DTO (Task B)

- **Decision (PROPOSED for coordinator acceptance):** the canonical internal
  Worker -> License Server reserve DTO is
  `{session_token, version_id, idempotency_key, expected_sha256, expected_size_bytes}`.
  The License Server verifies the session token and derives the license/device claims.
- **Superseded:** the edge draft's `license_ref + device_id`. It cannot prove a live,
  unrevoked session at the server-authoritative operation.
- **Affected parties:** Cloudflare Worker (must forward the session token), Backend
  (**IMPLEMENTED** with `session_token`), Windows (unchanged; it holds the session token).
- No protocol change is made in this phase; the edge draft must confirm before any freeze.

### 11.2 Two-layer state machine (Task C)

- **License Server reservation (IMPLEMENTED):** `RESERVED -> COMMITTED | RELEASED | EXPIRED`;
  terminal afterwards. The server drives this layer.
- **Customer download (Worker-owned, PROPOSED):** `RESERVED -> DOWNLOADING -> VERIFIED ->
  COMMITTED | FAILED`. The Worker drives this layer.
- **Mapping:** the Worker stores `download_id` together with the License `reservation_id`
  in its own D1 table. `download_id` never leaves the Worker; the License Server only knows
  `reservation_id`.
- **HASH_MISMATCH:** the reservation stays `RESERVED` and no quota is charged, so the client
  may retry with the same reservation. The Worker may release it on user cancel or let it expire.
- **Retry commit:** the same `reservation_id` with identical SHA/size is idempotent; different
  values return `COMMIT_CONFLICT`.
- **Expired reservation:** commit returns `RESERVATION_EXPIRED`; the Worker must create a new
  reservation. Expired reservations are never charged.
- **No double charge:** `quota_events.reservation_id` is UNIQUE, so one reservation can be
  charged at most once (regression-tested).

### 11.3 Worker -> Ubuntu ingress (Task D, design only)

**PROPOSED, NOT APPROVED FOR PRODUCTION.** The prototype listens on loopback only.

- TLS 1.3 terminated at a reverse proxy on Ubuntu, forwarding only to `127.0.0.1:19476`.
- Firewall allow-list limited to Cloudflare egress ranges; no public port without that policy.
- HMAC request signing (uppercase method, raw path + query, decimal timestamp, nonce,
  lowercase SHA-256 of the body, LF separators), +/-300 s window, single-use nonce table.
- Rate limiting, 5 s upstream timeout, retries only for idempotent calls with the same
  idempotency key and bounded backoff.
- Dual-secret rotation with a bounded overlap window; no secrets in logs or metrics.
- Alternatives considered: Cloudflare Tunnel (no inbound port, adds a third party) and a
  private mesh (not reachable from Workers). The reverse-proxy option is the working proposal.
- No port is opened and no service is deployed in this phase.

### 11.4 Status of each protocol

| Protocol | Status |
|---|---|
| Session token (issue/verify) | **IMPLEMENTED** (Python) + shared golden vector; Cloudflare parity **PROPOSED** |
| Reserve/commit/release DTO | **IMPLEMENTED** with `session_token`; edge-draft reconciliation **PROPOSED** |
| Customer download state machine | **PROPOSED** (Worker-owned; not implemented here) |
| Sync Agent event outbox | **IMPLEMENTED** with **MOCK ONLY** ingestion client |
| Cache-fill transfer | **MOCK ONLY** adapter |
| Worker -> Ubuntu ingress | **PROPOSED**; **NOT APPROVED FOR PRODUCTION** |
| Quota tier/window, device rebinding, key persistence, offline grace | **OWNER DECISIONS v1 recorded in Issue #7** (30-day periods, FREE 30, VIP configured, one device, no raw key persistence, 72 h offline grace). Lease/quota status is canonical in §14. |

## 12. HISTORICAL: Offline License Lease notes (superseded by §14)

Labels: **IMPLEMENTED** (`edzbot/license/lease.py` + `tests/test_offline_lease.py` on this branch, run with `requirements-license.txt`), **PROPOSED** (wire contract), **OWNER DECISION** (values beyond the FREE policy).

- **Entitlement periods (IMPLEMENTED):** 30-day windows anchored at the first successful activation (`licenses.activated_at`), rolled lazily and recorded in `license_periods`.
- **Plan policy (IMPLEMENTED):** `FREE` = 30 successfully completed downloads per 30-day period (fixed policy constant). `VIP` quota comes from the same shared `plans` table as the reservation path (single quota authority); an unconfigured or zero-quota VIP license is **denied**. No VIP number is hard-coded.
- **Lease (IMPLEMENTED, wire PROPOSED):** Ed25519-signed token `oumj-lease1.<payload>.<signature>` (Base64URL, no padding). Payload: `v, typ, iss, aud, kid, sub, dev, plan, period_start, period_end, period_index, grant_id, lease_id, credits_granted, iat, exp` (payload v2: no mutable remaining counter). `exp = min(iat + 72h, period_end)`; the 12-hour sync cadence is client behavior, not enforced server-side. The private key stays on the License Server; Worker and Windows receive public keys by `kid` only.
- **Credit partition (IMPLEMENTED):** under `BEGIN IMMEDIATE`, `available = quota - used - outstanding_remaining(ACTIVE grants)`; a new grant can never overlap an outstanding one. Expired grants keep their credits reserved (`AWAITING_RECONCILIATION`) until the Worker closes them with authenticated evidence (§13).
- **Download accounting (IMPLEMENTED):** one credit per unique `download_id`; retry/resume of the same id is idempotent; only completed downloads with verified SHA-256 are reconciled; `download_credits.download_id` is the primary key and is bound to one `grant_id` (cross-grant reuse is a conflict).
- **Reconciliation (IMPLEMENTED):** `reconcile(lease_id, downloads)` is idempotent. The Worker records usage while Ubuntu is unavailable and reconciles later without double charging.
- **Key rotation (PROPOSED):** `kid` selects the verification key; multiple public keys can be accepted during overlap; the active signing key rotates on the License Server only.
- **Authority boundary:** the Windows counter is UX only; the Worker + D1 enforce authorization atomically, and Ubuntu issues/reconciles grants.
- **Golden vector:** `contracts/offline_lease_v2_golden.json` uses the RFC 8032 test key (PUBLIC TEST ONLY; never configure it in production).
- **Security signals (PROPOSED):** invalid signature, grant/account/device mismatch or replayed identifiers block the request and create auditable evidence; `SUSPICIOUS`/temporary `SUSPENDED` for investigation; permanent `REVOKED` is a server-side policy decision.

## 13. Lease corrections (Phase 2 Coordinator review)

- **Grant states (IMPLEMENTED):** `ACTIVE -> AWAITING_RECONCILIATION` at wall-clock expiry only **reserves** credits; they are never returned by expiry alone. `CLOSED` happens only through `close_grant()` with an authenticated Worker summary: `grant_id` match, `outstanding_d1_reservations = 0`, and `usage_summary_sha256` bound to the canonical downloads list. `REVOKED` blocks the lease but keeps credits reserved until close; usage under a revoked grant is still charged.
- **Period attribution (IMPLEMENTED):** every `download_credits` row stores the grant's original `period_index`; Backend arrival time is audit metadata only.
- **Single quota source (IMPLEMENTED):** the shared `plans` table is the only configuration; `configure_plan()` updates it. A VIP plan with quota 0 or no row is DENY.
- **Idempotency (IMPLEMENTED):** exact evidence replay is a no-op; any SHA-256, size, license, device or period difference raises `DOWNLOAD_ID_CONFLICT` and writes a `LEASE_USAGE_CONFLICT` audit row.
- **Period anchor (IMPLEMENTED):** `licenses.activated_at` is set at the first successful activation.
- **Device policy (IMPLEMENTED prototype):** one active device per license in v1. `rebind_device()` is online-only, at most once per period without `support_override`, revokes old sessions, and never returns credits held by old grants.
- **Payload v2 (IMPLEMENTED):** `credits_remaining` is removed; `credits_granted` is an issuance-time allocation only. Consumption lives in Worker/D1.
- **Device proof-of-possession (PROPOSED, needs AGENT-01/03 ACK):** a device keypair (Ed25519; Windows CNG/TPM where available, DPAPI-protected fallback); the public key is registered at activation and the Worker verifies a signature over `oumj-device-proof1\\ngrant_id\\ndownload_id\\nnonce\\ntimestamp` on each request. `dev` alone is not anti-clone proof.
- **Two flows (PROPOSED):** online activation/renewal/rebind uses `session_token`; offline downloads use the dedicated `X-OUMIJIA-Offline-Lease` header plus device proof, with Worker/D1 authoritative and **no Ubuntu call per download**.
- **Key rotation (PROPOSED):** 90-day target; old public keys stay on the Worker at least 7 days after the last lease under them; emergency retirement may interrupt still-valid leases and must be documented.
- Evidence boundary: all lease tests are SQLite/Python prototype (Ed25519 via `requirements-license.txt`, installed in CI). No production deployment, real key or customer data.

## 14. CANONICAL Lease v2 contract

This is the single canonical description of the offline lease. It supersedes the details in §12 and the lease/quota status rows of §11.4.

- **Token:** `oumj-lease1.<base64url(payload)>.<base64url(Ed25519-signature)>`; signature over the ASCII bytes `oumj-lease1.<payload>`, canonical unpadded Base64URL. Private key only on the License Server; verifiers hold public keys by `kid`.
- **Payload v2:** `v, typ, iss, aud, kid, sub, dev, plan, period_start, period_end, period_index, grant_id, lease_id, credits_granted, iat, exp`. There is no mutable remaining counter. `exp = min(iat + 72h, period_end)`.
- **Periods:** plan-configured 30-day windows anchored at the first successful activation (`licenses.activated_at`). FREE = 30 downloads; VIP = configured quota (0 or absent = DENY). One quota source: the `plans` table.
- **Credit accounting (canonical):**
  - `outstanding = SUM(credits_granted - credits_used)` over grants with `state IN ('ACTIVE','AWAITING_RECONCILIATION','REVOKED')` and the current `period_index`;
  - `available = plan_quota - committed_usage(period) - outstanding`.
  - Wall-clock expiry moves a grant to `AWAITING_RECONCILIATION`; it returns **no** credit. Only an authenticated Worker close (`CLOSED`) does.
- **Usage rows:** `download_id` is unique; `period_index` is the grant's original period; replay is accepted only for identical evidence (SHA-256, size, license, device, period), otherwise `DOWNLOAD_ID_CONFLICT` plus audit.
- **Worker close authentication:** HMAC-SHA256 over `POST\n/internal/v1/grants/{lease_id}/close\n{timestamp}\n{nonce}\n{sha256(canonical summary)}` with Worker-only secrets, +/-300 s window, one-time nonce, grant_id and canonical download-list binding, conditional single transition. No credit release on any failure.
- **Device proof:** `oumj-device-proof1\ngrant_id\ndownload_id\nnonce\ntimestamp`, signed by a device-held Ed25519 key enrolled through an authenticated online session; Worker checks +/-120 s freshness, grant/device binding, non-revoked key and nonce replay. `dev` alone is not proof.
- **Revocation contract (PROPOSED):** on revoke/rebind, Ubuntu appends a signed, ordered `revocation_events` row (`event_id` deterministic, monotonic `sequence`). The Worker verifies the signature, deduplicates by `event_id`, rejects out-of-order sequences, blocks the grant, and ACKs `{event_id, sequence, applied|duplicate}`. If the Worker has not received the event, the old device can keep using a still-valid lease until expiry (bounded by 72 h); instant revocation is **not** claimed.
- **Nonce retention:** nonces only need to outlive the timestamp window (300 s Worker, 120 s device) plus request lifetime; cleanup defaults to 24 h and a replay after cleanup is still rejected by the timestamp check.
- **Evidence boundary:** SQLite/Python prototype, Ed25519 via `requirements-license.txt`, run in CI. D1/Worker/Windows behavior remains PROPOSED or BLOCKED.

### 14.1 Revocation event canonical form

- **Identity fields** (signed and used for `event_id`): `grant_id, lease_id, license_id, device_hash, revoked_at, reason`. `sequence` is signed but excluded from the id.
- **event_id rule:** \`rev_ + hex(SHA-256(UTF-8 of canonical JSON of those six fields, sorted keys, no whitespace))\`.
- **Signature message:** LF-joined \`oumj-revocation1, grant_id, lease_id, license_id, device_hash, revoked_at, reason, sequence\` (UTF-8, no trailing LF), Ed25519.
- **Worker obligation:** verify the signature AND recompute \`event_id\` with the same function before dedupe or ACK. A received \`event_id\` is never trusted. A tampered \`event_id\` or any tampered signed field fails with \`REVOCATION_EVENT_ID_MISMATCH\` (tested).
- **Golden fixture:** \`contracts/revocation_event_v1_golden.json\` (RFC 8032 public test key; PUBLIC TEST VECTOR ONLY).
- **Ordering:** strictly increasing \`sequence\`; duplicates are ACKed as \`duplicate\`; gaps are held until filled.

### 14.2 Device proof HTTP headers and byte encoding (canonical)

For an Offline Lease download request, all four headers below are mandatory:

- `X-OUMIJIA-Offline-Lease: oumj-lease1.<payload-b64url>.<signature-b64url>`
- `X-OUMIJIA-Device-Proof: <Ed25519-signature-base64url>`
- `X-OUMIJIA-Device-Nonce: <stable nonce>`
- `X-OUMIJIA-Device-Timestamp: <ASCII decimal Unix seconds>`

The proof signature is the unpadded RFC 4648 Base64URL encoding (alphabet `A-Z a-z 0-9 - _`; no `=` padding) of the 64-byte Ed25519 signature. The signed message is UTF-8 bytes with LF separators and no trailing LF:
`oumj-device-proof1\n<grant_id>\n<download_id>\n<nonce>\n<timestamp>`.
The timestamp is the canonical ASCII decimal representation of Unix seconds (no sign, no leading zero except the value `0`). It must be within +/-120 seconds of Worker time. The nonce is stable for retries of the same download operation, and D1 consumes it once; a fresh proof nonce is required for a new operation.

The headers are part of the canonical protocol, not optional implementation hints. DTO §16 and this section must remain byte-for-byte consistent.

### 14.3 Device public-key binding and trusted Worker sync

Backend enrollment binds a public key to `(license_id, device_hash)` only after an active online session proves the same license and device. The hash is an identifier and is NOT mathematically derived from the public key. The Worker must never accept this mapping from a customer request.

The proposed internal sync request is:
- `POST /internal/v1/offline-lease/device-keys`
- Raw UTF-8 JSON body with exactly `license_id`, `device_hash`, `public_key_hex`.
- HMAC-SHA256 headers `X-OUMIJIA-Timestamp`, `X-OUMIJIA-Nonce`, `X-OUMIJIA-Signature`.
- Signature input (UTF-8, LF, no trailing LF):
  `POST\n/internal/v1/offline-lease/device-keys\n<timestamp>\n<nonce>\n<lowercase-hex-sha256-of-raw-body>`.
- Timestamp freshness +/-300 seconds; nonce is one-use in Worker D1. The exact raw body bytes used for SHA-256 must be the bytes sent on the wire. HMAC secret is private to Backend and Worker, separate from Ed25519 Lease keys.

Backend enrollment remains authoritative. Worker D1 receives mappings only through this authenticated service channel. A successful sync response acknowledges storage in D1; production sender/retry/outbox and revocation sync still require implementation and operational tests.

### 14.4 Outage semantics

- **Ubuntu License Server unavailable, Worker + D1 + R2 + customer Internet available:** a not-expired, validly signed grant may continue to authorize downloads within its remaining credits. Reconciliation is retried on the 12-hour cadence. Revocation cannot be instantaneous while Ubuntu is unreachable.
- **Worker or D1 unavailable:** no new download reservation can be authorized. Return a retryable service-unavailable state; do not fall back to the Windows local counter.
- **R2 unavailable or object integrity unavailable:** do not return bytes; fail the transfer and release/expire an uncommitted reservation according to Worker state rules.
- **Customer Internet unavailable:** a new remote download is impossible. The Offline Lease does not imply offline access to uncached R2 objects.

### 14.5 Revocation key identifier — decision required before freeze

The current v1 revocation event has no `kid`, although Lease v2 uses `kid` for key rotation. Do NOT silently resolve a revocation event with whichever Lease key happens to be current.

Proposed resolution for owner review: add a required `kid` to the signed revocation event and signature message, resolve the public key by that `kid`, and keep `event_id` based on the existing six identity fields (sequence and signing-key identity are signed metadata, not event identity). This changes the signed bytes and therefore requires a versioned golden vector plus coordinated Backend/Worker/Windows ACK before implementation. Until approved, revocation ingress remains disabled and the protocol is CANDIDATE / NOT FROZEN.

## 15. Device-key outbox and revocation-key proposal (M3)

- **Device-key outbox (IMPLEMENTED prototype, `edzbot/license/device_key_outbox.py`):** durable ENROLL/REVOKE events, idempotent by `(device_hash, revision)` with a deterministic `event_id`, HMAC-SHA256-signed `POST /internal/v1/device-keys/events` (uppercase method, raw path, decimal timestamp, nonce, lowercase body SHA-256, LF, no trailing LF), Worker ACK statuses `APPLIED | DUPLICATE | CONFLICT`, contiguous-ACK checkpoint, bounded exponential retry, `kid` rotation with an overlap window, and local device-key sync state. 10/10 mock-Worker tests PASS.
- **Revocation kid proposal (PROPOSED):** revocation events currently carry no `kid` and are verified with the lease public key. Proposal: a v2 event that includes `kid` in both the payload and the signed message (`oumj-revocation2` domain), so the Worker can select the correct public key during rotation. v1 events remain verifiable with the legacy key during the overlap.
- **Key rotation (PROPOSED):** 90-day target for lease/revocation signing keys; old public keys stay on the Worker for at least 7 days after the last lease or revocation event issued under them (covers the 72 h lease TTL plus rollout). Emergency compromise means immediate retirement and may interrupt still-valid offline leases - documented, never silent.
- **Golden vector:** `contracts/m3/device_key_outbox_hmac_v1.json` (HMAC-SHA256, public test key only; signature `1b3949df...`).
- **AGENT-03 coordination:** the Backend -> Worker conversation is tested only against a local mock Worker. Real Worker endpoints, ACK persistence and nonce storage remain PROPOSED and must be agreed before integration.

### 15.1 Worker device-key endpoint alignment (Worker HEAD a959df7)

- Event fields: `event_id, license_id, device_hash, action, public_key_hex, revision`. `license_id` comes only from the authenticated online-session binding `(license_id, device_hash) -> public_key` (`enqueue_from_session`), never from customer request fields.
- `POST /internal/v1/device-keys/events` keeps the canonical HMAC over the raw body; `X-OUMIJIA-Kid` selects the secret but **is not part of the canonical bytes**.
- The Worker response is the standard envelope: ACKs are read from `response.data.acks` (never top level). Statuses `APPLIED | DUPLICATE` advance the contiguous checkpoint; `CONFLICT` marks the event FAILED; unknown, malformed or missing ACKs do not advance the checkpoint and follow bounded retry/backoff.
- `REVOKE` events carry `public_key_hex: null`.
- Shared HMAC golden vector regenerated over the actual batch body including the trusted `license_id` (`contracts/m3/device_key_outbox_hmac_v1.json`, signature `a0271ddd...`).
- The separate signed revocation-event v2 is **not dispatched** until the owner, AGENT-01 and AGENT-03 ACK the exact golden bytes.

## 16. Owner-approved reservation lifecycle contract (2026-12-16)

Source: [Issue #5 comment 7770508507](https://github.com/wuwenhou/oumijia-edz-python/issues/5#issuecomment-7770508507). Implemented in `edzbot/license/service.py` and `edzbot/license/http_api.py` on branch `agent/m3-backend-reservation-contract`.

| Case | Public result | Backend behavior |
|---|---|---|
| Quota exhausted | **429 `LIMIT_REACHED`** | `details.retry_after` = whole seconds to the end of the current entitlement period; also `period_end`, `committed`, `live`, `limit`. No charge. |
| Exact commit replay | **200 `COMMITTED`** | Same persisted terminal DTO; one `quota_events` row only. |
| Different SHA/size after commit | **409 `COMMIT_CONFLICT`** | No second charge. |
| Commit after `RELEASED` | **409 `RESERVATION_NOT_ACTIVE`** | Terminal RELEASED is authoritative. |
| Commit after `EXPIRED` | **410 `RESERVATION_EXPIRED`** | HTTP boundary now returns 410 directly. |
| Release after `COMMITTED` | **200 `COMMITTED`** no-op | No undo, refund, usage decrement or second quota event; state unchanged. Repeated calls return the same DTO. |
| Repeated release after `RELEASED`/`EXPIRED` | **200** same terminal DTO | Idempotent. |
| Commit vs release race | Exactly one terminal winner | `BEGIN IMMEDIATE` + conditional updates; charge only if COMMITTED wins. |
| URL not ready | `RESERVED`, `url: null` | Client polls `GET /internal/v1/reservations/{download_id}`; same session token in `X-OUMIJIA-Session-Token`. |

**Exactly-once:** `quota_events.reservation_id` is UNIQUE and only the live-`RESERVED` -> `COMMITTED` transition inserts a charge. `RELEASED`/`EXPIRED` never insert; release-after-COMMITTED never deletes.

**Shared fixtures:** `contracts/m3/reservation_lifecycle_v1.json` (all 11 cases incl. replay, expiry, race vectors and status/error map) and `contracts/m3/activation_session_v1.json` (public DTO fields, forbidden internal fields, signed `oumj1` claims, negative vectors). Both are PUBLIC TEST VECTORS ONLY and are **CANDIDATE / NOT FROZEN** until AGENT-01 and AGENT-03 consume the identical files.

**No policy change:** FREE = 30 / 30-day period and VIP from server-side `plans` are unchanged. `retry_after` is derived from the existing entitlement-period end; no new quota number, tier, price or window was invented.

**Issue #7 status (Lease v2 / revocation / offline grace):** Lease v2 payload (`contracts/offline_lease_v2_golden.json`), grant state machine, Ed25519 device proof, close-grant Worker HMAC auth, revocation events and 30-day period enforcement are IMPLEMENTED as local SQLite prototypes. Worker/D1 consumption, revocation ACK ingestion and R2 remain MOCK ONLY. Instant revocation during an outage is explicitly NOT claimed (bounded by lease expiry, ≤72 h). **Offline grace is NOT enabled** — Issue #7 leaves any grace/credit grant as an OWNER decision; this branch does not add one. Conflict noted: Issue #7's "offline" means Ubuntu unreachable while Worker/D1/R2 still reachable, and cloud authority must remain atomic; a client-local counter can never authorize a download.
