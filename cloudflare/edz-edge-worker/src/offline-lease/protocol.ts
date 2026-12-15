export type OfflineLeaseClaims = {
  v: 2;
  typ: "offline-lease";
  iss: "oumijia-license-server";
  aud: "oumijia-catalog";
  kid: string;
  sub: string;
  dev: string;
  plan: string;
  period_start: number;
  period_end: number;
  period_index: number;
  grant_id: string;
  lease_id: string;
  credits_granted: number;
  iat: number;
  exp: number;
};
export type RevocationEvent = {
  sequence: number; event_id: string; grant_id: string; lease_id: string;
  license_id: string; device_hash: string; revoked_at: string; reason: string; signature: string;
};
export type OfflineLeaseKeyResolver =
  (kid: string) => string | Uint8Array | null | Promise<string | Uint8Array | null>;

export class OfflineLeaseError extends Error {
  readonly code: string;
  constructor(code: string, message = code) {
    super(message); this.name = "OfflineLeaseError"; this.code = code;
  }
}

const encoder = new TextEncoder();
const decoder = new TextDecoder("utf-8", { fatal: true });
export const OFFLINE_LEASE_PREFIX = "oumj-lease1";
export const REVOCATION_DOMAIN = "oumj-revocation1";
export const DEVICE_PROOF_PREFIX = "oumj-device-proof1";
const MAX_LEASE_LENGTH = 8192;
const MAX_LEASE_TTL_SECONDS = 72 * 60 * 60;
const IDENTITY_FIELDS = [
  "grant_id", "lease_id", "license_id", "device_hash", "revoked_at", "reason",
] as const;

function sortedJsonValue(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(sortedJsonValue);
  if (value && typeof value === "object") {
    const record = value as Record<string, unknown>;
    return Object.fromEntries(Object.keys(record).sort().map(
      (key) => [key, sortedJsonValue(record[key])],
    ));
  }
  return value;
}
/** Mirrors Python json.dumps(sort_keys=True, separators=(",", ":"), ensure_ascii=False). */
export function canonicalJson(value: unknown): string {
  return JSON.stringify(sortedJsonValue(value)) ?? "null";
}
function encodeBase64Url(bytes: Uint8Array): string {
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/=/g, "").replace(/\+/g, "-").replace(/\//g, "_");
}
function decodeBase64Url(value: string, code = "LEASE_INVALID"): Uint8Array {
  if (!value || !/^[A-Za-z0-9_-]+$/.test(value)) throw new OfflineLeaseError(code);
  const padded = value.replace(/-/g, "+").replace(/_/g, "/") +
    "=".repeat((4 - value.length % 4) % 4);
  let decoded: Uint8Array;
  try { decoded = Uint8Array.from(atob(padded), (c) => c.charCodeAt(0)); }
  catch { throw new OfflineLeaseError(code); }
  if (encodeBase64Url(decoded) !== value) throw new OfflineLeaseError(code);
  return decoded;
}
function hexToBytes(value: string, length = 32): Uint8Array {
  if (value.length !== length * 2 || !/^[0-9a-f]+$/.test(value)) {
    throw new OfflineLeaseError("LEASE_UNKNOWN_KID");
  }
  return Uint8Array.from(value.match(/.{2}/g) ?? [], (part) => Number.parseInt(part, 16));
}
function boundedString(value: unknown, max = 128): value is string {
  return typeof value === "string" && value.length > 0 && value.length <= max &&
    !/[\r\n\0]/.test(value);
}
function integer(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value);
}
function validateClaims(value: unknown, now: number, audience: string): OfflineLeaseClaims {
  if (!value || typeof value !== "object" || Array.isArray(value)) throw new OfflineLeaseError("LEASE_CLAIMS");
  const c = value as Partial<OfflineLeaseClaims>;
  if (
    c.v !== 2 || c.typ !== "offline-lease" || c.iss !== "oumijia-license-server" ||
    !boundedString(c.kid, 64) || !boundedString(c.sub) || !boundedString(c.dev) ||
    !boundedString(c.plan, 64) || !boundedString(c.grant_id) || !boundedString(c.lease_id) ||
    !integer(c.period_start) || !integer(c.period_end) || !integer(c.period_index) ||
    !integer(c.credits_granted) || !integer(c.iat) || !integer(c.exp) ||
    c.period_start! < 0 || c.period_end! <= c.period_start! ||
    c.period_index! < 0 || c.credits_granted! < 0
  ) throw new OfflineLeaseError("LEASE_CLAIMS");
  if (c.aud !== audience) throw new OfflineLeaseError("LEASE_AUDIENCE");
  if (
    c.iat! >= c.exp! || c.exp! > c.period_end! ||
    c.exp! - c.iat! > MAX_LEASE_TTL_SECONDS
  ) throw new OfflineLeaseError("LEASE_PERIOD");
  if (c.exp! <= now) throw new OfflineLeaseError("LEASE_EXPIRED");
  if (c.iat! > now + 300) throw new OfflineLeaseError("LEASE_IAT_FUTURE");
  return c as OfflineLeaseClaims;
}

