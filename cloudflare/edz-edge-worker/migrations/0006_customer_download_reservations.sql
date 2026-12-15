-- Worker-side idempotent mapping between public download IDs and License Server reservations.
-- Never stores signed R2 URLs, License Keys, session tokens, service secrets or object keys.
CREATE TABLE IF NOT EXISTS customer_download_reservations (
  download_id TEXT PRIMARY KEY,
  reservation_id TEXT NOT NULL UNIQUE,
  license_ref TEXT NOT NULL,
  device_hash TEXT NOT NULL,
  version_id TEXT NOT NULL,
  idempotency_key TEXT NOT NULL,
  expected_sha256 TEXT NOT NULL CHECK(length(expected_sha256)=64),
  expected_size_bytes INTEGER NOT NULL CHECK(expected_size_bytes>0),
  filename TEXT NOT NULL,
  state TEXT NOT NULL CHECK(state IN ('RESERVED','DOWNLOADING','COMMITTED','RELEASED','EXPIRED')),
  expires_at TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  committed_sha256 TEXT,
  committed_size_bytes INTEGER,
  UNIQUE(license_ref,idempotency_key)
);
CREATE INDEX IF NOT EXISTS idx_customer_download_device
  ON customer_download_reservations(license_ref,device_hash,state,expires_at);
