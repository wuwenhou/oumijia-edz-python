# OUMIJIA EDZ Library v2 — API DTO & State Contract v0.3

- **Status:** PROPOSED wire contract for review. No Worker, API, D1 or R2 resource is deployed.
- **Branch:** `agent/phase1-8-backend-reconciliation`
- **Base:** `coord/phase-1-6-reconciliation` @ `2e57272`
- **Companion:** `D1_TECHNICAL_DESIGN_v0.3.1.md`, `d1/0002_catalog_schema_v0.3.sql`
- **Scope:** customer catalog/search DTO, download authorization DTO, snapshot/delta DTO, cursor and error codes, internal License Server boundary.
- **Privacy rule:** no Telegram `destination_id`, `destination_message_id`, `source_chat_id`, `source_message_id`, tokens, evidence IDs, operator identities or private paths ever appear in a customer DTO, snapshot or delta (see §2).

## 1. Conventions

- Base path: `/api/v1`.
- JSON, UTF-8. Timestamps are ISO-8601 UTC strings. All integer-valued JSON DTO fields (including `size_bytes`, `record_count`, `total_bytes`, `row_count`, `shard_number`, `event_count`, `entity_revision` and schema/version counters) must be represented as exact integers within JavaScript's safe-integer range (`abs(value) <= 9007199254740991`). Floats, booleans used as numbers and out-of-range integer values are invalid; each field retains its own positive/non-negative constraints.
- Customer activation uses the single OUMIJIA License Key. After activation, `Authorization: Bearer <session_token>` carries the short-lived License Server session token; there is no separate customer API key. License Key persistence is transient/re-entry by default; OS-vault persistence requires an explicit owner decision.
- Once catalog integration exists, every catalog API request also carries `X-OUMIJIA-Catalog-Client-Version: MAJOR.MINOR.PATCH.BUILD` in canonical form. No client or Worker implements this header yet; it is a proposal.
- Idempotency: mutating calls accept `Idempotency-Key` header (required for download creation).
- Envelope:
```json
{ "api_version": 1, "request_id": "<opaque>", "data": { }, "error": null }
```
This envelope is mandatory for every customer-facing API response, including activation, catalogue, downloads and snapshot/delta operations. `api_version` is the JSON integer `1`; `request_id` is a non-empty opaque string. On success, `error` is null and `data` contains the endpoint payload. On error, `data` is null and `error` is an object (§11). The response payload examples in sections 4–10 describe the contents of `data`, not the root HTTP response. Clients must reject malformed, missing or unsupported envelopes rather than treating root-level fields as a legacy payload.

### 1.1 Customer activation and session

`POST /api/v1/session/activate` (no bearer token; the customer supplies the single OUMIJIA License Key).

Request body:
```json
{ "license_key": "<customer key, transient>", "device_id": "<stable installation id>",
  "client_version": "MAJOR.MINOR.PATCH.BUILD" }
```

Successful HTTP `200` response uses the standard envelope with `data`:
```json
{ "license_ref": "lic_<opaque>", "session_token": "<short-lived bearer token>",
  "expires_at": "<RFC3339 UTC>", "plan": "<owner-configured plan>" }
```

The License Key is not echoed or persisted by the customer client. After activation, subsequent customer requests use `Authorization: Bearer <session_token>`; the token is never placed in a URL. Session lifetime and revocation rules are defined in `M3_LICENSE_SERVER_PROTOCOL.md` §2.2. Activation failures use the standard error envelope and the error codes in §11.

## 2. Identifier and privacy contract

| Field | Type | In customer DTO | Notes |
|---|---|---|---|
| `catalog_artifact_id` | opaque string (UUID) | YES | no Telegram identity |
| `publication_id` | opaque string (UUID) | YES | 1:1 with artifact in release 1 |
| `version_id` | opaque string (UUID) | YES | request key for downloads |
| `product_id` | opaque string (UUID) | YES | |
| `part_key` | string | YES | exact EPLAN part key, case preserved |
| `filename` | string | YES | published EDZ basename |
| `filename_key_v1` | string | YES | Candidate wire value: `@edz-file:` + NFC basename processed by the pinned Unicode 15.1 per-scalar single-scalar lowercase map in `contracts/filename_key_v1_unicode_15_1.json`; prefixless storage candidate is the same computed value without the sentinel, using BINARY comparison. NOT FROZEN pending all-workstream acceptance. |
| `sha256` | 64 lowercase hex | YES | blob content identity |
| `size_bytes` | integer | YES | |
| `destination_id` / `destination_message_id` | integer | **NO** | backend only |
| `source_chat_id` / `source_message_id` | integer | **NO** | backend only |
| `blob_id`, `evidence_id`, `token` | string | **NO** | internal |
| operator identity, private paths, signed URLs | string | **NO** | never |

