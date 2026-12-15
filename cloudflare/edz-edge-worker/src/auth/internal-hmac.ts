import type { D1Result, D1Statement } from "../catalog/repository";

export interface InternalAuthStatement extends D1Statement {
  bind(...values: Array<string | number | null>): InternalAuthStatement;
  all<T>(): Promise<D1Result<T>>;
}
export interface InternalAuthDatabase {
  prepare(sql: string): InternalAuthStatement;
  batch<T = unknown>(statements: InternalAuthStatement[]): Promise<Array<D1Result<T>>>;
}
export type InternalHmacEnv = {
  DB: InternalAuthDatabase;
  INTERNAL_HMAC_SECRET?: string;
  INTERNAL_HMAC_PREVIOUS_SECRET?: string;
  /** JSON map of service-key kid -> UTF-8 secret. Used by the device-key event channel. */
  INTERNAL_HMAC_KEYS_JSON?: string;
};
export type InternalHmacIdentity = { nonce: string; timestamp: number; body: Uint8Array };

export class InternalHmacError extends Error {
  readonly code: string;
  readonly status: number;
  constructor(code: string, message: string, status = 401) {
    super(message); this.name = "InternalHmacError"; this.code = code; this.status = status;
  }
}
const encoder = new TextEncoder();
const MAX_BODY_BYTES = 64 * 1024;
const CLOCK_SKEW_SECONDS = 300;
const NONCE_RETENTION_SECONDS = 600;
const NONCE_FORMAT = /^[A-Za-z0-9_-]{8,64}$/;
const SIGNATURE_FORMAT = /^[0-9a-f]{64}$/;

