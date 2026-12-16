-- Migration 0007: customer snapshot wire schema v3 identity fields.
-- Additive only: migrations 0001-0006 are immutable historical contracts.
-- Legacy READY rows retain NULL generation/payload_ref and are intentionally
-- excluded from customer snapshot resolution. Publish a fresh v3 snapshot;
-- never infer public identity fields from timestamps or private R2 object keys.

ALTER TABLE catalog_snapshots
  ADD COLUMN generation INTEGER
  CHECK (
    generation IS NULL OR
    (typeof(generation) = 'integer' AND generation > 0)
  );

ALTER TABLE catalog_snapshot_shards
  ADD COLUMN payload_ref TEXT
  CHECK (
    payload_ref IS NULL OR (
      length(payload_ref) = 26
      AND substr(payload_ref, 1, 4) = 'pr1_'
      AND substr(payload_ref, 5) NOT GLOB '*[^A-Za-z0-9_-]*'
    )
  );

CREATE UNIQUE INDEX idx_catalog_snapshots_generation
  ON catalog_snapshots(generation)
  WHERE generation IS NOT NULL;

CREATE UNIQUE INDEX idx_catalog_snapshot_shards_payload_ref
  ON catalog_snapshot_shards(payload_ref)
  WHERE payload_ref IS NOT NULL;

-- One global monotonic allocator. Gaps are allowed; values are never reused.
CREATE TABLE catalog_snapshot_generation_state (
  id INTEGER PRIMARY KEY CHECK(id = 1),
  last_generation INTEGER NOT NULL
    CHECK(typeof(last_generation) = 'integer' AND last_generation >= 0)
);

INSERT INTO catalog_snapshot_generation_state(id, last_generation)
SELECT 1, COALESCE(MAX(generation), 0)
FROM catalog_snapshots;

-- A generation allocation is only valid while a current snapshot build lease
-- is active, and it must advance by exactly one. The counter is append-forward.
CREATE TRIGGER trg_snapshot_generation_state_update
BEFORE UPDATE OF last_generation ON catalog_snapshot_generation_state
WHEN NEW.last_generation <> OLD.last_generation + 1
  OR NOT EXISTS (
    SELECT 1 FROM catalog_snapshot_build_lock
    WHERE id = 1
      AND expires_at > strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
  )
BEGIN
  SELECT RAISE(ABORT, 'snapshot generation requires active build lease and +1 allocation');
END;

CREATE TRIGGER trg_snapshot_generation_state_no_delete
BEFORE DELETE ON catalog_snapshot_generation_state
BEGIN
  SELECT RAISE(ABORT, 'snapshot generation state cannot be deleted');
END;

CREATE TRIGGER trg_snapshot_generation_state_no_reinsert
BEFORE INSERT ON catalog_snapshot_generation_state
WHEN EXISTS (SELECT 1 FROM catalog_snapshot_generation_state)
BEGIN
  SELECT RAISE(ABORT, 'snapshot generation state is a singleton');
END;

-- New rows must use the most recently allocated positive generation.
CREATE TRIGGER trg_snapshot_generation_insert
BEFORE INSERT ON catalog_snapshots
WHEN NEW.generation IS NULL
  OR NEW.generation < 1
  OR NEW.generation <> (
    SELECT last_generation FROM catalog_snapshot_generation_state WHERE id = 1
  )
BEGIN
  SELECT RAISE(ABORT, 'snapshot generation must be allocated before insert');
END;

-- Existing BUILDING rows from before migration may be resumed once by assigning
-- a new generation. READY/RETIRED/FAILED legacy rows are never backfilled.
CREATE TRIGGER trg_snapshot_generation_assign_once
BEFORE UPDATE OF generation ON catalog_snapshots
WHEN OLD.generation IS NOT NULL
  OR NEW.generation IS NULL
  OR NEW.generation < 1
  OR OLD.snapshot_state <> 'BUILDING'
  OR NEW.generation <> (
    SELECT last_generation FROM catalog_snapshot_generation_state WHERE id = 1
  )
BEGIN
  SELECT RAISE(ABORT, 'snapshot generation can only be assigned once while BUILDING');
END;

CREATE TRIGGER trg_snapshot_generation_immutable_after_ready
BEFORE UPDATE OF generation ON catalog_snapshots
WHEN OLD.snapshot_state IN ('READY', 'RETIRED', 'FAILED')
  AND NEW.generation IS NOT OLD.generation
BEGIN
  SELECT RAISE(ABORT, 'snapshot generation is immutable after READY');
END;

-- A snapshot cannot transition to READY unless it has a v3 generation and
-- every shard has a globally unique opaque payload_ref. Legacy READY rows are
-- left untouched and are not customer-servable because generation remains NULL.
CREATE TRIGGER trg_snapshot_ready_requires_v3_identity
BEFORE UPDATE OF snapshot_state ON catalog_snapshots
WHEN NEW.snapshot_state = 'READY'
  AND OLD.snapshot_state = 'BUILDING'
  AND (
    NEW.generation IS NULL
    OR NEW.generation < 1
    OR NOT EXISTS (
      SELECT 1 FROM catalog_snapshot_shards
      WHERE snapshot_id = NEW.snapshot_id
    )
    OR EXISTS (
      SELECT 1 FROM catalog_snapshot_shards
      WHERE snapshot_id = NEW.snapshot_id
        AND payload_ref IS NULL
    )
  )
BEGIN
  SELECT RAISE(ABORT, 'snapshot READY requires generation and opaque shard payload refs');
END;

-- New shard rows must carry their opaque public reference from the first insert.
-- Pre-existing BUILDING rows with NULL refs may be assigned once after migration.
CREATE TRIGGER trg_snapshot_shard_insert_requires_payload_ref
BEFORE INSERT ON catalog_snapshot_shards
WHEN NEW.payload_ref IS NULL
BEGIN
  SELECT RAISE(ABORT, 'new snapshot shard requires opaque payload_ref');
END;

CREATE TRIGGER trg_snapshot_shard_payload_ref_immutable
BEFORE UPDATE OF payload_ref ON catalog_snapshot_shards
WHEN NEW.payload_ref IS NULL
  OR (OLD.payload_ref IS NOT NULL AND NEW.payload_ref IS NOT OLD.payload_ref)
BEGIN
  SELECT RAISE(ABORT, 'snapshot shard payload_ref is write-once');
END;
