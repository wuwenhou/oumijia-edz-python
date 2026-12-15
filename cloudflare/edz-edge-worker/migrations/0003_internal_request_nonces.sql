-- M3 replay-protection storage for authenticated internal service requests.
-- Rows expire after the sender/receiver replay window; no customer or license data is stored.
CREATE TABLE IF NOT EXISTS internal_request_nonces (
  nonce TEXT PRIMARY KEY CHECK(length(nonce) BETWEEN 8 AND 64),
  seen_at TEXT NOT NULL,
  expires_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_internal_request_nonces_expiry
  ON internal_request_nonces(expires_at);
