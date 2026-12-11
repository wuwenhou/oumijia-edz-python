# OUMIJIA EDZ Library v2 — Data Contract v1

- **Document ID:** `OUMIJIA-EDZ-LIBRARY-DATA-CONTRACT-v1`
- **Status:** Proposed contract for source review; not a production schema or deployment instruction
- **Scope:** Eligibility, identity, provenance, validation level, metadata, catalog distribution, and download-availability records for the OUMIJIA EDZ Library
- **Review target:** `wuwenhou/oumijia-edz-python` (production v2 code path)
- **Important:** This document is the review baseline. The reviewing agent must verify every implementation claim against the current repository source and report discrepancies. It must not infer that a proposed rule is already implemented.

---

## 1. Purpose

Define a deterministic, auditable contract for converting EDZ output records from the existing Telegram publishing pipeline into a searchable customer catalog that can eventually contain millions of EDZ entries.

The contract separates five concepts that must not be conflated:

1. **Product identity** — the exact EPLAN part key (`part_key`).
2. **File identity** — the normalized EDZ filename key (`filename_key`).
3. **Content identity** — the SHA-256 digest of the actual EDZ bytes (`sha256`).
4. **Publication evidence** — proof that the corresponding output was successfully published to the configured destination.
5. **Validation level** — what is actually known about the EDZ: original source, structurally checked generated output, or successfully imported/tested in EPLAN.

A matching hash does not prove product identity. A Telegram upload receipt does not prove EPLAN import success. A filename match does not prove that two files contain identical bytes.

## 2. Scope and non-goals

### In scope

- Catalog eligibility from the v2 output/publish/receipt/proof records.
- Stable identity and deduplication rules.
- Validation-status semantics and evidence requirements.
- Metadata fields and provenance.
- Snapshot/delta distribution to the Windows client.
- Download availability and the separation between catalog metadata and file storage.
- Review requirements for the current repository implementation.

### Out of scope

- Changing the live Telegram runtime, active SQLite database, Telegram sessions, or production services.
- Performing schema migrations or backfills.
- Implementing the Cloudflare Worker, R2, license server, or Windows UI.
- Treating a proposed field or rule in this document as evidence that the current code already implements it.
- Claiming that every record in `outputs`, `receipts`, or `upload_proofs` is a valid customer-downloadable catalog item.

## 3. Source-of-truth mapping to inspect

The Phase 0 runtime inventory reported the following v2 tables and fields. The agent must confirm these against the exact checked-out source and migration definitions before accepting this mapping.

| Source | Relevant fields | Intended meaning |
|---|---|---|
| `outputs` | `id`, `part_key`, `chat_id`, `message_id`, `path`, `sha256` | A locally recorded output and its source/provenance reference |
| `output_validation` | `output_id`, `sha256`, `generated`, `approval` | Validation metadata associated with an output; the stored hash must match the output hash |
| `publish` | `part_key`, `destination_id`, `output_id`, `state`, `token`, `updated_at` | Publication lifecycle for a part key |
| `receipts` | `destination_id`, `message_id`, `part_key`, `origin` | Destination message receipt; `origin` distinguishes upload receipts from inventory observations |
| `upload_proofs` | `destination_id`, `message_id`, `part_key`, `sha256`, `size_bytes` | Positive upload proof associated with a receipt |
| `parts` | `part_key` | Exact product/part identity key |

Reported relationships to verify:

- `outputs.id` is referenced by `publish.output_id` and `output_validation.output_id`.
- The receipt identity is the tuple `(destination_id, message_id, part_key)`.
- `upload_proofs` is tied to the same destination/message/part tuple as its receipt.
- `publish.state` includes at least `claimed`, `ambiguous`, and `posted`.
- `receipts.origin` distinguishes at least `inventory` from `upload`.

The agent must identify the exact source files, functions, SQL statements, and migrations implementing these relationships. Do not use an old v1 API branch or the legacy `state.sqlite3` as a substitute for the current v2 runtime path.

## 4. Canonical catalog record

The logical unit of the v1 catalog is **one published EDZ output for one exact `part_key`**. The current v2 data model appears to publish by `part_key`; the agent must flag any source behavior that violates this assumption (for example, one EDZ output representing multiple part keys).

Proposed logical record:

