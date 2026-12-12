-- OUMIJIA EDZ Library v2 - D1 catalog schema candidate v0.3
-- STATUS: PROPOSED ONLY. NOT DEPLOYED. NOT A FINAL MIGRATION.
-- Companion to D1_TECHNICAL_DESIGN_v0.3.1.md and API_DTO_CONTRACT_v0.3.md.
-- Requires disposable-D1 verification before acceptance (partial indexes, CHECK,
-- composite FKs, view plans, batch semantics). No Cloudflare resource is created.
-- Privacy: destination/message/source IDs stay in private tables only.

PRAGMA foreign_keys = ON;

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
-- One artifact = one immutable published EDZ output for one exact part_key
-- = one Telegram destination message (private tuple in catalog_publications).
CREATE TABLE catalog_artifacts (
  catalog_artifact_id TEXT PRIMARY KEY,          -- opaque public UUID
  artifact_type TEXT NOT NULL DEFAULT 'EDZ' CHECK(artifact_type='EDZ'),
  filename_original TEXT NOT NULL,
  filename_key_v1 TEXT NOT NULL,                 -- NFC + lower(), frozen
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
  published_at_source TEXT CHECK(published_at_source IN ('ACK_V24_ACK_AT','OPERATOR_RECORDED','NONE')),
  archived_by TEXT, archived_at TEXT, archive_reason TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE(destination_id, destination_message_id),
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
  FOREIGN KEY(blob_id, sha256, size_bytes) REFERENCES blob_objects(blob_id, sha256, size_bytes)
);
CREATE UNIQUE INDEX idx_versions_one_active ON artifact_versions(catalog_artifact_id)
  WHERE version_state='ACTIVE';                  -- requires D1 partial-index verification
CREATE INDEX idx_versions_sha ON artifact_versions(sha256);
CREATE INDEX idx_versions_state ON artifact_versions(version_state);

-- ---------------------------------------------------------------- evidence
CREATE TABLE publication_evidence (
  evidence_id TEXT PRIMARY KEY,
  version_id TEXT NOT NULL REFERENCES artifact_versions(version_id),
  evidence_kind TEXT NOT NULL CHECK(evidence_kind IN ('LEGACY_UPLOAD_PROOF','ACK_V24')),
  evidence_state TEXT NOT NULL DEFAULT 'UNVERIFIED'
    CHECK(evidence_state IN ('UNVERIFIED','VERIFIED','INCOMPLETE','CONFLICT')),
  observed_destination_id INTEGER,
  observed_message_id INTEGER CHECK(observed_message_id IS NULL OR observed_message_id>0),
  observed_part_key TEXT,
  verified_sha256 TEXT CHECK(verified_sha256 IS NULL OR (length(verified_sha256)=64 AND verified_sha256 NOT GLOB '*[^0-9a-f]*')),
  verified_size_bytes INTEGER CHECK(verified_size_bytes IS NULL OR verified_size_bytes>0),
  source_ref TEXT NOT NULL,
  verified_at TEXT,
  created_at TEXT NOT NULL,
  CHECK(evidence_state<>'VERIFIED' OR (observed_destination_id IS NOT NULL AND observed_message_id IS NOT NULL
        AND observed_part_key IS NOT NULL AND verified_sha256 IS NOT NULL AND verified_size_bytes IS NOT NULL)),
  FOREIGN KEY(version_id, verified_sha256) REFERENCES artifact_versions(version_id, sha256)
);
CREATE INDEX idx_pub_evidence_version ON publication_evidence(version_id, evidence_kind, evidence_state);
CREATE INDEX idx_pub_evidence_hash ON publication_evidence(verified_sha256);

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
  CHECK(target_state<>'RETIRED' OR retired_at IS NOT NULL)
);

