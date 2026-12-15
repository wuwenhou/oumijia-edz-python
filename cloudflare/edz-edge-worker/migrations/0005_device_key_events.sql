-- Authenticated Backend -> Worker device-key event inbox.
-- Device-key revision and applied event identities are durable and replay-safe.
ALTER TABLE offline_device_keys ADD COLUMN revision INTEGER NOT NULL DEFAULT 1 CHECK(revision > 0);
ALTER TABLE offline_device_keys ADD COLUMN worker_key_id TEXT;

CREATE TABLE IF NOT EXISTS offline_device_key_sync_events (
  event_id TEXT PRIMARY KEY,
  license_id TEXT NOT NULL,
  device_hash TEXT NOT NULL,
  action TEXT NOT NULL CHECK(action IN ('ENROLL','REVOKE')),
  public_key_hex TEXT,
  revision INTEGER NOT NULL CHECK(revision > 0),
  worker_key_id TEXT,
  status TEXT NOT NULL CHECK(status IN ('APPLIED')),
  applied_at INTEGER NOT NULL,
  UNIQUE(license_id, device_hash, revision)
);
CREATE INDEX IF NOT EXISTS idx_offline_device_key_sync_events_device
  ON offline_device_key_sync_events(license_id, device_hash, revision);