/** Verifies oumj-lease1.<canonical-payload-b64url>.<Ed25519-signature-b64url>. */
export async function verifyOfflineLease(
  token: string,
  options: {
    resolveKey: OfflineLeaseKeyResolver; nowSeconds?: number;
    audience?: string; expectedDeviceHash?: string;
  },
): Promise<OfflineLeaseClaims> {
  if (typeof token !== "string" || token.length > MAX_LEASE_LENGTH) throw new OfflineLeaseError("LEASE_INVALID");
  const parts = token.split(".");
  if (parts.length !== 3 || parts[0] !== OFFLINE_LEASE_PREFIX) throw new OfflineLeaseError("LEASE_INVALID");
  const payloadBytes = decodeBase64Url(parts[1]);
  const signature = decodeBase64Url(parts[2]);
  if (signature.length !== 64) throw new OfflineLeaseError("LEASE_INVALID_SIGNATURE");
  let payload: unknown;
  let payloadText: string;
  try { payloadText = decoder.decode(payloadBytes); payload = JSON.parse(payloadText); }
  catch { throw new OfflineLeaseError("LEASE_CLAIMS"); }
  if (canonicalJson(payload) !== payloadText) throw new OfflineLeaseError("LEASE_INVALID");
  if (!payload || typeof payload !== "object" || Array.isArray(payload)) throw new OfflineLeaseError("LEASE_CLAIMS");
  const kid = (payload as Partial<OfflineLeaseClaims>).kid;
  if (!boundedString(kid, 64)) throw new OfflineLeaseError("LEASE_CLAIMS");
  const resolved = await options.resolveKey(kid);
  if (!resolved) throw new OfflineLeaseError("LEASE_UNKNOWN_KID");
  const publicKey = typeof resolved === "string" ? hexToBytes(resolved) : resolved;
  if (publicKey.length !== 32) throw new OfflineLeaseError("LEASE_UNKNOWN_KID");
  let key: CryptoKey;
  try { key = await crypto.subtle.importKey("raw", publicKey, { name: "Ed25519" }, false, ["verify"]); }
  catch { throw new OfflineLeaseError("LEASE_CRYPTO_UNAVAILABLE"); }
  const valid = await crypto.subtle.verify(
    { name: "Ed25519" }, key, signature, encoder.encode(OFFLINE_LEASE_PREFIX + "." + parts[1]),
  );
  if (!valid) throw new OfflineLeaseError("LEASE_INVALID_SIGNATURE");
  const claims = validateClaims(payload, options.nowSeconds ?? Math.floor(Date.now() / 1000),
    options.audience ?? "oumijia-catalog");
  if (options.expectedDeviceHash && claims.dev !== options.expectedDeviceHash) {
    throw new OfflineLeaseError("LEASE_DEVICE_MISMATCH");
  }
  return claims;
}

