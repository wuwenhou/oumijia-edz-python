import {
  OfflineLeaseError, canonicalJson, verifyDeviceProof, verifyRevocationEvent,
  type OfflineLeaseClaims, type RevocationEvent,
} from "./protocol";

export interface OfflineD1Result<T> { success: boolean; results: T[]; meta?: { changes?: number } }
export interface OfflineD1Statement {
  bind(...values: Array<string | number | null>): OfflineD1Statement;
  all<T>(): Promise<OfflineD1Result<T>>;
}
export interface OfflineD1Database {
  prepare(sql: string): OfflineD1Statement;
  batch<T = unknown>(statements: OfflineD1Statement[]): Promise<Array<OfflineD1Result<T>>>;
}
export class OfflineStoreError extends Error {
  readonly code: string; readonly status: number; readonly retryable: boolean;
  constructor(code: string, status = 409, retryable = false) {
    super(code); this.name = "OfflineStoreError"; this.code = code; this.status = status; this.retryable = retryable;
  }
}
export type OfflineGrantRow = {
  grant_id: string; lease_id: string; license_id: string; device_hash: string; plan: string;
  period_start: number; period_end: number; period_index: number; credits_granted: number;
  issued_at: number; expires_at: number; state: "ACTIVE" | "REVOKED" | "CLOSED";
};
export type OfflineDownloadRow = {
  download_id: string; grant_id: string; lease_id: string; license_id: string; device_hash: string;
  period_index: number; object_key: string; expected_sha256: string; expected_size_bytes: number;
  state: "RESERVED" | "STREAMING" | "COMMITTED" | "RELEASED"; reserved_at: number; reservation_expires_at: number;
  sha256: string | null; size_bytes: number | null; completed_at: number | null; failure_code: string | null;
};
async function queryRows<T>(db: OfflineD1Database, sql: string, ...values: Array<string | number | null>): Promise<T[]> {
  const r = await db.prepare(sql).bind(...values).all<T>();
  if (!r.success || !Array.isArray(r.results)) throw new OfflineStoreError("OFFLINE_D1_UNAVAILABLE", 503, true);
  return r.results;
}
function grantFromClaims(c: OfflineLeaseClaims): OfflineGrantRow {
  return {
    grant_id: c.grant_id, lease_id: c.lease_id, license_id: c.sub, device_hash: c.dev, plan: c.plan,
    period_start: c.period_start, period_end: c.period_end, period_index: c.period_index,
    credits_granted: c.credits_granted, issued_at: c.iat, expires_at: c.exp, state: "ACTIVE",
  };
}

/** First-use registration is safe because every value is copied from a verified Ed25519 Lease. */
export async function ensureOfflineGrant(
  db: OfflineD1Database, claims: OfflineLeaseClaims, now = Math.floor(Date.now() / 1000),
): Promise<OfflineGrantRow> {
  const grant = grantFromClaims(claims);
  const batch = await db.batch([
    db.prepare(
      `INSERT INTO offline_lease_grants(
        grant_id,lease_id,license_id,device_hash,plan,period_start,period_end,period_index,
        credits_granted,issued_at,expires_at,state,registered_at
      )
      SELECT ?,?,?,?,?,?,?,?,?,?,?,'ACTIVE',?
      WHERE NOT EXISTS (SELECT 1 FROM offline_revocation_events WHERE grant_id=?)
      ON CONFLICT(grant_id) DO NOTHING`,
    ).bind(
      grant.grant_id, grant.lease_id, grant.license_id, grant.device_hash, grant.plan,
      grant.period_start, grant.period_end, grant.period_index, grant.credits_granted,
      grant.issued_at, grant.expires_at, now, grant.grant_id,
    ),
    db.prepare("SELECT * FROM offline_lease_grants WHERE grant_id=?").bind(grant.grant_id),
  ]);
  if (batch.length !== 2 || batch.some((r) => !r.success)) {
    throw new OfflineStoreError("OFFLINE_D1_UNAVAILABLE", 503, true);
  }
  const row = batch[1].results[0] as OfflineGrantRow | undefined;
  if (!row) throw new OfflineStoreError("LEASE_REVOKED");
  const immutable: Array<keyof OfflineGrantRow> = [
    "grant_id", "lease_id", "license_id", "device_hash", "plan", "period_start",
    "period_end", "period_index", "credits_granted", "issued_at", "expires_at",
  ];
  if (immutable.some((key) => row[key] !== grant[key])) throw new OfflineStoreError("GRANT_CONFLICT");
  if (row.state === "REVOKED") throw new OfflineStoreError("LEASE_REVOKED");
  if (row.state === "CLOSED") throw new OfflineStoreError("LEASE_CLOSED");
  if (row.expires_at <= now || row.period_end <= now) throw new OfflineStoreError("LEASE_EXPIRED");
  return row;
}

