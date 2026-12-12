# OUMIJIA EDZ Library v2 — API DTO & State Contract v0.3

- **Status:** PROPOSED wire contract for review. No Worker, API, D1 or R2 resource is deployed.
- **Branch:** `agent/phase1-8-backend-reconciliation`
- **Base:** `coord/phase-1-6-reconciliation` @ `2e57272`
- **Companion:** `D1_TECHNICAL_DESIGN_v0.3.1.md`, `d1/0002_catalog_schema_v0.3.sql`
- **Scope:** customer catalog/search DTO, download authorization DTO, snapshot/delta DTO, cursor and error codes, internal License Server boundary.
- **Privacy rule:** no Telegram `destination_id`, `destination_message_id`, `source_chat_id`, `source_message_id`, tokens, evidence IDs, operator identities or private paths ever appear in a customer DTO, snapshot or delta (see §2).

## 1. Conventions

- Base path: `/api/v1`.
- JSON, UTF-8. Timestamps are ISO-8601 UTC strings.
- Every request carries `Authorization: Bearer <api-key>` (customer key, distinct from the Telegram bot tokens).
- Idempotency: mutating calls accept `Idempotency-Key` header (required for download creation).
- Envelope:
```json
{ "api_version": 1, "request_id": "<opaque>", "data": { }, "error": null }
```
On error `data` is null and `error` is an object (§11).

## 2. Identifier and privacy contract

| Field | Type | In customer DTO | Notes |
|---|---|---|---|
| `catalog_artifact_id` | opaque string (UUID) | YES | no Telegram identity |
| `publication_id` | opaque string (UUID) | YES | 1:1 with artifact in release 1 |
| `version_id` | opaque string (UUID) | YES | request key for downloads |
| `product_id` | opaque string (UUID) | YES | |
| `part_key` | string | YES | exact EPLAN part key, case preserved |
| `filename` | string | YES | published EDZ basename |
| `filename_key_v1` | string | YES | NFC + lower, informational |
| `sha256` | 64 lowercase hex | YES | blob content identity |
| `size_bytes` | integer | YES | |
| `destination_id` / `destination_message_id` | integer | **NO** | backend only |
| `source_chat_id` / `source_message_id` | integer | **NO** | backend only |
| `blob_id`, `evidence_id`, `token` | string | **NO** | internal |
| operator identity, private paths, signed URLs | string | **NO** | never |

`catalog_record_id` used by the Windows local catalog is `version_id + ':' + product_id` (both opaque).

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
  "versions": [ {"version_id": "...", "is_current": true, "validation_level": "...", "availability": "...", "sha256": "...", "size_bytes": 0} ] }
```
`version_id` identifies one immutable content instance. `publication_id` identifies the publication sidecar (1:1 with the artifact in release 1). Neither is derived from Telegram IDs.

## 6. Download

### 6.1 Create
`POST /api/v1/downloads` with `Idempotency-Key`.
```json
request:  { "version_id": "<opaque>" }
response: { "download_id": "<opaque>", "state": "RESERVED", "expires_at": "...", "url": null }
```
If the version is not download-capable:
- `403 LICENSE_REQUIRED` when the license server denies,
- `409 NOT_DOWNLOADABLE` when availability/eligibility is not satisfied,
- `503 CACHE_PENDING` when `PENDING_CACHE` (retry later).

### 6.2 Presigned URL
When authorized, the same call (or `GET /api/v1/downloads/{id}`) returns:
```json
{ "download_id": "...", "state": "DOWNLOADING",
  "url": "https://<r2-host>/<object>?<signed>", "url_expires_at": "...",
  "expected_sha256": "<64hex>", "expected_size_bytes": 123456,
  "content_disposition_filename": "example.edz" }
```
The URL is a bearer secret: it is returned once, never stored in D1, snapshots, logs or download history, and never forwarded across an unapproved redirect. A retry obtains a fresh URL under the same idempotency reservation.

### 6.3 Completion
`POST /api/v1/downloads/{id}/commit` `{ "sha256": "<64hex>", "size_bytes": 123456 }`
→ `{ "state": "COMMITTED" }` or `{ "state": "RELEASED", "reason": "HASH_MISMATCH" }`.
The client report is an assertion, not independent proof of retention or EPLAN import.

`DELETE /api/v1/downloads/{id}` releases the reservation.

## 7. License/quota boundary (internal, server-to-server)

Not exposed to customers. Draft interface (see D1 design §12): reserve / commit / release with idempotency key, states `RESERVED → DOWNLOADING → VERIFIED → COMMITTED` and `RESERVED → EXPIRED | RELEASED | FAILED`. The Worker never issues a presigned URL before a successful reserve. No license secret or device secret appears in D1, snapshots or customer DTOs.

## 8. Snapshot manifest

`GET /api/v1/catalog/snapshot/latest`
```json
{ "catalog_schema_version": 3,
  "snapshot_id": "<opaque>",
  "generated_at": "...",
  "record_count": 0,
  "previous_snapshot_id": "<opaque|null>",
  "data_watermark": "<opaque>",
  "total_bytes": 0,
  "manifest_sha256": "<64hex>",
  "minimum_client_version": 1,
  "shards": [ { "shard_number": 0, "object_key": "catalog-snapshots/v3/<id>/shard-00000.sqlite.zst", "sha256": "<64hex>", "size_bytes": 0, "row_count": 0 } ] }
```
`data_watermark` is opaque to clients; the raw D1 sequence is never exposed.

## 9. Delta events

`GET /api/v1/catalog/deltas?cursor=<opaque>`
```json
{ "batch_id": "<opaque>", "base_snapshot_id": "<opaque>", "from_watermark": "<opaque>", "to_watermark": "<opaque>",
  "schema_version": 3, "minimum_client_version": 1, "event_count": 0, "total_bytes": 0, "manifest_sha256": "<64hex>",
  "events": [ { "event_id": "<opaque>", "entity_type": "catalog_artifact|version|product|selection",
                "entity_id": "<opaque>", "entity_revision": 1,
                "operation": "UPSERT|TOMBSTONE", "payload": { }, "schema_version": 3 } ] }
```
Rules: apply transactionally; reject if `base_snapshot_id` differs from the installed snapshot; tombstone requires a reason code in the payload; never hard-delete local history without a tombstone; on `410 SNAPSHOT_REQUIRED` download the full snapshot and atomically swap.

## 10. Cursor

Opaque, authenticated token bound to `{snapshot_id, watermark, schema_version, expiry}`. Clients treat it as bytes: never parse, never construct, never reuse across schemas. Expired/unknown cursor → `410 SNAPSHOT_REQUIRED`.

## 11. Error codes

```json
{ "error": { "code": "SNAPSHOT_REQUIRED", "message": "download the latest snapshot", "retryable": false, "details": null } }
```
| Code | HTTP | Retryable |
|---|---|---|
| INVALID_REQUEST | 400 | no |
| UNAUTHORIZED | 401 | no |
| FORBIDDEN | 403 | no |
| LICENSE_REQUIRED | 403 | no |
| NOT_FOUND | 404 | no |
| NOT_DOWNLOADABLE | 409 | no |
| IDEMPOTENCY_CONFLICT | 409 | no |
| SNAPSHOT_REQUIRED | 410 | no (fetch snapshot) |
| RESERVATION_EXPIRED | 410 | yes (new reservation) |
| RATE_LIMITED | 429 | yes (after `retry_after`) |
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