| Field | Type | Required | Meaning / rule |
|---|---|---:|---|
| `catalog_record_id` | string | Yes | Stable identifier for this published output record. Derive from an immutable publication identity, not from filename alone. Candidate: destination ID + destination message ID + exact part key. |
| `part_key` | string | Yes | Exact EPLAN part key. Preserve the original value and case; do not silently case-fold or fuzzy-normalize it. |
| `filename` | string | Yes | Published EDZ basename, including `.edz`; take from verified output/upload metadata. Do not invent a filename if unavailable. |
| `filename_key` | string | Yes | Normalized filename identity using the repository's existing `file_key` behavior. Confirm exact NFC/casefold/extension rules in source. |
| `sha256` | 64-char hex string | Yes | SHA-256 of the actual output bytes. Must agree across output metadata, upload proof, and stored blob verification. |
| `size_bytes` | integer > 0 | Yes | Exact byte size of the uploaded/available EDZ. Must agree with proof and actual bytes. |
| `validation_level` | enum | Yes | One of the defined values in Section 6. |
| `manufacturer` | string or null | No | Manufacturer/brand only when extracted from verifiable EDZ metadata. |
| `product_group` | string or null | No | EPLAN product group only when present in verifiable metadata. |
| `description` | string or null | No | Optional enriched description; null when not available from source evidence. |
| `ean` | string or null | No | Optional EAN; null unless explicitly extracted and validated. |
| `source_chat_id` | string/integer | Yes | Origin source chat reference from `outputs.chat_id`. |
| `source_message_id` | string/integer | Yes | Origin source message reference from `outputs.message_id`. |
| `destination_id` | string/integer | Yes | Publishing destination ID. |
| `destination_message_id` | string/integer | Yes | Confirmed destination message ID from the upload receipt/proof tuple. |
| `published_at` | timestamp or null | No | Publication time only if the v2 database/source exposes a reliable timestamp. Do not substitute `updated_at` without documenting its semantics. |
| `first_seen_at` | timestamp or null | No | First catalog-observation time, if maintained by the catalog indexer. |
| `blob_key` | string | Yes for downloadable records | Content-addressed object key, preferably derived from SHA-256. This is a catalog/storage mapping, not a field claimed to exist in the current Telegram database. |
| `availability` | enum | Yes | `AVAILABLE`, `PENDING_CACHE`, `UNAVAILABLE`, or another explicitly documented state. A published Telegram message alone does not mean an R2 object is already available. |
| `schema_version` | integer/string | Yes | Catalog record schema version. |

### 4.1 Record identity

Use separate keys for separate purposes:

- **Product:** exact `part_key`.
- **Filename:** normalized `filename_key`.
- **Bytes:** `sha256`.
- **Published instance:** destination/message/part identity.

Do not use SHA-256 as the sole catalog-record key. Two different part keys or filenames can legitimately refer to the same byte content. They may share one physical blob while remaining separate logical catalog records.

Do not use `part_key` as the only catalog-record key either: the same part may have multiple published EDZ versions over time. The contract must preserve multiple immutable published instances and define which one is the current/default result without deleting history.

## 5. Eligibility gate — a record may enter the customer catalog only when all checks pass

The proposed v1 inclusion predicate is a conjunction, not a score. A candidate is eligible only if:

1. A matching `outputs` row exists.
2. A matching `publish` row points to that exact `outputs.id` and exact `part_key`.
3. `publish.state = 'posted'`.
4. A matching `receipts` row exists for the exact `(destination_id, destination_message_id, part_key)` tuple.
5. The matching receipt has `origin = 'upload'`; an `inventory` receipt is not upload evidence.
6. A matching `upload_proofs` row exists for the same tuple.
7. `upload_proofs.sha256` equals `outputs.sha256` (case/format normalization only for hex representation, not digest value).
8. `upload_proofs.size_bytes > 0` and equals the actual EDZ byte size.
9. The actual bytes are available to the catalog ingestion/cache process and their recomputed SHA-256 equals the proof/output SHA-256.
10. A matching `output_validation` row exists if the runtime contract requires it to determine `generated`; its stored SHA must equal the output SHA. If it is absent or mismatched, the candidate is held for reconciliation rather than assigned a validation level by assumption.
11. The publication is not `claimed`, `ambiguous`, or otherwise uncertain.
12. The filename and part identity checks pass; contradictory metadata is held for review.

A candidate that fails any gate must not silently appear as downloadable. It should be omitted or placed in a separate internal quarantine/reconciliation queue with a machine-readable reason.

### 5.1 Failure/reconciliation reason codes

Suggested stable reason codes:

- `MISSING_OUTPUT`
- `MISSING_PUBLISH`
- `PUBLISH_NOT_POSTED`
- `PUBLISH_OUTPUT_MISMATCH`
- `MISSING_UPLOAD_RECEIPT`
- `RECEIPT_NOT_UPLOAD_ORIGIN`
- `MISSING_UPLOAD_PROOF`
- `PROOF_HASH_MISMATCH`
- `PROOF_SIZE_INVALID`
- `ACTUAL_FILE_MISSING`
- `ACTUAL_HASH_MISMATCH`
- `ACTUAL_SIZE_MISMATCH`
- `MISSING_OUTPUT_VALIDATION`
- `OUTPUT_VALIDATION_HASH_MISMATCH`
- `FILENAME_IDENTITY_MISMATCH`
- `PART_KEY_MISMATCH`
- `AMBIGUOUS_PUBLICATION`
- `DUPLICATE_CONFLICT`

The implementation may use different names, but it must expose equivalent explainable outcomes.

## 6. Validation-level semantics

The catalog must never imply that an upload operation is equivalent to an EPLAN import test.

| `validation_level` | Meaning | Minimum evidence required | Customer-facing wording |
|---|---|---|---|
| `SOURCE_ORIGINAL` | An original/source EDZ, not a generated/split/rebuilt output. This status does not imply EPLAN import testing. | `generated = 0` with matching output-validation SHA, plus the eligibility/upload checks in Section 5. | “Original source file; EPLAN import not independently verified by this status.” |
| `STRUCTURAL_ONLY` | A generated EDZ that passed a defined structural/package validation, but has not passed a recorded EPLAN import test. | `generated = 1` plus explicit structural-validation evidence tied to the exact SHA-256, validator/version, timestamp, and PASS result. `generated = 1` alone is insufficient. | “Package structure checked; EPLAN import not confirmed.” |
| `EPLAN_APPROVED` | A generated EDZ that passed a recorded EPLAN import/open validation. | `generated = 1` plus an evidence record tied to the exact SHA-256, EPLAN version/build, test environment or runner, PASS result, timestamp, and evidence reference (log/report). | “EPLAN import tested successfully in the stated version.” |
| `GENERATED_UNVERIFIED` | A generated output for which no acceptable structural or EPLAN evidence is available. | `generated = 1`, but required validation evidence is absent or incomplete. | Internal state by default; do not present as validated. |

### 6.1 Critical interpretation of `output_validation.approval`

The Phase 0 audit reported `output_validation.approval` as free text. A non-null free-text value must **not automatically** be interpreted as `EPLAN_APPROVED`.

The source reviewer must determine:

- Which function writes `approval` (reported function name: `approve_generated`; verify exact implementation).
- Who/what is allowed to call it.
- Whether it stores evidence that an EPLAN import actually succeeded, or merely an administrative approval/comment.
- Whether evidence is structured, immutable, attributable, hash-bound, and independently auditable.

If the existing field cannot prove a successful EPLAN import, the implementation must not map it directly to `EPLAN_APPROVED`. Propose a separate structured validation-evidence record or a documented equivalent. Do not alter the production schema during this review.

### 6.2 What `upload_proofs` proves — and does not prove

A matching positive `upload_proofs` row can support the claim that a particular output was uploaded to a destination with a recorded SHA-256 and byte size, assuming the writer and transaction logic are correct.

It does **not** prove:

- EPLAN opened or imported the EDZ successfully.
- The EDZ is semantically correct for the named part.
- The displayed manufacturer/description is accurate unless separately parsed and checked.
- The customer's later download completed or the file was imported on the customer's machine.

## 7. Metadata extraction rules

The Phase 0/source review notes reported that current metadata parsing can inspect an EPLAN manifest and, in some cases, a single Part XML. Reported fields/attributes include:

- Manifest package type / part key.
- Manufacturer candidates such as `P_ARTICLE_MANUFACTURER_NAME`, `P_ARTICLE_MANUFACTURER`, or `MANUFACTURER`.
- Product-group candidates such as `P_ARTICLE_PRODUCTGROUP` or `P_ARTICLE_PRODUCTTOPGROUP`.

The agent must verify the parser's actual behavior and limitations in the current source. In particular:

- Do not claim comprehensive metadata extraction if only one Part XML is inspected.
- Do not invent `description`, `EAN`, manufacturer, product group, or other fields when absent.
- Preserve raw extracted values and record parser/version provenance when enrichment is introduced.
- Keep `part_key` as the authoritative exact identity; manufacturer/name metadata is searchable descriptive data, not a replacement key.
- Store nullable metadata as null, not as guessed values or empty strings with implied meaning.