/**
 * Internal-only adapter. The future caller must first authenticate the Backend
 * service HMAC and confirm the device public key was enrolled online by Backend.
 */
export async function registerOfflineDeviceKeyFromTrustedService(
  db: OfflineD1Database,
  input: { licenseId: string; deviceHash: string; publicKeyHex: string; nowSeconds?: number },
): Promise<void> {
  if (!input.licenseId || !input.deviceHash || !/^[0-9a-f]{64}$/.test(input.publicKeyHex)) {
    throw new OfflineStoreError("INVALID_DEVICE_KEY", 400);
  }
  const now = input.nowSeconds ?? Math.floor(Date.now() / 1000);
  const result = await db.prepare(
    `INSERT INTO offline_device_keys(license_id,device_hash,public_key_hex,registered_at,revoked_at)
     VALUES(?,?,?,?,NULL)
     ON CONFLICT(license_id,device_hash) DO UPDATE SET
       public_key_hex=excluded.public_key_hex,registered_at=excluded.registered_at,revoked_at=NULL
     RETURNING device_hash`,
  ).bind(input.licenseId, input.deviceHash, input.publicKeyHex, now).all<{ device_hash: string }>();
  if (!result.success || result.results.length !== 1) {
    throw new OfflineStoreError("OFFLINE_D1_UNAVAILABLE", 503, true);
  }
}

