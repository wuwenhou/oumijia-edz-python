-- D1 migration 0001: OUMIJIA EDZ Library v2 catalog schema (M1, D1-safe variant)
-- Generated from docs/proposals/d1-r2-v0.3/d1/0002_catalog_schema_v0.3.sql
-- D1 transformation: PRAGMA statements removed (D1 always enforces foreign keys).

-- OUMIJIA EDZ Library v2 - D1 catalog schema candidate v0.3 (reconciled)
-- STATUS: PROPOSED ONLY. NOT DEPLOYED. NOT A FINAL MIGRATION.
-- Companion to D1_TECHNICAL_DESIGN_v0.3.1.md and API_DTO_CONTRACT_v0.3.md.
-- Reconciled against PHASE1_8_BACKEND_COORDINATOR_REVIEW.md findings.
-- Validation evidence is SQLite-prototype only; D1-specific behavior is BLOCKED
-- until a disposable D1 database is explicitly authorized.
-- Privacy: destination/message/source IDs stay in private tables only.


-- ---------------------------------------------------------------- reference
-- Canonical client-version registry. The text must equal the canonical
-- rendering of the four bounded integer components (no leading zeros,
-- exactly four components). This is the single source of canonicality for
-- snapshot/delta minimum_client_version.
CREATE TABLE client_versions (
  version TEXT PRIMARY KEY,
  major INTEGER NOT NULL CHECK(typeof(major)='integer' AND major BETWEEN 0 AND 2147483647),
  minor INTEGER NOT NULL CHECK(typeof(minor)='integer' AND minor BETWEEN 0 AND 2147483647),
  patch INTEGER NOT NULL CHECK(typeof(patch)='integer' AND patch BETWEEN 0 AND 2147483647),
  build INTEGER NOT NULL CHECK(typeof(build)='integer' AND build BETWEEN 0 AND 2147483647),
  CHECK(version = major || '.' || minor || '.' || patch || '.' || build)
);
-- Strict numeric order over the registry (pair rows; small registry expected).
CREATE VIEW v_client_version_order AS
SELECT a.version AS lower_version, b.version AS higher_version
FROM client_versions a JOIN client_versions b
WHERE a.major < b.major
   OR (a.major = b.major AND (a.minor < b.minor
   OR (a.minor = b.minor AND (a.patch < b.patch
   OR (a.patch = b.patch AND a.build < b.build)))));

-- Compatibility cohort registry (option A): one immutable cohort per catalog
-- schema version. Changing the supported-client range requires a NEW schema
-- version, so schema equality is cohort equality by construction.
CREATE TABLE catalog_schema_cohorts (
  catalog_schema_version INTEGER PRIMARY KEY CHECK(catalog_schema_version>0),
  compatibility_cohort_id TEXT NOT NULL UNIQUE,
  supported_client_min TEXT NOT NULL REFERENCES client_versions(version),
  supported_client_max TEXT NOT NULL REFERENCES client_versions(version),
  policy_revision INTEGER NOT NULL CHECK(policy_revision>0),
  frozen INTEGER NOT NULL DEFAULT 1 CHECK(frozen=1),
  created_at TEXT NOT NULL,
  CHECK(supported_client_min<>supported_client_max)
);
CREATE TRIGGER trg_schema_cohort_immutable_update BEFORE UPDATE ON catalog_schema_cohorts
BEGIN SELECT RAISE(ABORT,'compatibility cohort is immutable'); END;
CREATE TRIGGER trg_schema_cohort_immutable_delete BEFORE DELETE ON catalog_schema_cohorts
BEGIN SELECT RAISE(ABORT,'compatibility cohort is immutable'); END;
-- The supported range is [min, max): numeric order, never lexical text order.
CREATE TRIGGER trg_schema_cohort_range BEFORE INSERT ON catalog_schema_cohorts
WHEN NOT EXISTS(SELECT 1 FROM v_client_version_order o
                WHERE o.lower_version=NEW.supported_client_min
                  AND o.higher_version=NEW.supported_client_max)
BEGIN SELECT RAISE(ABORT,'cohort range must be numerically increasing [min,max)'); END;

-- ---------------------------------------------------------------- reference
CREATE TABLE manufacturers (
  manufacturer_id TEXT PRIMARY KEY,
  canonical_name TEXT NOT NULL,
  normalized_name TEXT NOT NULL UNIQUE,
  created_at TEXT NOT NULL
);

CREATE TABLE product_groups (
  product_group_id TEXT PRIMARY KEY,
  parent_group_id TEXT REFERENCES product_groups(product_group_id),
  group_code TEXT,
  canonical_name TEXT NOT NULL,
  UNIQUE(parent_group_id, group_code, canonical_name)
);

