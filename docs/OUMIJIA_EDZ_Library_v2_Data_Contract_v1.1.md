# OUMIJIA EDZ Library v2 — Data Contract v1.1

- **Document ID:** `OUMIJIA-EDZ-LIBRARY-DATA-CONTRACT-v1.1`
- **Supersedes (for review):** `OUMIJIA-EDZ-LIBRARY-DATA-CONTRACT-v1` (kept unchanged for history)
- **Status:** Proposed contract for source review; not a production schema or deployment instruction
- **Scope:** Eligibility, identity, provenance, validation level, metadata, catalog distribution, and download-availability records for the OUMIJIA EDZ Library
- **Review target:** `wuwenhou/oumijia-edz-python`, branch `chatgpt/rc27-independent-publish-20261208`, commit `1b15b116f604977885cbec968de84f1f20be7899` (production v2 code path)
- **Important:** This document is the review baseline. Every implementation claim must be verified against the current repository source. A proposed rule is not an implemented rule.

### Labels used in this document

- **EXISTING** — verified in the rc27 source at the commit above.
- **PROPOSED** — design rule that is not implemented in the current source.
- **MISSING** — required evidence or implementation that does not exist and cannot be established from source.

---

## 0. Changes from v1

| # | Area | v1 | v1.1 |
|---|---|---|---|
| A | Publication evidence | Required `receipts` + `upload_proofs` for every record | Two accepted evidence types: `LEGACY_UPLOAD_PROOF` (receipts + upload_proofs) and `ACK_V24` (receipts + publish_ack_v24). ACK is not required to write upload_proofs. |
| B | Catalog identity | One record per published output; `part_key` used implicitly | Separate immutable `catalog_artifact_id`; catalog stored in its own `catalog_artifacts` table (PROPOSED). `publish.part_key` is a runtime limitation, not a catalog key. History is derivable only from surviving receipts/proofs/ACK rows. |
| C | Validation evidence | `generated` plus optional free-text `approval` | Structured, hash-bound validation-evidence record required for `STRUCTURAL_ONLY` and `EPLAN_APPROVED`. Free-text approval never maps to `EPLAN_APPROVED`. |
| D | Metadata | Parser fields listed as if available in v2 | v2 runtime does not integrate the metadata parser. Legacy-parser fields versus unavailable fields are separated explicitly. |
| E | Source/API compatibility | Review at `main` | `main` is not the v2 runtime. Review is at rc27 `1b15b11`; reported image commit `3d3c630` is distinguished and not assumed identical. `library_api.py` is a v1 branch that reads the v1 schema and cannot run on the v2 database directly. |
| F | Filename normalization | "Confirm exact NFC/casefold rules" | Exact current algorithm: `filename_key_v1 = "@edz-file:" + NFC(basename).lower()`. No change to `casefold()` in this contract; an upgrade would require a compatibility plan. |

---

## 1. Purpose

Define a deterministic, auditable contract for converting EDZ output records from the existing Telegram publishing pipeline into a searchable customer catalog that can eventually contain millions of EDZ entries.

The contract separates five concepts that must not be conflated:

1. **Product identity** — the exact EPLAN part key (`part_key`).
2. **File identity** — the normalized EDZ filename key (`filename_key_v1`).
3. **Content identity** — the SHA-256 digest of the actual EDZ bytes (`sha256`).
4. **Publication evidence** — proof that the corresponding output was successfully published to the configured destination (`LEGACY_UPLOAD_PROOF` or `ACK_V24`).
5. **Validation level** — what is actually known about the EDZ: original source, structurally checked generated output, or successfully imported/tested in EPLAN.

A matching hash does not prove product identity. A Telegram upload receipt does not prove EPLAN import success. A filename match does not prove that two files contain identical bytes.

---

## 2. Scope and non-goals

### In scope

- Catalog eligibility from the v2 output/publish/receipt/proof/ACK records.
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
- Claiming that every record in `outputs`, `receipts`, `upload_proofs` or `publish_ack_v24` is a valid customer-downloadable catalog item.

---

## 3. Source-of-truth mapping (verified against rc27 `1b15b11`)

The v1 document targeted `main`. **`main` is not the v2 runtime source** (see Section E of the review). The following mapping was verified in `edzbot/state_v2.py` on rc27.