CREATE TABLE validation_evidence (
  evidence_id TEXT PRIMARY KEY,
  version_id TEXT NOT NULL,
  sha256 TEXT NOT NULL CHECK(length(sha256)=64 AND sha256 NOT GLOB '*[^0-9a-f]*'),
  validation_type TEXT NOT NULL CHECK(validation_type IN ('STRUCTURAL','EPLAN_IMPORT')),
  validation_level TEXT NOT NULL
    CHECK(validation_level IN ('SOURCE_ORIGINAL','GENERATED_UNVERIFIED','STRUCTURAL_ONLY','EPLAN_APPROVED')),
  result TEXT NOT NULL CHECK(result IN ('PASS','FAIL','INCONCLUSIVE')),
  validator_name TEXT NOT NULL,
  validator_version TEXT NOT NULL,
  environment TEXT,
  evidence_ref TEXT,
  performed_by TEXT NOT NULL,
  eplan_target_id TEXT REFERENCES eplan_supported_targets(target_id),
  validated_at TEXT NOT NULL,
  FOREIGN KEY(version_id, sha256) REFERENCES artifact_versions(version_id, sha256),
  CHECK(validation_level<>'EPLAN_APPROVED' OR (validation_type='EPLAN_IMPORT' AND result='PASS' AND eplan_target_id IS NOT NULL AND evidence_ref IS NOT NULL)),
  CHECK(validation_level<>'STRUCTURAL_ONLY' OR (validation_type='STRUCTURAL' AND result='PASS' AND evidence_ref IS NOT NULL))
);
CREATE INDEX idx_validation_version ON validation_evidence(version_id, validation_type, validated_at);
CREATE INDEX idx_validation_level ON validation_evidence(validation_level, result);

CREATE TABLE validation_label_policy (
  validation_level TEXT PRIMARY KEY
    CHECK(validation_level IN ('SOURCE_ORIGINAL','STRUCTURAL_ONLY','EPLAN_APPROVED')),
  customer_label TEXT NOT NULL,
  policy_version INTEGER NOT NULL CHECK(policy_version>0),
  approved_by TEXT NOT NULL,
  approved_at TEXT NOT NULL,
  active INTEGER NOT NULL DEFAULT 0 CHECK(active IN (0,1))
);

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
  action_type TEXT NOT NULL CHECK(action_type IN ('QUARANTINE','RESOLVE','WITHDRAW','UNPROVEN_ARCHIVE','RELABEL_POLICY','EPLAN_TARGET_CHANGE','SELECTION_REVIEW')),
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
  event_seq INTEGER PRIMARY KEY,                -- rowid alias; no AUTOINCREMENT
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

CREATE TABLE catalog_snapshots (
  snapshot_id TEXT PRIMARY KEY,
  schema_version INTEGER NOT NULL,
  generated_at TEXT NOT NULL,
  record_count INTEGER NOT NULL CHECK(record_count>=0),
  previous_snapshot_id TEXT REFERENCES catalog_snapshots(snapshot_id),
  data_watermark_seq INTEGER NOT NULL,
  total_bytes INTEGER NOT NULL CHECK(total_bytes>=0),
  manifest_sha256 TEXT NOT NULL CHECK(length(manifest_sha256)=64),
  minimum_client_version INTEGER NOT NULL,
  snapshot_state TEXT NOT NULL CHECK(snapshot_state IN ('BUILDING','READY','RETIRED','FAILED'))
);

CREATE TABLE catalog_snapshot_shards (
  snapshot_id TEXT NOT NULL REFERENCES catalog_snapshots(snapshot_id),
  shard_number INTEGER NOT NULL CHECK(shard_number>=0),
  object_key TEXT NOT NULL,
  sha256 TEXT NOT NULL CHECK(length(sha256)=64),
  size_bytes INTEGER NOT NULL CHECK(size_bytes>=0),
  row_count INTEGER NOT NULL CHECK(row_count>=0),
  PRIMARY KEY(snapshot_id, shard_number)
);

