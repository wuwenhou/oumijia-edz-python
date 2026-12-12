# CONTRACT v1.1 → D1/R2 schema v0.2 audit

- **Task:** PHASE 1.5 / AGENT-02 / Issue #3, Review B
- **Schema under audit (PROPOSED, not deployed):** `docs/proposals/d1-r2-v0.2/d1/0001_catalog_schema.sql` on branch `coord/phase-1-5-d1-r2-v0.2`
- **Contract baseline:** `docs/OUMIJIA_EDZ_Library_v2_Data_Contract_v1.1.md` (local commit `1ff03b0...`, SHA-256 `d294a97...`)
- **Backend v2 source facts:** rc27 `1b15b116f604977885cbec968de84f1f20be7899` (`edzbot/state_v2.py`, `publisher_v2.py`, `ack_commit_v24.py`, `processor_v2.py`, `filename_inventory_v2.py`, `name_guard.py`, `metadata.py`)
- **Status legend:** `PASS` = schema supports the contract; `GAP` = missing/weak constraint or entity (proposed correction, not applied); `BLOCKED` = cannot be finalized until an Owner decision.
- **Provenance labels:** `EXISTING` = already in the v2 runtime DB; `PROPOSED` = only in this D1/R2 candidate; `MISSING` = nowhere.
- This audit **does not modify** the SQL candidate. Every correction is a proposal.

Line references are to `0001_catalog_schema.sql` as on the branch above.

## Summary

| Status | Count |
|---|---|
| PASS | 17 |
| GAP | 24 |
| BLOCKED | 6 |

Overall: the schema captures the v1.1 architecture correctly (separate artifact/version/publication/validation entities, fail-closed flags, hash-bound validation FK). It is **not yet sufficient as a D1 baseline**: it lacks constraints that make the evidence rules enforceable, lacks an eligibility view, and depends on 6 Owner decisions.

---

## Audit table