| Source | Relevant fields | Intended meaning | Status |
|---|---|---|---|
| `parts` | `part_key` | Exact product/part identity key | **EXISTING** (`state_v2.py:18`) |
| `outputs` | `id`, `part_key`, `chat_id`, `message_id`, `path`, `sha256` | A locally recorded output and its source/provenance reference | **EXISTING** (`state_v2.py:19`) |
| `output_validation` | `output_id`, `sha256`, `generated`, `approval` | Validation metadata associated with an output | **EXISTING** (`state_v2.py:52`) |
| `publish` | `part_key`, `destination_id`, `output_id`, `state`, `token`, `updated_at` | Publication lifecycle for a part key | **EXISTING** (`state_v2.py:20`); `part_key` is PRIMARY KEY |
| `receipts` | `destination_id`, `message_id`, `part_key`, `origin` | Destination message receipt; `origin` distinguishes upload from inventory observation | **EXISTING** (`state_v2.py:21`) |
| `upload_proofs` | `destination_id`, `message_id`, `part_key`, `sha256`, `size_bytes` | Positive upload proof associated with a receipt | **EXISTING** (`state_v2.py:60`) |
| `publish_ack_v24` | `token`, `destination_id`, `message_id`, `output_id`, `part_key`, `name_key`, `local_sha256`, `size_bytes`, `filename`, `ack_at` | Positive send acknowledgement from the ACK-mode publisher | **EXISTING** (`ack_commit_v24.py:16-23`) |

Verified relationships:

- `outputs.id` is referenced by `publish.output_id` (`state_v2.py:20`) and `output_validation.output_id` (`state_v2.py:52`).
- Receipt identity is the tuple `(destination_id, message_id, part_key)` (`state_v2.py:21`).
- `upload_proofs` shares the same tuple and has a foreign key to `receipts` (`state_v2.py:60`).
- `publish.state` is `CHECK(state IN ('claimed','ambiguous','posted'))` (`state_v2.py:20`).
- `receipts.origin` is `CHECK(origin IN ('inventory','upload'))` (`state_v2.py:21`).
- Inventory-origin writers: `destination_inventory.py:131`, `filename_inventory_v2.py:34`, `state_v2.py:264`.
- Upload-origin writers: `publisher_v2.py:87` (legacy proof path) and `ack_commit_v24.py:59` (ACK path).

---

## 4. Canonical catalog record

The logical unit of the v1 catalog is **one published EDZ output for one exact `part_key`**, identified by an immutable publication identity.

### 4.1 Identity model

| Identity | Value | Rule |
|---|---|---|
| Product | exact `part_key` | Preserve case and punctuation |
| Filename | `filename_key_v1` | Section F |
| Content | `sha256` | 64 hex chars |
| Publication | `catalog_artifact_id` | Immutable; see below |

`catalog_artifact_id` (PROPOSED) is derived from the durable publication identity, not from the filename alone. For both evidence types the only durable remote identity is the destination message:

- `catalog_artifact_id = "publication:{destination_id}:{destination_message_id}:{part_key}"`

The ACK attempt token is durable but belongs to one send attempt; the destination message id is the remote artifact identity and is preferred. Tokens must be kept as provenance, not as the catalog primary identity.

`publish.part_key` MUST NOT be used as the catalog history key. In the current runtime it is `PRIMARY KEY` (`state_v2.py:20`), so only one publish row exists per Part; older published instances survive only in `receipts`, `upload_proofs` and `publish_ack_v24`. A separate `catalog_artifacts` table is PROPOSED; it must not reuse `publish`.

### 4.2 Proposed logical record (PROPOSED unless marked)