`catalog_record_id` used by the Windows local catalog is `version_id + ':' + product_id` (both opaque).

### 2.1 Filename-key Unicode candidate (IA-10, NOT FROZEN)

The shared candidate is defined by `contracts/filename_key_v1_unicode_15_1.json` (Unicode 15.1.0). Extract basename after the last `/` or `\\`, normalize to NFC, then map each Unicode scalar through the frozen one-scalar lowercase offset table. If a Unicode lowercase mapping expands to multiple scalars (for example U+0130 LATIN CAPITAL LETTER I WITH DOT ABOVE), preserve the original scalar. This is deliberately per-scalar and context-free (capital Greek sigma maps to ordinary small sigma, not contextual final sigma). Do not use `str.lower()`, `ToLowerInvariant()`, JavaScript `toLowerCase()`, `casefold()` or SQL `lower()` as the definition.

The proposed wire key adds exactly `@edz-file:`; the proposed historical-storage representation omits that prefix. Both values are computed by application code from the same map and compared/stored with SQLite/D1 BINARY semantics. No SQL lowercase function is used. The table SHA-256 is `6b5d676001ecf42bc03fb53af7335fe29c076be2bdee6b000f646f2efdf12d6e`. This is a candidate implementation only: prefixless-storage compatibility, Unicode 15.1 adoption, and all 21 shared vectors still require explicit Backend, Cloudflare and Windows acceptance. No M1 rewrite or migration is authorized.

**Historical-key compatibility gate — unresolved:** The shared algorithm does not prove that existing M1/D1 values were generated with this exact rule. Historical rows may have been populated by Python full `str.lower()` or SQLite ASCII-only `lower()`, both of which can differ (for example U+0130 and contextual sigma). Before enabling any reader or export, recompute the candidate key from every authoritative `filename_original` and compare byte-for-byte with the stored `filename_key_v1`. If any mismatch exists, keep customer routes disabled and submit a separately approved versioned reindex/backfill plan. Never silently overwrite existing keys; the no-rewrite compatibility proposal remains unproven.

## 3. Enums

### 3.1 `validation_level` (customer-visible subset)
| Value | Customer label (from active label policy) |
|---|---|
| `SOURCE_ORIGINAL` | "Original source file — EPLAN import not independently verified." |
| `STRUCTURAL_ONLY` | "Package structure checked — EPLAN import not confirmed." |
| `EPLAN_APPROVED` | "EPLAN import tested successfully in <version/build>." |
| `GENERATED_UNVERIFIED` | never returned to customers |

Internal derivation `UNKNOWN` = no accepted evidence; it is a projection, never persisted or returned as a level.

### 3.2 `availability`
| Value | Meaning |
|---|---|
| `AVAILABLE` | R2 object exists and full SHA/size verified |
| `PENDING_CACHE` | catalog record valid; bytes not staged yet (fill queued or source recoverable) |
| `UNAVAILABLE` | no verified cache object and no confirmed recoverable source |

### 3.3 Blob state (internal, canonical)
`ABSENT`, `UPLOAD_PENDING`, `UPLOADING`, `VERIFYING`, `AVAILABLE`, `VERIFY_FAILED`, `DELETE_PENDING` → projected to §3.2 as defined in D1 design §10.

## 4. Search

`GET /api/v1/catalog?q=<text>&part_key=<exact>&filename=<text>&brand=<name>&validation_level=<enum>&availability=<enum>&limit=30&cursor=<opaque>`

- `q`: free text over part key, filename, manufacturer, product group, description.
- Exact `part_key` uses an index; `q` may be a scan until FTS is measured (documented limitation).
- `limit`: 1..100, default 30.

Response:
```json
{ "api_version": 1, "request_id": "...",
  "data": { "items": [
    { "catalog_artifact_id": "...", "publication_id": "...", "version_id": "...", "product_id": "...",
      "part_key": "EXACT-PART", "filename": "example.edz", "filename_key_v1": "@edz-file:example.edz",
      "sha256": "<64hex>", "size_bytes": 123456,
      "validation_level": "SOURCE_ORIGINAL",
      "validation_label": "Original source file — EPLAN import not independently verified.",
      "availability": "PENDING_CACHE",
      "manufacturer": null, "product_group": null, "description": null, "ean": null,
      "published_at": "2026-12-12T00:00:00Z", "schema_version": 3 }
  ], "next_cursor": "<opaque|null>", "total_estimate": 0 },
  "error": null }
```