| ID | Area | Finding | Status | Proposed correction (not applied) |
|---|---|---|---|---|
| A1 | Identity | `catalog_artifacts` is independent of `publish.part_key` (`:41-51`); identity is its own table | PASS | — |
| A2 | Identity | `catalog_artifact_id` / `publication_id` formats are undocumented (`:41`, `:138-146`); contract §4.1 requires an immutable, derivable publication identity | GAP | Document and enforce `publication:{destination}:{message}:{part_key}` with a CHECK/LIKE pattern |
| A3 | Identity | `products` has no exact EPLAN `part_key` column (`:21-32`); only `manufacturer_part_number`/`mpn_normalized` | GAP | Add `eplan_part_key TEXT UNIQUE` preserving exact case, or document an exact mapping |
| A4 | Identity | No unique partial index for one `is_current=1` per artifact (`:98`) | GAP | `CREATE UNIQUE INDEX ... ON artifact_versions(catalog_artifact_id) WHERE is_current=1` |
| A5 | Identity | `UNIQUE(version_id, sha256)` (`:103`) + composite FK (`:104`) binds a version to its blob hash | PASS | — |
| A6 | Identity | `artifact_versions.sha256` only checks length (`:95`) | GAP | CHECK lowercase hex |
| A7 | Identity | Blob identity `sha256 UNIQUE` (`:74`) and `object_key UNIQUE` (`:78`) | PASS | — |
| A8 | Identity | `blob_objects.size_bytes >= 0` (`:75`) allows zero-byte EDZ | GAP | Require `>0` for EDZ blobs |
| B1 | Evidence separation | Separate `publication_evidence` (`:115-135`) and `validation_evidence` (`:176-205`); validation FK binds `(version_id, sha256)` (`:193`) | PASS | — |
| B2 | Evidence separation | `evidence_kind` allows `SOURCE_INVENTORY` and `MANUAL_IMPORT` (`:118-121`); contract §5 says inventory is not upload evidence | GAP | Eligibility view must require `LEGACY_UPLOAD_PROOF` or `ACK_V24`; document `MANUAL_IMPORT` authority |
| B3 | Evidence separation | `verified_sha256`/`verified_size_bytes` nullable (`:123-124`); no CHECK tying `VERIFIED` to values; not bound to version hash | GAP | CHECK on state + composite FK `(version_id, verified_sha256) REFERENCES artifact_versions(version_id, sha256)` |
| B4 | Evidence separation | `catalog_publications.publication_evidence_id` nullable (`:141`); `RECORDED` possible without evidence | GAP | CHECK/trigger requiring evidence for `RECORDED`; nullable only for `RECONCILE_REQUIRED` |
| B5 | Evidence separation | `EPLAN_APPROVED` requires PASS + evidence/tool/version/operator (`:194-200`) | PASS | — |
| B6 | Evidence separation | No constraint for `STRUCTURAL_ONLY` evidence requirements | GAP | Extend CHECK: structural level requires tool name/version/evidence URI |
| B7 | Evidence separation | `evidence_type` free text (`:185`); no supersede/current rule across rows | GAP | Constrain enum and define latest-PASS rule/view |
| C1 | Hash/size | Version hash must exist as blob hash (FK `:104`) | PASS | — |
| C2 | Hash/size | No guarantee `is_downloadable=1` implies blob `AVAILABLE` and verified hash/size | GAP | Trigger + documented eligibility view |
| C3 | Hash/size | `evidence_state='CONFLICT'` does not force artifact flags to 0 (`:127`) | GAP | Trigger setting `is_searchable=0`/`is_downloadable=0` + quarantine row |
| C4 | Hash/size | Index on evidence hash (`:132-134`) | PASS | — |
| D1 | Metadata | `artifact_metadata` carries manufacturer/product group/description/ean + state + parser provenance (`:151-165`) | PASS | — |
| D2 | Metadata | `metadata_state='AVAILABLE'` not tied to parser name/version/parsed_at | GAP | CHECK |
| D3 | Metadata | `ean` has no format check (`:157`) | GAP | CHECK digits / documented validation |
| D4 | Metadata | Absent metadata stays NULL (no fabricated defaults) | PASS | — |
| E1 | Quarantine | `reason_code` free text (`:227`) while contract §5.1 defines stable codes | GAP | CHECK enum or reference table |
| E2 | Quarantine | Indexes by entity and reason (`:233-236`) | PASS | — |
| F1 | Lifecycle | Withdraw/supersede states exist at artifact, version and publication level (`:45`, `:97`, `:144`) | PASS | — |
| F2 | Lifecycle | No withdrawal reason/history columns; sync events carry no reason (`:245`) | GAP | Add `reason_code` to events/withdrawal records |
| F3 | Lifecycle | `catalog_publications`/`artifact_versions` have no `updated_at` | GAP | Add timestamps for reliable sync |
| F4 | Lifecycle | `catalog_sync_events` has AUTOINCREMENT seq, UNIQUE event_id, `UPSERT/WITHDRAW` (`:239-248`) | PASS | — |
| F5 | Lifecycle | No uniqueness on `(entity_type, entity_id, entity_revision)` | GAP | Add unique constraint |
| G1 | Snapshot | `catalog_snapshots` with `manifest_sha256`/state (`:251-258`), shards (`:260-267`) | PASS | — |
| G2 | Snapshot | Missing `previous_snapshot_id`, minimum client version, and delta objects required by contract §11.1 | GAP | Add columns/table for delta manifests |
| G3 | Snapshot | Shard PK `(snapshot_id, shard_number)` (`:260-267`) | PASS | — |
| H1 | Missing entities | No license/quota/download-event tables (contract §10) | GAP | Document scope or add a separate quota schema |
| H2 | Missing entities | No eligibility view implementing contract §5 conjunction | GAP | Add `v_catalog_eligible` view (documented, single source) |
| H3 | Missing entities | Free-form `source_ref` with no link table to source rows (`upload_proofs`, `publish_ack_v24`) | GAP | Define `source_ref` format or a link table |
| H4 | Missing entities | No audit record for signed-URL issuance | GAP | Optional: issuance event table without storing the URL |
| H5 | Missing entities | `source_locations` keeps private provenance separate (`:208-221`) | PASS | — |
| I1 | D1 specifics | No SQLite `BEGIN IMMEDIATE` in the schema (worker uses `env.DB.batch`) | PASS | — |
| I2 | D1 specifics | `AUTOINCREMENT` usage (`:240`) should be confirmed against D1 support/limits | GAP (minor) | Confirm on disposable D1 |
| I3 | D1 specifics | Large `raw_metadata_json`/`details_json` TEXT could exceed D1 statement limits | GAP (minor) | Add size CHECKs |
| I4 | D1 specifics | FK semantics rely on D1 defaults | PASS | — |
| J1 | Owner dependency | Exact `is_searchable`/`is_downloadable` rules depend on D-01, D-02, D-03, D-05 | BLOCKED | Wait for Owner decisions |
| J2 | Owner dependency | Evidence precedence depends on D-08 | BLOCKED | Wait |
| J3 | Owner dependency | Retirement of unprovable ambiguous publications (D-09) has no schema representation | BLOCKED | Wait; may need a new publication state or quarantine-only approach |
| J4 | Owner dependency | EPLAN version policy (D-03) | BLOCKED | Wait |
| J5 | Owner dependency | Snapshot vs delta format (D-06) | BLOCKED | Wait |
| J6 | Owner dependency | Charging policy (D-07) and quota tables | BLOCKED | Wait |

