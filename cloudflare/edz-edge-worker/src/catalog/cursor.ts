export class InvalidCatalogCursorError extends Error {
  constructor(message = "The catalogue cursor is invalid or expired.") {
    super(message);
    this.name = "InvalidCatalogCursorError";
  }
}
export class StaleCatalogCursorError extends Error {
  constructor() {
    super("The catalogue changed between pages; a new search is required.");
    this.name = "StaleCatalogCursorError";
  }
}

export const CURRENT_CATALOG_SCHEMA_VERSION = 3;

export type CatalogCursorPayload = {
  v: 1;
  schemaVersion: number;
  filters: string;
  watermark: number;
  afterFilenameKey: string;
  afterArtifactId: string;
  expiresAt: number;
};

const encoder = new TextEncoder();
const decoder = new TextDecoder();

function toBase64Url(bytes: Uint8Array): string {
  let binary = "";
  for (let index = 0; index < bytes.length; index += 1) binary += String.fromCharCode(bytes[index]);
  return btoa(binary).replace(/=/g, "").replace(/\+/g, "-").replace(/\//g, "_");
}
function fromBase64Url(value: string): Uint8Array {
  if (!/^[A-Za-z0-9_-]+$/.test(value)) throw new InvalidCatalogCursorError();
  const normalized = value.replace(/-/g, "+").replace(/_/g, "/");
  const padded = normalized + "=".repeat((4 - (normalized.length % 4)) % 4);
  try {
    return Uint8Array.from(atob(padded), (character) => character.charCodeAt(0));
  } catch {
    throw new InvalidCatalogCursorError();
  }
}
async function importHmacKey(secret: string): Promise<CryptoKey> {
  if (secret.length < 32) throw new Error("CURSOR_HMAC_SECRET must contain at least 32 characters.");
  return crypto.subtle.importKey(
    "raw",
    encoder.encode(secret),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign", "verify"],
  );
}

export async function digestCatalogFilters(filters: {
  partKey: string | null;
  filenamePrefixKey: string | null;
  manufacturer: string | null;
  limit: number;
}): Promise<string> {
  const canonical = JSON.stringify({
    schemaVersion: CURRENT_CATALOG_SCHEMA_VERSION,
    partKey: filters.partKey,
    filenamePrefixKey: filters.filenamePrefixKey,
    manufacturer: filters.manufacturer,
    limit: filters.limit,
  });
  const digest = await crypto.subtle.digest("SHA-256", encoder.encode(canonical));
  return [...new Uint8Array(digest)].map((byte) => byte.toString(16).padStart(2, "0")).join("");
}

export async function encodeCatalogCursor(
  payload: Omit<CatalogCursorPayload, "v">,
  secret: string,
): Promise<string> {
  const complete: CatalogCursorPayload = { v: 1, ...payload };
  const encodedPayload = toBase64Url(encoder.encode(JSON.stringify(complete)));
  const key = await importHmacKey(secret);
  const signature = await crypto.subtle.sign("HMAC", key, encoder.encode(encodedPayload));
  return encodedPayload + "." + toBase64Url(new Uint8Array(signature));
}

export async function decodeCatalogCursor(
  token: string,
  secret: string,
  expectedFiltersDigest: string,
): Promise<CatalogCursorPayload> {
  if (!token || token.length > 4096) throw new InvalidCatalogCursorError();
  const separator = token.indexOf(".");
  if (separator <= 0 || separator !== token.lastIndexOf(".")) throw new InvalidCatalogCursorError();

  const encodedPayload = token.slice(0, separator);
  const signature = fromBase64Url(token.slice(separator + 1));
  const key = await importHmacKey(secret);
  if (!await crypto.subtle.verify("HMAC", key, signature, encoder.encode(encodedPayload))) {
    throw new InvalidCatalogCursorError();
  }

  let payload: unknown;
  try {
    payload = JSON.parse(decoder.decode(fromBase64Url(encodedPayload)));
  } catch {
    throw new InvalidCatalogCursorError();
  }
  if (!payload || typeof payload !== "object" || (payload as CatalogCursorPayload).v !== 1) {
    throw new InvalidCatalogCursorError();
  }

  const cursor = payload as CatalogCursorPayload;
  if (
    cursor.schemaVersion !== CURRENT_CATALOG_SCHEMA_VERSION ||
    typeof cursor.filters !== "string" ||
    cursor.filters !== expectedFiltersDigest ||
    !Number.isSafeInteger(cursor.watermark) ||
    cursor.watermark < 0 ||
    typeof cursor.afterFilenameKey !== "string" ||
    typeof cursor.afterArtifactId !== "string" ||
    !Number.isSafeInteger(cursor.expiresAt) ||
    cursor.expiresAt <= Date.now()
  ) {
    throw new InvalidCatalogCursorError();
  }
  return cursor;
}
