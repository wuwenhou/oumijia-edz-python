export type SessionClaims = {
  sub: string;
  dev: string;
  aud: string;
  iat: number;
  exp: number;
  jti: string;
  plan: string;
  kid: string;
};

export type SessionKeyResolver = (kid: string) => Promise<string | Uint8Array | null> | string | Uint8Array | null;

export class SessionTokenError extends Error {
  readonly code: string;
  constructor(code: string, message: string) {
    super(message);
    this.name = "SessionTokenError";
    this.code = code;
  }
}

const encoder = new TextEncoder();
const decoder = new TextDecoder();
const PREFIX = "oumj1";
const MAX_TOKEN_LENGTH = 4096;
const MAX_TTL_SECONDS = 3600;
const FUTURE_IAT_SKEW_SECONDS = 300;

function encodeBase64Url(bytes: Uint8Array): string {
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/=/g, "").replace(/\+/g, "-").replace(/\//g, "_");
}

function decodeBase64Url(value: string): Uint8Array {
  if (!value || !/^[A-Za-z0-9_-]+$/.test(value)) {
    throw new SessionTokenError("INVALID_SESSION", "The session token encoding is invalid.");
  }
  const padded = value.replace(/-/g, "+").replace(/_/g, "/") +
    "=".repeat((4 - (value.length % 4)) % 4);
  let bytes: Uint8Array;
  try {
    bytes = Uint8Array.from(atob(padded), (character) => character.charCodeAt(0));
  } catch {
    throw new SessionTokenError("INVALID_SESSION", "The session token encoding is invalid.");
  }
  // Reject non-canonical encodings so signature verification has one spelling.
  if (encodeBase64Url(bytes) !== value) {
    throw new SessionTokenError("INVALID_SESSION", "The session token encoding is not canonical.");
  }
  return bytes;
}

function boundedString(value: unknown, maxLength = 128): value is string {
  return typeof value === "string" &&
    value.length > 0 &&
    value.length <= maxLength &&
    !/[\r\n\0]/.test(value);
}

function validateClaims(value: unknown, nowSeconds: number, audience: string): SessionClaims {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new SessionTokenError("INVALID_SESSION", "The session token payload is invalid.");
  }
  const claims = value as Partial<SessionClaims>;
  if (
    !boundedString(claims.sub) ||
    !boundedString(claims.dev) ||
    !boundedString(claims.jti) ||
    !boundedString(claims.plan, 64) ||
    !boundedString(claims.kid, 64) ||
    typeof claims.aud !== "string"
  ) {
    throw new SessionTokenError("INVALID_SESSION", "The session token is missing required claims.");
  }
  if (claims.aud !== audience) {
    throw new SessionTokenError("SESSION_AUDIENCE_INVALID", "The session token is not valid for this service.");
  }
  if (
    !Number.isSafeInteger(claims.iat) ||
    !Number.isSafeInteger(claims.exp) ||
    claims.iat! < 0 ||
    claims.exp! <= claims.iat! ||
    claims.iat! > nowSeconds + FUTURE_IAT_SKEW_SECONDS
  ) {
    throw new SessionTokenError("INVALID_SESSION", "The session token time claims are invalid.");
  }
  if (claims.exp! <= nowSeconds) {
    throw new SessionTokenError("SESSION_EXPIRED", "The session token has expired.");
  }
  if (claims.exp! - claims.iat! > MAX_TTL_SECONDS) {
    throw new SessionTokenError("INVALID_SESSION", "The session token lifetime exceeds policy.");
  }
  return claims as SessionClaims;
}

/**
 * Verifies AGENT-02's proposed session format:
 * oumj1.<base64url(payload)>.<base64url(HMAC-SHA256(key[kid], "oumj1."+payload)>)
 *
 * This verifies cryptographic integrity and token claims only. It does not
 * prove current license status or session revocation. Reservation/activation
 * operations must still consult the License Server.
 */
export async function verifySessionToken(
  token: string,
  options: {
    resolveKey: SessionKeyResolver;
    nowSeconds?: number;
    audience?: string;
  },
): Promise<SessionClaims> {
  if (typeof token !== "string" || token.length > MAX_TOKEN_LENGTH) {
    throw new SessionTokenError("INVALID_SESSION", "The session token is invalid.");
  }
  const parts = token.split(".");
  if (parts.length !== 3 || parts[0] !== PREFIX) {
    throw new SessionTokenError("INVALID_SESSION", "The session token format is invalid.");
  }

  const payloadBytes = decodeBase64Url(parts[1]);
  const signature = decodeBase64Url(parts[2]);
  if (signature.length !== 32) {
    throw new SessionTokenError("INVALID_SESSION", "The session token signature has an invalid length.");
  }

  let payload: unknown;
  try {
    payload = JSON.parse(decoder.decode(payloadBytes));
  } catch {
    throw new SessionTokenError("INVALID_SESSION", "The session token payload is not valid JSON.");
  }

  if (!payload || typeof payload !== "object" || Array.isArray(payload)) {
    throw new SessionTokenError("INVALID_SESSION", "The session token payload is invalid.");
  }
  const untrustedKid = (payload as Partial<SessionClaims>).kid;
  if (!boundedString(untrustedKid, 64)) {
    throw new SessionTokenError("INVALID_SESSION", "The session token key identifier is invalid.");
  }

  const secret = await options.resolveKey(untrustedKid);
  if (!secret) {
    throw new SessionTokenError("INVALID_SESSION", "The session token signing key is unknown.");
  }
  const keyBytes = typeof secret === "string" ? encoder.encode(secret) : secret;
  if (keyBytes.length < 32) {
    throw new Error("Session signing keys must contain at least 32 bytes.");
  }

  const cryptoKey = await crypto.subtle.importKey(
    "raw",
    keyBytes,
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["verify"],
  );
  const valid = await crypto.subtle.verify(
    "HMAC",
    cryptoKey,
    signature,
    encoder.encode(PREFIX + "." + parts[1]),
  );
  if (!valid) {
    throw new SessionTokenError("INVALID_SESSION", "The session token signature is invalid.");
  }

  return validateClaims(
    payload,
    options.nowSeconds ?? Math.floor(Date.now() / 1000),
    options.audience ?? "edz-catalog",
  );
}