| Field | Type | Required | Meaning / rule |
|---|---|---:|---|
| `catalog_artifact_id` | string | Yes | As in 4.1 |
| `part_key` | string | Yes | Exact EPLAN part key |
| `filename` | string | Yes | Published EDZ basename with `.edz` |
| `filename_key` | string | Yes | `filename_key_v1` |
| `sha256` | 64-hex string | Yes | Actual EDZ bytes; must agree across output, evidence record and blob |
| `size_bytes` | integer > 0 | Yes | Exact byte size |
| `evidence_type` | enum | Yes | `LEGACY_UPLOAD_PROOF` or `ACK_V24` |
| `evidence_token` | string | Yes | ACK token for `ACK_V24`; publish token for legacy |
| `destination_id` | integer | Yes | Receiving channel |
| `destination_message_id` | integer > 0 | Yes | From the verified receipt |
| `source_chat_id` | integer | Yes | From `outputs.chat_id` |
| `source_message_id` | integer | Yes | From `outputs.message_id` |
| `validation_level` | enum | Yes | Section 6 |
| `validation_evidence_id` | string or null | Yes if `STRUCTURAL_ONLY`/`EPLAN_APPROVED` | Section 6.3 |
| `manufacturer` | string or null | No | Only verified metadata |
| `product_group` | string or null | No | Only verified metadata |
| `description` | string or null | No | Null unless extracted and validated |
| `ean` | string or null | No | Null unless extracted and validated |
| `published_at` | timestamp or null | No | Only from a field with documented semantics |
| `first_seen_at` | timestamp or null | No | Catalog indexer time |
| `blob_key` | string | Yes for downloadable | `edz/sha256/<first-two-hex>/<sha256>.edz` |
| `availability` | enum | Yes | `AVAILABLE`, `PENDING_CACHE`, `UNAVAILABLE` |
| `schema_version` | integer | Yes | Catalog schema version |

`publish.updated_at` is a runtime state-change timestamp and MUST NOT be used as `published_at` without documenting that semantics.

---

## 5. Eligibility gate

A candidate is eligible only if the whole conjunction passes. There is no scoring.

Common gates:

1. A matching `outputs` row exists. **(EXISTING data model)**
2. The publication is `publish.state = 'posted'` and points to that exact `outputs.id` and exact `part_key`. **(EXISTING in the legacy API query; the v2 catalog does not exist yet)**
3. A matching `receipts` row exists for the exact `(destination_id, destination_message_id, part_key)` tuple with `origin = 'upload'`. An `inventory` receipt is not upload evidence. **(EXISTING distinction; enforcement in catalog is MISSING)**
4. The publication is not `claimed` or `ambiguous`. **(EXISTING in `library_api.py:127-135` for the v1 schema; MISSING for v2 catalog)**
5. Filename and part identity checks pass; contradictory metadata is quarantined. **(MISSING as a catalog component)**

Publication-evidence gates (one branch must pass):

**Branch A — `LEGACY_UPLOAD_PROOF` (EXISTING, proof path):**

6A. A matching `upload_proofs` row exists for the same tuple.
7A. `upload_proofs.sha256` equals `outputs.sha256` and `upload_proofs.size_bytes` equals the actual EDZ byte size.
- Writer: `publisher_v2.commit_upload_receipt()` (`publisher_v2.py:67-93`), after `_confirm_tx` validates the remote receipt against the claimed output (`publisher_v2.py:283-308`, including `receipt.sha256 != row["sha256"]` and `receipt.size_bytes != size`).

**Branch B — `ACK_V24` (EXISTING, ACK path):**

6B. A matching `publish_ack_v24` row exists for the same `token`, `destination_id`, `message_id`, `part_key` and `name_key`.
7B. `publish_ack_v24.local_sha256` equals `outputs.sha256`, `size_bytes` equals the actual EDZ size, `filename` equals the published filename, and the referenced `publish`/`publish_attempts` rows are `posted` with `candidate_message_id = message_id`.
- Writer: `ack_commit_v24.commit_ack()` (`ack_commit_v24.py:30-80`), called only from the ACK-mode publisher (`publisher_v2.py`, `ack_commit` branch of `execute`). It validates the ACK against the prepared descriptor, the claim, the queue reservation and the destination before committing (`ack_commit_v24.py:38-52`).
- The ACK path **does not write `upload_proofs`** (`ack_commit_v24.py:57-71`). Requiring `upload_proofs` on this path would be a **FAIL** of the contract against the real implementation.

Both branches:

8. The actual bytes are available to the catalog cache process and their recomputed SHA-256 equals the evidence SHA-256. **(MISSING: no blob cache/availability component)**
9. Where `output_validation` exists, its stored SHA equals the output SHA; if absent or mismatched, hold for reconciliation rather than assume a validation level. **(EXISTING row writer: `processor_v2.py:302-316`; catalog gate MISSING)**

A candidate failing any gate must be omitted or placed in an internal quarantine with a machine-readable reason.

### 5.1 Reason codes

