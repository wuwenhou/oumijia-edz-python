# OUMIJIA EDZ Library v2 — R2 Object Contract v0.3

**Status:** PROPOSED — owner decisions D-01 through D-10 approved; object/storage behavior is not deployed.  
**Branch:** `coord/phase-1-6-reconciliation`  
**Role:** Private on-demand binary cache plus immutable catalog snapshot/delta assets. Telegram remains the authoritative source of EDZ binaries.  
**Boundary:** No bucket, key, Worker, paid Cloudflare resource, or production configuration was created or changed.

## 1. R2 responsibilities

R2 stores:
1. EDZ binary cache objects keyed by verified content SHA-256.
2. Full catalog snapshot shards used to bootstrap Windows local SQLite.
3. Incremental catalog delta batches and their manifests after the delta release gate passes.

R2 does **not** become the authoritative EDZ archive. A cache miss is recovered from the private Telegram source only when source recoverability is confirmed. R2 is private; no public bucket or public custom domain is required.

Workers authorize and mint short-lived download URLs. Windows downloads directly from R2. Neither Ubuntu License Server nor a Worker proxies EDZ bytes.

## 2. Canonical object namespace

### 2.1 EDZ binary object

Canonical key:

```text
edz/sha256/{first_two_hex}/{sha256}.edz
```

Rules:
- `sha256` is exactly 64 lowercase hexadecimal characters.
- The first path component is the first two SHA-256 characters.
- Source filename, part key, Telegram IDs, license key, and customer/device identity are not included in the object key.
- The same bytes shared by multiple filenames/part keys map to one blob object.
- Catalog/publication records remain separate even when they share the same SHA-256.
- Key derivation is deterministic and immutable. Never overwrite an existing key with unverified bytes.

### 2.2 Full catalog snapshot

```text
catalog-snapshots/v3/{snapshot_id}/shard-{shard_number:05}.sqlite.zst
catalog-snapshots/v3/{snapshot_id}/manifest.json
```

A snapshot is immutable after state READY. Its manifest includes:
- catalog schema version;
- snapshot ID and previous snapshot ID;
- generation timestamp;
- data watermark (opaque to Windows; raw D1 sequence remains server-internal);
- record/shard counts;
- total compressed/uncompressed byte sizes as applicable;
- SHA-256 for each shard and the manifest;
- minimum supported client version;
- compression/encoding identifiers.

### 2.3 Incremental delta batch

```text
catalog-deltas/v3/{base_snapshot_id}/{batch_id}/events-{part_number:05}.jsonl.zst
catalog-deltas/v3/{base_snapshot_id}/{batch_id}/manifest.json
```

Delta is not enabled for release 1 until consistency and recovery tests pass. Each manifest binds:
- base snapshot ID and schema version;
- from/to data watermarks;
- event count and shard/part count;
- compressed/uncompressed byte sizes;
- SHA-256 values;
- minimum client version;
- explicit UPSERT and TOMBSTONE semantics.

Public API cursors are opaque/authenticated and bound to a base snapshot and watermark. They must not expose D1 `event_seq` or internal entity IDs.

## 3. Binary integrity contract

- SHA-256 is the content identity; an R2 ETag (especially multipart ETag) is **not** the original file SHA-256.
- Store expected size and SHA-256 in D1 before a cache object can be treated as available.
- Upload metadata/custom metadata containing a claimed hash is useful for reconciliation but is not proof of object-byte integrity.
- Mark an object AVAILABLE only after the object has been verified end-to-end: read back and hash the complete stored object, or use a checksum mechanism only after its exact end-to-end behavior has been proven in the deployed R2/S3-compatible path.
- A zero-byte EDZ is invalid.
- A failed/mismatched verification leaves the object non-downloadable and creates a reconciliation record; never silently overwrite a good object.

Required equality before AVAILABLE:
```text
actual_size_bytes == catalog_size_bytes
actual_sha256     == catalog_sha256 == canonical_object_key_sha256
```

## 4. Cache-fill workflow

