import { verifySessionToken, type SessionClaims, type SessionKeyResolver } from "../auth/session";
import { compareCanonicalClientVersions, InvalidClientVersionError } from "../protocol/version";
import { blobObjectKey, assertCanonicalBlobObjectKey } from "../storage/object-key";
import type { CatalogD1Database } from "../catalog/repository";
import { createBlobPresignedUrl, type R2SigningEnv, type SignedR2Url } from "../storage/r2";
import { signInternalRequest } from "../auth/internal-hmac";

export type ReservationDto = {
  reservation_id: string;
  state: "RESERVED" | "COMMITTED" | "RELEASED" | "EXPIRED";
  expires_at: string;
  expected_sha256: string;
  expected_size_bytes: number;
  created_at?: string;
  committed_at?: string | null;
};
export type ReservationRequest = {
  session_token: string;
  version_id: string;
  idempotency_key: string;
  expected_sha256: string;
  expected_size_bytes: number;
};
export interface LicenseReservationGateway {
  reserve(input: ReservationRequest): Promise<ReservationDto>;
  get(reservationId: string, sessionToken: string): Promise<ReservationDto>;
  commit(reservationId: string, input: { session_token: string; sha256: string; size_bytes: number }): Promise<ReservationDto>;
  release(reservationId: string, input: { session_token: string; reason: string }): Promise<ReservationDto>;
}
export class LicenseServerError extends Error {
  readonly code: string;
  readonly status: number;
  readonly details: Record<string, unknown> | null;
  constructor(code: string, status: number, details: Record<string, unknown> | null = null) {
    super(code); this.name = "LicenseServerError"; this.code = code; this.status = status;
    this.details = details;
  }
}
export type DownloadLifecycleRow = {
  download_id: string;
  reservation_id: string;
  license_ref: string;
  device_hash: string;
  version_id: string;
  idempotency_key: string;
  expected_sha256: string;
  expected_size_bytes: number;
  filename: string;
  state: string;
  expires_at: string;
  committed_sha256: string | null;
  committed_size_bytes: number | null;
};
type DownloadableVersion = {
  version_id: string; sha256: string; size_bytes: number; object_key: string | null; filename: string;
  availability: "AVAILABLE" | "PENDING_CACHE" | "UNAVAILABLE";
};
export type DownloadLifecycleDeps = {
  db: CatalogD1Database;
  resolveSessionKey: SessionKeyResolver;
  licenseServer: LicenseReservationGateway;
  /** Return null only when URL issuance is deliberately deferred; throw on signer/configuration errors. */
  signUrl: (sha256: string, expiresInSeconds: number) => Promise<SignedR2Url | null>;
  expectedR2Host: string;
  expectedR2BucketName: string;
  nowSeconds?: () => number;
  nowIso?: () => string;
  /** The compatibility matrix is default-deny until the owner publishes an active list. */
  isClientSupported?: (version: string) => boolean;
};
export type DownloadLifecycleEnv = {
  DB?: CatalogD1Database;
  SESSION_SIGNING_KEYS_JSON?: string;
  LICENSE_SERVER_BASE_URL?: string;
  LICENSE_SERVER_HMAC_SECRET?: string;
  R2_ACCOUNT_ID?: string; R2_BUCKET_NAME?: string;
  R2_ACCESS_KEY_ID?: string; R2_SECRET_ACCESS_KEY?: string;
  /** JSON array of exact canonical MAJOR.MINOR.PATCH.BUILD versions allowed by the owner. Missing means deny all. */
  SUPPORTED_CATALOG_CLIENT_VERSIONS_JSON?: string;
};
const encoder = new TextEncoder();
function json(
  status: number, data: unknown, code: string | null = null, retryable = false,
  details: Record<string, unknown> | null = null,
): Response {
  const requestId = crypto.randomUUID();
  const ok = status >= 200 && status < 300;
  return new Response(JSON.stringify({
    api_version: 1, request_id: requestId, data: ok ? data : null,
    error: ok ? null : { code: code ?? "INTERNAL", message: code ?? "INTERNAL", retryable, details },
  }), { status, headers: { "content-type": "application/json; charset=utf-8",
    "cache-control": "no-store", "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer", "x-request-id": requestId } });
}
function parseSessionKeyRing(raw: string | undefined): Record<string, string> {
  if (!raw || raw.length > 16384) throw new Error("SESSION_KEYS_NOT_CONFIGURED");
  const value: unknown = JSON.parse(raw);
  if (!value || typeof value !== "object" || Array.isArray(value)) throw new Error("SESSION_KEYS_NOT_CONFIGURED");
  const keys: Record<string, string> = {};
  for (const [kid, secret] of Object.entries(value as Record<string, unknown>)) {
    if (!/^[A-Za-z0-9_-]{1,64}$/.test(kid) || typeof secret !== "string" || encoder.encode(secret).length < 32) {
      throw new Error("SESSION_KEYS_NOT_CONFIGURED");
    }
    keys[kid] = secret;
  }
  return keys;
}
export function createHttpLicenseReservationGateway(input: {
  baseUrl: string; hmacSecret: string; fetcher?: typeof fetch; nowSeconds?: () => number;
}): LicenseReservationGateway {
  const base = new URL(input.baseUrl);
  if (base.protocol !== "https:" && !base.hostname.match(/^(localhost|127\.0\.0\.1)$/)) {
    throw new Error("LICENSE_SERVER_HTTPS_REQUIRED");
  }
  if (encoder.encode(input.hmacSecret).length < 32) throw new Error("LICENSE_SERVER_HMAC_NOT_CONFIGURED");
  const fetcher = input.fetcher ?? fetch;
  const nowSeconds = input.nowSeconds ?? (() => Math.floor(Date.now() / 1000));
  async function request(
    method: "GET" | "POST",
    path: string,
    body?: Record<string, unknown>,
    sessionToken?: string,
  ): Promise<ReservationDto> {
    const raw = body === undefined ? "" : JSON.stringify(body);
    const headers = await signInternalRequest({
      method, pathAndQuery: path, body: raw, secret: input.hmacSecret,
      nowSeconds: nowSeconds(),
    });
    // The Backend GET poll route requires the customer session in a dedicated
    // header. It must never be embedded in the URL or query string.
    if (sessionToken !== undefined) headers.set("X-OUMIJIA-Session-Token", sessionToken);
    const init: RequestInit = {
      method, headers, redirect: "error", signal: AbortSignal.timeout(5000),
    };
    if (body !== undefined) init.body = raw;
    let response: Response;
    try {
      response = await fetcher(new URL(path, base), init);
    } catch {
      throw new LicenseServerError("LICENSE_SERVER_UNAVAILABLE", 503);
    }
    let payload: unknown;
    try { payload = await response.json(); } catch { throw new LicenseServerError("LICENSE_SERVER_BAD_RESPONSE", 502); }
    if (!response.ok) {
      const body = payload as { error?: { code?: string }; details?: unknown };
      const code = body?.error?.code ?? "LICENSE_SERVER_ERROR";
      const details = body?.details && typeof body.details === "object" && !Array.isArray(body.details)
        ? body.details as Record<string, unknown> : null;
      if (code === "LIMIT_REACHED") {
        const required = ["committed", "limit", "live", "period_end", "retry_after"];
        const keys = details ? Object.keys(details).sort() : [];
        const retryAfter = details?.retry_after;
        const committed = details?.committed;
        const live = details?.live;
        const limit = details?.limit;
        if (keys.join(",") !== required.join(",") ||
            typeof retryAfter !== "number" || !Number.isSafeInteger(retryAfter) || retryAfter < 0 ||
            typeof details?.period_end !== "string" || !Number.isFinite(Date.parse(details.period_end)) ||
            typeof committed !== "number" || !Number.isSafeInteger(committed) || committed < 0 ||
            typeof live !== "number" || !Number.isSafeInteger(live) || live < 0 ||
            typeof limit !== "number" || !Number.isSafeInteger(limit) || limit < 0) {
          throw new LicenseServerError("LICENSE_SERVER_BAD_RESPONSE", 502);
        }
      }
      throw new LicenseServerError(code, response.status, details);
    }
    const dto = payload as Partial<ReservationDto>;
    const validStates: ReservationDto["state"][] = ["RESERVED", "COMMITTED", "RELEASED", "EXPIRED"];
    if (!dto.reservation_id || !validStates.includes(dto.state as ReservationDto["state"]) || !dto.expires_at ||
        !Number.isFinite(Date.parse(dto.expires_at)) ||
        !/^[0-9a-f]{64}$/.test(dto.expected_sha256 ?? "") ||
        !Number.isSafeInteger(dto.expected_size_bytes) || (dto.expected_size_bytes ?? 0) <= 0) {
      throw new LicenseServerError("LICENSE_SERVER_BAD_RESPONSE", 502);
    }
    return dto as ReservationDto;
  }
  return {
    reserve: (v) => request("POST", "/internal/v1/reservations", v),
    get: (id, sessionToken) => request(
      "GET", "/internal/v1/reservations/" + encodeURIComponent(id), undefined, sessionToken,
    ),
    commit: (id, v) => request("POST", "/internal/v1/reservations/" + encodeURIComponent(id) + "/commit", v),
    release: (id, v) => request("POST", "/internal/v1/reservations/" + encodeURIComponent(id) + "/release", v),
  };
}
function parseSupportedClientVersions(raw: string | undefined): Set<string> | null {
  if (!raw) return null;
  if (raw.length > 8192) throw new Error("CLIENT_VERSION_POLICY_INVALID");
  let value: unknown;
  try { value = JSON.parse(raw); } catch { throw new Error("CLIENT_VERSION_POLICY_INVALID"); }
  if (!Array.isArray(value) || value.length < 1 || value.length > 256 ||
      value.some((item) => typeof item !== "string")) {
    throw new Error("CLIENT_VERSION_POLICY_INVALID");
  }
  const versions = new Set<string>();
  for (const version of value as string[]) {
    try { compareCanonicalClientVersions(version, version); }
    catch { throw new Error("CLIENT_VERSION_POLICY_INVALID"); }
    if (versions.has(version)) throw new Error("CLIENT_VERSION_POLICY_INVALID");
    versions.add(version);
  }
  return versions;
}
export function createDownloadLifecycleDependencies(env: DownloadLifecycleEnv): DownloadLifecycleDeps {
  if (!env.DB) throw new Error("DOWNLOAD_D1_NOT_CONFIGURED");
  const supportedVersions = parseSupportedClientVersions(env.SUPPORTED_CATALOG_CLIENT_VERSIONS_JSON);
  const ring = parseSessionKeyRing(env.SESSION_SIGNING_KEYS_JSON);
  if (!env.LICENSE_SERVER_BASE_URL || !env.LICENSE_SERVER_HMAC_SECRET) throw new Error("LICENSE_SERVER_NOT_CONFIGURED");
  const licenseServer = createHttpLicenseReservationGateway({
    baseUrl: env.LICENSE_SERVER_BASE_URL, hmacSecret: env.LICENSE_SERVER_HMAC_SECRET,
  });
  const r2Env: R2SigningEnv = {
    R2_ACCOUNT_ID: env.R2_ACCOUNT_ID, R2_BUCKET_NAME: env.R2_BUCKET_NAME,
    R2_ACCESS_KEY_ID: env.R2_ACCESS_KEY_ID, R2_SECRET_ACCESS_KEY: env.R2_SECRET_ACCESS_KEY,
  };
  if (!env.R2_ACCOUNT_ID || !/^[0-9a-f]{32}$/.test(env.R2_ACCOUNT_ID) ||
      !env.R2_BUCKET_NAME || !/^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$/.test(env.R2_BUCKET_NAME)) {
    throw new Error("R2_NOT_CONFIGURED");
  }
  return {
    db: env.DB,
    resolveSessionKey: (kid) => ring[kid] ?? null,
    licenseServer,
    expectedR2Host: env.R2_ACCOUNT_ID + ".r2.cloudflarestorage.com",
    expectedR2BucketName: env.R2_BUCKET_NAME,
    isClientSupported: supportedVersions ? (version) => supportedVersions.has(version) : undefined,
    signUrl: (sha, ttl) => createBlobPresignedUrl(r2Env, sha, "GET", ttl),
  };
}
async function all<T>(db: CatalogD1Database, sql: string, ...values: Array<string | number | null>): Promise<T[]> {
  const result = await db.prepare(sql).bind(...values).all<T>();
  if (!result.success || !Array.isArray(result.results)) throw new Error("D1_UNAVAILABLE");
  return result.results;
}
function nowIso(deps: DownloadLifecycleDeps): string {
  return deps.nowIso?.() ?? new Date((deps.nowSeconds?.() ?? Math.floor(Date.now() / 1000)) * 1000).toISOString();
}
async function authenticate(request: Request, deps: DownloadLifecycleDeps): Promise<SessionClaims> {
  const auth = request.headers.get("authorization") ?? "";
  if (!auth.startsWith("Bearer ") || auth.length <= 7 || auth.length > 4103) throw new LicenseServerError("UNAUTHORIZED", 401);
  const version = request.headers.get("X-OUMIJIA-Catalog-Client-Version") ?? "";
  try { compareCanonicalClientVersions(version, version); }
  catch (error) {
    if (error instanceof InvalidClientVersionError) throw new LicenseServerError("CLIENT_VERSION_REQUIRED", 400);
    throw error;
  }
  if (!deps.isClientSupported) throw new LicenseServerError("CLIENT_VERSION_POLICY_NOT_CONFIGURED", 503);
  if (!deps.isClientSupported(version)) throw new LicenseServerError("CLIENT_VERSION_UNSUPPORTED", 400);
  return verifySessionToken(auth.slice(7), {
    resolveKey: deps.resolveSessionKey,
    nowSeconds: deps.nowSeconds?.(),
    audience: "edz-catalog",
  });
}
async function resolveVersion(db: CatalogD1Database, versionId: string): Promise<DownloadableVersion> {
  // Searchability/eligibility is checked before cache availability. This keeps
  // withdrawn/quarantined versions out and lets PENDING_CACHE reach its own error.
  const rows = await all<DownloadableVersion>(db, [
    "SELECT av.version_id,av.sha256,av.size_bytes,b.object_key,ca.filename_original AS filename,",
    "CASE",
    "WHEN b.object_state='AVAILABLE' AND b.verified_sha256=av.sha256 AND b.verified_size_bytes=av.size_bytes THEN 'AVAILABLE'",
    "WHEN EXISTS (SELECT 1 FROM source_locations sl WHERE sl.version_id=av.version_id AND sl.availability_state='AVAILABLE') THEN 'PENDING_CACHE'",
    "ELSE 'UNAVAILABLE' END AS availability",
    "FROM v_catalog_searchable s",
    "JOIN artifact_versions av ON av.version_id=s.version_id",
    "JOIN catalog_artifacts ca ON ca.catalog_artifact_id=s.catalog_artifact_id",
    "LEFT JOIN blob_objects b ON b.blob_id=av.blob_id AND b.sha256=av.sha256 AND b.size_bytes=av.size_bytes",
    "WHERE s.version_id=? ORDER BY s.product_id LIMIT 1",
  ].join(" "), versionId);
  const row = rows[0];
  if (!row) {
    const known = await all<{ version_id: string }>(db,
      "SELECT version_id FROM artifact_versions WHERE version_id=? LIMIT 1", versionId);
    if (!known[0]) throw new LicenseServerError("NOT_FOUND", 404);
    throw new LicenseServerError("NOT_DOWNLOADABLE", 409);
  }
  if (row.availability === "PENDING_CACHE") throw new LicenseServerError("CACHE_PENDING", 503);
  if (row.availability === "UNAVAILABLE") throw new LicenseServerError("NOT_DOWNLOADABLE", 409);
  if (!Number.isSafeInteger(row.size_bytes) || row.size_bytes <= 0 ||
      !/^[0-9a-f]{64}$/.test(row.sha256)) throw new LicenseServerError("CATALOG_OBJECT_INVALID", 503);
  if (typeof row.object_key !== "string") throw new LicenseServerError("CATALOG_OBJECT_INVALID", 503);
  try { assertCanonicalBlobObjectKey(row.object_key, row.sha256); }
  catch { throw new LicenseServerError("CATALOG_OBJECT_INVALID", 503); }
  return row;
}
async function readBoundedRequestText(request: Request, maxBytes: number): Promise<string> {
  const contentLength = request.headers.get("content-length");
  if (contentLength !== null) {
    if (!/^\d+$/.test(contentLength)) throw new LicenseServerError("INVALID_REQUEST", 413);
    const declaredBytes = Number(contentLength);
    if (!Number.isSafeInteger(declaredBytes) || declaredBytes > maxBytes) {
      throw new LicenseServerError("INVALID_REQUEST", 413);
    }
  }
  if (!request.body) return "";
  const reader = request.body.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  try {
    while (true) {
      const next = await reader.read();
      if (next.done) break;
      total += next.value.byteLength;
      if (total > maxBytes) {
        try { await reader.cancel(); } catch { /* Preserve the bounded-size failure. */ }
        throw new LicenseServerError("INVALID_REQUEST", 413);
      }
      chunks.push(next.value);
    }
  } finally {
    reader.releaseLock();
  }
  const bytes = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, offset);
    offset += chunk.byteLength;
  }
  try {
    return new TextDecoder("utf-8", { fatal: true }).decode(bytes);
  } catch {
    throw new LicenseServerError("INVALID_REQUEST", 400);
  }
}
function parseCreateBody(raw: string): { version_id: string } {
  if (raw.length > 2048) throw new LicenseServerError("INVALID_REQUEST", 413);
  let value: unknown;
  try { value = JSON.parse(raw); } catch { throw new LicenseServerError("INVALID_REQUEST", 400); }
  if (!value || typeof value !== "object" || Array.isArray(value)) throw new LicenseServerError("INVALID_REQUEST", 400);
  const body = value as Record<string, unknown>;
  if (Object.keys(body).length !== 1 || typeof body.version_id !== "string" ||
      !/^[A-Za-z0-9_-]{8,128}$/.test(body.version_id)) throw new LicenseServerError("INVALID_REQUEST", 400);
  return { version_id: body.version_id };
}
function parseCommitBody(raw: string): { sha256: string; size_bytes: number } {
  if (raw.length > 1024) throw new LicenseServerError("INVALID_REQUEST", 413);
  let value: unknown;
  try { value = JSON.parse(raw); } catch { throw new LicenseServerError("INVALID_REQUEST", 400); }
  if (!value || typeof value !== "object" || Array.isArray(value)) throw new LicenseServerError("INVALID_REQUEST", 400);
  const body = value as Record<string, unknown>;
  if (Object.keys(body).length !== 2 || !/^[0-9a-f]{64}$/.test(String(body.sha256 ?? "")) ||
      typeof body.size_bytes !== "number" || !Number.isSafeInteger(body.size_bytes) || body.size_bytes <= 0) {
    throw new LicenseServerError("INVALID_REQUEST", 400);
  }
  return { sha256: body.sha256 as string, size_bytes: body.size_bytes };
}
function mapLicenseError(error: LicenseServerError): { status: number; code: string; retryable: boolean } {
  const map: Record<string, { status: number; code: string; retryable: boolean }> = {
    INVALID_LICENSE_KEY: { status: 403, code: "LICENSE_REQUIRED", retryable: false },
    UNKNOWN_LICENSE: { status: 403, code: "LICENSE_REQUIRED", retryable: false },
    LICENSE_EXPIRED: { status: 403, code: "LICENSE_REQUIRED", retryable: false },
    LICENSE_REVOKED: { status: 403, code: "LICENSE_REQUIRED", retryable: false },
    DEVICE_MISMATCH: { status: 403, code: "DEVICE_MISMATCH", retryable: false },
    UNAUTHORIZED: { status: 401, code: "UNAUTHORIZED", retryable: false },
    UNAUTHORIZED_REVOKED: { status: 401, code: "UNAUTHORIZED", retryable: false },
    UNAUTHORIZED_EXPIRED: { status: 401, code: "SESSION_EXPIRED", retryable: false },
    LIMIT_REACHED: { status: 429, code: "LIMIT_REACHED", retryable: true },
    QUOTA_EXHAUSTED: { status: 429, code: "LIMIT_REACHED", retryable: false },
    IDEMPOTENCY_CONFLICT: { status: 409, code: "IDEMPOTENCY_CONFLICT", retryable: false },
    HASH_MISMATCH: { status: 422, code: "HASH_MISMATCH", retryable: false },
    COMMIT_CONFLICT: { status: 409, code: "COMMIT_CONFLICT", retryable: false },
    // The Owner-approved contract requires a COMMITTED DTO/200 no-op.
    // Treat a legacy Backend rejection as an upstream contract mismatch, not as
    // a public release outcome and never synthesize success without its DTO.
    CANNOT_RELEASE_COMMITTED: { status: 502, code: "LICENSE_SERVER_CONTRACT_MISMATCH", retryable: false },
    RESERVATION_NOT_ACTIVE: { status: 409, code: "RESERVATION_NOT_ACTIVE", retryable: false },
    RESERVATION_EXPIRED: { status: 410, code: "RESERVATION_EXPIRED", retryable: false },
    RESERVATION_EXPIRING: { status: 409, code: "RESERVATION_EXPIRING", retryable: false },
    R2_NOT_CONFIGURED: { status: 503, code: "R2_NOT_CONFIGURED", retryable: false },
    R2_SIGNING_UNAVAILABLE: { status: 503, code: "R2_SIGNING_UNAVAILABLE", retryable: true },
    R2_URL_POLICY: { status: 502, code: "R2_URL_POLICY", retryable: false },
    RESERVATION_INVALID: { status: 502, code: "RESERVATION_INVALID", retryable: false },
    LICENSE_SERVER_UNAVAILABLE: { status: 503, code: "LICENSE_SERVER_UNAVAILABLE", retryable: true },
    LICENSE_SERVER_BAD_RESPONSE: { status: 502, code: "LICENSE_SERVER_BAD_RESPONSE", retryable: true },
    NOT_FOUND: { status: 404, code: "NOT_FOUND", retryable: false },
    NOT_DOWNLOADABLE: { status: 409, code: "NOT_DOWNLOADABLE", retryable: false },
    CACHE_PENDING: { status: 503, code: "CACHE_PENDING", retryable: true },
    CLIENT_VERSION_POLICY_NOT_CONFIGURED: { status: 503, code: "CLIENT_VERSION_POLICY_NOT_CONFIGURED", retryable: false },
  };
  return map[error.code] ?? { status: error.status >= 500 ? 503 : error.status, code: error.code, retryable: error.status >= 500 };
}
async function loadById(db: CatalogD1Database, downloadId: string): Promise<DownloadLifecycleRow | null> {
  const rows = await all<DownloadLifecycleRow>(db,
    "SELECT * FROM customer_download_reservations WHERE download_id=?", downloadId);
  return rows[0] ?? null;
}
async function reconcileTerminalReservation(
  db: CatalogD1Database, row: DownloadLifecycleRow, dto: ReservationDto, updatedAt: string,
): Promise<void> {
  if (dto.state === "RESERVED") return;
  if (dto.state === "COMMITTED") {
    // A COMMITTED reservation can only be returned by the License Server after
    // exact expected SHA/size verification, so mirror those trusted expected values.
    await all(db,
      "UPDATE customer_download_reservations SET state='COMMITTED',committed_sha256=expected_sha256," +
      "committed_size_bytes=expected_size_bytes,updated_at=? " +
      "WHERE download_id=? AND reservation_id=? AND state IN ('RESERVED','DOWNLOADING')",
      updatedAt, row.download_id, row.reservation_id);
    return;
  }
  await all(db,
    "UPDATE customer_download_reservations SET state=?,updated_at=? " +
    "WHERE download_id=? AND reservation_id=? AND state IN ('RESERVED','DOWNLOADING')",
    dto.state, updatedAt, row.download_id, row.reservation_id);
}
async function persistReservation(db: CatalogD1Database, input: {
  dto: ReservationDto; claims: SessionClaims; version: DownloadableVersion; idempotencyKey: string; now: string;
}): Promise<DownloadLifecycleRow> {
  const { dto, claims, version, idempotencyKey, now } = input;
  if (!["RESERVED", "COMMITTED", "RELEASED", "EXPIRED"].includes(dto.state) ||
      dto.expected_sha256 !== version.sha256 || dto.expected_size_bytes !== version.size_bytes ||
      !/^res_[A-Za-z0-9_-]{8,128}$/.test(dto.reservation_id)) {
    throw new LicenseServerError("LICENSE_SERVER_RESERVATION_MISMATCH", 502);
  }
  await all(db, [
    "INSERT INTO customer_download_reservations(download_id,reservation_id,license_ref,device_hash,version_id,idempotency_key,",
    "expected_sha256,expected_size_bytes,filename,state,expires_at,created_at,updated_at,committed_sha256,committed_size_bytes)",
    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,NULL,NULL) ON CONFLICT(license_ref,idempotency_key) DO NOTHING RETURNING download_id",
  ].join(" ").replace(/\s+/g," "), dto.reservation_id, dto.reservation_id, claims.sub, claims.dev,
     version.version_id, idempotencyKey, version.sha256, version.size_bytes, version.filename,
     dto.state, dto.expires_at, now, now);
  const row = await loadById(db, dto.reservation_id);
  if (!row || row.license_ref !== claims.sub || row.device_hash !== claims.dev ||
      row.version_id !== version.version_id || row.expected_sha256 !== version.sha256 ||
      row.expected_size_bytes !== version.size_bytes || row.idempotency_key !== idempotencyKey) {
    throw new LicenseServerError("IDEMPOTENCY_CONFLICT", 409);
  }
  return row;
}
async function issueUrl(
  row: DownloadLifecycleRow, deps: DownloadLifecycleDeps, successStatus = 200,
): Promise<Response> {
  const nowText = nowIso(deps);
  const now = Date.parse(nowText);
  const expiry = Date.parse(row.expires_at);
  if (!Number.isFinite(now) || !Number.isFinite(expiry)) {
    throw new LicenseServerError("RESERVATION_INVALID", 502);
  }
  if (expiry <= now) return json(410, null, "RESERVATION_EXPIRED");

  // Keep at least one second between the signed URL expiry and reservation expiry.
  // The R2 signer accepts 30–300 seconds, so a reservation with too little life
  // remaining is not safe to issue a new URL against.
  const remainingSeconds = Math.floor((expiry - now) / 1000);
  const ttlSeconds = Math.min(300, remainingSeconds - 1);
  if (ttlSeconds < 30) return json(409, null, "RESERVATION_EXPIRING");

  if (!/^[0-9a-f]{32}\.r2\.cloudflarestorage\.com$/.test(deps.expectedR2Host) ||
      !/^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$/.test(deps.expectedR2BucketName)) {
    throw new LicenseServerError("R2_NOT_CONFIGURED", 503);
  }

  let signed: SignedR2Url | null;
  try {
    signed = await deps.signUrl(row.expected_sha256, ttlSeconds);
  } catch {
    // Signing/configuration failures are errors, not proof that the reservation
    // is merely waiting for a deferred URL.
    throw new LicenseServerError("R2_SIGNING_UNAVAILABLE", 503);
  }
  if (signed === null) {
    // 202 is reserved for an explicit deferred response from the signer.
    return json(202, {
      download_id: row.download_id, state: "RESERVED", expires_at: row.expires_at,
      url: null, expected_sha256: row.expected_sha256, expected_size_bytes: row.expected_size_bytes,
      content_disposition_filename: row.filename,
    });
  }

  let url: URL;
  try { url = new URL(signed.url); }
  catch { throw new LicenseServerError("R2_URL_POLICY", 502); }
  const urlExpiry = Date.parse(signed.expires_at);
  const expectedPath = "/" + deps.expectedR2BucketName + "/" + blobObjectKey(row.expected_sha256);
  if (signed.method !== "GET" || url.protocol !== "https:" ||
      url.hostname !== deps.expectedR2Host || url.pathname !== expectedPath ||
      url.username !== "" || url.password !== "" || url.hash !== "" ||
      !Number.isFinite(urlExpiry) || urlExpiry <= now || urlExpiry >= expiry ||
      urlExpiry > now + (ttlSeconds + 2) * 1000) {
    throw new LicenseServerError("R2_URL_POLICY", 502);
  }

  // Do not turn D1 state-write failures into a misleading 202. The caller must
  // retry GET with the same download_id and let the reservation authority reconcile.
  await all(deps.db,
    "UPDATE customer_download_reservations SET state='DOWNLOADING',updated_at=? WHERE download_id=? AND state='RESERVED'",
    nowText, row.download_id);
  return json(successStatus, {
    download_id: row.download_id, state: "DOWNLOADING", expires_at: row.expires_at,
    url: signed.url, url_expires_at: signed.expires_at,
    expected_sha256: row.expected_sha256, expected_size_bytes: row.expected_size_bytes,
    content_disposition_filename: row.filename, required_headers: signed.required_headers,
  });
}
export async function handleDownloadLifecycleCandidate(
  request: Request, deps: DownloadLifecycleDeps,
): Promise<Response> {
  try {
    if (request.method !== "GET" && request.method !== "POST" && request.method !== "DELETE") {
      return json(405, null, "METHOD_NOT_ALLOWED");
    }
    const url = new URL(request.url);
    const path = url.pathname.replace(/\/+$/, "") || "/";
    const create = request.method === "POST" && path === "/api/v1/downloads";
    const commitMatch = request.method === "POST" ? path.match(/^\/api\/v1\/downloads\/([A-Za-z0-9_-]{8,128})\/commit$/) : null;
    const itemMatch = path.match(/^\/api\/v1\/downloads\/([A-Za-z0-9_-]{8,128})$/);
    if (!create && !commitMatch && !(itemMatch && (request.method === "GET" || request.method === "DELETE"))) {
      return json(404, null, "NOT_FOUND");
    }
    const claims = await authenticate(request, deps);
    if (create) {
      const idem = request.headers.get("Idempotency-Key") ?? "";
      if (!/^[A-Za-z0-9_-]{8,128}$/.test(idem)) return json(400, null, "IDEMPOTENCY_KEY_REQUIRED");
      const body = parseCreateBody(await readBoundedRequestText(request, 2048));
      const version = await resolveVersion(deps.db, body.version_id);
      const existingRows = await all<DownloadLifecycleRow>(deps.db,
        "SELECT * FROM customer_download_reservations WHERE license_ref=? AND idempotency_key=?",
        claims.sub, idem);
      const existing = existingRows[0];
      if (existing && (existing.version_id !== version.version_id ||
          existing.expected_sha256 !== version.sha256 || existing.expected_size_bytes !== version.size_bytes)) {
        return json(409, null, "IDEMPOTENCY_CONFLICT");
      }
      const dto = await deps.licenseServer.reserve({
        session_token: request.headers.get("authorization")!.slice(7),
        version_id: version.version_id, idempotency_key: idem,
        expected_sha256: version.sha256, expected_size_bytes: version.size_bytes,
      });
      const row = await persistReservation(deps.db, {
        dto, claims, version, idempotencyKey: idem, now: nowIso(deps),
      });
      await reconcileTerminalReservation(deps.db, row, dto, nowIso(deps));
      if (dto.state === "EXPIRED") return json(410, null, "RESERVATION_EXPIRED");
      if (dto.state === "RELEASED") return json(409, null, "RESERVATION_NOT_ACTIVE");
      if (dto.state === "COMMITTED") return json(200, { download_id: row.download_id, state: "COMMITTED", expires_at: row.expires_at });
      return await issueUrl(row, deps, existing ? 200 : 201);
    }
    const downloadId = (commitMatch?.[1] ?? itemMatch?.[1]) as string;
    const row = await loadById(deps.db, downloadId);
    if (!row) return json(404, null, "NOT_FOUND");
    if (row.license_ref !== claims.sub || row.device_hash !== claims.dev) return json(403, null, "FORBIDDEN");
    if (commitMatch) {
      const body = parseCommitBody(await readBoundedRequestText(request, 1024));
      const dto = await deps.licenseServer.commit(downloadId, {
        session_token: request.headers.get("authorization")!.slice(7),
        sha256: body.sha256, size_bytes: body.size_bytes,
      });
      // The License Server owns reservation terminal state. Reconcile monotonically so
      // a stale/late response cannot downgrade RELEASED/EXPIRED/COMMITTED in the D1 mirror.
      await reconcileTerminalReservation(deps.db, row, dto, nowIso(deps));
      return json(200, { download_id: downloadId, state: dto.state });
    }
    if (request.method === "DELETE") {
      const dto = await deps.licenseServer.release(downloadId, {
        session_token: request.headers.get("authorization")!.slice(7), reason: "CLIENT_CANCELLED",
      });
      // COMMITTED release is an Owner-approved no-op. Reconcile using the same
      // guarded transition as GET so COMMITTED remains terminal and its verified
      // SHA/size evidence is retained even when the D1 mirror was stale.
      await reconcileTerminalReservation(deps.db, row, dto, nowIso(deps));
      return json(200, { download_id: downloadId, state: dto.state });
    }
    if (row.state === "COMMITTED") return json(200, { download_id: downloadId, state: "COMMITTED", expires_at: row.expires_at });
    if (row.state === "RELEASED") return json(409, null, "RESERVATION_NOT_ACTIVE");
    if (row.state === "EXPIRED") return json(410, null, "RESERVATION_EXPIRED");

    // The Backend is authoritative for the terminal state. Poll it before using
    // the D1 expiry mirror or resolving current catalogue visibility: a commit
    // may have succeeded just before expiry while the Worker response was lost.
    const dto = await deps.licenseServer.get(
      downloadId, request.headers.get("authorization")!.slice(7),
    );
    if (dto.reservation_id !== row.reservation_id || dto.expected_sha256 !== row.expected_sha256 ||
        dto.expected_size_bytes !== row.expected_size_bytes) throw new LicenseServerError("LICENSE_SERVER_RESERVATION_MISMATCH", 502);
    await reconcileTerminalReservation(deps.db, row, dto, nowIso(deps));
    if (dto.state === "EXPIRED") return json(410, null, "RESERVATION_EXPIRED");
    if (dto.state === "RELEASED") return json(409, null, "RESERVATION_NOT_ACTIVE");
    if (dto.state === "COMMITTED") return json(200, { download_id: downloadId, state: "COMMITTED", expires_at: dto.expires_at });
    if (Date.parse(dto.expires_at) <= Date.parse(nowIso(deps))) return json(410, null, "RESERVATION_EXPIRED");

    const version = await resolveVersion(deps.db, row.version_id);
    return await issueUrl({ ...row, filename: version.filename, expires_at: dto.expires_at }, deps);
  } catch (error) {
    if (error instanceof LicenseServerError) {
      const mapped = mapLicenseError(error);
      return json(mapped.status, null, mapped.code, mapped.retryable, error.details);
    }
    const e = error as { code?: string };
    if (e?.code === "SESSION_EXPIRED" || e?.code === "INVALID_SESSION" ||
        e?.code === "SESSION_AUDIENCE_INVALID" || e?.code === "UNAUTHORIZED") {
      return json(401, null, e.code);
    }
    if (error instanceof Error && error.message === "D1_UNAVAILABLE") return json(503, null, "DEPENDENCY_UNAVAILABLE", true);
    return json(500, null, "INTERNAL", true);
  }
}