export type ReserveOfflineDownloadInput = {
  claims: OfflineLeaseClaims; downloadId: string; objectKey: string;
  expectedSha256: string; expectedSizeBytes: number;
  proof: { nonce: string; timestamp: string; signature: string };
  nowSeconds?: number; reservationTtlSeconds?: number;
};
export async function reserveOfflineDownload(
  db: OfflineD1Database, input: ReserveOfflineDownloadInput,
): Promise<OfflineDownloadRow> {
  const now = input.nowSeconds ?? Math.floor(Date.now() / 1000);
  const ttl = input.reservationTtlSeconds ?? 1800;
  if (
    !/^[A-Za-z0-9_-]{8,128}$/.test(input.downloadId) ||
    !/^[0-9a-f]{64}$/.test(input.expectedSha256) ||
    !Number.isSafeInteger(input.expectedSizeBytes) || input.expectedSizeBytes <= 0 ||
    !Number.isInteger(ttl) || ttl < 30 || ttl > 7200 ||
    !input.objectKey || input.objectKey.length > 1024 || input.objectKey.startsWith("/") ||
    input.objectKey.includes("\\") ||
    input.objectKey.split("/").some((p) => !p || p === "." || p === "..")
  ) throw new OfflineStoreError("INVALID_DOWNLOAD_REQUEST", 400);

  const grant = await ensureOfflineGrant(db, input.claims, now);
  const keys = await queryRows<{ public_key_hex: string }>(
    db,
    "SELECT public_key_hex FROM offline_device_keys WHERE license_id=? AND device_hash=? AND revoked_at IS NULL LIMIT 1",
    grant.license_id, grant.device_hash,
  );
  if (!keys[0]) throw new OfflineStoreError("DEVICE_KEY_UNKNOWN", 401);
  try {
    await verifyDeviceProof(keys[0].public_key_hex, {
      grantId: grant.grant_id, downloadId: input.downloadId, nonce: input.proof.nonce,
      timestamp: input.proof.timestamp, signature: input.proof.signature, nowSeconds: now,
    });
  } catch (error) {
    if (error instanceof OfflineLeaseError) throw new OfflineStoreError(error.code, 401);
    throw new OfflineStoreError("INVALID_DEVICE_PROOF", 401);
  }

  const attemptId = crypto.randomUUID();
  const statements = [
    db.prepare(
      "UPDATE offline_downloads SET state='RELEASED',failure_code='RESERVATION_EXPIRED' " +
      "WHERE grant_id=? AND state IN ('RESERVED','STREAMING') AND reservation_expires_at<=?",
    ).bind(grant.grant_id, now),
    db.prepare("DELETE FROM offline_device_proof_nonces WHERE expires_at<=?").bind(now),
    db.prepare(
      `INSERT INTO offline_device_proof_nonces(
        nonce,attempt_id,grant_id,download_id,device_hash,seen_at,expires_at
      ) VALUES(?,?,?,?,?,?,?)
      ON CONFLICT(nonce) DO NOTHING RETURNING nonce`,
    ).bind(input.proof.nonce, attemptId, grant.grant_id, input.downloadId, grant.device_hash, now, now + 86400),
    db.prepare(
      `INSERT INTO offline_downloads(
        download_id,grant_id,lease_id,license_id,device_hash,period_index,object_key,
        expected_sha256,expected_size_bytes,state,reserved_at,reservation_expires_at
      )
      SELECT ?,?,?,?,?,?,?,?,?,'RESERVED',?,?
      WHERE EXISTS (
        SELECT 1 FROM offline_lease_grants g
        WHERE g.grant_id=? AND g.lease_id=? AND g.license_id=? AND g.device_hash=?
          AND g.state='ACTIVE' AND g.expires_at>? AND g.period_end>?
      )
      AND EXISTS (
        SELECT 1 FROM offline_device_keys k
        WHERE k.license_id=? AND k.device_hash=? AND k.public_key_hex=? AND k.revoked_at IS NULL
      )
      AND EXISTS (
        SELECT 1 FROM offline_device_proof_nonces n WHERE n.nonce=? AND n.attempt_id=?
      )
      AND NOT EXISTS (SELECT 1 FROM offline_revocation_events r WHERE r.grant_id=?)
      AND (SELECT COUNT(*) FROM offline_downloads d
        WHERE d.grant_id=? AND d.state IN ('RESERVED','STREAMING','COMMITTED'))
        < (SELECT g.credits_granted FROM offline_lease_grants g WHERE g.grant_id=?)
      ON CONFLICT(download_id) DO UPDATE SET
        state='RESERVED',reserved_at=excluded.reserved_at,
        reservation_expires_at=excluded.reservation_expires_at,failure_code=NULL
      WHERE offline_downloads.state='RELEASED'
        AND offline_downloads.grant_id=excluded.grant_id
        AND offline_downloads.lease_id=excluded.lease_id
        AND offline_downloads.license_id=excluded.license_id
        AND offline_downloads.device_hash=excluded.device_hash
        AND offline_downloads.object_key=excluded.object_key
        AND offline_downloads.expected_sha256=excluded.expected_sha256
        AND offline_downloads.expected_size_bytes=excluded.expected_size_bytes
      RETURNING download_id,state`,
    ).bind(
      input.downloadId, grant.grant_id, grant.lease_id, grant.license_id, grant.device_hash,
      grant.period_index, input.objectKey, input.expectedSha256, input.expectedSizeBytes,
      now, now + ttl,
      grant.grant_id, grant.lease_id, grant.license_id, grant.device_hash, now, now,
      grant.license_id, grant.device_hash, keys[0].public_key_hex,
      input.proof.nonce, attemptId, grant.grant_id, grant.grant_id, grant.grant_id,
    ),
    db.prepare("SELECT * FROM offline_downloads WHERE download_id=?").bind(input.downloadId),
  ];
  let batch: Array<OfflineD1Result<unknown>>;
  try { batch = await db.batch(statements); }
  catch { throw new OfflineStoreError("OFFLINE_D1_UNAVAILABLE", 503, true); }
  if (batch.length !== 5 || batch.some((r) => !r.success)) {
    throw new OfflineStoreError("OFFLINE_D1_UNAVAILABLE", 503, true);
  }
  if (batch[2].results.length === 0) throw new OfflineStoreError("REPLAY_DETECTED");
  const row = batch[4].results[0] as OfflineDownloadRow | undefined;
  if (!row) throw new OfflineStoreError("LIMIT_REACHED", 403);
  const same =
    row.grant_id === grant.grant_id && row.lease_id === grant.lease_id &&
    row.license_id === grant.license_id && row.device_hash === grant.device_hash &&
    row.object_key === input.objectKey && row.expected_sha256 === input.expectedSha256 &&
    row.expected_size_bytes === input.expectedSizeBytes;
  if (!same) throw new OfflineStoreError("DOWNLOAD_ID_CONFLICT");
  if (row.state === "RELEASED") throw new OfflineStoreError("LIMIT_REACHED", 403);
  return row;
}