Suggested stable codes (extend v1): `MISSING_OUTPUT`, `MISSING_PUBLISH`, `PUBLISH_NOT_POSTED`, `PUBLISH_OUTPUT_MISMATCH`, `MISSING_UPLOAD_RECEIPT`, `RECEIPT_NOT_UPLOAD_ORIGIN`, `MISSING_UPLOAD_PROOF`, `MISSING_ACK_V24`, `ACK_IDENTITY_MISMATCH`, `ACK_HASH_MISMATCH`, `ACK_SIZE_MISMATCH`, `PROOF_HASH_MISMATCH`, `PROOF_SIZE_INVALID`, `ACTUAL_FILE_MISSING`, `ACTUAL_HASH_MISMATCH`, `ACTUAL_SIZE_MISMATCH`, `MISSING_OUTPUT_VALIDATION`, `OUTPUT_VALIDATION_HASH_MISMATCH`, `FILENAME_IDENTITY_MISMATCH`, `PART_KEY_MISMATCH`, `AMBIGUOUS_PUBLICATION`, `DUPLICATE_CONFLICT`. **MISSING** as an implementation.

---

## 6. Validation-level semantics

The catalog must never imply that an upload operation is equivalent to an EPLAN import test.

| `validation_level` | Meaning | Minimum evidence | Customer wording |
|---|---|---|---|
| `SOURCE_ORIGINAL` | Original/source EDZ, not generated/split/rebuilt. Does not imply EPLAN testing. | `generated = 0` with matching `output_validation.sha256`, plus eligibility. | "Original source file; EPLAN import not independently verified by this status." |
| `GENERATED_UNVERIFIED` | Generated output with no acceptable structural or EPLAN evidence. | `generated = 1` and nothing else. | Internal state; not presented as validated. |
| `STRUCTURAL_ONLY` | Generated EDZ that passed a defined structural/package validation, not an EPLAN import. | A structured validation-evidence record (6.3): exact SHA-256, validator + version, PASS, timestamp, evidence reference. `generated = 1` alone is insufficient; running `edzsplit verify` without persisting the result is insufficient. | "Package structure checked; EPLAN import not confirmed." |
| `EPLAN_APPROVED` | Generated EDZ that passed a recorded EPLAN import/open validation. | Structured evidence (6.3): exact SHA-256, EPLAN version/build, environment/runner, PASS, timestamp, evidence reference. | "EPLAN import tested successfully in the stated version." |

### 6.1 `output_validation.approval` interpretation

- `approval` is nullable free text (`state_v2.py:52`).
- The only writer is `publisher_v2.approve_generated()` (`publisher_v2.py:109-118`).
- **In the v2 runtime it is never called** (repository-wide search: only the definition exists). The legacy CLI `approve` command edits the v1 `artifacts` table instead (`__main__.py:163-171`).
- It stores an arbitrary evidence string; it is not immutable, not attributable, not hash-bound to a validator result.
- Therefore a non-null `approval` MUST NOT map to `EPLAN_APPROVED`.

### 6.2 What the evidence proves

A `LEGACY_UPLOAD_PROOF` row or an `ACK_V24` row can support the claim that a particular output was uploaded to a destination with a recorded SHA-256 and byte size, assuming the writer and transaction logic are correct.

It does **not** prove:

- EPLAN opened or imported the EDZ successfully.
- The EDZ is semantically correct for the named part.
- Displayed manufacturer/description are accurate.
- The customer's download completed or was imported on the customer machine.

### 6.3 Proposed validation-evidence record (PROPOSED)

```
validation_evidence_id       stable id
catalog_artifact_id          immutable publication identity
sha256                       exact artifact SHA-256
validation_type              STRUCTURAL | EPLAN_IMPORT
validator_name               e.g. edzsplit, EPLAN
validator_version            exact tool/build version
environment                  runner/OS/EPLAN profile
result                       PASS | FAIL
validated_at                 timestamp
evidence_ref                 log/report path or hash
performed_by                 human or system identity
```

Only a PASS record bound to the exact SHA-256 may be used to assign `STRUCTURAL_ONLY` or `EPLAN_APPROVED`. Records must be append-only; a later FAIL must not delete an older PASS, it must supersede it with a visible reason.

---

## 7. Metadata extraction rules

### 7.1 Verified state (rc27 `1b15b11`)