## 5. Artifact and versions

`GET /api/v1/catalog/{catalog_artifact_id}` → artifact detail with the same fields plus:
```json
{ "related_products": [ {"product_id": "...", "part_key": "...", "relation_type": "RELATED"} ],
  "versions": [ {"version_id": "...", "validation_level": "...", "validation_label": "...", "availability": "...", "sha256": "...", "size_bytes": 0} ],
  "product_selection": [ {"product_id": "...", "selection_state": "SELECTED|REVIEW_REQUIRED", "selected_version_id": "<opaque|null>", "policy_version": 1} ] }
```
`version_id` identifies one immutable content instance. `publication_id` identifies the publication sidecar (1:1 with the artifact in release 1). Neither is derived from Telegram IDs.

There is no artifact-level `is_current` flag. D-04 selection is per exact product (an artifact may have RELATED product links), so current status is returned as `product_selection` entries; an invalid stored pointer is reported as `REVIEW_REQUIRED` with a null `selected_version_id`.

## 6. Download

### 6.1 Create
`POST /api/v1/downloads` with `Idempotency-Key` (required).
```json
request:  { "version_id": "<opaque>" }
response: { "download_id": "<opaque>", "state": "RESERVED|DOWNLOADING", "expires_at": "...", "url": null }
```
Deterministic sequence:
1. Authenticate and authorize → `401`, `403 FORBIDDEN`.
2. Version exists → `404 NOT_FOUND`.
3. Catalog eligibility/searchability (`v_catalog_searchable`: identity, publication proof, validation visibility, not withdrawn/quarantined) → `409 NOT_DOWNLOADABLE`.
4. Availability (blob state).
5. If `PENDING_CACHE` → `503 CACHE_PENDING`; do not reserve quota.
6. If `UNAVAILABLE` → `409 NOT_DOWNLOADABLE`; do not reserve quota.
7. If `AVAILABLE` and SHA/size verified → reserve quota through the License Server (idempotent).
8. After a successful reserve → issue the short-lived signed URL (`201`, `state=DOWNLOADING`), or `202 RESERVED` if signing is deferred.

Step 3 must not use `v_catalog_downloadable`: a `PENDING_CACHE` blob is searchable but not downloadable, so checking downloadability first would make step 5 unreachable. Availability is evaluated before the License Server reservation, so a cache-pending or unavailable request never holds quota, and a license denial never takes precedence over `CACHE_PENDING`.

Error precedence is exactly the numbered order above: a request that fails an earlier step never reports a later error. Retrying the same `Idempotency-Key` returns the stored outcome (same `download_id`, no second reservation); it never re-charges. If the associated License Server reservation is `EXPIRED`, the replay returns terminal `410 RESERVATION_EXPIRED`; a new authorization requires a new download request with a new `Idempotency-Key`.

### 6.2 Presigned URL
When authorized, the create call, or `GET /api/v1/downloads/{id}` once `state=DOWNLOADING`, returns:
```json
{ "download_id": "...", "state": "DOWNLOADING",
  "url": "https://<r2-host>/<object>?<signed>", "url_expires_at": "...",
  "expected_sha256": "<64hex>", "expected_size_bytes": 123456,
  "content_disposition_filename": "example.edz" }
```
If the signed URL expired while its reservation remains `RESERVED`, `GET` may issue a fresh URL under the **same** reservation, without another quota hold; the new URL TTL must be strictly shorter than the reservation's remaining lifetime. If the reservation itself is `EXPIRED`, the gateway returns `410 RESERVATION_EXPIRED` and must not issue a URL or revive that reservation. A new download authorization requires a new `Idempotency-Key`. The URL is a bearer secret: returned once, never stored in D1, snapshots, logs or download history, never forwarded across an unapproved redirect.

### 6.3 Completion
`POST /api/v1/downloads/{id}/commit` `{ "sha256": "<64hex>", "size_bytes": 123456 }`
→ `{ "state": "COMMITTED" }` or `{ "state": "RELEASED", "reason": "HASH_MISMATCH" }`.
The client report is an assertion, not independent proof of retention or EPLAN import.

`DELETE /api/v1/downloads/{id}` releases the reservation.

### 6.4 Client version validation sequence (proposed Worker behavior)

