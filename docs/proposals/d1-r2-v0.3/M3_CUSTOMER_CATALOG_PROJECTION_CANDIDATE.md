# M3 Customer Catalogue Projection — IA-09 Candidate

**Status: DESIGN CANDIDATE / NOT FROZEN / NOT IMPLEMENTED.**  
**Scope:** define how the operational M1/D1 model becomes the Windows customer shard table `catalog_records`. This document authorizes no migration, route, D1 write, Worker deployment or customer exposure.

## 1. Finding: the customer table is a projection

The current `migrations/d1/0001_catalog_m1.sql` does not create a `catalog_records` table. It defines operational entities including `catalog_artifacts`, `catalog_publications`, `artifact_versions`, `artifact_product_links`, `products`, `blob_objects`, metadata, validation evidence, quarantine, selections, and snapshot/outbox state.

The Windows `catalog_records` table is therefore an export representation, not a table that can be copied directly from D1. Its single-table customer schema remains isolated in the Windows proposal. This candidate does not add it to M1/D1.

## 2. Eligibility and relationship expansion

Use `v_catalog_searchable` as the authoritative **artifact/version eligibility anchor**. The M1 view returns one row for the PRIMARY product only. It already requires an ACTIVE artifact, RECORDED publication, ACTIVE version, verified publication proof, visible validation, and no blocking quarantine on the artifact/publication/version/evidence/metadata or the PRIMARY product.

First reduce the view to the artifact/publication/version identity (do not carry the PRIMARY product as the sole relation), then expand each eligible artifact/version into all of its `artifact_product_links` rows:
- Emit one customer record for each PRIMARY or RELATED product relation.
- A PRIMARY product quarantine already removes the eligibility anchor.
- A RELATED product with unresolved product quarantine remains representable only as a row marked `is_conflict_hidden=1`; the customer catalogue must not display it as a normal searchable association. This follows the D1 design rule that RELATED-product quarantine hides that relation, not the artifact's other valid relations.
- Fail snapshot construction if `version_id + ':' + product_id` is not unique. In particular, a product linked to the same artifact as both PRIMARY and RELATED must be reconciled rather than silently deduplicated.

Candidate identity:

```text
record_id = version_id + ":" + product_id
```

Both components are opaque UUIDs. The version identifies the exact artifact version; the product identifies the relation represented by the row. This remains stable across snapshots for the same version/product pair and changes when a new version is created.

## 3. Candidate field mapping

| Windows `catalog_records` field | Candidate source / derivation |
|---|---|
| `record_id` | `version_id || ':' || product_id`; reject duplicate identities before publishing. |
| `version_id`, `product_id`, `artifact_id`, `publication_id` | Opaque IDs from eligible version, relation, artifact and publication. |
| `sha256`, `size_bytes` | `artifact_versions.sha256/size_bytes`; never obtain from unverified blob metadata. |
| `part_key` | `products.eplan_part_key`, exact and unchanged. |
| `filename` | Basename of `catalog_artifacts.filename_original`; use both slash styles, independent of host OS. |
| `filename_key_v1` | Wire form `@edz-file:` + validated prefixless `catalog_artifacts.filename_key_v1`, using the separate IA-10 candidate. Never SQL-lowercase it. |
| `manufacturer_id/name/norm` | Product → `manufacturers`; expose only ID, canonical name and the approved search-normalized value. |
| `product_group_id/name` | Product → `product_groups`; canonical group name. |
| `description`, `ean`, `metadata_state` | `artifact_metadata`, with product-level description/EAN fallback only if agreed and deterministic. |
| `validation_level` | `v_validation_level`; the eligibility anchor already requires `v_validation_visible`. |
| `validation_result` | Candidate constant `PASS` because only a visible level supported by PASS evidence can enter `v_catalog_searchable`; cross-review this derivation. |
| `eplan_version_build` | Latest PASS EPLAN_IMPORT row joined to an ACTIVE `eplan_supported_targets` row; exact string rendering still needs agreement. NULL for other validation levels. |
| `availability` | Apply the exact C8 mapping below; do not infer availability from existence of a blob row alone. |
| `download_capable` | For a non-hidden relation, true when `EXISTS (SELECT 1 FROM v_catalog_downloadable d WHERE d.version_id = row.version_id)`. Match by version only, **not** by `product_id`: `v_catalog_downloadable` is based on `v_catalog_searchable`, which emits PRIMARY rows only. Hidden RELATED rows are never downloadable. |
| `is_current_selected` | True only when `v_product_current_selection.selected_version_id = version_id` for this product row. |
| `selection_state` | Product-level state from `v_product_current_selection`; keep separate from the per-row `is_current_selected` flag. |
| `relation_type` | `artifact_product_links.relation_type` (PRIMARY or RELATED). |
| `is_conflict_hidden` | True for a RELATED row whose product has unresolved product quarantine; false otherwise. |
| `is_withdrawn`, `withdrawn_reason` | Candidate values false/NULL because the eligibility anchor requires ACTIVE artifact and ACTIVE version. Withdrawn rows are not exported. |
| `updated_at` | Deterministic maximum of the relevant public-row update timestamps; exact timestamp source set must be frozen before export implementation. |