/** Claims the only active R2 stream for this download operation. */
export async function claimOfflineDownloadStream(
  db: OfflineD1Database,
  downloadId: string,
  nowSeconds = Math.floor(Date.now() / 1000),
): Promise<OfflineDownloadRow> {
  const claimed = await queryRows<OfflineDownloadRow>(
    db,
    `UPDATE offline_downloads SET state='STREAMING'
     WHERE download_id=? AND state='RESERVED' AND reservation_expires_at>?
     RETURNING *`,
    downloadId, nowSeconds,
  );
  if (claimed[0]) return claimed[0];

  const existing = await queryRows<OfflineDownloadRow>(
    db, "SELECT * FROM offline_downloads WHERE download_id=? LIMIT 1", downloadId,
  );
  if (!existing[0]) throw new OfflineStoreError("UNKNOWN_DOWNLOAD", 404);
  if (existing[0].state === "STREAMING") throw new OfflineStoreError("DOWNLOAD_IN_PROGRESS", 409, true);
  if (existing[0].state === "COMMITTED") throw new OfflineStoreError("DOWNLOAD_ALREADY_COMPLETED", 409);
  if (existing[0].state === "RELEASED") throw new OfflineStoreError("DOWNLOAD_RESERVATION_RELEASED", 409);
  if (existing[0].reservation_expires_at <= nowSeconds) {
    await db.prepare(
      `UPDATE offline_downloads SET state='RELEASED',failure_code='RESERVATION_EXPIRED'
       WHERE download_id=? AND state='RESERVED' AND reservation_expires_at<=?`,
    ).bind(downloadId, nowSeconds).all();
    throw new OfflineStoreError("RESERVATION_EXPIRED", 409, true);
  }
  throw new OfflineStoreError("DOWNLOAD_IN_PROGRESS", 409, true);
}

export async function commitOfflineDownload(
  db: OfflineD1Database,
  input: { downloadId: string; sha256: string; sizeBytes: number; nowSeconds?: number },
): Promise<void> {
  if (!/^[0-9a-f]{64}$/.test(input.sha256) || !Number.isSafeInteger(input.sizeBytes) || input.sizeBytes <= 0) {
    throw new OfflineStoreError("INVALID_DOWNLOAD_EVIDENCE", 400);
  }
  const result = await db.prepare(
    `UPDATE offline_downloads SET state='COMMITTED',sha256=?,size_bytes=?,completed_at=?
     WHERE download_id=? AND state='STREAMING' AND expected_sha256=? AND expected_size_bytes=?
     RETURNING download_id`,
  ).bind(
    input.sha256, input.sizeBytes, input.nowSeconds ?? Math.floor(Date.now() / 1000),
    input.downloadId, input.sha256, input.sizeBytes,
  ).all<{ download_id: string }>();
  if (!result.success) throw new OfflineStoreError("OFFLINE_D1_UNAVAILABLE", 503, true);
  if (result.results.length === 1) return;
  const existing = await queryRows<OfflineDownloadRow>(
    db, "SELECT * FROM offline_downloads WHERE download_id=? LIMIT 1", input.downloadId,
  );
  if (existing[0]?.state === "COMMITTED" &&
      existing[0].sha256 === input.sha256 && existing[0].size_bytes === input.sizeBytes) return;
  throw new OfflineStoreError("DOWNLOAD_COMMIT_CONFLICT");
}
export async function releaseOfflineDownload(
  db: OfflineD1Database, downloadId: string, failureCode: string,
): Promise<void> {
  const result = await db.prepare(
    `UPDATE offline_downloads SET state='RELEASED',failure_code=?
     WHERE download_id=? AND state IN ('RESERVED','STREAMING') RETURNING download_id`,
  ).bind(failureCode.slice(0, 80), downloadId).all<{ download_id: string }>();
  if (!result.success) throw new OfflineStoreError("OFFLINE_D1_UNAVAILABLE", 503, true);
}