Suggested optional enrichment provenance:

- `metadata_parser_name`
- `metadata_parser_version`
- `metadata_extracted_at`
- `metadata_source_path` or internal source reference
- `metadata_quality` / extraction warnings

These are proposed catalog fields, not assertions about existing production columns.

## 8. Duplicate, version, and conflict policy

1. **Same SHA-256, different part keys:** keep separate catalog records; allow them to reference the same physical blob.
2. **Same SHA-256, different filenames:** keep distinct file identities when both are valid publications; share the blob.
3. **Same part key, different SHA-256:** preserve both published instances. Select a current/default version only through an explicit deterministic policy (for example, latest confirmed publication time), never by arbitrary row order.
4. **Same normalized filename, different SHA-256:** treat as a conflict/version case; do not overwrite silently.
5. **Same destination/message/part tuple with conflicting proof data:** quarantine and reconcile; do not choose one value silently.
6. **`claimed` or `ambiguous` publication:** never index as a confirmed publication.
7. **Inventory-only receipt:** never treat as a successful upload proof.
8. **Missing local source file:** do not mark downloadable merely because a Telegram receipt exists. Confirm a readable origin or verified cached blob before issuing a download URL.

The reviewer must inspect uniqueness constraints and upsert behavior to see whether they preserve these rules or accidentally discard historical versions.

## 9. Storage and download availability contract

Catalog metadata and EDZ file bytes are separate assets.

- Catalog metadata can be distributed as snapshots/deltas.
- EDZ bytes may be cached on demand in object storage (for example, R2) instead of preloading every source file.
- Use SHA-256 as the content-addressed physical blob key, for example `edz/sha256/<first-two-hex>/<sha256>.edz`; exact object-key format is an implementation choice.
- Before changing an artifact's state to `AVAILABLE`, verify the cached object's size and SHA-256 against the catalog record.
- `PENDING_CACHE` means the catalog entry exists but the file is not yet staged for direct download.
- `UNAVAILABLE` means no verified origin/cache path is currently available.
- Do not proxy large EDZ files through the license API/Worker unless a measured requirement explicitly justifies it. The public API should authorize and issue a short-lived download reference; object storage should carry the file bytes.
- A signed URL is a bearer credential. Use a short expiry, avoid logging it, and do not treat it as a permanent catalog field.

The agent's review scope is to identify data/source dependencies and risks, not to deploy R2 or change the Telegram service.

## 10. Download and quota event semantics (interface boundary)

The catalog record does not itself consume a customer quota. A license/download service should account for a download through a separate transaction state machine, not by changing publication/receipt rows.

Suggested lifecycle:

`RESERVED -> DOWNLOADING -> VERIFIED -> COMMITTED`

- Reserve quota idempotently before issuing the download authorization.
- Commit only after the client reports that the downloaded bytes match the expected SHA-256 and size.
- Release or expire a reservation on a failed/abandoned transfer according to a documented timeout policy.
- Use an idempotency key so retries cannot double-charge.
- Record the artifact ID, license/device binding, expected SHA-256, expected size, and final outcome.

Important limitation: when the client downloads directly from object storage and later reports its own hash result, the server receives a client assertion. It is not absolute proof that the file was retained or imported. Stronger server-side completion verification would require a controlled transfer gateway or another independently verifiable mechanism, with additional bandwidth/cost implications.

This section defines an interface boundary only; the agent should not implement quota or license changes in this task.

## 11. Catalog scale and local search contract

Target scale: approximately 3 million EDZ catalog entries, as stated by the project owner. This is a design target, not a verified current production row count.

Recommended division of responsibilities:

- **Windows Tool:** local SQLite catalog and FTS5 search; exact lookup by `part_key`, exact/prefix filename lookup by `filename_key`, and text search over available descriptive metadata.
- **Cloud delivery:** versioned catalog snapshot and incremental delta files; download the metadata assets only when needed.
- **Object storage:** on-demand EDZ blob cache, deduplicated by SHA-256.
- **License service:** license/device/quota authorization only; not a per-keystroke catalog search engine.
- **Telegram sync agent:** private source access and controlled fetch/cache workflow; independent from public search traffic.

Do not assume a specific SQLite file size for 3 million rows. Benchmark a representative dataset, including indexes and FTS5, and report actual database size, build time, update time, and search latency before finalizing deployment limits.

