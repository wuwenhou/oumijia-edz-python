import {
  verifyInternalHmacRequest, InternalHmacError,
  type InternalHmacEnv, type InternalAuthDatabase,
} from "../auth/internal-hmac";
import { canonicalJson } from "../offline-lease/protocol";
import { OfflineStoreError } from "../offline-lease/store";

export type DeviceKeyEventsEnv = Omit<InternalHmacEnv, "DB"> & { DB?: InternalAuthDatabase };
type DeviceKeyEvent = {
  event_id: string; license_id: string; device_hash: string;
  action: "ENROLL" | "REVOKE"; public_key_hex: string | null; revision: number;
};
type DeviceKeyRow = {
  license_id: string; device_hash: string; public_key_hex: string;
  registered_at: number; revoked_at: number | null; revision: number; worker_key_id: string | null;
};
type EventRow = {
  event_id: string; license_id: string; device_hash: string; action: string;
  public_key_hex: string | null; revision: number; worker_key_id: string | null; status: string;
};
type Result<T> = { success: boolean; results: T[] };
const encoder = new TextEncoder();
const MAX_EVENTS = 50;

function json(status: number, code: string, retryable = false, data: unknown = null): Response {
  const requestId = crypto.randomUUID();
  const success = status >= 200 && status < 300;
  return new Response(JSON.stringify({
    api_version: 1, request_id: requestId, data: success ? data : null,
    error: success ? null : { code, message: code, retryable, details: null },
  }), {
    status, headers: {
      "content-type": "application/json; charset=utf-8",
      "cache-control": "no-store", "x-content-type-options": "nosniff",
      "x-request-id": requestId,
    },
  });
}
function validIdentifier(value: unknown, max = 128): value is string {
  return typeof value === "string" && value.length > 0 && value.length <= max &&
    !/[\r\n\0]/.test(value);
}
function hasExactKeys(value: Record<string, unknown>, keys: string[]): boolean {
  return Object.keys(value).length === keys.length && keys.every((key) => Object.prototype.hasOwnProperty.call(value, key));
}
async function sha256Hex(bytes: Uint8Array): Promise<string> {
  const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
  return [...digest].map((b) => b.toString(16).padStart(2, "0")).join("");
}
async function eventIdMatches(event: DeviceKeyEvent): Promise<boolean> {
  const identity = {
    license_id: event.license_id,
    device_hash: event.device_hash,
    action: event.action,
    public_key_hex: event.public_key_hex,
    revision: event.revision,
  };
  return event.event_id === "dk_" + (await sha256Hex(encoder.encode(canonicalJson(identity)))).slice(0, 32);
}
function parseEvents(raw: Uint8Array): DeviceKeyEvent[] {
  let parsed: unknown;
  try { parsed = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(raw)); }
  catch { throw new OfflineStoreError("INVALID_DEVICE_KEY_BATCH", 400); }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    throw new OfflineStoreError("INVALID_DEVICE_KEY_BATCH", 400);
  }
  const body = parsed as Record<string, unknown>;
  if (!hasExactKeys(body, ["schema_version", "events"]) || body.schema_version !== 1 ||
      !Array.isArray(body.events) || body.events.length < 1 || body.events.length > MAX_EVENTS) {
    throw new OfflineStoreError("INVALID_DEVICE_KEY_BATCH", 400);
  }
  const ids = new Set<string>();
  const events: DeviceKeyEvent[] = [];
  for (const value of body.events) {
    if (!value || typeof value !== "object" || Array.isArray(value)) {
      throw new OfflineStoreError("INVALID_DEVICE_KEY", 400);
    }
    const e = value as Record<string, unknown>;
    if (!hasExactKeys(e, ["event_id", "license_id", "device_hash", "action", "public_key_hex", "revision"]) ||
        !validIdentifier(e.event_id, 64) || !/^dk_[0-9a-f]{32}$/.test(e.event_id) ||
        !validIdentifier(e.license_id) || !validIdentifier(e.device_hash) ||
        (e.action !== "ENROLL" && e.action !== "REVOKE") ||
        !Number.isSafeInteger(e.revision) || Number(e.revision) <= 0 ||
        (e.action === "ENROLL" && (typeof e.public_key_hex !== "string" || !/^[0-9a-f]{64}$/.test(e.public_key_hex))) ||
        (e.action === "REVOKE" && e.public_key_hex !== null)) {
      throw new OfflineStoreError("INVALID_DEVICE_KEY", 400);
    }
    const event = e as unknown as DeviceKeyEvent;
    if (ids.has(event.event_id)) throw new OfflineStoreError("INVALID_DEVICE_KEY_BATCH", 400);
    ids.add(event.event_id);
    events.push(event);
  }
  return events;
}
async function query<T>(db: InternalAuthDatabase, sql: string, ...values: Array<string | number | null>): Promise<T[]> {
  const result = await db.prepare(sql).bind(...values).all<T>();
  if (!result.success || !Array.isArray(result.results)) throw new OfflineStoreError("OFFLINE_D1_UNAVAILABLE", 503, true);
  return result.results;
}
async function processEvent(
  db: InternalAuthDatabase, event: DeviceKeyEvent, now: number,
): Promise<{ ack_event_id: string; status: "APPLIED" | "DUPLICATE" | "CONFLICT"; worker_key_id: string | null }> {
  if (!(await eventIdMatches(event))) {
    return { ack_event_id: event.event_id, status: "CONFLICT", worker_key_id: null };
  }
  const prior = (await query<EventRow>(db,
    "SELECT * FROM offline_device_key_sync_events WHERE event_id=? LIMIT 1", event.event_id))[0];
  if (prior) {
    const same = prior.license_id === event.license_id && prior.device_hash === event.device_hash &&
      prior.action === event.action && prior.public_key_hex === event.public_key_hex &&
      prior.revision === event.revision;
    return { ack_event_id: event.event_id, status: same ? "DUPLICATE" : "CONFLICT",
      worker_key_id: same ? prior.worker_key_id : null };
  }
  const revisionConflict = (await query<{ event_id: string }>(db,
    "SELECT event_id FROM offline_device_key_sync_events WHERE license_id=? AND device_hash=? AND revision=? LIMIT 1",
    event.license_id, event.device_hash, event.revision))[0];
  if (revisionConflict) return { ack_event_id: event.event_id, status: "CONFLICT", worker_key_id: null };

  const current = (await query<DeviceKeyRow>(db,
    "SELECT * FROM offline_device_keys WHERE license_id=? AND device_hash=? LIMIT 1",
    event.license_id, event.device_hash))[0];
  if (event.action === "REVOKE" && (!current || current.revoked_at !== null || current.revision >= event.revision)) {
    return { ack_event_id: event.event_id, status: "CONFLICT", worker_key_id: current?.worker_key_id ?? null };
  }
  if (current && current.revision >= event.revision) {
    return { ack_event_id: event.event_id, status: "CONFLICT", worker_key_id: current.worker_key_id };
  }

  const workerKeyId = event.action === "ENROLL"
    ? "wk_" + (await sha256Hex(encoder.encode([
        event.license_id, event.device_hash, event.public_key_hex, String(event.revision),
      ].join("\0")))).slice(0, 16)
    : current?.worker_key_id ?? null;
  const identityValues = [
    event.event_id, event.license_id, event.device_hash, event.action,
    event.public_key_hex, event.revision, workerKeyId, now,
  ];
  try {
    if (event.action === "ENROLL") {
      const insertEvent = db.prepare(
        `INSERT INTO offline_device_key_sync_events(
          event_id,license_id,device_hash,action,public_key_hex,revision,worker_key_id,status,applied_at
        )
        SELECT ?,?,?,?,?,?,?,'APPLIED',?
        WHERE NOT EXISTS (SELECT 1 FROM offline_device_key_sync_events WHERE event_id=? OR
          (license_id=? AND device_hash=? AND revision=?))
          AND NOT EXISTS (SELECT 1 FROM offline_device_keys WHERE license_id=? AND device_hash=? AND revision>=?)
        RETURNING event_id`,
      ).bind(...identityValues, event.event_id, event.license_id, event.device_hash, event.revision,
        event.license_id, event.device_hash, event.revision);
      const upsertKey = db.prepare(
        `INSERT INTO offline_device_keys(
          license_id,device_hash,public_key_hex,registered_at,revoked_at,revision,worker_key_id
        )
        SELECT ?,?,?,?,NULL,?,? WHERE EXISTS (
          SELECT 1 FROM offline_device_key_sync_events WHERE event_id=? AND status='APPLIED'
        )
        ON CONFLICT(license_id,device_hash) DO UPDATE SET
          public_key_hex=excluded.public_key_hex,registered_at=excluded.registered_at,
          revoked_at=NULL,revision=excluded.revision,worker_key_id=excluded.worker_key_id
        WHERE offline_device_keys.revision < excluded.revision
        RETURNING device_hash`,
      ).bind(event.license_id, event.device_hash, event.public_key_hex!, now,
        event.revision, workerKeyId, event.event_id);
      const results = await db.batch([insertEvent, upsertKey]);
      if (results.length !== 2 || results.some((r) => !r.success)) {
        throw new OfflineStoreError("OFFLINE_D1_UNAVAILABLE", 503, true);
      }
    } else {
      const insertEvent = db.prepare(
        `INSERT INTO offline_device_key_sync_events(
          event_id,license_id,device_hash,action,public_key_hex,revision,worker_key_id,status,applied_at
        )
        SELECT ?,?,?,?,?,?,?,'APPLIED',?
        WHERE EXISTS (SELECT 1 FROM offline_device_keys WHERE license_id=? AND device_hash=?
          AND revoked_at IS NULL AND revision<?)
          AND NOT EXISTS (SELECT 1 FROM offline_device_key_sync_events WHERE event_id=? OR
            (license_id=? AND device_hash=? AND revision=?))
        RETURNING event_id`,
      ).bind(...identityValues, event.license_id, event.device_hash, event.revision,
        event.event_id, event.license_id, event.device_hash, event.revision);
      const revokeKey = db.prepare(
        `UPDATE offline_device_keys SET revoked_at=?,revision=?,worker_key_id=?
         WHERE license_id=? AND device_hash=? AND revoked_at IS NULL AND revision<?
           AND EXISTS (SELECT 1 FROM offline_device_key_sync_events WHERE event_id=? AND status='APPLIED')
         RETURNING device_hash`,
      ).bind(now, event.revision, workerKeyId, event.license_id, event.device_hash,
        event.revision, event.event_id);
      const revokeGrants = db.prepare(
        `UPDATE offline_lease_grants SET state='REVOKED',revoked_at=?
         WHERE license_id=? AND device_hash=? AND state='ACTIVE'
           AND EXISTS (SELECT 1 FROM offline_device_key_sync_events WHERE event_id=? AND status='APPLIED')`,
      ).bind(now, event.license_id, event.device_hash, event.event_id);
      const results = await db.batch([insertEvent, revokeKey, revokeGrants]);
      if (results.length !== 3 || results.some((r) => !r.success)) {
        throw new OfflineStoreError("OFFLINE_D1_UNAVAILABLE", 503, true);
      }
    }
  } catch (error) {
    if (error instanceof OfflineStoreError) throw error;
    throw new OfflineStoreError("OFFLINE_D1_UNAVAILABLE", 503, true);
  }
  const applied = (await query<EventRow>(db,
    "SELECT * FROM offline_device_key_sync_events WHERE event_id=? LIMIT 1", event.event_id))[0];
  if (applied && applied.license_id === event.license_id && applied.revision === event.revision &&
      applied.action === event.action) {
    return { ack_event_id: event.event_id, status: "APPLIED", worker_key_id: applied.worker_key_id };
  }
  const duplicate = (await query<EventRow>(db,
    "SELECT * FROM offline_device_key_sync_events WHERE event_id=? LIMIT 1", event.event_id))[0];
  if (duplicate && duplicate.license_id === event.license_id && duplicate.device_hash === event.device_hash &&
      duplicate.action === event.action && duplicate.public_key_hex === event.public_key_hex &&
      duplicate.revision === event.revision) {
    return { ack_event_id: event.event_id, status: "DUPLICATE", worker_key_id: duplicate.worker_key_id };
  }
  return { ack_event_id: event.event_id, status: "CONFLICT", worker_key_id: current?.worker_key_id ?? null };
}

/** KID-bound, replay-protected Backend batch endpoint. It is internal-only, never customer-facing. */
export async function handleDeviceKeyEventsRequest(
  request: Request, env: DeviceKeyEventsEnv,
): Promise<Response> {
  if (request.method !== "POST") return json(405, "METHOD_NOT_ALLOWED");
  if (!env.DB) return json(503, "OFFLINE_D1_UNAVAILABLE", true);
  try {
    const identity = await verifyInternalHmacRequest(request, { ...env, DB: env.DB }, { requireKid: true });
    const events = parseEvents(identity.body);
    const acks = [];
    const now = Math.floor(Date.now() / 1000);
    for (const event of events) acks.push(await processEvent(env.DB, event, now));
    return json(200, "OK", false, { acks });
  } catch (error) {
    if (error instanceof InternalHmacError) return json(error.status, error.code, error.status >= 500);
    if (error instanceof OfflineStoreError) return json(error.status, error.code, error.retryable);
    return json(500, "INTERNAL", true);
  }
}