export async function applyRevocationEvent(
  db: OfflineD1Database, publicKeyHex: string, event: RevocationEvent,
  now = Math.floor(Date.now() / 1000),
): Promise<"applied" | "duplicate" | "gap"> {
  await verifyRevocationEvent(publicKeyHex, event);
  const cursor = await queryRows<{ last_sequence: number }>(
    db, "SELECT last_sequence FROM offline_revocation_cursor WHERE singleton_id=1",
  );
  if (!cursor[0]) throw new OfflineStoreError("REVOCATION_CURSOR_MISSING", 503);
  const prior = cursor[0].last_sequence;
  const known = await queryRows<{ event_id: string; sequence: number }>(
    db, "SELECT event_id,sequence FROM offline_revocation_events WHERE event_id=? LIMIT 1", event.event_id,
  );
  if (known[0]) {
    if (known[0].sequence === event.sequence) return "duplicate";
    throw new OfflineStoreError("REVOCATION_EVENT_CONFLICT");
  }
  if (event.sequence <= prior) throw new OfflineStoreError("REVOCATION_SEQUENCE_CONFLICT");
  if (event.sequence > prior + 1) return "gap";
  const result = await db.batch([
    db.prepare(
      `INSERT INTO offline_revocation_events(
        sequence,event_id,grant_id,lease_id,license_id,device_hash,revoked_at,reason,signature,applied_at
      )
      SELECT ?,?,?,?,?,?,?,?,?,?
      WHERE (SELECT last_sequence FROM offline_revocation_cursor WHERE singleton_id=1)=?
      ON CONFLICT(sequence) DO NOTHING RETURNING event_id`,
    ).bind(
      event.sequence,event.event_id,event.grant_id,event.lease_id,event.license_id,
      event.device_hash,event.revoked_at,event.reason,event.signature,now,prior,
    ),
    db.prepare(
      `UPDATE offline_lease_grants SET state='REVOKED',revoked_at=?
       WHERE grant_id=? AND lease_id=? AND EXISTS (
         SELECT 1 FROM offline_revocation_events WHERE event_id=? AND sequence=?
       )`,
    ).bind(now,event.grant_id,event.lease_id,event.event_id,event.sequence),
    db.prepare(
      `UPDATE offline_revocation_cursor SET last_sequence=?,updated_at=?
       WHERE singleton_id=1 AND last_sequence=? AND EXISTS (
         SELECT 1 FROM offline_revocation_events WHERE event_id=? AND sequence=?
       )`,
    ).bind(event.sequence,now,prior,event.event_id,event.sequence),
  ]);
  if (result.length !== 3 || result.some((r) => !r.success)) {
    throw new OfflineStoreError("OFFLINE_D1_UNAVAILABLE", 503, true);
  }
  const after = await queryRows<{ last_sequence: number }>(
    db, "SELECT last_sequence FROM offline_revocation_cursor WHERE singleton_id=1",
  );
  if (after[0]?.last_sequence === event.sequence) return "applied";
  const raced = await queryRows<{ event_id: string; sequence: number }>(
    db, "SELECT event_id,sequence FROM offline_revocation_events WHERE sequence=? LIMIT 1", event.sequence,
  );
  if (raced[0]?.event_id === event.event_id) return "duplicate";
  if ((after[0]?.last_sequence ?? 0) < event.sequence - 1) return "gap";
  throw new OfflineStoreError("REVOCATION_SEQUENCE_CONFLICT");
}