function revocationIdentity(event: RevocationEvent): Record<string, string> {
  return Object.fromEntries(IDENTITY_FIELDS.map((field) => [field, event[field]]));
}
function revocationMessage(event: RevocationEvent): Uint8Array {
  return encoder.encode([
    REVOCATION_DOMAIN, event.grant_id, event.lease_id, event.license_id,
    event.device_hash, event.revoked_at, event.reason, String(event.sequence),
  ].join("\n"));
}
async function sha256Hex(bytes: Uint8Array): Promise<string> {
  const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
  return [...digest].map((b) => b.toString(16).padStart(2, "0")).join("");
}
export async function computeRevocationEventId(event: RevocationEvent): Promise<string> {
  return "rev_" + await sha256Hex(encoder.encode(canonicalJson(revocationIdentity(event))));
}
/** Recompute event_id before dedupe; sequence is signed, but excluded from identity. */
export async function verifyRevocationEvent(
  publicKeyHex: string, event: RevocationEvent,
): Promise<RevocationEvent> {
  if (
    !event || typeof event !== "object" || !integer(event.sequence) || event.sequence <= 0 ||
    !IDENTITY_FIELDS.every((field) => boundedString(event[field], field === "reason" ? 200 : 256)) ||
    !boundedString(event.event_id, 80) || !boundedString(event.signature, 128)
  ) throw new OfflineLeaseError("REVOCATION_CLAIMS");
  if (await computeRevocationEventId(event) !== event.event_id) {
    throw new OfflineLeaseError("REVOCATION_EVENT_ID_MISMATCH");
  }
  const publicKey = hexToBytes(publicKeyHex);
  const signature = decodeBase64Url(event.signature, "REVOCATION_SIGNATURE_INVALID");
  if (signature.length !== 64) throw new OfflineLeaseError("REVOCATION_SIGNATURE_INVALID");
  try {
    const key = await crypto.subtle.importKey("raw", publicKey, { name: "Ed25519" }, false, ["verify"]);
    if (!await crypto.subtle.verify({ name: "Ed25519" }, key, signature, revocationMessage(event))) {
      throw new OfflineLeaseError("REVOCATION_SIGNATURE_INVALID");
    }
  } catch (error) {
    if (error instanceof OfflineLeaseError) throw error;
    throw new OfflineLeaseError("REVOCATION_SIGNATURE_INVALID");
  }
  return event;
}
export function deviceProofMessage(
  grantId: string, downloadId: string, nonce: string, timestamp: string,
): Uint8Array {
  if (
    !boundedString(grantId) || !boundedString(downloadId) ||
    !/^[A-Za-z0-9_-]{8,64}$/.test(nonce) ||
    !/^(?:0|[1-9][0-9]{0,11})$/.test(timestamp)
  ) throw new OfflineLeaseError("INVALID_DEVICE_PROOF");
  return encoder.encode([
    "oumj-device-proof1", grantId, downloadId, nonce, timestamp,
  ].join("\n"));
}
export async function verifyDeviceProof(
  publicKeyHex: string,
  input: {
    grantId: string; downloadId: string; nonce: string; timestamp: string;
    signature: string; nowSeconds?: number;
  },
): Promise<void> {
  const ts = Number(input.timestamp);
  if (
    !Number.isSafeInteger(ts) ||
    Math.abs((input.nowSeconds ?? Math.floor(Date.now() / 1000)) - ts) > 120
  ) throw new OfflineLeaseError("DEVICE_PROOF_STALE");
  const message = deviceProofMessage(input.grantId, input.downloadId, input.nonce, input.timestamp);
  const publicKey = hexToBytes(publicKeyHex);
  const signature = decodeBase64Url(input.signature, "INVALID_DEVICE_PROOF");
  if (signature.length !== 64) throw new OfflineLeaseError("INVALID_DEVICE_PROOF");
  try {
    const key = await crypto.subtle.importKey("raw", publicKey, { name: "Ed25519" }, false, ["verify"]);
    if (!await crypto.subtle.verify({ name: "Ed25519" }, key, signature, message)) {
      throw new OfflineLeaseError("INVALID_DEVICE_PROOF");
    }
  } catch (error) {
    if (error instanceof OfflineLeaseError) throw error;
    throw new OfflineLeaseError("INVALID_DEVICE_PROOF");
  }
}