### 11.1 Snapshot and delta proposal

A practical initial format is:

- A versioned SQLite snapshot (optionally compressed for transport) containing canonical catalog records and required indexes.
- Incremental delta files containing deterministic `UPSERT` and `DELETE`/`TOMBSTONE` operations.
- A manifest containing at least:
  - `catalog_schema_version`
  - `snapshot_id`
  - `generated_at`
  - `record_count`
  - `previous_snapshot_id` or base version
  - snapshot/delta byte size and SHA-256
  - supported client minimum version

Client update rules:

- Verify manifest and downloaded asset hashes before applying.
- Apply deltas transactionally.
- Reject a delta whose base version does not match the installed catalog; recover by downloading a full snapshot.
- Never delete a historical artifact merely because a newer version is published. Use explicit tombstones with a reason.
- Keep the local catalog usable if an update is interrupted; use an atomic swap or transactional update strategy.

These are proposed distribution rules. They are not claims about an existing deployed API.

## 12. Search behavior and normalization

- Exact `part_key` lookup must preserve exact identity. Any case-insensitive or punctuation-normalized alternative must be an additional search behavior, not a rewrite of the canonical key.
- Filename lookup must use the repository's established `file_key` normalizer. The reviewer must capture the exact normalization behavior and test cases.
- Text search may index available fields such as filename, manufacturer, product group, and description. Missing metadata must not be fabricated to improve search recall.
- Search results should expose `validation_level`, `availability`, filename, part key, size, and version/provenance indicators so users can distinguish original from tested/generated files.
- Search ranking must not promote an unverified generated file above a verified record solely because its text matches more strongly.

## 13. Minimum API/data exchange shape

The following is an illustrative logical JSON shape only. It is not a claim that the existing API returns this response.

```json
{
  "catalog_schema_version": 1,
  "record": {
    "catalog_record_id": "destination:message:part-key",
    "part_key": "EXACT_PART_KEY",
    "filename": "example.edz",
    "filename_key": "NORMALIZED_FILENAME_KEY",
    "sha256": "<64-hex-sha256>",
    "size_bytes": 123456,
    "validation_level": "SOURCE_ORIGINAL",
    "manufacturer": null,
    "product_group": null,
    "description": null,
    "ean": null,
    "source_chat_id": "<source-chat-id>",
    "source_message_id": "<source-message-id>",
    "destination_id": "<destination-id>",
    "destination_message_id": "<destination-message-id>",
    "published_at": null,
    "blob_key": "edz/sha256/ab/<sha256>.edz",
    "availability": "PENDING_CACHE"
  }
}
```

Do not use the literal placeholder values above in production.

## 14. Security and privacy constraints

- Never expose private source chat IDs, source message IDs, Telegram session details, internal filesystem paths, or internal destination metadata in the customer-facing API unless explicitly required and approved.
- Keep internal provenance references in an operator-only/audit view or map them to opaque IDs.
- Never place license secrets, Telegram credentials, signed URLs, or API tokens in catalog snapshots.
- Catalog snapshots should contain metadata and opaque blob references, not credentials.
- Avoid logging raw signed URLs or customer license keys.

## 15. Open decisions requiring explicit owner approval

The reviewer must not decide these silently:

1. Whether all `SOURCE_ORIGINAL` files are customer-visible by default, or some require an additional manual review.
2. Whether `STRUCTURAL_ONLY` is customer-visible by default and how it is labeled in the UI.
3. Whether `EPLAN_APPROVED` requires one designated EPLAN version or a supported-version matrix.
4. How the default/latest version is chosen when the same exact `part_key` has multiple confirmed outputs.
5. Whether filename conflicts should coexist as separate versions or be hidden pending manual review.
6. Whether the first release uses a full SQLite snapshot plus deltas or another measured format.
7. Whether download completion is charged based on client SHA confirmation or a stronger server-verifiable transfer event.

## 16. Agent review deliverable

Review the proposal against the current repository source and report each requirement using exactly one status:

- **PASS** — implemented and backed by exact source evidence.
- **FAIL** — current implementation contradicts the requirement or creates an unsafe result.
- **MISSING** — the requirement is not implemented or cannot be established from source.
- **RECOMMENDATION** — a concrete change or follow-up needed; do not imply it is already implemented.

For each finding include:

1. Contract section/requirement ID.
2. Status.
3. Exact source path and function/class/SQL statement (line numbers if available).
4. What the source actually does.
5. Gap/risk and smallest safe recommendation.