This sequence is a proposal; no Worker exists in the repository. It applies to catalog API requests that reference an artifact/version.

1. Authenticate and authorize (§6.1 steps 1-2).
2. Validate the header syntax: missing → `400 CLIENT_VERSION_REQUIRED`; non-canonical (wrong component count, leading zero, non-ASCII digit, overflow) → `400 INVALID_CLIENT_VERSION`.
3. Resolve the requested version → `404 NOT_FOUND` when unknown.
4. Compare the numeric tuple with the artifact's `minimum_client_version`: lower → `400 CLIENT_VERSION_TOO_OLD`.
5. Check the compatibility matrix for the artifact's catalog schema: not allowed → `400 CLIENT_VERSION_UNSUPPORTED`.
6. Continue with eligibility (§6.1 step 3), availability (steps 4-6), License Server reserve (step 7) and URL issuance (step 8).

A numerically newer major version is never accepted just because it is numerically greater: step 5 must authorize it. The application-version failures always use HTTP `400` (never `426`).

Error body example:
```json
{ "api_version": 1, "request_id": "...", "data": null,
  "error": { "code": "CLIENT_VERSION_TOO_OLD", "message": "minimum catalog client version is 1.2.0.0",
             "retryable": false, "details": { "client_version": "1.1.9.9", "minimum_client_version": "1.2.0.0" } } }
```

## 7. License/quota boundary (internal, server-to-server)

Not exposed to customers. Draft interface (see D1 design §12): reserve / commit / release with idempotency key, states `RESERVED → DOWNLOADING → VERIFIED → COMMITTED` and `RESERVED → EXPIRED | RELEASED | FAILED`. The Worker never issues a presigned URL before a successful reserve. No license secret or device secret appears in D1, snapshots or customer DTOs.

## 8. Snapshot manifest — revised transport candidate

**Status: proposed correction for cross-workstream review; NOT FROZEN.** The earlier DTO shape in this section did not preserve the exact canonical schema-v3 manifest bytes required by the Windows parser and the Cloudflare `snapshot/wire-manifest.ts` candidate. This revised candidate keeps the canonical manifest as an immutable byte sequence and supplies its trusted digest separately.

### 8.1 Fetch latest manifest

`GET /api/v1/catalog/snapshot/latest`

Required headers:
- `Authorization: Bearer <session_token>`
- `X-OUMIJIA-Catalog-Client-Version: MAJOR.MINOR.PATCH.BUILD`

Standard API envelope `data` payload:

```json
{
  "manifest_bytes_base64": "<base64 of exact canonical UTF-8 manifest bytes>",
  "manifest_sha256": "<lowercase SHA-256 over those exact bytes>"
}
```

The manifest bytes use the fixed schema-v3 wire template: `schema_version`, `contract_version`, `snapshot_id`, `generation`, `generated_at_utc`, `record_count`, `total_bytes`, `previous_snapshot_id`, `min_client_version`, `data_watermark`, `shards`. Each shard descriptor uses `number`, `sha256`, `size_bytes`, `row_count`, `codec`, and `payload_ref`. Property order and compact UTF-8 serialization are fixed by the shared wire-manifest candidate. The manifest itself has no embedded self-hash. The Worker returns `manifest_sha256` out-of-band in the envelope data; the client verifies the digest against the exact decoded bytes before parsing.

The watermark remains opaque to clients; the internal D1 event sequence must never be exposed. `min_client_version` is canonical four-part `MAJOR.MINOR.PATCH.BUILD`, compared numerically.

### 8.2 Resolve and fetch a shard

`GET /api/v1/catalog/snapshot/shards/{payload_ref}`

Required headers are the same as §8.1. `payload_ref` is an opaque API reference from the authenticated manifest, never a numeric sequence, R2 object key or URL.

Standard API envelope `data` payload:

```json
{
  "url": "https://<allow-listed-storage-host>/<short-lived-signed-object-url>",
  "url_expires_at": "<RFC3339 UTC>",
  "sha256": "<same lowercase hash as the manifest shard>",
  "size_bytes": 12345,
  "required_headers": {}
}
```

The resolved SHA and byte size must exactly match the selected manifest descriptor. The URL is short-lived and memory-only. The client validates HTTPS, the configured exact-host allow-list and expiry; redirects are blocked by default. The API bearer token is never forwarded to the object URL. The client verifies exact payload size and SHA before decompressing/using the shard.

R2 object keys, bucket identifiers, source Telegram references, job/lease IDs and signed URLs must not appear in the manifest or durable customer state.