1. A Worker/API request or background sync asks for a version by `version_id`; clients never submit an arbitrary R2 object key.
2. Resolve the version to D1 blob metadata by SHA-256.
3. If the blob is AVAILABLE and verified, skip filling.
4. Otherwise claim an idempotent fill job keyed by SHA-256. A unique active lease/job per SHA prevents duplicate concurrent workers from racing.
5. Telegram Sync Agent checks the corresponding private-source locator and confirms the origin is recoverable.
6. Agent downloads/streams the source, checks expected byte size and computes SHA-256 before upload.
7. Upload to the deterministic key. Use multipart/resumable upload for large files and persist upload ID, part numbers, ETags, and lease expiry.
8. Complete multipart only after every expected part is present. A multipart ETag is not a SHA-256.
9. Read back and verify the complete object (or prove an equivalent trusted checksum workflow).
10. Transition D1 blob state to AVAILABLE only after verification has passed and the fill lease is still valid.
11. Record fill result, size/hash, verification timestamp and attempt information. Do not expose Telegram origin metadata in customer responses.

Concurrency:
- one active fill lease per SHA;
- lease renewal while the worker is active;
- idempotent retries;
- lease expiry recovery;
- reconcile an object that exists after a worker crash before re-uploading;
- never allow a stale lease holder to overwrite or mark the object AVAILABLE after its lease is lost.

For a final EDZ file up to approximately 200 MiB, multipart is preferred for retry/resume reliability. Re-evaluate thresholds from measured transfer size and failure rate; do not infer final EDZ size from large source archives or split-volume inputs.

## 5. Download workflow

1. Windows requests a catalog `version_id`, not a SHA or arbitrary key.
2. Worker loads the canonical search/download projection and confirms:
   - publication provenance is eligible;
   - validation/visibility policy passes;
   - the selected version is not withdrawn, quarantined, or `UNPROVEN_ARCHIVED`;
   - blob object is AVAILABLE with verified SHA and size.
3. Worker calls Ubuntu License Server server-to-server to reserve quota idempotently for the license/device/version.
4. Only after successful reservation does Worker create a short-lived presigned GET URL.
5. URL TTL target: approximately 2–5 minutes, configurable from observed download/retry behavior. A retry obtains a fresh URL using the same idempotency reservation; do not lengthen URL lifetime just to hide retry problems.
6. Windows downloads to a temporary `.part` file.
7. Client checks actual byte count and SHA-256 against the catalog expectation.
8. On exact match, atomically rename to the final cache path and send the completion assertion to the Worker/License Server.
9. License Server commits quota on matching client-reported SHA/size. This is an explicit client assertion, not independent proof of long-term retention or EPLAN import.
10. On mismatch, interruption, expiry or failure, do not import the file; release/expire the reservation according to the License Server policy.

The R2 URL is a bearer secret:
- never store it in D1, snapshots, download history, telemetry, crash dumps or logs;
- redact query strings in HTTP/client logs and exception messages;
- use HTTPS only;
- the Windows client must enforce an expected R2 host/allowlist and must not forward a signed URL across an arbitrary cross-origin redirect;
- use a fresh signed URL for a retry rather than persisting it.

The R2 Workers binding is not assumed to create an S3-compatible presigned URL by itself. Implement signing through a reviewed SigV4-compatible signer/SDK and test the exact endpoint, region, canonical headers and expiry behavior end-to-end before release.

## 6. Cache budget and admission policy

Initial owner-approved operational target is **10,000,000,000 decimal bytes** (10 GB), not 10 GiB.

| Threshold | Action |
|---:|---|
| 8,000,000,000 bytes | Begin proactive eviction of eligible objects |
| 9,000,000,000 bytes | Raise pressure alert and intensify cleanup/reconciliation |
| Projected 10,000,000,000 bytes | Pause new cache fills until capacity is recovered |

These are initial policy values, not measurements of current R2 use. Make them configurable and report actual stored bytes, in-flight multipart bytes, and projected post-upload bytes.

Admission must account for:
- stored objects;
- uploads currently in progress;
- multipart parts not yet completed;
- objects in DELETE_PENDING until deletion is confirmed.

## 7. Eviction contract

Never evict:
- an object with an unexpired active download lease;
- an object being uploaded, verified, or reconciled;
- an operator-pinned object;
- a blob whose Telegram origin is not confirmed recoverable;
- an object under a retention/legal hold;
- an object whose delete operation is already uncertain or awaiting reconciliation.

Eligible candidates are ordered by:
1. least recently accessed;
2. then least frequently accessed;
3. then oldest successful cache time.

Update access metadata on successful authorized access, not merely on search. The eviction candidate must be rechecked against leases, pin state and recoverability immediately before deletion.

State transition:
```text
AVAILABLE -> DELETE_PENDING -> ABSENT
```