- **v2 runtime does not use the metadata parser.** `metadata.read_metadata` is imported only by the legacy `pipeline.py` (`pipeline.py:12,28,141`); `processor_v2.py` does not parse EPLAN manifest metadata.
- The legacy parser (`metadata.py:49-86`) reads `manifest.xml` and at most **one** Part XML, producing: `part_numbers` (manifest keys), `brand` (filename map or `P_ARTICLE_MANUFACTURER_NAME` / `P_ARTICLE_MANUFACTURER` / `MANUFACTURER`), `group` (`P_ARTICLE_PRODUCTGROUP` / `P_ARTICLE_PRODUCTTOPGROUP`), and `manifest_version`.
- Parse errors inside the Part XML are swallowed (`metadata.py:81-82`), silently degrading brand/group.

### 7.2 Field classification

| Field | From current v2 source | From legacy parser only | No evidence |
|---|---|---|---|
| `part_key` | Yes (manifest key, exact) | Yes | — |
| `manufacturer` | No | Yes (filename map or Part XML attribute) | — |
| `product_group` | No | Yes (Part XML attribute) | — |
| `manifest_version` | No | Yes | — |
| `description` | No | No | **MISSING** |
| `ean` | No | No | **MISSING** |

Rules: never fabricate a value; store absent metadata as null; keep `part_key` authoritative; record parser name/version/provenance if enrichment is introduced.

---

## 8. Duplicate, version and conflict policy

1. **Same SHA-256, different part keys:** separate catalog records, shared blob. **EXISTING-compatible** (`outputs` has no unique constraint on `sha256`, `state_v2.py:19`).
2. **Same SHA-256, different filenames:** distinct file identities when both are valid publications; shared blob.
3. **Same part key, different SHA-256:** preserve both published instances in `catalog_artifacts`. Select a current/default version only by an explicit deterministic policy, never by row order. **MISSING in runtime** because `publish.part_key` is PRIMARY KEY (`state_v2.py:20`); the catalog must not inherit that limitation.
4. **Same normalized filename, different SHA-256:** conflict/version case, never overwrite silently.
5. **Same destination/message/part tuple with conflicting evidence:** quarantine; never pick one silently.
6. **`claimed` or `ambiguous` publication:** never index as confirmed. **EXISTING** in the v1 API query only.
7. **Inventory-only receipt:** never upload evidence. **EXISTING** distinction by `origin`.
8. **Missing local source file:** do not mark downloadable merely because a receipt exists. **MISSING** (no blob cache / availability verification).

History preservation: `receipts` (PK includes `message_id`) and `publish_ack_v24` (unique per destination message) can preserve multiple publications per Part. **EXISTING.** However, full history cannot be reconstructed if older receipts/proofs/ACK rows were deleted; the catalog must expose only what survives and must not claim complete history. `outputs` upserts use `INSERT OR IGNORE` (`processor_v2.py:302-316`) and receipts promote `inventory → upload` with `ON CONFLICT DO UPDATE` (`publisher_v2.py:87-89`), which preserves the tuple but does not create a version chain.

---

## 9. Storage and download availability

Catalog metadata and EDZ bytes are separate assets.

- Metadata is distributed as snapshots/deltas.
- EDZ bytes are cached on demand in R2. Initial R2 budget is **10 GB**, with SHA-256 deduplication and cache eviction; exact key format: `edz/sha256/<first-two-hex>/<sha256>.edz`.
- Before `AVAILABLE`: verify cached object size and SHA-256 against the catalog record.
- `PENDING_CACHE`: entry exists, bytes not staged.
- `UNAVAILABLE`: no verified origin/cache path.
- Do not proxy large EDZ files through the license API unless a measured requirement justifies it; issue short-lived download references instead.
- Signed URLs are bearer credentials: short expiry, never logged, never a catalog field.

D1 is the central catalog; R2 stores EDZ cache. This section is **PROPOSED**; no R2 integration exists in the source.

---

## 10. Download and quota event semantics (interface boundary)

`RESERVED -> DOWNLOADING -> VERIFIED -> COMMITTED`

- Reserve quota idempotently before issuing authorization.
- Commit only after the client reports bytes matching the expected SHA-256 and size.
- Release/expire on failure per a documented timeout.
- Use an idempotency key so retries cannot double-charge.
- Record artifact id, license/device binding, expected SHA-256, expected size and outcome.

Client hash confirmation is an assertion, not absolute proof of retention or import. This section is an interface boundary only and is **MISSING** from the source.

---

## 11. Catalog scale and local search

Target: ~3 million EDZ catalog entries (owner target, not a verified row count).