### 8.3 Reconciliation

This candidate aligns with the Windows `HttpSnapshotTransport` loopback implementation and Cloudflare `SnapshotWireManifest` candidate. It deliberately supersedes the previous §8 proposal to resolve shards by `snapshot_id + shard_number`; Backend, Cloudflare and Windows must explicitly ACCEPT / CHANGE REQUIRED before any customer route is implemented. No Worker route, D1 migration, remote R2 operation or deployment is authorized by this documentation change.

## 9. Delta events

`GET /api/v1/catalog/deltas?cursor=<opaque>`
```json
{ "batch_id": "<opaque>", "base_snapshot_id": "<opaque>", "from_watermark": "<opaque>", "to_watermark": "<opaque>",
  "schema_version": 3, "minimum_client_version": "0.8.0.8", "event_count": 0, "total_bytes": 0, "manifest_sha256": "<64hex>",
  "events": [ { "event_id": "<opaque>", "entity_type": "catalog_artifact|version|product|selection",
                "entity_id": "<opaque>", "entity_revision": 1,
                "operation": "UPSERT|TOMBSTONE", "payload": { }, "schema_version": 3 } ] }
```
Rules: a batch covers exactly the half-open event range between `from_watermark` and `to_watermark`; apply transactionally and idempotently (a replayed batch or replayed event must not duplicate a revision); reject if `base_snapshot_id` differs from the installed snapshot; tombstone requires a reason code in the payload; never hard-delete local history without a tombstone; on `410 SNAPSHOT_REQUIRED` download the full snapshot and atomically swap.

## 10. Cursor

Opaque, authenticated token bound to `{snapshot_id, watermark, schema_version, expiry}`. Clients treat it as bytes: never parse, never construct, never reuse across schemas.

Expiry and recovery: a cursor is invalid when it is expired, unknown, bound to a retired snapshot, or older than the oldest retained delta (server `pruned_through_seq`). Any invalid cursor returns `410 SNAPSHOT_REQUIRED` with the latest snapshot manifest. Recovery is: fetch manifest → fetch shards through the shard retrieval endpoint → verify SHA-256/size → apply atomically (interruption leaves the previous catalog usable) → resume deltas from the new snapshot.

## 11. Error codes

```json
{ "error": { "code": "SNAPSHOT_REQUIRED", "message": "download the latest snapshot", "retryable": false, "details": null } }
```
| Code | HTTP | Retryable |
|---|---|---|
| INVALID_REQUEST | 400 | no |
| INVALID_CLIENT_VERSION | 400 | no |
| CLIENT_VERSION_REQUIRED | 400 | no |
| CLIENT_VERSION_TOO_OLD | 400 | no |
| CLIENT_VERSION_UNSUPPORTED | 400 | no |
| UNAUTHORIZED | 401 | no |
| FORBIDDEN | 403 | no |
| LICENSE_REQUIRED | 403 | no |
| NOT_FOUND | 404 | no |
| NOT_DOWNLOADABLE | 409 | no |
| IDEMPOTENCY_CONFLICT | 409 | no |
| COMMIT_CONFLICT | 409 | no (different SHA-256/size after COMMITTED) |
| RESERVATION_NOT_ACTIVE | 409 | no (commit against RELEASED) |
| SNAPSHOT_REQUIRED | 410 | no (fetch snapshot) |
| RESERVATION_EXPIRED | 410 | yes (new download authorization with a new `Idempotency-Key`) |
| RATE_LIMITED | 429 | yes (after `retry_after`) |
| LIMIT_REACHED | 429 | yes (after `details.retry_after`, end of the entitlement period) |
| CACHE_PENDING | 503 | yes |
| TEMPORARILY_UNAVAILABLE | 503 | yes |
| INTERNAL | 500 | yes |

## 12. Security requirements

- HTTPS only; the Windows client enforces an expected R2 host allow-list and a redirect policy; signed URLs are never forwarded cross-origin.
- Redact query strings and signed URL material in logs, telemetry, crash reports and errors.
- No Telegram credentials, session data or license secrets in any DTO, snapshot or delta.
- Snapshot/delta payloads contain only the allow-listed public fields of §2.

## 13. Compatibility notes

- The v1 API (`library_api.py`, branch `feature/edz-library-api-v1`) returns a different shape (`brand`, `part_number`, `validation` text) and reads the v1 `artifacts` schema; it is not compatible with this contract or with the v2 database.
- Windows local catalog: `catalog_record_id = version_id + ':' + product_id`; both opaque.