CREATE TABLE products (
  product_id TEXT PRIMARY KEY,
  eplan_part_key TEXT NOT NULL UNIQUE,           -- exact, binary comparison
  manufacturer_id TEXT REFERENCES manufacturers(manufacturer_id),
  manufacturer_part_number TEXT,
  mpn_normalized TEXT,
  product_group_id TEXT REFERENCES product_groups(product_group_id),
  canonical_name TEXT,
  description TEXT,
  ean TEXT CHECK(ean IS NULL OR (length(ean) IN (8,12,13,14) AND ean NOT GLOB '*[^0-9]*')),
  identity_status TEXT NOT NULL DEFAULT 'UNRESOLVED'
    CHECK(identity_status IN ('UNRESOLVED','MATCHED','REVIEW_REQUIRED','MERGED')),
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX idx_products_mpn ON products(mpn_normalized);
CREATE INDEX idx_products_manufacturer_mpn ON products(manufacturer_id, mpn_normalized);
CREATE INDEX idx_products_group ON products(product_group_id);
CREATE INDEX idx_products_ean ON products(ean);

-- ------------------------------------------------------- catalog artifacts
CREATE TABLE catalog_artifacts (
  catalog_artifact_id TEXT PRIMARY KEY,          -- opaque public UUID
  artifact_type TEXT NOT NULL DEFAULT 'EDZ' CHECK(artifact_type='EDZ'),
  filename_original TEXT NOT NULL,
  filename_key_v1 TEXT NOT NULL,                 -- application-computed Unicode 15.1 NFC+scalar-map; BINARY; no SQL lower()
  lifecycle_state TEXT NOT NULL DEFAULT 'ACTIVE'
    CHECK(lifecycle_state IN ('ACTIVE','QUARANTINED','WITHDRAWN')),
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX idx_artifacts_filename_key ON catalog_artifacts(filename_key_v1);
CREATE INDEX idx_artifacts_lifecycle ON catalog_artifacts(lifecycle_state);

-- 1:1 privacy/provenance sidecar. Private tuple is authoritative here.
CREATE TABLE catalog_publications (
  publication_id TEXT PRIMARY KEY,              -- opaque public UUID
  catalog_artifact_id TEXT NOT NULL UNIQUE
    REFERENCES catalog_artifacts(catalog_artifact_id),
  destination_id INTEGER NOT NULL,              -- PRIVATE, never in DTO
  destination_message_id INTEGER NOT NULL CHECK(destination_message_id>0),
  publication_state TEXT NOT NULL DEFAULT 'RECORDED'
    CHECK(publication_state IN ('RECORDED','RECONCILE_REQUIRED','WITHDRAWN','UNPROVEN_ARCHIVED')),
  published_at TEXT,
  published_at_source TEXT NOT NULL DEFAULT 'NONE'
    CHECK(published_at_source IN ('ACK_V24_ACK_AT','OPERATOR_RECORDED_APPROVED','NONE')),
  published_at_approved_by TEXT,
  published_at_approved_at TEXT,
  archived_by TEXT, archived_at TEXT, archive_reason TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE(destination_id, destination_message_id),
  CHECK(published_at_source<>'OPERATOR_RECORDED_APPROVED'
        OR (published_at IS NOT NULL AND published_at_approved_by IS NOT NULL AND published_at_approved_at IS NOT NULL)),
  CHECK(published_at_source<>'ACK_V24_ACK_AT' OR published_at IS NOT NULL),
  CHECK(publication_state<>'UNPROVEN_ARCHIVED' OR (archived_by IS NOT NULL AND archived_at IS NOT NULL AND archive_reason IS NOT NULL))
);
CREATE INDEX idx_publications_state ON catalog_publications(publication_state);
CREATE INDEX idx_publications_published ON catalog_publications(published_at);

-- Multi-product relations. Exactly one PRIMARY per artifact; no PRIMARY = ineligible.
CREATE TABLE artifact_product_links (
  catalog_artifact_id TEXT NOT NULL REFERENCES catalog_artifacts(catalog_artifact_id),
  product_id TEXT NOT NULL REFERENCES products(product_id),
  relation_type TEXT NOT NULL CHECK(relation_type IN ('PRIMARY','RELATED')),
  confidence REAL CHECK(confidence IS NULL OR (confidence>=0 AND confidence<=1)),
  PRIMARY KEY(catalog_artifact_id, product_id, relation_type)
);
CREATE UNIQUE INDEX idx_one_primary_product ON artifact_product_links(catalog_artifact_id)
  WHERE relation_type='PRIMARY';                 -- requires D1 partial-index verification
CREATE INDEX idx_artifact_product_links_product ON artifact_product_links(product_id);

-- ------------------------------------------------------------- blob/version
CREATE TABLE blob_objects (
  blob_id TEXT PRIMARY KEY,
  sha256 TEXT NOT NULL UNIQUE CHECK(length(sha256)=64 AND sha256 NOT GLOB '*[^0-9a-f]*'),
  size_bytes INTEGER NOT NULL CHECK(size_bytes>0),
  object_key TEXT NOT NULL UNIQUE,
  object_state TEXT NOT NULL DEFAULT 'ABSENT'
    CHECK(object_state IN ('ABSENT','UPLOAD_PENDING','UPLOADING','VERIFYING','AVAILABLE','VERIFY_FAILED','DELETE_PENDING')),
  verified_sha256 TEXT CHECK(verified_sha256 IS NULL OR (length(verified_sha256)=64 AND verified_sha256 NOT GLOB '*[^0-9a-f]*')),
  verified_size_bytes INTEGER CHECK(verified_size_bytes IS NULL OR verified_size_bytes>0),
  verified_at TEXT,
  last_access_at TEXT,
  access_count INTEGER NOT NULL DEFAULT 0 CHECK(access_count>=0),
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE(blob_id, sha256, size_bytes),
  CHECK(object_state<>'AVAILABLE' OR (verified_sha256=sha256 AND verified_size_bytes=size_bytes AND verified_at IS NOT NULL))
);
CREATE INDEX idx_blob_objects_state ON blob_objects(object_state);

CREATE TABLE artifact_versions (
  version_id TEXT PRIMARY KEY,                   -- opaque public UUID
  catalog_artifact_id TEXT NOT NULL REFERENCES catalog_artifacts(catalog_artifact_id),
  blob_id TEXT NOT NULL,
  sha256 TEXT NOT NULL CHECK(length(sha256)=64 AND sha256 NOT GLOB '*[^0-9a-f]*'),
  size_bytes INTEGER NOT NULL CHECK(size_bytes>0),
  version_state TEXT NOT NULL DEFAULT 'ACTIVE'
    CHECK(version_state IN ('ACTIVE','SUPERSEDED','WITHDRAWN','QUARANTINED')),
  created_at TEXT NOT NULL,
  UNIQUE(catalog_artifact_id, blob_id),
  UNIQUE(version_id, sha256),
  UNIQUE(version_id, sha256, size_bytes),
  FOREIGN KEY(blob_id, sha256, size_bytes) REFERENCES blob_objects(blob_id, sha256, size_bytes)
);
CREATE UNIQUE INDEX idx_versions_one_active ON artifact_versions(catalog_artifact_id)
  WHERE version_state='ACTIVE';                  -- requires D1 partial-index verification
CREATE INDEX idx_versions_sha ON artifact_versions(sha256);
CREATE INDEX idx_versions_state ON artifact_versions(version_state);

-- ---------------------------------------------------------------- evidence
-- Publication provenance only. Branch-specific mirror tables hold the exact
-- rc27 writer fields so the proof can be reconciled field by field.
CREATE TABLE publication_evidence (
  evidence_id TEXT PRIMARY KEY,
  version_id TEXT NOT NULL REFERENCES artifact_versions(version_id),
  publication_id TEXT NOT NULL REFERENCES catalog_publications(publication_id),
  evidence_kind TEXT NOT NULL CHECK(evidence_kind IN ('LEGACY_UPLOAD_PROOF','ACK_V24')),
  evidence_state TEXT NOT NULL DEFAULT 'UNVERIFIED'
    CHECK(evidence_state IN ('UNVERIFIED','VERIFIED','INCOMPLETE','CONFLICT')),
  observed_destination_id INTEGER,
  observed_message_id INTEGER CHECK(observed_message_id IS NULL OR observed_message_id>0),
  observed_part_key TEXT,
  verified_sha256 TEXT CHECK(verified_sha256 IS NULL OR (length(verified_sha256)=64 AND verified_sha256 NOT GLOB '*[^0-9a-f]*')),
  verified_size_bytes INTEGER CHECK(verified_size_bytes IS NULL OR verified_size_bytes>0),
  source_ref TEXT NOT NULL,                    -- provenance pointer, never the only proof
  verified_at TEXT,
  created_at TEXT NOT NULL,
  CHECK(evidence_state<>'VERIFIED' OR (observed_destination_id IS NOT NULL AND observed_message_id IS NOT NULL
        AND observed_part_key IS NOT NULL AND verified_sha256 IS NOT NULL AND verified_size_bytes IS NOT NULL)),
  FOREIGN KEY(version_id, verified_sha256, verified_size_bytes)
    REFERENCES artifact_versions(version_id, sha256, size_bytes)
);
CREATE INDEX idx_pub_evidence_version ON publication_evidence(version_id, evidence_kind, evidence_state);
CREATE INDEX idx_pub_evidence_hash ON publication_evidence(verified_sha256);
CREATE INDEX idx_pub_evidence_publication ON publication_evidence(publication_id);

-- ACK_V24 branch: exact mirror of publish_ack_v24 fields.
CREATE TABLE evidence_ack_v24 (
  evidence_id TEXT PRIMARY KEY REFERENCES publication_evidence(evidence_id),
  ack_token TEXT NOT NULL UNIQUE,
  ack_destination_id INTEGER NOT NULL,
  ack_message_id INTEGER NOT NULL CHECK(ack_message_id>0),
  ack_output_id INTEGER NOT NULL,
  ack_part_key TEXT NOT NULL,
  ack_name_key TEXT NOT NULL,
  ack_local_sha256 TEXT NOT NULL CHECK(length(ack_local_sha256)=64 AND ack_local_sha256 NOT GLOB '*[^0-9a-f]*'),
  ack_size_bytes INTEGER NOT NULL CHECK(ack_size_bytes>0),
  ack_filename TEXT NOT NULL,
  ack_at REAL NOT NULL,
  source_publish_state TEXT NOT NULL CHECK(source_publish_state='posted'),
  source_attempt_stage TEXT NOT NULL CHECK(source_attempt_stage='posted'),
  source_candidate_message_id INTEGER NOT NULL CHECK(source_candidate_message_id=ack_message_id),
  source_receipt_origin TEXT NOT NULL CHECK(source_receipt_origin='upload'),
  source_publish_output_id INTEGER NOT NULL CHECK(source_publish_output_id=ack_output_id),
  verifier_contract TEXT NOT NULL CHECK(verifier_contract='rc27.ack-publish-attempt-receipt-output.v1')
);

-- LEGACY_UPLOAD_PROOF branch: exact mirror of receipts + upload_proofs.
CREATE TABLE evidence_legacy_upload (
  evidence_id TEXT PRIMARY KEY REFERENCES publication_evidence(evidence_id),
  receipt_destination_id INTEGER NOT NULL,
  receipt_message_id INTEGER NOT NULL CHECK(receipt_message_id>0),
  receipt_part_key TEXT NOT NULL,
  proof_sha256 TEXT NOT NULL CHECK(length(proof_sha256)=64 AND proof_sha256 NOT GLOB '*[^0-9a-f]*'),
  proof_size_bytes INTEGER NOT NULL CHECK(proof_size_bytes>0),
  proof_written_at TEXT,
  source_publish_state TEXT NOT NULL CHECK(source_publish_state='posted'),
  source_attempt_stage TEXT NOT NULL CHECK(source_attempt_stage='posted'),
  source_candidate_message_id INTEGER NOT NULL CHECK(source_candidate_message_id=receipt_message_id),
  source_receipt_origin TEXT NOT NULL CHECK(source_receipt_origin='upload'),
  source_output_id INTEGER NOT NULL,
  source_publish_output_id INTEGER NOT NULL CHECK(source_publish_output_id=source_output_id),
  source_output_part_key TEXT NOT NULL CHECK(source_output_part_key=receipt_part_key),
  source_output_sha256 TEXT NOT NULL CHECK(source_output_sha256=proof_sha256),
  source_output_size INTEGER NOT NULL CHECK(source_output_size=proof_size_bytes),
  verifier_contract TEXT NOT NULL CHECK(verifier_contract='rc27.receipt-publish-attempt-output-proof.v1')
);

-- SOURCE_ORIGINAL provenance. A generic PASS validation row cannot grant it.
CREATE TABLE source_origin_evidence (
  evidence_id TEXT PRIMARY KEY,
  version_id TEXT NOT NULL,
  sha256 TEXT NOT NULL CHECK(length(sha256)=64 AND sha256 NOT GLOB '*[^0-9a-f]*'),
  generated INTEGER NOT NULL CHECK(generated IN (0,1)),
  origin_kind TEXT NOT NULL CHECK(origin_kind IN ('OUTPUT_VALIDATION','PROVEN_V2_EQUIVALENT')),
  output_validation_sha256 TEXT CHECK(output_validation_sha256 IS NULL OR length(output_validation_sha256)=64),
  result TEXT NOT NULL CHECK(result IN ('PASS','FAIL','INCONCLUSIVE')),
  evidence_ref TEXT NOT NULL,
  performer TEXT NOT NULL,
  validated_at TEXT NOT NULL,
  FOREIGN KEY(version_id, sha256) REFERENCES artifact_versions(version_id, sha256),
  CHECK(generated=1 OR origin_kind<>'OUTPUT_VALIDATION' OR output_validation_sha256=sha256)
);
CREATE INDEX idx_source_origin_version ON source_origin_evidence(version_id, validated_at);

CREATE TABLE eplan_supported_targets (
  target_id TEXT PRIMARY KEY,
  eplan_version TEXT NOT NULL,                   -- normalized: trim + uppercase
  eplan_build TEXT NOT NULL,
  environment_profile TEXT NOT NULL,
  target_state TEXT NOT NULL DEFAULT 'ACTIVE' CHECK(target_state IN ('ACTIVE','RETIRED')),
  approved_by TEXT NOT NULL,
  approved_at TEXT NOT NULL,
  retired_at TEXT,
  notes TEXT,
  UNIQUE(eplan_version, eplan_build, environment_profile),
  UNIQUE(target_id, eplan_version, eplan_build, environment_profile),
  CHECK(target_state<>'RETIRED' OR retired_at IS NOT NULL)
);

-- Attempts (evidence), not the derived level. PASS/FAIL/INCONCLUSIVE all retained.
CREATE TABLE validation_evidence (
  evidence_id TEXT PRIMARY KEY,
  version_id TEXT NOT NULL,
  sha256 TEXT NOT NULL CHECK(length(sha256)=64 AND sha256 NOT GLOB '*[^0-9a-f]*'),
  validation_type TEXT NOT NULL CHECK(validation_type IN ('STRUCTURAL','EPLAN_IMPORT')),
  result TEXT NOT NULL CHECK(result IN ('PASS','FAIL','INCONCLUSIVE')),
  writer_role TEXT NOT NULL
    CHECK(writer_role IN ('RUNTIME_STRUCTURAL','AUTHORIZED_OPERATOR','CONTROLLED_EPLAN_RUNNER')),
  validator_name TEXT NOT NULL,
  validator_version TEXT NOT NULL,
  environment TEXT,
  evidence_ref TEXT,
  performed_by TEXT NOT NULL,
  eplan_target_id TEXT,
  eplan_version TEXT,
  eplan_build TEXT,
  validated_at TEXT NOT NULL,
  FOREIGN KEY(version_id, sha256) REFERENCES artifact_versions(version_id, sha256),
  FOREIGN KEY(eplan_target_id, eplan_version, eplan_build, environment)
    REFERENCES eplan_supported_targets(target_id, eplan_version, eplan_build, environment_profile),
  CHECK(validation_type<>'STRUCTURAL' OR writer_role='RUNTIME_STRUCTURAL'),
  CHECK(validation_type<>'EPLAN_IMPORT' OR writer_role IN ('AUTHORIZED_OPERATOR','CONTROLLED_EPLAN_RUNNER')),
  CHECK(validation_type<>'EPLAN_IMPORT' OR (eplan_target_id IS NOT NULL AND eplan_version IS NOT NULL
        AND eplan_build IS NOT NULL AND environment IS NOT NULL)),
  CHECK(result<>'PASS' OR (evidence_ref IS NOT NULL AND length(trim(evidence_ref))>0))
);
CREATE INDEX idx_validation_version ON validation_evidence(version_id, validation_type, validated_at);
CREATE INDEX idx_validation_result ON validation_evidence(result);

CREATE TABLE validation_label_policy (
  policy_id TEXT PRIMARY KEY,
  validation_level TEXT NOT NULL
    CHECK(validation_level IN ('SOURCE_ORIGINAL','STRUCTURAL_ONLY','EPLAN_APPROVED')),
  customer_label TEXT NOT NULL,
  policy_version INTEGER NOT NULL CHECK(policy_version>0),
  approved_by TEXT NOT NULL,
  approved_at TEXT NOT NULL,
  active INTEGER NOT NULL DEFAULT 0 CHECK(active IN (0,1)),
  retired_at TEXT,
  UNIQUE(validation_level, policy_version),
  CHECK(active=0 OR retired_at IS NULL)
);
CREATE UNIQUE INDEX idx_label_policy_one_active ON validation_label_policy(validation_level)
  WHERE active=1;                                -- requires D1 partial-index verification

-- ---------------------------------------------------------------- metadata
CREATE TABLE artifact_metadata (
  catalog_artifact_id TEXT PRIMARY KEY REFERENCES catalog_artifacts(catalog_artifact_id),
  manufacturer_id TEXT REFERENCES manufacturers(manufacturer_id),
  product_group_id TEXT REFERENCES product_groups(product_group_id),
  description TEXT,
  ean TEXT,
  metadata_state TEXT NOT NULL DEFAULT 'MISSING'
    CHECK(metadata_state IN ('MISSING','LEGACY_ONLY','AVAILABLE','PARSE_FAILED','REVIEW_REQUIRED')),
  metadata_source TEXT NOT NULL DEFAULT 'UNKNOWN',
  parser_name TEXT,
  parser_version TEXT,
  parsed_at TEXT,
  raw_metadata_json TEXT CHECK(raw_metadata_json IS NULL OR length(raw_metadata_json)<=65536),
  updated_at TEXT NOT NULL,
  CHECK(metadata_state<>'AVAILABLE' OR (parser_name IS NOT NULL AND parser_version IS NOT NULL AND parsed_at IS NOT NULL))
);
CREATE INDEX idx_artifact_metadata_manufacturer ON artifact_metadata(manufacturer_id);
CREATE INDEX idx_artifact_metadata_group ON artifact_metadata(product_group_id);
CREATE INDEX idx_artifact_metadata_ean ON artifact_metadata(ean);

-- ------------------------------------------------------- quarantine/audit
CREATE TABLE catalog_quarantine (
  quarantine_id TEXT PRIMARY KEY,
  entity_type TEXT NOT NULL CHECK(entity_type IN ('artifact','publication','version','evidence','product','metadata')),
  entity_id TEXT NOT NULL,
  reason_code TEXT NOT NULL CHECK(reason_code IN (
    'MISSING_OUTPUT','MISSING_PUBLISH','PUBLISH_NOT_POSTED','PUBLISH_OUTPUT_MISMATCH',
    'MISSING_UPLOAD_RECEIPT','RECEIPT_NOT_UPLOAD_ORIGIN','MISSING_UPLOAD_PROOF','MISSING_ACK_V24',
    'ACK_IDENTITY_MISMATCH','ACK_HASH_MISMATCH','ACK_SIZE_MISMATCH','PROOF_HASH_MISMATCH',
    'PROOF_SIZE_INVALID','ACTUAL_FILE_MISSING','ACTUAL_HASH_MISMATCH','ACTUAL_SIZE_MISMATCH',
    'MISSING_OUTPUT_VALIDATION','OUTPUT_VALIDATION_HASH_MISMATCH','FILENAME_IDENTITY_MISMATCH',
    'PART_KEY_MISMATCH','AMBIGUOUS_PUBLICATION','DUPLICATE_CONFLICT',
    'PUBLICATION_EVIDENCE_INCOMPLETE','PUBLICATION_EVIDENCE_CONFLICT','FILENAME_HASH_CONFLICT',
    'PART_KEY_UNRESOLVED','METADATA_CONFLICT','VALIDATION_EVIDENCE_INVALID','UNPROVEN_ARCHIVE_REVIEW')),
  reason_detail TEXT,
  evidence_ref TEXT,
  created_at TEXT NOT NULL,
  resolved_at TEXT,
  resolved_by TEXT,
  resolution_code TEXT
);
CREATE INDEX idx_quarantine_entity ON catalog_quarantine(entity_type, entity_id);
CREATE INDEX idx_quarantine_reason ON catalog_quarantine(reason_code, resolved_at);

CREATE TABLE operator_actions (
  action_id TEXT PRIMARY KEY,
  action_type TEXT NOT NULL CHECK(action_type IN ('QUARANTINE','RESOLVE','WITHDRAW','UNPROVEN_ARCHIVE','RELABEL_POLICY','EPLAN_TARGET_CHANGE','SELECTION_REVIEW','TIMESTAMP_APPROVAL')),
  entity_type TEXT NOT NULL,
  entity_id TEXT NOT NULL,
  actor_ref TEXT NOT NULL,
  reason TEXT NOT NULL,
  details_json TEXT CHECK(details_json IS NULL OR length(details_json)<=65536),
  created_at TEXT NOT NULL
);
CREATE INDEX idx_operator_actions_entity ON operator_actions(entity_type, entity_id, created_at);

-- ------------------------------------------------------- current selection
CREATE TABLE product_current_selection (
  product_id TEXT PRIMARY KEY REFERENCES products(product_id),
  selected_version_id TEXT REFERENCES artifact_versions(version_id),
  selection_state TEXT NOT NULL CHECK(selection_state IN ('SELECTED','REVIEW_REQUIRED')),
  policy_version INTEGER NOT NULL,
  selection_reason TEXT,
  selected_at TEXT NOT NULL,
  CHECK(selection_state<>'SELECTED' OR selected_version_id IS NOT NULL)
);

-- ------------------------------------------------------- source recovery
CREATE TABLE source_locations (
  source_location_id TEXT PRIMARY KEY,
  version_id TEXT NOT NULL REFERENCES artifact_versions(version_id),
  source_kind TEXT NOT NULL DEFAULT 'TELEGRAM' CHECK(source_kind IN ('TELEGRAM')),
  source_chat_ref TEXT,
  source_message_ref TEXT,
  source_file_ref TEXT,
  availability_state TEXT NOT NULL DEFAULT 'UNKNOWN'
    CHECK(availability_state IN ('AVAILABLE','MISSING','ACCESS_DENIED','UNKNOWN')),
  checked_at TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX idx_source_locations_version ON source_locations(version_id, availability_state);

-- ---------------------------------------------------------------- R2 jobs
CREATE TABLE r2_fill_jobs (
  fill_job_id TEXT PRIMARY KEY,
  blob_id TEXT NOT NULL REFERENCES blob_objects(blob_id),
  job_state TEXT NOT NULL
    CHECK(job_state IN ('QUEUED','CLAIMED','UPLOADING','VERIFYING','COMPLETED','RETRYABLE_FAILED','PERMANENT_FAILED','ABORTED')),
  lease_owner TEXT,
  lease_expires_at TEXT,
  attempt_count INTEGER NOT NULL DEFAULT 0 CHECK(attempt_count>=0),
  multipart_upload_id TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE UNIQUE INDEX idx_fill_active_lease ON r2_fill_jobs(blob_id)
  WHERE job_state IN ('CLAIMED','UPLOADING','VERIFYING');   -- requires D1 partial-index verification

CREATE TABLE blob_leases (
  lease_id TEXT PRIMARY KEY,
  blob_id TEXT NOT NULL REFERENCES blob_objects(blob_id),
  lease_type TEXT NOT NULL CHECK(lease_type IN ('DOWNLOAD','UPLOAD','VERIFY','PIN')),
  holder_ref TEXT NOT NULL,
  expires_at TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE INDEX idx_blob_leases_expiry ON blob_leases(blob_id, expires_at);

-- ---------------------------------------------------------------- sync
CREATE TABLE catalog_sync_events (
  event_seq INTEGER PRIMARY KEY CHECK(event_seq>0),  -- rowid alias; no AUTOINCREMENT
  event_id TEXT NOT NULL UNIQUE,
  entity_type TEXT NOT NULL,
  entity_id TEXT NOT NULL,
  entity_revision INTEGER NOT NULL CHECK(entity_revision>0),
  operation TEXT NOT NULL CHECK(operation IN ('UPSERT','TOMBSTONE')),
  payload_json TEXT NOT NULL CHECK(length(payload_json)<=65536),
  schema_version INTEGER NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE(entity_type, entity_id, entity_revision)
);
CREATE INDEX idx_sync_events_entity ON catalog_sync_events(entity_type, entity_id, event_seq);

-- Retention is measured/configurable; the logical contract is enforced here.
CREATE TABLE catalog_sync_state (
  id INTEGER PRIMARY KEY CHECK(id=1),
  high_watermark_seq INTEGER NOT NULL DEFAULT 0 CHECK(high_watermark_seq>=0),
  pruned_through_seq INTEGER NOT NULL DEFAULT 0
    CHECK(pruned_through_seq>=0 AND ((high_watermark_seq=0 AND pruned_through_seq=0) OR pruned_through_seq<high_watermark_seq))
);
INSERT OR IGNORE INTO catalog_sync_state(id) VALUES(1);

CREATE TABLE catalog_snapshots (
  snapshot_id TEXT PRIMARY KEY,
  schema_version INTEGER NOT NULL REFERENCES catalog_schema_cohorts(catalog_schema_version),
  generated_at TEXT NOT NULL,
  record_count INTEGER NOT NULL CHECK(record_count>=0),
  previous_snapshot_id TEXT REFERENCES catalog_snapshots(snapshot_id),
  data_watermark_seq INTEGER NOT NULL,
  total_bytes INTEGER NOT NULL CHECK(total_bytes>=0),
  manifest_sha256 TEXT NOT NULL CHECK(length(manifest_sha256)=64 AND manifest_sha256 NOT GLOB '*[^0-9a-f]*'),
  -- canonical cross-platform version: MAJOR.MINOR.PATCH.BUILD
  minimum_client_version TEXT NOT NULL REFERENCES client_versions(version)
    CHECK(minimum_client_version NOT GLOB '*[^0-9.]*' AND minimum_client_version GLOB '[0-9]*'
      AND minimum_client_version GLOB '*[0-9]' AND minimum_client_version NOT GLOB '*..*'
      AND length(minimum_client_version)-length(replace(minimum_client_version,'.',''))=3),
  snapshot_state TEXT NOT NULL CHECK(snapshot_state IN ('BUILDING','READY','RETIRED','FAILED'))
);

CREATE TABLE catalog_snapshot_shards (
  snapshot_id TEXT NOT NULL REFERENCES catalog_snapshots(snapshot_id),
  shard_number INTEGER NOT NULL CHECK(shard_number>=0),
  object_key TEXT NOT NULL,                     -- INTERNAL only, never in DTO
  sha256 TEXT NOT NULL CHECK(length(sha256)=64 AND sha256 NOT GLOB '*[^0-9a-f]*'),
  size_bytes INTEGER NOT NULL CHECK(size_bytes>=0),
  row_count INTEGER NOT NULL CHECK(row_count>=0),
  PRIMARY KEY(snapshot_id, shard_number)
);

CREATE TABLE catalog_delta_batches (
  batch_id TEXT PRIMARY KEY,
  base_snapshot_id TEXT NOT NULL REFERENCES catalog_snapshots(snapshot_id),
  from_seq INTEGER NOT NULL,
  to_seq INTEGER NOT NULL,
  schema_version INTEGER NOT NULL REFERENCES catalog_schema_cohorts(catalog_schema_version),
  minimum_client_version TEXT NOT NULL REFERENCES client_versions(version)
    CHECK(minimum_client_version NOT GLOB '*[^0-9.]*' AND minimum_client_version GLOB '[0-9]*'
      AND minimum_client_version GLOB '*[0-9]' AND minimum_client_version NOT GLOB '*..*'
      AND length(minimum_client_version)-length(replace(minimum_client_version,'.',''))=3),
  event_count INTEGER NOT NULL CHECK(event_count>=0),
  total_bytes INTEGER NOT NULL CHECK(total_bytes>=0),
  manifest_sha256 TEXT NOT NULL CHECK(length(manifest_sha256)=64 AND manifest_sha256 NOT GLOB '*[^0-9a-f]*'),
  created_at TEXT NOT NULL,
  CHECK(from_seq<to_seq)
);

-- Append-only retention record. The published batch row and its manifest are
-- never modified or deleted; only its serving state ends.
CREATE TABLE delta_batch_retirement (
  retirement_id TEXT PRIMARY KEY,
  batch_id TEXT NOT NULL UNIQUE REFERENCES catalog_delta_batches(batch_id),
  retired_at TEXT NOT NULL,
  retired_by TEXT NOT NULL,
  reason_code TEXT NOT NULL CHECK(reason_code IN ('BASE_SNAPSHOT_RETIRED','SUPERSEDED_BY_SNAPSHOT','POLICY_EXPIRED')),
  policy_version INTEGER NOT NULL CHECK(policy_version>0),
  details_json TEXT CHECK(details_json IS NULL OR length(details_json)<=65536)
);

-- ---------------------------------------------------------------- views
-- Branch identity: compare every field of the evidence branch mirror to the
-- private publication tuple, the PRIMARY product part key and the version.
CREATE VIEW v_evidence_branch_identity AS
SELECT e.evidence_id, e.version_id, e.publication_id, e.evidence_kind, e.evidence_state,
  e.verified_sha256, e.verified_size_bytes,
  cp.destination_id AS pub_destination_id,
  cp.destination_message_id AS pub_message_id,
  (SELECT p.eplan_part_key FROM artifact_product_links l
     JOIN products p ON p.product_id=l.product_id
     WHERE l.catalog_artifact_id=cp.catalog_artifact_id AND l.relation_type='PRIMARY' LIMIT 1) AS primary_part_key,
  av.sha256 AS version_sha256,
  av.size_bytes AS version_size,
  COALESCE(ka.ack_destination_id, ku.receipt_destination_id) AS branch_destination_id,
  COALESCE(ka.ack_message_id, ku.receipt_message_id) AS branch_message_id,
  COALESCE(ka.ack_part_key, ku.receipt_part_key) AS branch_part_key,
  COALESCE(ka.ack_local_sha256, ku.proof_sha256) AS branch_sha256,
  COALESCE(ka.ack_size_bytes, ku.proof_size_bytes) AS branch_size,
  CASE WHEN e.evidence_kind='ACK_V24' AND ka.evidence_id IS NOT NULL AND ku.evidence_id IS NULL THEN 1
       WHEN e.evidence_kind='LEGACY_UPLOAD_PROOF' AND ku.evidence_id IS NOT NULL AND ka.evidence_id IS NULL THEN 1
       ELSE 0 END AS mirror_ok
FROM publication_evidence e
JOIN catalog_publications cp ON cp.publication_id=e.publication_id
JOIN artifact_versions av ON av.version_id=e.version_id AND av.catalog_artifact_id=cp.catalog_artifact_id
LEFT JOIN evidence_ack_v24 ka ON ka.evidence_id=e.evidence_id
LEFT JOIN evidence_legacy_upload ku ON ku.evidence_id=e.evidence_id;

CREATE VIEW v_evidence_valid AS
SELECT * FROM v_evidence_branch_identity
WHERE evidence_state='VERIFIED'
  AND mirror_ok=1
  AND branch_destination_id=pub_destination_id
  AND branch_message_id=pub_message_id
  AND branch_part_key=primary_part_key
  AND branch_sha256=version_sha256
  AND branch_size=version_size
  AND verified_sha256=branch_sha256
  AND verified_size_bytes=branch_size;

CREATE VIEW v_publication_proof_status AS
SELECT av.version_id,
  COALESCE(MAX(CASE WHEN vi.evidence_id IS NOT NULL THEN 1 ELSE 0 END),0) AS has_verified_valid,
  COALESCE(MAX(CASE WHEN e.evidence_id IS NOT NULL AND vi.evidence_id IS NULL THEN 1 ELSE 0 END),0) AS has_bad,
  COUNT(DISTINCT CASE WHEN vi.evidence_id IS NOT NULL THEN e.evidence_kind END) AS valid_kind_count,
  COUNT(DISTINCT CASE WHEN vi.evidence_id IS NOT NULL THEN vi.branch_sha256 END) AS valid_sha_count,
  COUNT(DISTINCT CASE WHEN vi.evidence_id IS NOT NULL THEN vi.branch_size END) AS valid_size_count
FROM artifact_versions av
LEFT JOIN publication_evidence e ON e.version_id=av.version_id
LEFT JOIN v_evidence_valid vi ON vi.evidence_id=e.evidence_id
GROUP BY av.version_id;

CREATE VIEW v_latest_validation AS
SELECT e.* FROM validation_evidence e
WHERE NOT EXISTS (
  SELECT 1 FROM validation_evidence x
  WHERE x.version_id=e.version_id AND x.validation_type=e.validation_type
    AND (x.validated_at>e.validated_at OR (x.validated_at=e.validated_at AND x.evidence_id>e.evidence_id))
);

CREATE VIEW v_latest_source_origin AS
SELECT e.* FROM source_origin_evidence e
WHERE NOT EXISTS (
  SELECT 1 FROM source_origin_evidence x
  WHERE x.version_id=e.version_id
    AND (x.validated_at>e.validated_at OR (x.validated_at=e.validated_at AND x.evidence_id>e.evidence_id))
);

-- Derived level. A newer same-type FAIL supersedes an earlier PASS because only
-- the latest row per (version, validation_type) is considered.
CREATE VIEW v_validation_level AS
SELECT av.version_id,
  CASE
    WHEN EXISTS (SELECT 1 FROM v_latest_validation l
                 JOIN eplan_supported_targets t ON t.target_id=l.eplan_target_id AND t.target_state='ACTIVE'
                 WHERE l.version_id=av.version_id AND l.validation_type='EPLAN_IMPORT' AND l.result='PASS') THEN 'EPLAN_APPROVED'
    WHEN EXISTS (SELECT 1 FROM v_latest_source_origin s
                 WHERE s.version_id=av.version_id AND s.result='PASS' AND s.generated=0
                   AND (s.origin_kind='PROVEN_V2_EQUIVALENT'
                        OR (s.origin_kind='OUTPUT_VALIDATION' AND s.output_validation_sha256=s.sha256))) THEN 'SOURCE_ORIGINAL'
    WHEN EXISTS (SELECT 1 FROM v_latest_validation l
                 WHERE l.version_id=av.version_id AND l.validation_type='STRUCTURAL' AND l.result='PASS') THEN 'STRUCTURAL_ONLY'
    ELSE 'GENERATED_UNVERIFIED'
  END AS validation_level
FROM artifact_versions av;

CREATE VIEW v_validation_visible AS
SELECT l.version_id, l.validation_level
FROM v_validation_level l
LEFT JOIN validation_label_policy lp
  ON lp.validation_level=l.validation_level AND lp.active=1
WHERE l.validation_level='SOURCE_ORIGINAL'
   OR (l.validation_level='STRUCTURAL_ONLY' AND lp.policy_id IS NOT NULL)
   OR (l.validation_level='EPLAN_APPROVED' AND lp.policy_id IS NOT NULL);

CREATE VIEW v_quarantine_blocking AS
SELECT entity_type, entity_id FROM catalog_quarantine WHERE resolved_at IS NULL;

CREATE VIEW v_catalog_searchable AS
SELECT ca.catalog_artifact_id, cp.publication_id, av.version_id, l.product_id
FROM catalog_artifacts ca
JOIN catalog_publications cp
  ON cp.catalog_artifact_id=ca.catalog_artifact_id AND cp.publication_state='RECORDED'
JOIN artifact_versions av
  ON av.catalog_artifact_id=ca.catalog_artifact_id AND av.version_state='ACTIVE'
JOIN artifact_product_links l
  ON l.catalog_artifact_id=ca.catalog_artifact_id AND l.relation_type='PRIMARY'
JOIN v_publication_proof_status ps ON ps.version_id=av.version_id
WHERE ca.lifecycle_state='ACTIVE'
  AND ps.has_verified_valid=1 AND ps.has_bad=0
  AND (ps.valid_kind_count<2 OR (ps.valid_sha_count=1 AND ps.valid_size_count=1))
  AND EXISTS (SELECT 1 FROM v_validation_visible vv WHERE vv.version_id=av.version_id)
  AND NOT EXISTS (
    SELECT 1 FROM v_quarantine_blocking q
    WHERE (q.entity_type='artifact' AND q.entity_id=ca.catalog_artifact_id)
       OR (q.entity_type='publication' AND q.entity_id=cp.publication_id)
       OR (q.entity_type='version' AND q.entity_id=av.version_id)
       OR (q.entity_type='evidence' AND q.entity_id IN (
             SELECT evidence_id FROM publication_evidence WHERE version_id=av.version_id
             UNION SELECT evidence_id FROM validation_evidence WHERE version_id=av.version_id
             UNION SELECT evidence_id FROM source_origin_evidence WHERE version_id=av.version_id))
       OR (q.entity_type='product' AND q.entity_id=l.product_id)
       OR (q.entity_type='metadata' AND q.entity_id=ca.catalog_artifact_id));

CREATE VIEW v_catalog_downloadable AS
SELECT s.catalog_artifact_id, s.version_id, s.product_id
FROM v_catalog_searchable s
JOIN artifact_versions av ON av.version_id=s.version_id
JOIN blob_objects b
  ON b.blob_id=av.blob_id AND b.sha256=av.sha256 AND b.size_bytes=av.size_bytes
WHERE b.object_state='AVAILABLE'
  AND b.verified_sha256=av.sha256 AND b.verified_size_bytes=av.size_bytes;

-- Selection candidates: only trusted timestamp (ACK ack_at). Legacy-only records
-- have no trusted time and therefore cannot be auto-selected.
CREATE VIEW v_selection_candidates AS
SELECT cp.catalog_artifact_id, av.version_id, l.product_id,
       cp.published_at, cp.destination_id, cp.destination_message_id
FROM catalog_artifacts ca
JOIN catalog_publications cp
  ON cp.catalog_artifact_id=ca.catalog_artifact_id AND cp.publication_state='RECORDED'
JOIN artifact_versions av
  ON av.catalog_artifact_id=ca.catalog_artifact_id AND av.version_state='ACTIVE'
JOIN artifact_product_links l
  ON l.catalog_artifact_id=ca.catalog_artifact_id AND l.relation_type='PRIMARY'
WHERE cp.published_at_source='ACK_V24_ACK_AT' AND cp.published_at IS NOT NULL
  AND EXISTS (SELECT 1 FROM v_catalog_searchable s WHERE s.version_id=av.version_id);

-- Does not expose an invalid selection as SELECTED.
CREATE VIEW v_product_current_selection AS
SELECT s.product_id,
  CASE WHEN s.selected_version_id IS NOT NULL AND EXISTS (
         SELECT 1 FROM v_catalog_searchable cs
         WHERE cs.version_id=s.selected_version_id AND cs.product_id=s.product_id)
       THEN s.selected_version_id ELSE NULL END AS selected_version_id,
  CASE WHEN s.selected_version_id IS NOT NULL AND EXISTS (
         SELECT 1 FROM v_catalog_searchable cs
         WHERE cs.version_id=s.selected_version_id AND cs.product_id=s.product_id)
       THEN 'SELECTED' ELSE 'REVIEW_REQUIRED' END AS selection_state,
  s.policy_version
FROM product_current_selection s;

-- Delta membership is the half-open event range; replay is idempotent through
-- UNIQUE(entity_type, entity_id, entity_revision).
CREATE VIEW v_delta_batch_events AS
SELECT b.batch_id, e.event_seq, e.event_id
FROM catalog_delta_batches b
JOIN catalog_sync_events e ON e.event_seq>b.from_seq AND e.event_seq<=b.to_seq;

-- Serving state: ACTIVE batches protect their event range and are replayable;
-- EXPIRED batches keep their history/manifest but are no longer served.
CREATE VIEW v_delta_batch_serving AS
SELECT b.batch_id, b.base_snapshot_id, b.from_seq, b.to_seq, b.minimum_client_version,
  CASE WHEN r.batch_id IS NULL AND s.snapshot_state='READY'
       THEN 'ACTIVE' ELSE 'EXPIRED' END AS serving_state
FROM catalog_delta_batches b
JOIN catalog_snapshots s ON s.snapshot_id=b.base_snapshot_id
LEFT JOIN delta_batch_retirement r ON r.batch_id=b.batch_id;

-- ---------------------------------------------------------------- guards
-- F1: evidence kind <-> exactly one correctly typed mirror.
CREATE TRIGGER trg_ack_mirror_kind BEFORE INSERT ON evidence_ack_v24
BEGIN
  SELECT CASE WHEN (SELECT evidence_kind FROM publication_evidence WHERE evidence_id=NEW.evidence_id)<>'ACK_V24'
    THEN RAISE(ABORT,'ACK mirror requires ACK_V24 evidence') END;
  SELECT CASE WHEN EXISTS(SELECT 1 FROM evidence_legacy_upload WHERE evidence_id=NEW.evidence_id)
    THEN RAISE(ABORT,'dual evidence mirror not allowed') END;
END;
CREATE TRIGGER trg_legacy_mirror_kind BEFORE INSERT ON evidence_legacy_upload
BEGIN
  SELECT CASE WHEN (SELECT evidence_kind FROM publication_evidence WHERE evidence_id=NEW.evidence_id)<>'LEGACY_UPLOAD_PROOF'
    THEN RAISE(ABORT,'legacy mirror requires LEGACY_UPLOAD_PROOF evidence') END;
  SELECT CASE WHEN EXISTS(SELECT 1 FROM evidence_ack_v24 WHERE evidence_id=NEW.evidence_id)
    THEN RAISE(ABORT,'dual evidence mirror not allowed') END;
END;

-- F5: one atomic AFTER trigger rejects any reuse (implicit or explicit) and
-- advances the watermark in the same statement/transaction.
CREATE TRIGGER trg_sync_event_watermark AFTER INSERT ON catalog_sync_events
BEGIN
  SELECT CASE WHEN NEW.event_seq<=(SELECT high_watermark_seq FROM catalog_sync_state WHERE id=1)
    THEN RAISE(ABORT,'event sequence at or below high watermark') END;
  UPDATE catalog_sync_state SET high_watermark_seq=NEW.event_seq WHERE id=1;
END;
CREATE TRIGGER trg_sync_event_no_reuse BEFORE INSERT ON catalog_sync_events
WHEN NEW.event_seq>0 AND NEW.event_seq<=(SELECT pruned_through_seq FROM catalog_sync_state WHERE id=1)
BEGIN
  SELECT RAISE(ABORT,'event_seq at or below pruned watermark');
END;
CREATE TRIGGER trg_sync_event_immutable BEFORE UPDATE ON catalog_sync_events
BEGIN
  SELECT RAISE(ABORT,'sync events are immutable');
END;
CREATE TRIGGER trg_sync_event_no_delete_head BEFORE DELETE ON catalog_sync_events
WHEN OLD.event_seq>=(SELECT high_watermark_seq FROM catalog_sync_state WHERE id=1)
BEGIN
  SELECT RAISE(ABORT,'cannot delete the newest event; prune from the low end only');
END;
CREATE TRIGGER trg_sync_event_no_delete_sealed BEFORE DELETE ON catalog_sync_events
WHEN EXISTS(SELECT 1 FROM v_delta_batch_serving b WHERE b.serving_state='ACTIVE' AND OLD.event_seq>b.from_seq AND OLD.event_seq<=b.to_seq)
BEGIN
  SELECT RAISE(ABORT,'event belongs to a published delta batch');
END;
CREATE TRIGGER trg_sync_event_sealed_range BEFORE INSERT ON catalog_sync_events
WHEN NEW.event_seq>0 AND EXISTS(SELECT 1 FROM v_delta_batch_serving b WHERE b.serving_state='ACTIVE' AND NEW.event_seq>b.from_seq AND NEW.event_seq<=b.to_seq)
BEGIN
  SELECT RAISE(ABORT,'sequence range sealed by a published delta batch');
END;
CREATE TRIGGER trg_sync_state_monotonic BEFORE UPDATE ON catalog_sync_state
WHEN NEW.high_watermark_seq<OLD.high_watermark_seq OR NEW.pruned_through_seq<OLD.pruned_through_seq
BEGIN
  SELECT RAISE(ABORT,'sync watermark regression');
END;
-- F5-R2: the high watermark is never advanced independently of committed events.
CREATE TRIGGER trg_sync_state_high_integrity BEFORE UPDATE OF high_watermark_seq ON catalog_sync_state
WHEN NEW.high_watermark_seq<>OLD.high_watermark_seq
 AND NEW.high_watermark_seq<>(SELECT COALESCE(MAX(event_seq),0) FROM catalog_sync_events)
BEGIN
  SELECT RAISE(ABORT,'high watermark must equal MAX(event_seq)');
END;
-- F5-R1: prune is a prefix transaction. The marker is set first, only to an
-- existing event sequence, never past the oldest sealed delta range; then the
-- marked prefix may be deleted (in any order inside the prefix).
CREATE TRIGGER trg_sync_state_prune_intent BEFORE UPDATE OF pruned_through_seq ON catalog_sync_state
WHEN NEW.pruned_through_seq<>OLD.pruned_through_seq
 AND (EXISTS(SELECT 1 FROM v_delta_batch_serving v WHERE v.serving_state='ACTIVE' AND NEW.pruned_through_seq>v.from_seq)
      OR (NEW.pruned_through_seq<>0 AND NOT EXISTS(SELECT 1 FROM catalog_sync_events WHERE event_seq=NEW.pruned_through_seq)))
BEGIN
  SELECT RAISE(ABORT,'invalid prune intent');
END;
CREATE TRIGGER trg_sync_event_prune_prefix BEFORE DELETE ON catalog_sync_events
WHEN OLD.event_seq>(SELECT pruned_through_seq FROM catalog_sync_state WHERE id=1)
BEGIN
  SELECT RAISE(ABORT,'event outside the marked prune prefix');
END;

-- F6: delta batch must match its event range, snapshot watermark and retained window.
CREATE TRIGGER trg_delta_batch_valid BEFORE INSERT ON catalog_delta_batches
BEGIN
  SELECT CASE WHEN NEW.from_seq>=NEW.to_seq THEN RAISE(ABORT,'invalid delta range') END;
  SELECT CASE WHEN (SELECT snapshot_state FROM catalog_snapshots WHERE snapshot_id=NEW.base_snapshot_id)<>'READY'
    THEN RAISE(ABORT,'delta base snapshot must be READY') END;
  SELECT CASE WHEN NEW.to_seq>(SELECT data_watermark_seq FROM catalog_snapshots WHERE snapshot_id=NEW.base_snapshot_id)
    THEN RAISE(ABORT,'delta beyond snapshot watermark') END;
  SELECT CASE WHEN NEW.to_seq>(SELECT high_watermark_seq FROM catalog_sync_state WHERE id=1)
    THEN RAISE(ABORT,'delta beyond committed events') END;
  SELECT CASE WHEN NEW.from_seq<(SELECT pruned_through_seq FROM catalog_sync_state WHERE id=1)
    THEN RAISE(ABORT,'delta range pruned') END;
  SELECT CASE WHEN NEW.event_count<>(SELECT count(*) FROM catalog_sync_events WHERE event_seq>NEW.from_seq AND event_seq<=NEW.to_seq)
    THEN RAISE(ABORT,'event_count mismatch') END;
END;
CREATE TRIGGER trg_delta_batch_immutable_update BEFORE UPDATE ON catalog_delta_batches
BEGIN SELECT RAISE(ABORT,'published delta batch is immutable'); END;
CREATE TRIGGER trg_delta_batch_immutable_delete BEFORE DELETE ON catalog_delta_batches
BEGIN SELECT RAISE(ABORT,'published delta batch is immutable'); END;
-- A delta's minimum client version must be numerically >= its base snapshot's.
CREATE TRIGGER trg_delta_minimum_version BEFORE INSERT ON catalog_delta_batches
BEGIN
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM catalog_snapshots s
    WHERE s.snapshot_id=NEW.base_snapshot_id
      AND (s.minimum_client_version=NEW.minimum_client_version
           OR EXISTS(SELECT 1 FROM v_client_version_order o
                     WHERE o.lower_version=s.minimum_client_version
                       AND o.higher_version=NEW.minimum_client_version)))
  THEN RAISE(ABORT,'delta minimum below base snapshot minimum') END;
END;

-- F8: evidence is append-only. Publication evidence identity is immutable and
-- only its evidence_state / verified fields may transition; mirrors,
-- validation and source-origin evidence reject all UPDATE/DELETE.
CREATE TRIGGER trg_publication_evidence_no_delete BEFORE DELETE ON publication_evidence
BEGIN SELECT RAISE(ABORT,'append-only evidence'); END;
CREATE TRIGGER trg_publication_evidence_identity BEFORE UPDATE ON publication_evidence
WHEN NEW.evidence_id<>OLD.evidence_id OR NEW.version_id<>OLD.version_id OR NEW.publication_id<>OLD.publication_id
  OR NEW.evidence_kind<>OLD.evidence_kind OR NEW.source_ref<>OLD.source_ref OR NEW.created_at<>OLD.created_at
  OR NEW.observed_destination_id IS NOT OLD.observed_destination_id
  OR NEW.observed_message_id IS NOT OLD.observed_message_id
  OR NEW.observed_part_key IS NOT OLD.observed_part_key
BEGIN SELECT RAISE(ABORT,'publication evidence identity is immutable'); END;
CREATE TRIGGER trg_publication_evidence_oneway BEFORE UPDATE ON publication_evidence
WHEN OLD.evidence_state<>'UNVERIFIED' OR NEW.evidence_state NOT IN ('VERIFIED','INCOMPLETE','CONFLICT')
BEGIN SELECT RAISE(ABORT,'evidence transition must be UNVERIFIED -> VERIFIED|INCOMPLETE|CONFLICT'); END;
CREATE TRIGGER trg_publication_evidence_terminal BEFORE UPDATE ON publication_evidence
WHEN OLD.evidence_state<>'UNVERIFIED'
BEGIN SELECT RAISE(ABORT,'terminal evidence is immutable; create a new evidence row'); END;
CREATE TRIGGER trg_ack_mirror_no_update BEFORE UPDATE ON evidence_ack_v24
BEGIN SELECT RAISE(ABORT,'append-only evidence'); END;
CREATE TRIGGER trg_ack_mirror_no_delete BEFORE DELETE ON evidence_ack_v24
BEGIN SELECT RAISE(ABORT,'append-only evidence'); END;
CREATE TRIGGER trg_legacy_mirror_no_update BEFORE UPDATE ON evidence_legacy_upload
BEGIN SELECT RAISE(ABORT,'append-only evidence'); END;
CREATE TRIGGER trg_legacy_mirror_no_delete BEFORE DELETE ON evidence_legacy_upload
BEGIN SELECT RAISE(ABORT,'append-only evidence'); END;
CREATE TRIGGER trg_validation_no_update BEFORE UPDATE ON validation_evidence
BEGIN SELECT RAISE(ABORT,'append-only evidence'); END;
CREATE TRIGGER trg_validation_no_delete BEFORE DELETE ON validation_evidence
BEGIN SELECT RAISE(ABORT,'append-only evidence'); END;
CREATE TRIGGER trg_source_origin_no_update BEFORE UPDATE ON source_origin_evidence
BEGIN SELECT RAISE(ABORT,'append-only evidence'); END;
CREATE TRIGGER trg_source_origin_no_delete BEFORE DELETE ON source_origin_evidence
BEGIN SELECT RAISE(ABORT,'append-only evidence'); END;

-- F6-R1: a snapshot may become READY only at or below the committed event
-- high watermark, so published deltas can never reference uncommitted events.
CREATE TRIGGER trg_snapshot_watermark_insert BEFORE INSERT ON catalog_snapshots
WHEN NEW.snapshot_state='READY' AND NEW.data_watermark_seq>(SELECT high_watermark_seq FROM catalog_sync_state WHERE id=1)
BEGIN SELECT RAISE(ABORT,'snapshot watermark beyond committed events'); END;
CREATE TRIGGER trg_snapshot_watermark_update BEFORE UPDATE ON catalog_snapshots
WHEN NEW.snapshot_state='READY' AND NEW.data_watermark_seq>(SELECT high_watermark_seq FROM catalog_sync_state WHERE id=1)
BEGIN SELECT RAISE(ABORT,'snapshot watermark beyond committed events'); END;
-- Retiring a snapshot requires a covering READY replacement: numerically
-- lower-or-equal minimum client version, the same immutable schema cohort
-- (schema_version identifies one frozen cohort), and a watermark at least as
-- high. SQLite prototype only; D1 semantics remain unverified.
CREATE TRIGGER trg_snapshot_retire_requires_replacement BEFORE UPDATE OF snapshot_state ON catalog_snapshots
WHEN NEW.snapshot_state='RETIRED' AND OLD.snapshot_state<>'RETIRED'
 AND NOT EXISTS(SELECT 1 FROM catalog_snapshots n
      WHERE n.snapshot_id<>NEW.snapshot_id AND n.snapshot_state='READY'
        AND n.data_watermark_seq>=NEW.data_watermark_seq
        AND n.schema_version=NEW.schema_version
        AND (n.minimum_client_version=NEW.minimum_client_version
             OR EXISTS(SELECT 1 FROM v_client_version_order o
                       WHERE o.lower_version=n.minimum_client_version
                         AND o.higher_version=NEW.minimum_client_version)))
BEGIN SELECT RAISE(ABORT,'snapshot retirement requires a covering READY snapshot'); END;
-- Snapshot state machine: BUILDING -> READY|FAILED; READY -> RETIRED only.
-- READY can never go directly to FAILED (that would disable delta protection),
-- and RETIRED/FAILED are terminal.
CREATE TRIGGER trg_snapshot_state_transition BEFORE UPDATE OF snapshot_state ON catalog_snapshots
WHEN NEW.snapshot_state<>OLD.snapshot_state AND NOT (
  (OLD.snapshot_state='BUILDING' AND NEW.snapshot_state IN ('READY','FAILED'))
  OR (OLD.snapshot_state='READY' AND NEW.snapshot_state='RETIRED'))
BEGIN SELECT RAISE(ABORT,'invalid snapshot state transition'); END;
-- Once READY or terminal, manifest identity, watermark and immutable fields cannot change.
CREATE TRIGGER trg_snapshot_immutable_after_ready BEFORE UPDATE ON catalog_snapshots
WHEN OLD.snapshot_state IN ('READY','RETIRED','FAILED') AND (
  NEW.snapshot_id<>OLD.snapshot_id OR NEW.schema_version<>OLD.schema_version
  OR NEW.generated_at<>OLD.generated_at OR NEW.record_count<>OLD.record_count
  OR NEW.previous_snapshot_id IS NOT OLD.previous_snapshot_id
  OR NEW.data_watermark_seq<>OLD.data_watermark_seq OR NEW.total_bytes<>OLD.total_bytes
  OR NEW.manifest_sha256<>OLD.manifest_sha256
  OR NEW.minimum_client_version<>OLD.minimum_client_version)
BEGIN SELECT RAISE(ABORT,'snapshot is immutable after READY'); END;
-- INSERT bypass is closed: a snapshot is always created BUILDING.
CREATE TRIGGER trg_snapshot_insert_building BEFORE INSERT ON catalog_snapshots
WHEN NEW.snapshot_state<>'BUILDING'
BEGIN SELECT RAISE(ABORT,'snapshot must be inserted as BUILDING'); END;
-- BUILDING -> READY requires manifest totals to equal shard totals in every case.
-- An empty snapshot is allowed only when both manifest values are zero.
CREATE TRIGGER trg_snapshot_ready_requires_shard_totals BEFORE UPDATE ON catalog_snapshots
WHEN NEW.snapshot_state='READY' AND OLD.snapshot_state='BUILDING'
 AND (COALESCE((SELECT SUM(size_bytes) FROM catalog_snapshot_shards WHERE snapshot_id=NEW.snapshot_id),0)<>NEW.total_bytes
   OR COALESCE((SELECT SUM(row_count) FROM catalog_snapshot_shards WHERE snapshot_id=NEW.snapshot_id),0)<>NEW.record_count)
BEGIN SELECT RAISE(ABORT,'snapshot shard totals do not match manifest'); END;
-- Shard rows are mutable only while their parent snapshot is BUILDING.
CREATE TRIGGER trg_shard_insert_building BEFORE INSERT ON catalog_snapshot_shards
WHEN (SELECT snapshot_state FROM catalog_snapshots WHERE snapshot_id=NEW.snapshot_id)<>'BUILDING'
BEGIN SELECT RAISE(ABORT,'shards are mutable only while the snapshot is BUILDING'); END;
CREATE TRIGGER trg_shard_update_building BEFORE UPDATE ON catalog_snapshot_shards
WHEN (SELECT snapshot_state FROM catalog_snapshots WHERE snapshot_id=OLD.snapshot_id)<>'BUILDING'
  OR (SELECT snapshot_state FROM catalog_snapshots WHERE snapshot_id=NEW.snapshot_id)<>'BUILDING'
BEGIN SELECT RAISE(ABORT,'shards are mutable only while both snapshots are BUILDING'); END;
CREATE TRIGGER trg_shard_delete_building BEFORE DELETE ON catalog_snapshot_shards
WHEN (SELECT snapshot_state FROM catalog_snapshots WHERE snapshot_id=OLD.snapshot_id)<>'BUILDING'
BEGIN SELECT RAISE(ABORT,'shards are mutable only while the snapshot is BUILDING'); END;

-- Delta retention: append-only retirement records. A batch is eligible only when
-- a DIFFERENT READY snapshot covers the delta's own schema cohort, with a
-- numerically lower-or-equal minimum version and a watermark >= to_seq. A
-- RETIRED base snapshot alone never authorizes retirement.
CREATE TRIGGER trg_delta_retirement_immutable BEFORE UPDATE ON delta_batch_retirement
BEGIN SELECT RAISE(ABORT,'delta retirement is append-only'); END;
CREATE TRIGGER trg_delta_retirement_no_delete BEFORE DELETE ON delta_batch_retirement
BEGIN SELECT RAISE(ABORT,'delta retirement is append-only'); END;
CREATE TRIGGER trg_delta_retirement_eligible BEFORE INSERT ON delta_batch_retirement
BEGIN
  SELECT CASE WHEN NOT EXISTS (
    SELECT 1 FROM catalog_delta_batches b
    WHERE b.batch_id=NEW.batch_id
      AND EXISTS(SELECT 1 FROM catalog_snapshots n
           WHERE n.snapshot_id<>b.base_snapshot_id AND n.snapshot_state='READY'
             AND n.data_watermark_seq>=b.to_seq
             AND n.schema_version=b.schema_version
             AND (n.minimum_client_version=b.minimum_client_version
                  OR EXISTS(SELECT 1 FROM v_client_version_order o
                            WHERE o.lower_version=n.minimum_client_version
                              AND o.higher_version=b.minimum_client_version))))
  THEN RAISE(ABORT,'delta batch is not eligible for retirement') END;
END;