function hexToBytes(value: string): Uint8Array {
  return Uint8Array.from(value.match(/.{2}/g) ?? [], (part) => Number.parseInt(part, 16));
}
function bytesToHex(value: ArrayBuffer | Uint8Array): string {
  const bytes = value instanceof Uint8Array ? value : new Uint8Array(value);
  return [...bytes].map((byte) => byte.toString(16).padStart(2, "0")).join("");
}
async function sha256Hex(bytes: Uint8Array): Promise<string> {
  return bytesToHex(await crypto.subtle.digest("SHA-256", bytes));
}
async function importHmacKey(secret: string): Promise<CryptoKey> {
  const bytes = encoder.encode(secret);
  if (bytes.length < 32) {
    throw new InternalHmacError("INTERNAL_AUTH_NOT_CONFIGURED",
      "Internal HMAC authentication is not configured.", 503);
  }
  return crypto.subtle.importKey("raw", bytes, { name: "HMAC", hash: "SHA-256" }, false, ["sign", "verify"]);
}
export function canonicalInternalHmacInput(
  method: string, pathAndQuery: string, timestamp: string, nonce: string, bodySha256Hex: string,
): Uint8Array {
  if (!pathAndQuery.startsWith("/") || pathAndQuery.startsWith("//")) {
    throw new InternalHmacError("INVALID_INTERNAL_PATH", "The internal request path is invalid.");
  }
  return encoder.encode([
    method.toUpperCase(), pathAndQuery, timestamp, nonce, bodySha256Hex,
  ].join("\n"));
}
function parseKeyRing(raw: string | undefined): Record<string, string> {
  if (!raw || raw.length > 16384) {
    throw new InternalHmacError("INTERNAL_AUTH_NOT_CONFIGURED", "Internal HMAC key ring is not configured.", 503);
  }
  let value: unknown;
  try { value = JSON.parse(raw); }
  catch { throw new InternalHmacError("INTERNAL_AUTH_NOT_CONFIGURED", "Internal HMAC key ring is invalid.", 503); }
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new InternalHmacError("INTERNAL_AUTH_NOT_CONFIGURED", "Internal HMAC key ring is invalid.", 503);
  }
  const keys: Record<string, string> = {};
  for (const [kid, secret] of Object.entries(value as Record<string, unknown>)) {
    if (!/^[A-Za-z0-9_-]{1,64}$/.test(kid) || typeof secret !== "string" || encoder.encode(secret).length < 32) {
      throw new InternalHmacError("INTERNAL_AUTH_NOT_CONFIGURED", "Internal HMAC key ring is invalid.", 503);
    }
    keys[kid] = secret;
  }
  return keys;
}
export async function signInternalRequest(input: {
  method: string; pathAndQuery: string; body: Uint8Array | string; secret: string;
  nowSeconds?: number; nonce?: string; kid?: string;
}): Promise<Headers> {
  const bodyBytes = typeof input.body === "string" ? encoder.encode(input.body) : input.body;
  if (bodyBytes.byteLength > MAX_BODY_BYTES) {
    throw new InternalHmacError("INVALID_REQUEST_SIZE", "Internal request body exceeds 64 KiB.", 413);
  }
  const timestamp = String(input.nowSeconds ?? Math.floor(Date.now() / 1000));
  const nonce = input.nonce ?? encodeNonce(crypto.getRandomValues(new Uint8Array(18)));
  if (!/^(?:0|[1-9][0-9]{0,11})$/.test(timestamp) || !NONCE_FORMAT.test(nonce)) {
    throw new InternalHmacError("INVALID_INTERNAL_AUTH_INPUT", "Internal signing inputs are invalid.", 400);
  }
  const digest = await sha256Hex(bodyBytes);
  const canonical = canonicalInternalHmacInput(input.method, input.pathAndQuery, timestamp, nonce, digest);
  const key = await importHmacKey(input.secret);
  const signature = bytesToHex(await crypto.subtle.sign("HMAC", key, canonical));
  const headers = new Headers({
    "X-OUMIJIA-Timestamp": timestamp,
    "X-OUMIJIA-Nonce": nonce,
    "X-OUMIJIA-Signature": signature,
    "Content-Type": "application/json",
  });
  if (input.kid) headers.set("X-OUMIJIA-Kid", input.kid);
  return headers;
}
function encodeNonce(bytes: Uint8Array): string {
  let binary = ""; for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/=/g, "").replace(/\+/g, "-").replace(/\//g, "_");
}
async function nonceWasUsed(db: InternalAuthDatabase, nonce: string, nowIso: string): Promise<boolean> {
  const result = await db.prepare(
    "SELECT nonce FROM internal_request_nonces WHERE nonce = ? AND expires_at > ? LIMIT 1",
  ).bind(nonce, nowIso).all<{ nonce: string }>();
  if (!result.success) {
    throw new InternalHmacError("INTERNAL_AUTH_STORE_UNAVAILABLE",
      "Internal request replay protection is unavailable.", 503);
  }
  return result.results.length > 0;
}
/**
 * Verifies the raw request body and stores its nonce atomically in D1.
 * The optional KID-bound mode is required for Backend device-key event batches.
 * Legacy current/previous secret mode remains only for the existing singleton route.
 */
