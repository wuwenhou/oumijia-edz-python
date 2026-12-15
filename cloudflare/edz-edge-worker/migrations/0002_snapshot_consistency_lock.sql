-- M3 additive migration: snapshot consistency write barrier.
-- A single fenced lease freezes all customer-visible catalogue mutations while
-- the external SQLite snapshot builder exports bounded pages and uploads shards.
CREATE TABLE IF NOT EXISTS catalog_snapshot_build_fence (
  id INTEGER PRIMARY KEY CHECK(id = 1),
  last_fence_token INTEGER NOT NULL DEFAULT 0 CHECK(last_fence_token >= 0),
  updated_at TEXT NOT NULL
);
INSERT OR IGNORE INTO catalog_snapshot_build_fence(id, last_fence_token, updated_at)
VALUES (1, 0, '1970-01-01T00:00:00.000Z');
CREATE TABLE IF NOT EXISTS catalog_snapshot_build_lock (
  id INTEGER PRIMARY KEY CHECK(id = 1),
  build_id TEXT NOT NULL UNIQUE,
  lease_owner TEXT NOT NULL,
  fence_token INTEGER NOT NULL CHECK(fence_token > 0),
  snapshot_watermark_seq INTEGER NOT NULL CHECK(snapshot_watermark_seq >= 0),
  acquired_at TEXT NOT NULL,
  expires_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_snapshot_build_lock_expiry
  ON catalog_snapshot_build_lock(expires_at);

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_client_versions_insert
BEFORE INSERT ON client_versions
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_client_versions_update
BEFORE UPDATE ON client_versions
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_client_versions_delete
BEFORE DELETE ON client_versions
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_catalog_schema_cohorts_insert
BEFORE INSERT ON catalog_schema_cohorts
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_catalog_schema_cohorts_update
BEFORE UPDATE ON catalog_schema_cohorts
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_catalog_schema_cohorts_delete
BEFORE DELETE ON catalog_schema_cohorts
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_manufacturers_insert
BEFORE INSERT ON manufacturers
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_manufacturers_update
BEFORE UPDATE ON manufacturers
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_manufacturers_delete
BEFORE DELETE ON manufacturers
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_product_groups_insert
BEFORE INSERT ON product_groups
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_product_groups_update
BEFORE UPDATE ON product_groups
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_product_groups_delete
BEFORE DELETE ON product_groups
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_products_insert
BEFORE INSERT ON products
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_products_update
BEFORE UPDATE ON products
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_products_delete
BEFORE DELETE ON products
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_catalog_artifacts_insert
BEFORE INSERT ON catalog_artifacts
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_catalog_artifacts_update
BEFORE UPDATE ON catalog_artifacts
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_catalog_artifacts_delete
BEFORE DELETE ON catalog_artifacts
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_catalog_publications_insert
BEFORE INSERT ON catalog_publications
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_catalog_publications_update
BEFORE UPDATE ON catalog_publications
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_catalog_publications_delete
BEFORE DELETE ON catalog_publications
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_artifact_product_links_insert
BEFORE INSERT ON artifact_product_links
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_artifact_product_links_update
BEFORE UPDATE ON artifact_product_links
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_artifact_product_links_delete
BEFORE DELETE ON artifact_product_links
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_blob_objects_insert
BEFORE INSERT ON blob_objects
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_blob_objects_update
BEFORE UPDATE ON blob_objects
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_blob_objects_delete
BEFORE DELETE ON blob_objects
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_artifact_versions_insert
BEFORE INSERT ON artifact_versions
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_artifact_versions_update
BEFORE UPDATE ON artifact_versions
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_artifact_versions_delete
BEFORE DELETE ON artifact_versions
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_publication_evidence_insert
BEFORE INSERT ON publication_evidence
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_publication_evidence_update
BEFORE UPDATE ON publication_evidence
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_publication_evidence_delete
BEFORE DELETE ON publication_evidence
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_evidence_ack_v24_insert
BEFORE INSERT ON evidence_ack_v24
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_evidence_ack_v24_update
BEFORE UPDATE ON evidence_ack_v24
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_evidence_ack_v24_delete
BEFORE DELETE ON evidence_ack_v24
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_evidence_legacy_upload_insert
BEFORE INSERT ON evidence_legacy_upload
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_evidence_legacy_upload_update
BEFORE UPDATE ON evidence_legacy_upload
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_evidence_legacy_upload_delete
BEFORE DELETE ON evidence_legacy_upload
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_source_origin_evidence_insert
BEFORE INSERT ON source_origin_evidence
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_source_origin_evidence_update
BEFORE UPDATE ON source_origin_evidence
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_source_origin_evidence_delete
BEFORE DELETE ON source_origin_evidence
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_eplan_supported_targets_insert
BEFORE INSERT ON eplan_supported_targets
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_eplan_supported_targets_update
BEFORE UPDATE ON eplan_supported_targets
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_eplan_supported_targets_delete
BEFORE DELETE ON eplan_supported_targets
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_validation_evidence_insert
BEFORE INSERT ON validation_evidence
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_validation_evidence_update
BEFORE UPDATE ON validation_evidence
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_validation_evidence_delete
BEFORE DELETE ON validation_evidence
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_validation_label_policy_insert
BEFORE INSERT ON validation_label_policy
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_validation_label_policy_update
BEFORE UPDATE ON validation_label_policy
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_validation_label_policy_delete
BEFORE DELETE ON validation_label_policy
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_artifact_metadata_insert
BEFORE INSERT ON artifact_metadata
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_artifact_metadata_update
BEFORE UPDATE ON artifact_metadata
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_artifact_metadata_delete
BEFORE DELETE ON artifact_metadata
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_catalog_quarantine_insert
BEFORE INSERT ON catalog_quarantine
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_catalog_quarantine_update
BEFORE UPDATE ON catalog_quarantine
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_catalog_quarantine_delete
BEFORE DELETE ON catalog_quarantine
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_product_current_selection_insert
BEFORE INSERT ON product_current_selection
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_product_current_selection_update
BEFORE UPDATE ON product_current_selection
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_product_current_selection_delete
BEFORE DELETE ON product_current_selection
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_source_locations_insert
BEFORE INSERT ON source_locations
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_source_locations_update
BEFORE UPDATE ON source_locations
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_source_locations_delete
BEFORE DELETE ON source_locations
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_catalog_sync_events_insert
BEFORE INSERT ON catalog_sync_events
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_catalog_sync_events_update
BEFORE UPDATE ON catalog_sync_events
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_catalog_sync_events_delete
BEFORE DELETE ON catalog_sync_events
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_catalog_sync_state_insert
BEFORE INSERT ON catalog_sync_state
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_catalog_sync_state_update
BEFORE UPDATE ON catalog_sync_state
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;

CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_catalog_sync_state_delete
BEFORE DELETE ON catalog_sync_state
WHEN EXISTS (
  SELECT 1 FROM catalog_snapshot_build_lock
  WHERE id = 1
    AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
)
BEGIN
  SELECT RAISE(ABORT, 'catalog snapshot build lease active');
END;