Responsibilities: Windows SQLite + FTS5 for local search; versioned snapshot/delta delivery; R2 on-demand blob cache deduplicated by SHA-256; license service for authorization only; Telegram sync agent for private source access, independent from public search traffic.

- Do not assume a 3-million-row SQLite size. Benchmark a representative dataset with indexes and FTS5: DB size, build time, update time, search latency.
- **EXISTING limitation:** the v1 API uses leading-wildcard `LIKE` with `COUNT(*)` and `LIMIT/OFFSET` (`library_api.py:138-168`); the only index on `artifacts` is `idx_art_state(state, created_at)` (`db.py:45`). Measured plan on the empty v1-schema legacy DB: `SEARCH artifacts USING INDEX idx_art_state (state=?)` then a full filter of posted rows plus `USE TEMP B-TREE FOR ORDER BY`. This does not scale to 3 million rows. No FTS5 exists in v2 or in the v1 API branch.

### 11.1 Snapshot and delta

- Versioned SQLite snapshot plus deterministic `UPSERT`/`DELETE` (tombstone) deltas.
- Manifest: `catalog_schema_version`, `snapshot_id`, `generated_at`, `record_count`, `previous_snapshot_id`, byte size + SHA-256, minimum client version.
- Client: verify manifest and asset hashes; apply deltas transactionally; reject mismatched base version and recover by full snapshot; explicit tombstones only; atomic swap so an interrupted update leaves a usable catalog.

**MISSING** as an implementation.

---

## 12. Search behavior and normalization

`filename_key_v1` is the exact current algorithm (**EXISTING**):

```
normalize_edz_name(name) = NFC(basename(name)).lower()      # name_guard.py:17-20
filename_key(name)       = "@edz-file:" + normalize_edz_name(name)   # filename_inventory_v2.py:10-14
```

Known limitation: the code uses `lower()`, not `casefold()`. Names differing only by locale-specific case (`ß` vs `SS`, Greek sigma) remain distinct. Do **not** change this contract to `casefold()` now. A future upgrade needs a compatibility plan: compute both keys, map old receipts/name keys, detect merges that would create filename conflicts, and migrate with a journal.

`part_key` lookup preserves exact identity; any case-insensitive alternative is an additional search behavior, never a rewrite of the canonical key.

Search results should expose `validation_level`, `availability`, filename, part key, size and version/provenance indicators. Ranking must not promote an unverified generated file above a verified record.

---

## 13. Minimum API/data exchange shape

Illustrative only; not a claim about the existing API.

```json
{
  "catalog_schema_version": 2,
  "record": {
    "catalog_artifact_id": "publication:<destination>:<message>:<part-key>",
    "part_key": "EXACT_PART_KEY",
    "filename": "example.edz",
    "filename_key": "filename_key_v1",
    "sha256": "<64-hex>",
    "size_bytes": 123456,
    "evidence_type": "ACK_V24",
    "validation_level": "SOURCE_ORIGINAL",
    "manufacturer": null,
    "product_group": null,
    "description": null,
    "ean": null,
    "source_chat_id": "<opaque>",
    "source_message_id": "<opaque>",
    "destination_id": "<opaque>",
    "destination_message_id": "<opaque>",
    "published_at": null,
    "blob_key": "edz/sha256/ab/<sha256>.edz",
    "availability": "PENDING_CACHE"
  }
}
```

The v1 API branch (`library_api.py`) returns a different shape (`brand`, `part_number`, `validation`, …) and reads the v1 `artifacts` table. It cannot run against the v2 database without a mapping layer.

---

## 14. Security and privacy

- Never expose private source chat IDs, source message IDs, session details, internal paths or destination metadata in the customer API unless explicitly approved.
- Keep provenance in an operator-only audit view or map it to opaque IDs.
- Never place license secrets, Telegram credentials, signed URLs or API tokens in catalog snapshots.
- Avoid logging signed URLs or customer license keys.

---

## 15. Open decisions requiring owner approval

