-- OUMIJIA EDZ Library v2 — D1 schema candidate v0.2
-- STATUS: PROPOSED. NOT DEPLOYED. NOT A production migration.
-- Aligned to the Backend Agent's v1.1 review summary.
-- filename_key_v1 is computed by ingestion as NFC + lower().

CREATE TABLE IF NOT EXISTS manufacturers (
  manufacturer_id TEXT PRIMARY KEY,
  canonical_name TEXT NOT NULL,
  normalized_name TEXT NOT NULL UNIQUE,
  created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS product_groups (
  product_group_id TEXT PRIMARY KEY,
  parent_group_id TEXT REFERENCES product_groups(product_group_id),
  group_code TEXT,
  canonical_name TEXT NOT NULL,
  UNIQUE(parent_group_id, group_code, canonical_name)
);

CREATE TABLE IF NOT EXISTS products (
  product_id TEXT PRIMARY KEY,
  manufacturer_id TEXT REFERENCES manufacturers(manufacturer_id),
  manufacturer_part_number TEXT,
  mpn_normalized TEXT,
  product_group_id TEXT REFERENCES product_groups(product_group_id),
  canonical_name TEXT,
  description TEXT,
  ean TEXT,
  identity_status TEXT NOT NULL DEFAULT 'UNRESOLVED'
    CHECK(identity_status IN ('UNRESOLVED','MATCHED','REVIEW_REQUIRED','MERGED')),
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_products_mpn ON products(mpn_normalized);
CREATE INDEX IF NOT EXISTS idx_products_manufacturer_mpn
  ON products(manufacturer_id, mpn_normalized);
CREATE INDEX IF NOT EXISTS idx_products_group ON products(product_group_id);
CREATE INDEX IF NOT EXISTS idx_products_ean ON products(ean);

CREATE TABLE IF NOT EXISTS catalog_artifacts (
  catalog_artifact_id TEXT PRIMARY KEY,
  artifact_type TEXT NOT NULL DEFAULT 'EDZ' CHECK(artifact_type = 'EDZ'),
  lifecycle_state TEXT NOT NULL DEFAULT 'ACTIVE'
    CHECK(lifecycle_state IN ('ACTIVE','QUARANTINED','WITHDRAWN','SUPERSEDED')),
  source_system TEXT NOT NULL DEFAULT 'TELEGRAM_PRIVATE',
  filename_original TEXT NOT NULL,
  filename_key_v1 TEXT NOT NULL,
  is_searchable INTEGER NOT NULL DEFAULT 0 CHECK(is_searchable IN (0,1)),
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_artifacts_filename_key_v1
  ON catalog_artifacts(filename_key_v1);
CREATE INDEX IF NOT EXISTS idx_artifacts_searchable_filename
  ON catalog_artifacts(is_searchable, filename_key_v1);
CREATE INDEX IF NOT EXISTS idx_artifacts_lifecycle
  ON catalog_artifacts(lifecycle_state);

CREATE TABLE IF NOT EXISTS artifact_product_links (
  catalog_artifact_id TEXT NOT NULL
    REFERENCES catalog_artifacts(catalog_artifact_id),
  product_id TEXT NOT NULL REFERENCES products(product_id),
  relation_type TEXT NOT NULL DEFAULT 'CONTAINS'
    CHECK(relation_type IN ('CONTAINS','PRIMARY','RELATED')),
  confidence REAL CHECK(confidence IS NULL OR (confidence >= 0 AND confidence <= 1)),
  PRIMARY KEY(catalog_artifact_id, product_id, relation_type)
);
CREATE INDEX IF NOT EXISTS idx_artifact_product_links_product
  ON artifact_product_links(product_id);

CREATE TABLE IF NOT EXISTS blob_objects (
  blob_id TEXT PRIMARY KEY,
  sha256 TEXT NOT NULL UNIQUE CHECK(length(sha256) = 64),
  size_bytes INTEGER NOT NULL CHECK(size_bytes >= 0),
  storage_provider TEXT NOT NULL DEFAULT 'R2' CHECK(storage_provider = 'R2'),
  bucket_name TEXT NOT NULL,
  object_key TEXT NOT NULL UNIQUE,
  object_state TEXT NOT NULL DEFAULT 'ABSENT'
    CHECK(object_state IN ('ABSENT','UPLOAD_PENDING','AVAILABLE','VERIFY_FAILED','DELETE_PENDING')),
  verified_at TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE(blob_id, sha256)
);
CREATE INDEX IF NOT EXISTS idx_blob_objects_state
  ON blob_objects(object_state);

CREATE TABLE IF NOT EXISTS artifact_versions (
  version_id TEXT PRIMARY KEY,
  catalog_artifact_id TEXT NOT NULL
    REFERENCES catalog_artifacts(catalog_artifact_id),
  version_label TEXT,
  blob_id TEXT NOT NULL,
  sha256 TEXT NOT NULL CHECK(length(sha256) = 64),
  version_state TEXT NOT NULL DEFAULT 'ACTIVE'
    CHECK(version_state IN ('ACTIVE','SUPERSEDED','WITHDRAWN','QUARANTINED')),
  is_current INTEGER NOT NULL DEFAULT 1 CHECK(is_current IN (0,1)),
  is_searchable INTEGER NOT NULL DEFAULT 0 CHECK(is_searchable IN (0,1)),
  is_downloadable INTEGER NOT NULL DEFAULT 0 CHECK(is_downloadable IN (0,1)),
  created_at TEXT NOT NULL,
  UNIQUE(catalog_artifact_id, blob_id),
  UNIQUE(version_id, sha256),
  FOREIGN KEY(blob_id, sha256) REFERENCES blob_objects(blob_id, sha256)
);
CREATE INDEX IF NOT EXISTS idx_versions_artifact_current
  ON artifact_versions(catalog_artifact_id, is_current);
CREATE INDEX IF NOT EXISTS idx_versions_downloadable
  ON artifact_versions(is_downloadable, version_state);
CREATE INDEX IF NOT EXISTS idx_versions_sha256
  ON artifact_versions(sha256);

-- Publication/source evidence is NOT technical validation evidence.
-- SOURCE_INVENTORY alone never establishes downloadability.
CREATE TABLE IF NOT EXISTS publication_evidence (
  publication_evidence_id TEXT PRIMARY KEY,
  version_id TEXT NOT NULL REFERENCES artifact_versions(version_id),
  evidence_kind TEXT NOT NULL
    CHECK(evidence_kind IN (
      'LEGACY_UPLOAD_PROOF','ACK_V24','SOURCE_INVENTORY','MANUAL_IMPORT'
    )),
  source_ref TEXT,
  verified_sha256 TEXT CHECK(verified_sha256 IS NULL OR length(verified_sha256) = 64),
  verified_size_bytes INTEGER CHECK(verified_size_bytes IS NULL OR verified_size_bytes >= 0),
  destination_ref TEXT,
  evidence_state TEXT NOT NULL DEFAULT 'UNVERIFIED'
    CHECK(evidence_state IN ('UNVERIFIED','VERIFIED','INCOMPLETE','CONFLICT')),
  verified_at TEXT,
  details_json TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pub_evidence_version
  ON publication_evidence(version_id, evidence_kind, evidence_state);
CREATE INDEX IF NOT EXISTS idx_pub_evidence_hash
  ON publication_evidence(verified_sha256);

-- Immutable publication identity. Never reuse Telegram publish.part_key as this ID.
CREATE TABLE IF NOT EXISTS catalog_publications (
  publication_id TEXT PRIMARY KEY,
  version_id TEXT NOT NULL REFERENCES artifact_versions(version_id),
  publication_evidence_id TEXT REFERENCES publication_evidence(publication_evidence_id),
  destination_ref TEXT,
  publication_state TEXT NOT NULL
    CHECK(publication_state IN ('RECORDED','RECONCILE_REQUIRED','WITHDRAWN')),
  published_at TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_catalog_publications_version
  ON catalog_publications(version_id, published_at);

CREATE TABLE IF NOT EXISTS artifact_metadata (
  catalog_artifact_id TEXT PRIMARY KEY
    REFERENCES catalog_artifacts(catalog_artifact_id),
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
  raw_metadata_json TEXT,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_artifact_metadata_manufacturer
  ON artifact_metadata(manufacturer_id);
CREATE INDEX IF NOT EXISTS idx_artifact_metadata_group
  ON artifact_metadata(product_group_id);
CREATE INDEX IF NOT EXISTS idx_artifact_metadata_ean
  ON artifact_metadata(ean);

-- Validation evidence is bound to the exact version SHA-256.
-- ACK_V24 / LEGACY_UPLOAD_PROOF belong to publication_evidence, never here.
CREATE TABLE IF NOT EXISTS validation_evidence (
  evidence_id TEXT PRIMARY KEY,
  version_id TEXT NOT NULL,
  sha256 TEXT NOT NULL CHECK(length(sha256) = 64),
  validation_level TEXT NOT NULL
    CHECK(validation_level IN (
      'SOURCE_ORIGINAL','GENERATED_UNVERIFIED','STRUCTURAL_ONLY','EPLAN_APPROVED'
    )),
  result TEXT NOT NULL CHECK(result IN ('PASS','FAIL','INCONCLUSIVE')),
  evidence_type TEXT NOT NULL,
  tool_name TEXT,
  tool_version TEXT,
  evidence_uri TEXT,
  operator_or_system TEXT,
  details_json TEXT,
  validated_at TEXT NOT NULL,
  FOREIGN KEY(version_id, sha256)
    REFERENCES artifact_versions(version_id, sha256),
  CHECK(validation_level != 'EPLAN_APPROVED' OR (
    result = 'PASS'
    AND evidence_uri IS NOT NULL
    AND tool_name IS NOT NULL
    AND tool_version IS NOT NULL
    AND operator_or_system IS NOT NULL
  ))
);
CREATE INDEX IF NOT EXISTS idx_validation_version
  ON validation_evidence(version_id, validated_at);
CREATE INDEX IF NOT EXISTS idx_validation_level
  ON validation_evidence(validation_level, result);

-- Private operator-side source locator. Do not expose chat/message IDs to client DTOs.
CREATE TABLE IF NOT EXISTS source_locations (
  source_location_id TEXT PRIMARY KEY,
  version_id TEXT NOT NULL REFERENCES artifact_versions(version_id),
  source_kind TEXT NOT NULL DEFAULT 'TELEGRAM',
  source_chat_ref TEXT,
  source_message_ref TEXT,
  source_file_ref TEXT,
  availability_state TEXT NOT NULL DEFAULT 'UNKNOWN'
    CHECK(availability_state IN ('AVAILABLE','MISSING','ACCESS_DENIED','UNKNOWN')),
  checked_at TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_source_locations_version
  ON source_locations(version_id, availability_state);

CREATE TABLE IF NOT EXISTS catalog_quarantine (
  quarantine_id TEXT PRIMARY KEY,
  entity_type TEXT NOT NULL,
  entity_id TEXT NOT NULL,
  reason_code TEXT NOT NULL,
  reason_detail TEXT,
  evidence_ref TEXT,
  created_at TEXT NOT NULL,
  resolved_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_quarantine_entity
  ON catalog_quarantine(entity_type, entity_id);
CREATE INDEX IF NOT EXISTS idx_quarantine_reason
  ON catalog_quarantine(reason_code, resolved_at);

-- Internal monotonic D1 sequence; API cursor remains opaque to clients.
CREATE TABLE IF NOT EXISTS catalog_sync_events (
  seq INTEGER PRIMARY KEY AUTOINCREMENT,
  event_id TEXT NOT NULL UNIQUE,
  entity_type TEXT NOT NULL,
  entity_id TEXT NOT NULL,
  entity_revision INTEGER NOT NULL,
  operation TEXT NOT NULL CHECK(operation IN ('UPSERT','WITHDRAW')),
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sync_events_entity
  ON catalog_sync_events(entity_type, entity_id, seq);

CREATE TABLE IF NOT EXISTS catalog_snapshots (
  snapshot_id TEXT PRIMARY KEY,
  schema_version TEXT NOT NULL,
  generated_at TEXT NOT NULL,
  total_rows INTEGER NOT NULL CHECK(total_rows >= 0),
  total_bytes INTEGER NOT NULL CHECK(total_bytes >= 0),
  manifest_sha256 TEXT NOT NULL CHECK(length(manifest_sha256) = 64),
  snapshot_state TEXT NOT NULL CHECK(snapshot_state IN ('BUILDING','READY','RETIRED','FAILED'))
);
CREATE TABLE IF NOT EXISTS catalog_snapshot_shards (
  snapshot_id TEXT NOT NULL REFERENCES catalog_snapshots(snapshot_id),
  shard_number INTEGER NOT NULL CHECK(shard_number >= 0),
  object_key TEXT NOT NULL,
  sha256 TEXT NOT NULL CHECK(length(sha256) = 64),
  size_bytes INTEGER NOT NULL CHECK(size_bytes >= 0),
  row_count INTEGER NOT NULL CHECK(row_count >= 0),
  PRIMARY KEY(snapshot_id, shard_number)
);