- A failed delete remains DELETE_PENDING and is retried/reconciled.
- D1 catalog records, product links, publication evidence, validation evidence and SHA identity are never deleted as a side effect of cache eviction.
- A later request may refill an ABSENT object from Telegram if source recovery is still confirmed.
- Never claim a blob is recoverable solely because a historical source locator exists; the source access/recovery state must be checked.

## 8. Object and job state model

Suggested D1 object states:
- `ABSENT`
- `UPLOAD_PENDING`
- `UPLOADING`
- `VERIFYING`
- `AVAILABLE`
- `VERIFY_FAILED`
- `DELETE_PENDING`

Fill job states:
- `QUEUED`
- `CLAIMED`
- `UPLOADING`
- `VERIFYING`
- `COMPLETED`
- `RETRYABLE_FAILED`
- `PERMANENT_FAILED`
- `ABORTED`

A state transition must be idempotent and conditional on the current lease/version. Do not accept stale-worker status updates.

Incomplete multipart uploads require lifecycle/reconciliation cleanup. The cleanup interval must be configured after measuring maximum expected transfer duration; it must not abort a live upload.

## 9. Security boundaries

- Private bucket only; no public object ACL.
- Workers signs access only after catalog eligibility, blob verification, license authorization and quota reservation.
- Windows receives access to one expected object through one short-lived URL, not listing/bucket credentials.
- Telegram credentials/session data remain in the Sync Agent environment.
- License keys/device secrets remain in the License Server; do not put them in R2 object keys or metadata.
- Snapshot/delta assets contain only approved public DTO fields. Exclude private Telegram source IDs/messages, local server paths, tokens, license/device secrets and signed URLs.
- Operator/debug logs may contain opaque internal IDs and error codes but must not contain signed URLs, raw Telegram credentials, or license secrets.

## 10. Failure and reconciliation cases

| Failure | Required behavior |
|---|---|
| Telegram source unavailable | Keep blob non-AVAILABLE; mark recovery state unavailable/unknown; retry only through bounded backoff |
| Downloaded source hash/size mismatch | Quarantine the fill attempt; do not upload or mark AVAILABLE |
| R2 upload interrupted | Preserve multipart state while lease is valid; resume or abort through reconciliation |
| Worker crashes after multipart complete | Reconcile object existence and independently verify before changing D1 to AVAILABLE |
| R2 object exists but D1 says ABSENT | Verify bytes and adopt only if key/hash/size all match; otherwise quarantine/delete safely |
| D1 says AVAILABLE but object is missing | Immediately make it non-downloadable and queue reconciliation/refill |
| Duplicate fill requests | One active SHA lease; other callers wait or receive PENDING_CACHE |
| Eviction races with download | Active lease protects object; recheck before delete |
| Delete request fails | Retain DELETE_PENDING until confirmed; never report capacity reclaimed early |
| Signed URL expires mid-transfer | Client requests fresh URL under same idempotency reservation; never reuse/log the old URL |
| Client SHA assertion mismatches | Do not commit quota; record failure and release/expire reservation |

## 11. Required tests before release

- SHA-key derivation and same-SHA deduplication across filenames/part keys.
- Full-object read-back SHA and size verification.
- Multipart part ordering, resume, completion, interrupted upload and abandoned upload cleanup.
- Concurrent same-SHA fill claim and stale lease rejection.
- Worker crash after upload completion, before D1 state transition.
- Presigned GET expiry, exact host, HTTPS, redirect handling and URL-log redaction.
- Client `.part`, size/hash verification, atomic rename and interruption recovery.
- Eviction at 8/9/10 GB, concurrent leases, pinning, non-recoverable source protection, failed deletes and re-fill.
- D1/R2 state reconciliation in both directions.
- Snapshot/delta asset SHA and manifest validation.
- R2 error/timeout/retry behavior under representative 100–200 MiB final EDZ sizes.

## 12. Non-goals and approval gates

- No EDZ byte proxy through Workers or Ubuntu.
- No Telegram/MTProto implementation inside Workers.
- No public bucket or public custom domain.
- No automatic eviction of unproven/unrecoverable source objects.
- No assumption that ETag equals SHA-256.
- No assumption that client SHA confirmation proves customer retention or EPLAN import.
- No bucket creation, paid Cloudflare resource, production key, Worker deployment, or billing change is authorized by this contract.

The R2 contract is ready for technical review only. It becomes an implementation baseline only after D1 schema review, security review, disposable-resource tests, and separate owner approval for Cloudflare resource creation/costs.