CREATE TABLE catalog_delta_batches (
  batch_id TEXT PRIMARY KEY,
  base_snapshot_id TEXT NOT NULL REFERENCES catalog_snapshots(snapshot_id),
  from_seq INTEGER NOT NULL,
  to_seq INTEGER NOT NULL,
  schema_version INTEGER NOT NULL,
  minimum_client_version INTEGER NOT NULL,
  event_count INTEGER NOT NULL CHECK(event_count>=0),
  total_bytes INTEGER NOT NULL CHECK(total_bytes>=0),
  manifest_sha256 TEXT NOT NULL CHECK(length(manifest_sha256)=64),
  created_at TEXT NOT NULL,
  CHECK(from_seq<to_seq)
);

-- ---------------------------------------------------------------- views
CREATE VIEW v_publication_proof_status AS
SELECT version_id,
  COALESCE(MAX(CASE WHEN evidence_state='VERIFIED' THEN 1 ELSE 0 END),0) AS has_verified,
  COALESCE(MAX(CASE WHEN evidence_state IN ('INCOMPLETE','CONFLICT') THEN 1 ELSE 0 END),0) AS has_bad,
  COUNT(DISTINCT CASE WHEN evidence_state='VERIFIED' THEN verified_sha256 END) AS verified_sha_count,
  COUNT(DISTINCT CASE WHEN evidence_state='VERIFIED' THEN verified_size_bytes END) AS verified_size_count,
  COUNT(DISTINCT CASE WHEN evidence_state='VERIFIED' THEN evidence_kind END) AS verified_kind_count
FROM publication_evidence
GROUP BY version_id;

CREATE VIEW v_latest_validation AS
SELECT e.* FROM validation_evidence e
WHERE NOT EXISTS (
  SELECT 1 FROM validation_evidence x
  WHERE x.version_id=e.version_id AND x.validation_type=e.validation_type
    AND (x.validated_at>e.validated_at OR (x.validated_at=e.validated_at AND x.evidence_id>e.evidence_id))
);

CREATE VIEW v_validation_visible AS
SELECT l.version_id, l.validation_level, l.validation_type
FROM v_latest_validation l
LEFT JOIN validation_label_policy lp
  ON lp.validation_level=l.validation_level AND lp.active=1
LEFT JOIN eplan_supported_targets t
  ON t.target_id=l.eplan_target_id AND t.target_state='ACTIVE'
WHERE l.result='PASS' AND (
  l.validation_level='SOURCE_ORIGINAL'
  OR (l.validation_level='STRUCTURAL_ONLY' AND l.validation_type='STRUCTURAL' AND lp.validation_level IS NOT NULL)
  OR (l.validation_level='EPLAN_APPROVED' AND l.validation_type='EPLAN_IMPORT' AND t.target_id IS NOT NULL)
);

CREATE VIEW v_blocking_quarantine AS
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
  AND ps.has_verified=1 AND ps.has_bad=0
  AND (ps.verified_kind_count<2 OR (ps.verified_sha_count=1 AND ps.verified_size_count=1))
  AND EXISTS (SELECT 1 FROM v_validation_visible vv WHERE vv.version_id=av.version_id)
  AND NOT EXISTS (
    SELECT 1 FROM v_blocking_quarantine q
    WHERE (q.entity_type='artifact' AND q.entity_id=ca.catalog_artifact_id)
       OR (q.entity_type='publication' AND q.entity_id=cp.publication_id)
       OR (q.entity_type='version' AND q.entity_id=av.version_id));

CREATE VIEW v_catalog_downloadable AS
SELECT s.catalog_artifact_id, s.version_id, s.product_id
FROM v_catalog_searchable s
JOIN artifact_versions av ON av.version_id=s.version_id
JOIN blob_objects b
  ON b.blob_id=av.blob_id AND b.sha256=av.sha256 AND b.size_bytes=av.size_bytes
WHERE b.object_state='AVAILABLE'
  AND b.verified_sha256=av.sha256 AND b.verified_size_bytes=av.size_bytes;

CREATE VIEW v_product_current_selection AS
SELECT p.product_id, s.selected_version_id, s.selection_state, s.policy_version
FROM products p LEFT JOIN product_current_selection s ON s.product_id=p.product_id;