1. Whether all `SOURCE_ORIGINAL` files are customer-visible by default.
2. Whether `STRUCTURAL_ONLY` is customer-visible and how it is labeled.
3. Whether `EPLAN_APPROVED` requires one designated EPLAN version or a version matrix.
4. How the default/latest version is chosen when one exact `part_key` has multiple confirmed outputs.
5. Whether filename conflicts coexist as versions or are hidden pending review.
6. Whether the first release uses a full SQLite snapshot + deltas or another measured format.
7. Whether download completion is charged on client SHA confirmation or a stronger server-verifiable event.
8. **New:** Which evidence type wins when both `LEGACY_UPLOAD_PROOF` and `ACK_V24` exist for the same publication.
9. **New:** How unprovable ambiguous publications are retired (they currently block capacity indefinitely).
10. **New:** Whether v2 should add structured structural/EPLAN validation writers, and who may call them.

---

## 16. Agent review deliverable

Each requirement must be reported as exactly one of **PASS / FAIL / MISSING / RECOMMENDATION**, with contract section, exact source path and function/SQL, actual behavior, and gap/risk.

### Verified review areas (rc27 `1b15b11`)

- **PASS:** exact production-v2 source path verified (rc27 branch; `main` is v1).
- **PASS:** schema mapping of Section 3 (with the note that `publish.part_key` is PK).
- **FAIL:** the full eligibility conjunction cannot be satisfied as originally written because the ACK path writes no `upload_proofs`.
- **PASS (v1 API only):** no claimed/ambiguous rows enter the catalog there.
- **FAIL:** `output_validation.approval` cannot be treated as EPLAN evidence; its writer is not called in v2.
- **MISSING:** independent structural validation evidence.
- **FAIL (v2): / PASS (legacy):** metadata parser integration.
- **PASS:** filename normalization documented exactly (`filename_key_v1`).
- **FAIL:** version history cannot be preserved in `publish`.
- **MISSING:** blob availability and hash/size revalidation at catalog level.
- **RECOMMENDATION:** benchmark the 3-million-row snapshot/FTS5 design before fixing limits.
- **FAIL:** the v1 API reads the v1 schema and cannot serve the v2 database directly.

---

## 17. Acceptance criteria

- Every Section 16 area has a status with exact source evidence or a clear MISSING explanation.
- Explicit statement: `upload_proofs` and `publish_ack_v24` prove upload/hash/size evidence only and do not prove EPLAN import success.
- Explicit statement on current assignability:
  - `SOURCE_ORIGINAL` — can be assigned when `generated = 0` and the validation SHA matches, with writer semantics reviewed.
  - `STRUCTURAL_ONLY` — cannot be assigned today (no persisted structural evidence).
  - `EPLAN_APPROVED` — cannot be assigned today (free-text approval only; no v2 writer; no structured evidence).
- Available-now versus proposed fields listed (Section 4.2 and 7.2).
- Contradictions identified (Section 0 and 16).
- No production data or runtime state accessed or changed.

---

## Appendix A — Context facts

Owner-provided runtime inventory (historical snapshot, not live measurements, not permission to query production): v2 database `/opt/oumijia/edz/data/state-v2.sqlite3`, `user_version=16`, 43 tables, ~325.6 MiB at audit time; `outputs` 126,736; `receipts` 703,530; `upload_proofs` 24,232; `publish` had posted/ambiguous/claimed records; all reported outputs had validation rows at that time. Runtime image was reported as `oumijia/edz-production-v2:rc27-fixes`.

**Provenance distinction:** the review source is commit `1b15b11` on `chatgpt/rc27-independent-publish-20261208`. The running image tag was reported as `3d3c630b0929`. Image tags conventionally carry a commit prefix, but image-to-source equivalence was **not independently verified** in this review and must not be asserted.

## Appendix B — Key distinctions

| Evidence | Can support | Cannot establish by itself |
|---|---|---|
| `publish.state='posted'` | Publication state recorded as posted | Actual bytes available/correct today |
| `receipts.origin='upload'` | Receipt class is an upload receipt | EPLAN import correctness |
| Matching `upload_proofs.sha256` + `size_bytes` | Recorded uploaded content hash and size | EPLAN import success or customer download completion |
| Matching `publish_ack_v24` identity + `local_sha256` + `size_bytes` | Positive Telegram ACK for that exact send | EPLAN import success or semantic correctness |
| `output_validation.generated=0` | Source marked non-generated, if writer verified | EPLAN import success |
| `output_validation.generated=1` | Output marked generated | Structural validity or EPLAN import success |
| Non-null `output_validation.approval` | Some approval text recorded | That EPLAN imported the exact file |
| Hash-verified R2 object | Cached bytes match digest | EDZ semantically correct or EPLAN-importable |