export type GrantCloseSummary = {
  grant_id: string; worker_ref: string; outstanding_d1_reservations: number;
  downloads: Array<{ download_id: string; sha256: string; size_bytes: number }>;
  usage_summary_sha256: string;
};
async function sha256Hex(value: string): Promise<string> {
  const d = new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(value)));
  return [...d].map((b) => b.toString(16).padStart(2, "0")).join("");
}
/** Produces the canonical download evidence expected by Backend close_grant(). */
export async function buildGrantCloseSummary(
  db: OfflineD1Database, input: { grantId: string; workerRef: string; nowSeconds?: number },
): Promise<GrantCloseSummary> {
  const now = input.nowSeconds ?? Math.floor(Date.now() / 1000);
  const result = await db.batch([
    db.prepare(
      "UPDATE offline_downloads SET state='RELEASED',failure_code='RESERVATION_EXPIRED' WHERE grant_id=? AND state IN ('RESERVED','STREAMING') AND reservation_expires_at<=?",
    ).bind(input.grantId,now),
    db.prepare("SELECT grant_id FROM offline_lease_grants WHERE grant_id=?").bind(input.grantId),
    db.prepare(
      "SELECT download_id,sha256,size_bytes FROM offline_downloads WHERE grant_id=? AND state='COMMITTED' ORDER BY download_id",
    ).bind(input.grantId),
    db.prepare(
      "SELECT COUNT(*) AS count FROM offline_downloads WHERE grant_id=? AND state IN ('RESERVED','STREAMING')",
    ).bind(input.grantId),
  ]);
  if (result.length !== 4 || result.some((r) => !r.success)) {
    throw new OfflineStoreError("OFFLINE_D1_UNAVAILABLE", 503, true);
  }
  if (!result[1].results[0]) throw new OfflineStoreError("UNKNOWN_LEASE");
  const downloads = result[2].results as GrantCloseSummary["downloads"];
  const outstanding = Number((result[3].results[0] as { count: number } | undefined)?.count);
  if (!Number.isSafeInteger(outstanding) || outstanding < 0) {
    throw new OfflineStoreError("OFFLINE_D1_UNAVAILABLE", 503, true);
  }
  return {
    grant_id: input.grantId,
    worker_ref: input.workerRef,
    outstanding_d1_reservations: outstanding,
    downloads,
    usage_summary_sha256: await sha256Hex(canonicalJson(downloads)),
  };
}
/** Matches Backend LeaseAuthority.worker_close_signature() byte-for-byte. */
export async function signGrantCloseSummary(
  secret: string, leaseId: string, summary: GrantCloseSummary,
  options: { timestamp?: number; nonce?: string } = {},
): Promise<{ timestamp: string; nonce: string; signature: string; body: string }> {
  if (!secret || new TextEncoder().encode(secret).length < 32) {
    throw new OfflineStoreError("WORKER_AUTH_NOT_CONFIGURED", 503);
  }
  if (!/^[A-Za-z0-9_-]{8,128}$/.test(leaseId)) throw new OfflineStoreError("UNKNOWN_LEASE", 400);
  const timestamp = String(options.timestamp ?? Math.floor(Date.now() / 1000));
  const nonce = options.nonce ?? crypto.randomUUID().replace(/-/g, "");
  if (!/^(?:0|[1-9][0-9]{0,11})$/.test(timestamp) || !/^[A-Za-z0-9_-]{8,64}$/.test(nonce)) {
    throw new OfflineStoreError("INVALID_WORKER_AUTH", 400);
  }
  const body = canonicalJson(summary);
  const bodyHash = await sha256Hex(body);
  const message = [
    "POST", `/internal/v1/grants/${leaseId}/close`, timestamp, nonce, bodyHash,
  ].join("\n");
  const key = await crypto.subtle.importKey(
    "raw", new TextEncoder().encode(secret), { name: "HMAC", hash: "SHA-256" }, false, ["sign"],
  );
  const sig = new Uint8Array(await crypto.subtle.sign("HMAC", key, new TextEncoder().encode(message)));
  return {
    timestamp, nonce,
    signature: [...sig].map((b) => b.toString(16).padStart(2, "0")).join(""),
    body,
  };
}