export async function verifyInternalHmacRequest(
  request: Request,
  env: InternalHmacEnv,
  options: { nowSeconds?: number; requireKid?: boolean } = {},
): Promise<InternalHmacIdentity> {
  const timestampHeader = request.headers.get("X-OUMIJIA-Timestamp") ?? "";
  const nonce = request.headers.get("X-OUMIJIA-Nonce") ?? "";
  const signature = request.headers.get("X-OUMIJIA-Signature") ?? "";
  const kid = request.headers.get("X-OUMIJIA-Kid") ?? "";
  if (
    !/^(?:0|[1-9][0-9]{0,11})$/.test(timestampHeader) ||
    !NONCE_FORMAT.test(nonce) || !SIGNATURE_FORMAT.test(signature)
  ) throw new InternalHmacError("UNAUTHORIZED", "Internal request authentication failed.");
  if (options.requireKid && !/^[A-Za-z0-9_-]{1,64}$/.test(kid)) {
    throw new InternalHmacError("UNAUTHORIZED", "Internal request key identifier is required.");
  }
  const timestamp = Number(timestampHeader);
  const nowSeconds = options.nowSeconds ?? Math.floor(Date.now() / 1000);
  if (!Number.isSafeInteger(timestamp) || Math.abs(nowSeconds - timestamp) > CLOCK_SKEW_SECONDS) {
    throw new InternalHmacError("UNAUTHORIZED_STALE", "Internal request timestamp is outside the allowed window.");
  }
  const contentLength = request.headers.get("Content-Length");
  if (contentLength && (!/^\d+$/.test(contentLength) || Number(contentLength) > MAX_BODY_BYTES)) {
    throw new InternalHmacError("INVALID_REQUEST_SIZE", "Internal request body exceeds 64 KiB.", 413);
  }
  const body = new Uint8Array(await request.clone().arrayBuffer());
  if (body.byteLength > MAX_BODY_BYTES) {
    throw new InternalHmacError("INVALID_REQUEST_SIZE", "Internal request body exceeds 64 KiB.", 413);
  }
  const url = new URL(request.url);
  const canonical = canonicalInternalHmacInput(
    request.method, url.pathname + url.search, timestampHeader, nonce, await sha256Hex(body),
  );
  let secrets: string[];
  if (kid) {
    const keys = parseKeyRing(env.INTERNAL_HMAC_KEYS_JSON);
    const selected = keys[kid];
    if (!selected) throw new InternalHmacError("UNAUTHORIZED_KID", "Internal request key identifier is unknown.");
    secrets = [selected];
  } else {
    if (options.requireKid) throw new InternalHmacError("UNAUTHORIZED", "Internal request key identifier is required.");
    secrets = [env.INTERNAL_HMAC_SECRET, env.INTERNAL_HMAC_PREVIOUS_SECRET]
      .filter((value): value is string => typeof value === "string" && value.length > 0);
    if (secrets.length === 0) {
      throw new InternalHmacError("INTERNAL_AUTH_NOT_CONFIGURED",
        "Internal HMAC authentication is not configured.", 503);
    }
  }
  const signatureBytes = hexToBytes(signature);
  let verified = false;
  for (const secret of secrets) {
    const key = await importHmacKey(secret);
    verified = (await crypto.subtle.verify("HMAC", key, signatureBytes, canonical)) || verified;
  }
  if (!verified) throw new InternalHmacError("UNAUTHORIZED", "Internal request authentication failed.");

  const nowIso = new Date(nowSeconds * 1000).toISOString();
  const expiresAt = new Date((nowSeconds + NONCE_RETENTION_SECONDS) * 1000).toISOString();
  try {
    const cleanup = env.DB.prepare("DELETE FROM internal_request_nonces WHERE expires_at <= ?").bind(nowIso);
    const insert = env.DB.prepare(
      "INSERT INTO internal_request_nonces(nonce, seen_at, expires_at) VALUES (?, ?, ?) RETURNING nonce",
    ).bind(nonce, nowIso, expiresAt);
    const result = await env.DB.batch([cleanup, insert]);
    if (result.length !== 2 || !result[1]?.success || result[1].results.length !== 1) {
      throw new InternalHmacError("INTERNAL_AUTH_STORE_UNAVAILABLE",
        "Internal request replay protection is unavailable.", 503);
    }
  } catch (error) {
    if (error instanceof InternalHmacError) throw error;
    if (await nonceWasUsed(env.DB, nonce, nowIso)) {
      throw new InternalHmacError("UNAUTHORIZED_REPLAY", "The internal request nonce has already been used.");
    }
    throw new InternalHmacError("INTERNAL_AUTH_STORE_UNAVAILABLE",
      "Internal request replay protection is unavailable.", 503);
  }
  return { nonce, timestamp, body };
}