### Availability mapping (D1 design §10 / C8)

Derive blob state from the version's referenced `blob_objects` row. `v_catalog_downloadable` is the proof gate for externally saying AVAILABLE: it requires the version to be searchable, an exact `blob_id + sha256 + size_bytes` match, object state `AVAILABLE`, and verified SHA/size equality.

1. `AVAILABLE`: only when `EXISTS (SELECT 1 FROM v_catalog_downloadable d WHERE d.version_id = row.version_id)`. Do not require a RELATED row's `product_id` to appear in that view; the view emits PRIMARY product rows only.
2. `UPLOAD_PENDING`, `UPLOADING`, `VERIFYING`: `PENDING_CACHE`.
3. `ABSENT`: `PENDING_CACHE` if at least one `source_locations` row for that version has `availability_state='AVAILABLE'`; otherwise `UNAVAILABLE`.
4. `DELETE_PENDING`: `PENDING_CACHE` only if a recoverable `source_locations` row is confirmed AVAILABLE **and** a refill `r2_fill_jobs` row is QUEUED; otherwise `UNAVAILABLE`.
5. `VERIFY_FAILED` and all other unmatched states: `UNAVAILABLE`.

Apply `download_capable = 0` to every `is_conflict_hidden=1` relation even when the underlying version is downloadable. The customer cannot download through a quarantined RELATED association.

Source-location and R2 job fields are internal booleans only. Do not project `source_chat_ref`, `source_message_ref`, `source_file_ref`, `object_key`, `blob_id`, fill-job IDs, lease IDs, or signed URLs.

**Historical-key compatibility gate — unresolved:** The shared algorithm does not prove that existing M1/D1 values were generated with this exact rule. Historical rows may have been populated by Python full `str.lower()` or SQLite ASCII-only `lower()`, both of which can differ (for example U+0130 and contextual sigma). Before enabling any reader or export, recompute the candidate key from every authoritative `filename_original` and compare byte-for-byte with the stored `filename_key_v1`. If any mismatch exists, keep customer routes disabled and submit a separately approved versioned reindex/backfill plan. Never silently overwrite existing keys; the no-rewrite compatibility proposal remains unproven.

## 4. Illustrative relational query shape (not executable migration SQL)