### Required review areas

- [ ] Verify exact production-v2 source path and branch; do not assume an old v1 branch is current.
- [ ] Verify schema/migrations and the source-of-truth field mapping in Section 3.
- [ ] Verify the full eligibility conjunction in Section 5, including `origin='upload'`, `publish.state='posted'`, exact tuple joins, SHA match, and byte-size match.
- [ ] Verify no `claimed` or `ambiguous` rows enter the catalog.
- [ ] Verify `output_validation.approval` semantics and writer authorization; do not equate a non-null string with EPLAN import success.
- [ ] Verify whether structural validation evidence exists independently of `generated=1`.
- [ ] Verify metadata parser limitations and report which fields can genuinely be populated today.
- [ ] Verify filename normalization (`file_key`) and exact `part_key` semantics.
- [ ] Verify duplicate/version/upsert behavior and whether publication history is preserved.
- [ ] Verify actual file/blob availability and hash/size revalidation path.
- [ ] Review whether the proposed 3-million-record snapshot/FTS5 approach is feasible from source architecture; identify what needs benchmarking rather than guessing.
- [ ] Identify any API v1/schema mismatch that makes a previous implementation unsuitable for the active v2 database.

### Review safety boundary

This is a **read-only source review**.

- Do not query the production SQLite database.
- Do not read or print secrets, `.env` values, Telegram session files, tokens, or license keys.
- Do not modify source files, database files, config, Docker containers, services, or runtime state.
- Do not run migrations, backfills, Telegram scans, uploads, downloads, or deployments.
- Do not restart or stop any service.
- Do not use sudo or request elevated privileges.
- If repository source alone cannot establish a fact, mark it `MISSING` and state what evidence would be needed; do not guess.

## 17. Acceptance criteria for this contract review

The review is complete only when:

- Every required review area in Section 16 has a status and exact source evidence or a clear `MISSING` explanation.
- The reviewer explicitly states that `upload_proofs` proves upload/hash/size evidence only and does not prove EPLAN import success.
- The reviewer explicitly states whether `SOURCE_ORIGINAL`, `STRUCTURAL_ONLY`, and `EPLAN_APPROVED` can be assigned safely with the current source model.
- The reviewer lists data fields available now versus proposed/new fields.
- The reviewer identifies contradictions between this contract and current source behavior.
- No production data or runtime state was accessed or changed.

---

## Appendix A — Phase 0 facts supplied by the owner (context, not a substitute for source verification)

The owner-provided read-only runtime inventory reported:

- Active v2 database path: `/opt/oumijia/edz/data/state-v2.sqlite3`.
- Database `user_version=16`, `schema_version=87`, 43 tables, about 325.6 MiB at audit time.
- Legacy `state.sqlite3` was small and empty of relevant current records; it must not be mistaken for the active v2 library database.
- `outputs`: 126,736 rows.
- `receipts`: 703,530 rows.
- `upload_proofs`: 24,232 rows; reported maximum output proof size was about 176 MiB.
- `publish` states included 42,988 `posted`, 103 `ambiguous`, and 3 `claimed` records at audit time.
- `source_files` represented large source archives and must not be confused with final split EDZ outputs.
- All reported `outputs` had a corresponding validation row at audit time, but this does not prove that validation evidence means EPLAN import success.
- Runtime image: `oumijia/edz-production-v2:rc27-fixes`; exact image-to-source commit provenance still requires verification.
- The machine had limited free disk capacity at audit time; no operational change is authorized by this document.

These are a historical snapshot from the owner's report, not live measurements and not a permission to query production. Re-check only through a separately authorized task.

## Appendix B — Key distinctions to preserve

| Evidence | Can support | Cannot establish by itself |
|---|---|---|
| `publish.state='posted'` | Publication state recorded as posted | Actual bytes are still available and correct today |
| `receipts.origin='upload'` | Receipt class is an upload receipt | EPLAN import correctness |
| Matching `upload_proofs.sha256` + `size_bytes` | Recorded uploaded content hash and size | EPLAN import success or customer download completion |
| `output_validation.generated=0` | Source is marked non-generated, if writer semantics are verified | EPLAN import success |
| `output_validation.generated=1` | Output is marked generated | Structural validity or EPLAN import success |
| Non-null `output_validation.approval` | Some approval text was recorded | That EPLAN actually imported the exact file successfully |
| Hash-verified object in R2 | Cached bytes match the expected digest | The EDZ is semantically correct or EPLAN-importable |