## 14. M3 reconciliation note (AGENT-02 Phase 1)

- The internal License Server reserve request uses the customer **session token**; the
  Worker derives nothing itself and forwards the token for server-authoritative session
  and revocation checks (decision PROPOSED, see `M3_LICENSE_SERVER_PROTOCOL.md` §11.1).
- Customer download states (§6/§7) are a **Worker-owned** layer mapped onto the License
  Server reservation states; they are not the same state machine (see §11.2).
- `HASH_MISMATCH` keeps the reservation `RESERVED` (no charge) so the client can retry;
  a terminal release is an explicit Worker action.

## 15. Offline lease note

Superseded by §16, the single canonical Lease v2 contract.

## 16. Offline lease v2 (M3, Issues #6/#7)

- **Wire placement:** offline Worker download operations send the lease in the dedicated header
  `X-OUMIJIA-Offline-Lease: oumj-lease1.<payload-b64url>.<signature-b64url>`.
  The online `Authorization: Bearer <session_token>` stays for activation, renewal, rebind and other
  server-authoritative account operations. Do not overload one header for both.
- **Payload v2:** `v, typ, iss, aud, kid, sub, dev, plan, period_start, period_end, period_index,
  grant_id, lease_id, credits_granted, iat, exp`. There is no `credits_remaining`: consumption is
  recorded in Worker/D1 and reconciled to Ubuntu.
- **Device proof:** `X-OUMIJIA-Device-Proof: <ed25519-signature-b64url>`,
  `X-OUMIJIA-Device-Nonce`, `X-OUMIJIA-Device-Timestamp`; the signature covers
  `oumj-device-proof1\n<grant_id>\n<download_id>\n<nonce>\n<timestamp>`. The Worker verifies the
  registered device public key, a +/-120 s window and one-time nonce use in D1.
  `dev` alone is not anti-clone proof.
- **Golden vector:** `contracts/offline_lease_v2_golden.json` (schema_version 2; the earlier
  `offline_lease_v2_golden.json` name was a versioning mistake and is renamed). It remains
  **CANDIDATE / NOT FROZEN** until AGENT-01 and AGENT-03 ACK the exact claim bytes and proof rules.

## 17. Reservation lifecycle DTO (Owner-approved, Issue #5 comment 7770508507)

Internal License Server routes (`/internal/v1/reservations...`) and their customer-facing Worker mapping share the following terminal semantics. The single shared fixture is `contracts/m3/reservation_lifecycle_v1.json`.

```json
{ "reservation_id": "res_<opaque>", "download_id": "res_<opaque>", "state": "RESERVED|COMMITTED|RELEASED|EXPIRED",
  "url": null, "expires_at": "<UTC>", "expected_sha256": "<64 hex>", "expected_size_bytes": 1234,
  "created_at": "<UTC>", "committed_at": null, "released_at": null }
```

- `download_id` = `reservation_id`; the same value is used for the deferred-URL poll `GET /internal/v1/reservations/{download_id}` (session token in `X-OUMIJIA-Session-Token`).
- `url` is always `null` from the License Server. The Worker issues the R2 URL when ready; Windows polls GET with the same `download_id`. A URL is a bearer secret and is never stored in D1, snapshots or logs.
- Quota exhaustion: `429` with `error.code = LIMIT_REACHED` and top-level `details = {retry_after, period_end, committed, live, limit}`; `retry_after` counts to the end of the current entitlement period.
- Exact commit replay returns the persisted `COMMITTED` DTO and never inserts a second `quota_events` row; different SHA/size returns `409 COMMIT_CONFLICT`.
- Commit after `RELEASED` is `409 RESERVATION_NOT_ACTIVE`; commit after `EXPIRED` is `410 RESERVATION_EXPIRED`.
- Release after `COMMITTED` is `200` with the unchanged `COMMITTED` DTO (no refund, no quota decrement, no state change). Repeated release after `RELEASED`/`EXPIRED` returns `200` with the same terminal DTO.
- Commit/release race: exactly one terminal winner; a charge exists iff `COMMITTED` won.
- Activation/session compatibility: `contracts/m3/activation_session_v1.json`. Signed `oumj1` token with required claims `sub, dev, aud=edz-catalog, iat, exp, jti, plan, kid`. Activation returns only `license_ref`, `session_token`, `expires_at`, `plan` — never internal quota fields, pepper, secrets or private keys.
- Contract status: **CANDIDATE / NOT FROZEN** until AGENT-01 and AGENT-03 consume these exact fixtures.