```sql
WITH eligible AS (
  SELECT DISTINCT catalog_artifact_id, publication_id, version_id
  FROM v_catalog_searchable
),
candidate_rows AS (
  SELECT
    e.version_id || ':' || l.product_id AS record_id,
    e.version_id,
    l.product_id,
    e.catalog_artifact_id AS artifact_id,
    e.publication_id,
    av.sha256,
    av.size_bytes,
    p.eplan_part_key AS part_key,
    ca.filename_original,
    ca.filename_key_v1 AS filename_key_v1_storage,
    l.relation_type,
    CASE WHEN EXISTS (
      SELECT 1 FROM catalog_quarantine q
      WHERE q.entity_type='product'
        AND q.entity_id=l.product_id
        AND q.resolved_at IS NULL
    ) THEN 1 ELSE 0 END AS is_conflict_hidden
  FROM eligible e
  JOIN catalog_artifacts ca ON ca.catalog_artifact_id=e.catalog_artifact_id
  JOIN catalog_publications cp ON cp.publication_id=e.publication_id
  JOIN artifact_versions av ON av.version_id=e.version_id
  JOIN artifact_product_links l ON l.catalog_artifact_id=e.catalog_artifact_id
  JOIN products p ON p.product_id=l.product_id
  WHERE l.relation_type IN ('PRIMARY','RELATED')
)
SELECT * FROM candidate_rows;
```

This illustrates only the anchor + relation expansion. The real query must derive `download_capable` and `availability` by `version_id` as specified in §3/C8, not by joining `v_catalog_downloadable.product_id` to a RELATED row. It is **not** the final projection query: joins for metadata, manufacturer/group, validation, selection, blob/source availability, deterministic basename extraction and search-normalized fields must be added with the rules above. Before writing any shard, the builder must verify unique `record_id`, valid lowercase SHA, positive safe-integer size, approved filename key, and absence of private columns.

## 5. Deterministic shard construction

- Sort all candidate rows by `record_id` using SQLite BINARY ordering.
- Split the ordered stream into contiguous chunks using an explicitly approved row/byte threshold; do not invent a capacity value from the current 2 MiB manifest / 2,048 descriptor parser limits.
- Each shard records exact minimum/maximum `record_id`; adjacent ranges must be strictly disjoint (`previous.max_record_id < next.min_record_id`). Duplicate IDs or overlapping ranges fail the build.
- `rowid` is local to each SQLite shard and is not a customer identity.
- Keep the Windows local search order `(part_key_norm, record_id)` as an index/query order; it is **not** the shard partition order.
- Generate the manifest only from final shard bytes: exact byte lengths, SHA-256, row counts, contiguous zero-based shard numbers and opaque `payload_ref` values. No object key or URL is embedded.

## 6. Snapshot consistency requirement

A snapshot must be a projection of one logical source state at watermark `W`, not a sequence of unrelated page reads:
1. Every write that changes a projected customer field must append its catalog sync event in the same atomic write boundary.
2. Acquire the existing snapshot write barrier/fence and capture the committed high watermark `W`.
3. Read/materialize the projection against one consistent source state corresponding to `W`. A paged export must be backed by an immutable staging generation or a proven consistent read snapshot; keyset pagination alone does not freeze rows.
4. Build all shard bytes, then validate record totals and hashes.
5. Publish only the `BUILDING → READY` transition when the barrier/fence and watermark conditions still hold. Lost fence, untracked writes, duplicate IDs or mismatched totals abort publication and leave the previous READY snapshot usable.

The current SQLite prototype guards and local Miniflare barrier tests do not yet prove that a future D1 projection exporter satisfies all five steps.

## 7. Remaining acceptance gates

- Backend + Cloudflare + Windows: accept/reject `record_id = version_id + ':' + product_id` and the PRIMARY/RELATED row semantics.
- Define cross-runtime algorithms and golden vectors for `part_key_norm`, `description_norm` and `manufacturer_norm`. Windows currently has `SearchTextNormalizer.Normalize`; no matching frozen Python/TypeScript contract is yet proven.
- Approve the fallback order for description/EAN/metadata and the exact `eplan_version_build` rendering.
- Approve the exact timestamp source set for `updated_at`.
- Prove the D1 snapshot fence + immutable export-generation semantics and paging/authentication contract.
- Agree exact shard row/byte ceilings, ZIP member/codec, out-of-band digest binding and `payload_ref` resolution/auth.
- Review and explicitly accept the RELATED-product quarantine representation and customer filtering behavior.

**No code route, projection table, migration, D1 write, R2 operation, Worker deployment or customer activation was added.** IA-09 remains OPEN until the above are implemented in local/mock tests and explicitly accepted by all workstreams.
