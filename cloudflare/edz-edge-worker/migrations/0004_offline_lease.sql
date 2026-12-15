-- M3 Offline Lease v2 candidate storage. Local-only until cross-workstream E2E and owner gate.
-- All time values are UTC Unix seconds. No secrets or raw License Keys are stored.
CREATE TABLE IF NOT EXISTS offline_lease_grants (
  grant_id TEXT PRIMARY KEY,
  lease_id TEXT NOT NULL UNIQUE,
  license_id TEXT NOT NULL,
  device_hash TEXT NOT NULL,
  plan TEXT NOT NULL,
  period_start INTEGER NOT NULL CHECK(period_start >= 0),
  period_end INTEGER NOT NULL CHECK(period_end > period_start),
  period_index INTEGER NOT NULL CHECK(period_index >= 0),
  credits_granted INTEGER NOT NULL CHECK(credits_granted >= 0),
  issued_at INTEGER NOT NULL,
  expires_at INTEGER NOT NULL CHECK(expires_at > issued_at AND expires_at <= period_end),
  state TEXT NOT NULL CHECK(state IN ('ACTIVE','REVOKED','CLOSED')),
  registered_at INTEGER NOT NULL,
  revoked_at INTEGER,
  closed_at INTEGER
);
CREATE INDEX IF NOT EXISTS idx_offline_lease_grants_license_period
  ON offline_lease_grants(license_id, period_index, state);

CREATE TABLE IF NOT EXISTS offline_device_keys (
  license_id TEXT NOT NULL,
  device_hash TEXT NOT NULL,
  public_key_hex TEXT NOT NULL CHECK(length(public_key_hex) = 64),
  registered_at INTEGER NOT NULL,
  revoked_at INTEGER,
  PRIMARY KEY(license_id, device_hash)
);
CREATE INDEX IF NOT EXISTS idx_offline_device_keys_active
  ON offline_device_keys(license_id, device_hash, revoked_at);

CREATE TABLE IF NOT EXISTS offline_device_proof_nonces (
  nonce TEXT PRIMARY KEY CHECK(length(nonce) BETWEEN 8 AND 64),
  attempt_id TEXT NOT NULL UNIQUE,
  grant_id TEXT NOT NULL,
  download_id TEXT NOT NULL,
  device_hash TEXT NOT NULL,
  seen_at INTEGER NOT NULL,
  expires_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_offline_device_proof_nonces_expiry
  ON offline_device_proof_nonces(expires_at);

CREATE TABLE IF NOT EXISTS offline_downloads (
  download_id TEXT PRIMARY KEY,
  grant_id TEXT NOT NULL REFERENCES offline_lease_grants(grant_id),
  lease_id TEXT NOT NULL,
  license_id TEXT NOT NULL,
  device_hash TEXT NOT NULL,
  period_index INTEGER NOT NULL,
  object_key TEXT NOT NULL,
  expected_sha256 TEXT NOT NULL CHECK(length(expected_sha256) = 64),
  expected_size_bytes INTEGER NOT NULL CHECK(expected_size_bytes > 0),
  state TEXT NOT NULL CHECK(state IN ('RESERVED','STREAMING','COMMITTED','RELEASED')),
  reserved_at INTEGER NOT NULL,
  reservation_expires_at INTEGER NOT NULL,
  sha256 TEXT,
  size_bytes INTEGER,
  completed_at INTEGER,
  failure_code TEXT,
  CHECK (
    (state = 'COMMITTED' AND sha256 IS NOT NULL AND size_bytes IS NOT NULL AND completed_at IS NOT NULL)
    OR state <> 'COMMITTED'
  )
);
CREATE INDEX IF NOT EXISTS idx_offline_downloads_grant_state
  ON offline_downloads(grant_id, state, reservation_expires_at);
CREATE INDEX IF NOT EXISTS idx_offline_downloads_license_period
  ON offline_downloads(license_id, period_index, state);

CREATE TABLE IF NOT EXISTS offline_revocation_events (
  sequence INTEGER PRIMARY KEY CHECK(sequence > 0),
  event_id TEXT NOT NULL UNIQUE,
  grant_id TEXT NOT NULL,
  lease_id TEXT NOT NULL,
  license_id TEXT NOT NULL,
  device_hash TEXT NOT NULL,
  revoked_at TEXT NOT NULL,
  reason TEXT NOT NULL,
  signature TEXT NOT NULL,
  applied_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_offline_revocation_events_grant
  ON offline_revocation_events(grant_id, sequence);

CREATE TABLE IF NOT EXISTS offline_revocation_cursor (
  singleton_id INTEGER PRIMARY KEY CHECK(singleton_id = 1),
  last_sequence INTEGER NOT NULL CHECK(last_sequence >= 0),
  updated_at INTEGER NOT NULL
);
INSERT INTO offline_revocation_cursor(singleton_id, last_sequence, updated_at)
VALUES (1, 0, 0)
ON CONFLICT(singleton_id) DO NOTHING;
