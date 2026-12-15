-- M2 runtime migration 0001: queue isolation + hot-reload flags (ADDITIVE ONLY)
-- Backward compatible: no existing table is altered or dropped; old code ignores it.
-- NOT APPLIED TO PRODUCTION.

CREATE TABLE IF NOT EXISTS publications(
    publication_id TEXT PRIMARY KEY,
    part_key TEXT NOT NULL,
    name_key TEXT NOT NULL,
    source_ref TEXT NOT NULL,
    legacy_ref TEXT,
    state TEXT NOT NULL DEFAULT 'READY' CHECK(state IN ('READY','RETRY','AMBIGUOUS','POSTED','HELD','FAILED')),
    attempts INTEGER NOT NULL DEFAULT 0 CHECK(attempts>=0),
    next_attempt_at REAL NOT NULL DEFAULT 0,
    last_failure TEXT,
    evidence_ref TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    version INTEGER NOT NULL DEFAULT 1);

CREATE TABLE IF NOT EXISTS publication_claims(
    publication_id TEXT PRIMARY KEY REFERENCES publications(publication_id),
    owner TEXT NOT NULL,
    claimed_at REAL NOT NULL,
    lease_expires_at REAL NOT NULL);

CREATE TABLE IF NOT EXISTS publication_events(
    seq INTEGER PRIMARY KEY,
    publication_id TEXT NOT NULL,
    at REAL NOT NULL,
    event TEXT NOT NULL,
    from_state TEXT,
    to_state TEXT,
    owner TEXT,
    evidence_ref TEXT,
    detail_json TEXT NOT NULL DEFAULT '{}' CHECK(length(detail_json)<=4096));

CREATE INDEX IF NOT EXISTS idx_pub_state ON publications(state, next_attempt_at);
CREATE INDEX IF NOT EXISTS idx_pub_events ON publication_events(publication_id, seq);

CREATE TABLE IF NOT EXISTS feature_flags(
    name TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    version INTEGER NOT NULL DEFAULT 1 CHECK(version>0),
    updated_at REAL NOT NULL,
    updated_by TEXT NOT NULL DEFAULT 'system',
    reason TEXT);

CREATE TABLE IF NOT EXISTS feature_flag_audit(
    seq INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    old_value TEXT,
    new_value TEXT NOT NULL,
    version INTEGER NOT NULL,
    actor TEXT NOT NULL,
    reason TEXT,
    at REAL NOT NULL);

INSERT OR IGNORE INTO feature_flags(name,value,updated_at,updated_by) VALUES('EDZ_QUEUE_ISOLATION_V1','0',0,'system');
INSERT OR IGNORE INTO feature_flags(name,value,updated_at,updated_by) VALUES('EDZ_QUEUE_ISOLATION_MODE','off',0,'system');