---

## Contract §4.2 field coverage

| Contract field | Schema location | Status |
|---|---|---|
| `catalog_record_id` | `catalog_artifacts.catalog_artifact_id` (`:41`) | PASS (format GAP A2) |
| `part_key` (exact) | `products.manufacturer_part_number` only | **GAP A3** |
| `filename` | `catalog_artifacts.filename_original` (`:46`) | PASS |
| `filename_key` | `filename_key_v1` (`:47`) | PASS |
| `sha256` | `artifact_versions.sha256` (`:95`) | PASS |
| `size_bytes` | `blob_objects.size_bytes` (`:75`) | PASS |
| `evidence_type` | `publication_evidence.evidence_kind` (`:118-121`) | PASS (rule GAP B2) |
| `destination_id/message_id` | `publication_evidence.destination_ref` (`:125`), `catalog_publications.destination_ref` (`:143`) | GAP: opaque text, no structured pair |
| `validation_level` | `validation_evidence.validation_level` (`:180-183`) | PASS |
| `manufacturer/product_group/description/ean` | `artifact_metadata` (`:154-158`) | PASS (D3 GAP on EAN check) |
| `source_chat_id/message_id` | `source_locations.source_chat_ref/source_message_ref` (`:211-213`) | PASS (internal only) |
| `published_at` | `catalog_publications.published_at` (`:145`) | PASS (semantics to document) |
| `first_seen_at` | `catalog_artifacts.created_at` (`:50`) | PASS |
| `blob_key` | `blob_objects.object_key` (`:78`) | PASS |
| `availability` | `blob_objects.object_state` (`:79-80`) | PASS (mapping to AVAILABLE/PENDING/UNAVAILABLE must be documented) |
| `schema_version` | only `catalog_snapshots.schema_version` (`:254`) | GAP: no per-record schema version |

---

## Detailed notes

### Evidence rules are not enforceable yet (B2, B3, B4, C2, C3, H2)
The schema stores evidence but does not enforce the contract gate. Example: a `SOURCE_INVENTORY` evidence row with `evidence_state='VERIFIED'` and a publication row pointing to it would be representable even though the contract forbids treating inventory as upload evidence. Because SQLite CHECK cannot express cross-table rules, the minimum correction is one documented eligibility view plus triggers for the flag transitions. This does not modify the candidate SQL in this task.

### ACK vs legacy evidence (D-08 dependency)
`publication_evidence.evidence_kind` already allows both `LEGACY_UPLOAD_PROOF` and `ACK_V24` (`:118-121`), matching Contract v1.1 §A. What is missing is (a) the rule that both must agree when they refer to the same destination message, and (b) a defined `source_ref` format. Both are ingestion rules (J2).

### Runtime facts vs proposed schema
- EXISTING runtime evidence: `receipts` PK tuple, `upload_proofs` FK tuple, `publish_ack_v24` identity fields, `publish.part_key` PK (`state_v2.py:20-21,60`; `ack_commit_v24.py:16-23`).
- PROPOSED only: manufacturers/products/publication/validation/quarantine/sync/snapshot tables.
- MISSING everywhere: eligibility view, delta manifests, quota tables, catalog ingestion worker.

### Metadata
The v2 runtime has no metadata parser integration (`metadata.py` is imported only by legacy `pipeline.py:12,28,141`), so `artifact_metadata` can only be filled by a new enrichment process. The schema is ready for that (`metadata_state`, parser provenance), but nothing produces the data yet.

### Validation evidence
`validation_evidence` is the strongest part of the candidate: the composite FK (`:193`) makes SHA binding real and the EPLAN CHECK (`:194-200`) is strict. Remaining gaps are structural-level checks and a defined latest-PASS rule.

---

## Bottom line

The v0.2 schema is a good **design skeleton** but is **not yet acceptable as the D1 baseline**:
- 24 GAPs must be corrected (at minimum A2, A3, A4, B2, B3, B4, B6, B7, C2, C3, E1, G2, H2).
- 6 items are BLOCKED on Owner decisions (D-01..D-09).
- No production database, service, or schema was modified during this audit.
