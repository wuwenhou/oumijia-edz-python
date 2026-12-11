# R2 Object Contract — v0.2

**Status:** Proposed, not deployed. R2 is an on-demand private binary cache; Telegram remains the source of truth.

## Object namespace
EDZ binary:
`blobs/edz/sha256/{first2}/{next2}/{sha256}.edz`

Catalog snapshot shards:
`catalog-snapshots/{schema_version}/{snapshot_id}/shard-{number:05}.sqlite.zst`

The source filename is display metadata only. It must not determine the R2 object key.

## Identity and integrity
- Canonical blob identity is lowercase 64-character SHA-256.
- Store `size_bytes` in D1.
- A multipart ETag is not the original file SHA-256.
- Mark the D1 blob `AVAILABLE` only after upload completion and integrity verification.
- Strong verification means reading back and hashing the full object, or using a trusted supported checksum path verified end-to-end.
- Claimed SHA metadata alone is not proof of object-byte integrity.

## Upload path
1. Claim an idempotent fill job keyed by SHA-256.
2. Telegram Sync Agent obtains the private-source file and checks expected size.
3. Agent computes SHA-256 before upload.
4. Upload to private R2 at deterministic object key.
5. For final files around 100–200 MiB, prefer multipart for retry/resume; single PUT restarts from byte zero on failure.
6. Complete multipart using exact part numbers and returned ETags.
7. Verify size and checksum; only then transition D1 to `AVAILABLE`.

R2 supports up to 10,000 parts and objects up to 5 TiB. Persist multipart state and abort abandoned uploads by reconciliation/lifecycle. A per-SHA claim/lease prevents duplicate workers repeatedly overwriting the same key.

## Download path
1. Windows requests an authorized `version_id`, never an arbitrary object key.
2. Workers checks `is_downloadable=1`, license/quota and blob state.
3. Workers resolves `version_id -> blob_id -> object_key`.
4. Workers generates a short-lived presigned GET URL (design target 2–5 minutes).
5. Windows downloads to a `.part` file.
6. Client verifies expected size and SHA-256, then atomically renames.
7. Only verified files reach EPLAN import.

Presigned URLs are bearer tokens: never log them or store them in download history. The R2 Workers binding does not itself generate S3 presigned URLs; use server-side SigV4 signing (for example `aws4fetch` or an S3 SDK in the Worker).

## Cache manager
Proposed decimal-byte defaults (configurable):
- budget: 10,000,000,000 bytes
- begin eviction: 8,000,000,000 bytes
- pressure alert: 9,000,000,000 bytes
- pause new fills at projected 10,000,000,000 bytes

If the owner intended GiB rather than GB, change values before implementation.

States: `NORMAL`, `EVICTING`, `PRESSURE`, `INSERT_PAUSED`.

Never evict:
- active download lease;
- upload or verification in progress;
- operator-pinned object;
- object whose Telegram origin is not confirmed recoverable;
- retention/legal-hold object.

Candidate order: least recently accessed, then least frequently accessed, then oldest cached. Deletion transitions `AVAILABLE -> DELETE_PENDING -> ABSENT`; failed deletes remain for reconciliation.

## Topology
Workers authorizes and signs; Windows downloads directly from R2. Ubuntu License Server is called server-to-server only and never carries EDZ bytes. Telegram remains the private origin. No public bucket or custom domain is required.
