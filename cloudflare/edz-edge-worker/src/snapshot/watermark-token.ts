const encoder = new TextEncoder();
const TOKEN_PREFIX = "w1_";
const SNAPSHOT_ID_PATTERN = /^[A-Za-z0-9_-]{8,80}$/;

export class SnapshotWatermarkTokenError extends Error {
  readonly code: string;
  constructor(code: string, message: string) {
    super(message);
    this.name = "SnapshotWatermarkTokenError";
    this.code = code;
  }
}

function validateInputs(snapshotId: string, sequence: number, key: CryptoKey): void {
  if (typeof snapshotId !== "string" || !SNAPSHOT_ID_PATTERN.test(snapshotId)) {
    throw new SnapshotWatermarkTokenError("SNAPSHOT_ID_INVALID", "Snapshot ID is invalid.");
  }
  if (!Number.isSafeInteger(sequence) || sequence < 0) {
    throw new SnapshotWatermarkTokenError("WATERMARK_SEQUENCE_INVALID", "Internal watermark sequence must be a non-negative safe integer.");
  }
  if (!key || key.algorithm.name !== "HMAC" || !key.usages.includes("sign") || !key.usages.includes("verify")) {
    throw new SnapshotWatermarkTokenError("WATERMARK_KEY_INVALID", "A signing and verification HMAC key is required.");
  }
}

function base64Url(bytes: Uint8Array): string {
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/g, "");
}

function fromBase64Url(value: string): Uint8Array {
  if (!/^[A-Za-z0-9_-]{43}$/.test(value)) {
    throw new SnapshotWatermarkTokenError("WATERMARK_TOKEN_INVALID", "Watermark token encoding is invalid.");
  }
  const padded = value.replace(/-/g, "+").replace(/_/g, "/") + "=";
  const binary = atob(padded);
  return Uint8Array.from(binary, (character) => character.charCodeAt(0));
}

function message(snapshotId: string, sequence: number): Uint8Array {
  return encoder.encode(
    "oumijia.snapshot-watermark.v1\0" + snapshotId + "\0" + String(sequence),
  );
}

/**
 * Create a deterministic opaque watermark token. The internal D1 sequence is
 * HMAC input only and is never included in the returned token.
 *
 * Key-version rotation is represented by the w1_ prefix. A future key
 * version must use a new prefix and its own verifier key.
 */
export async function createSnapshotWatermarkToken(
  snapshotId: string,
  sequence: number,
  key: CryptoKey,
): Promise<string> {
  validateInputs(snapshotId, sequence, key);
  const signature = await crypto.subtle.sign("HMAC", key, message(snapshotId, sequence));
  return TOKEN_PREFIX + base64Url(new Uint8Array(signature));
}

/** Verify an opaque token against the snapshot and internal sequence. */
export async function verifySnapshotWatermarkToken(
  token: string,
  snapshotId: string,
  sequence: number,
  key: CryptoKey,
): Promise<boolean> {
  validateInputs(snapshotId, sequence, key);
  if (typeof token !== "string" || !token.startsWith(TOKEN_PREFIX)) return false;
  let signature: Uint8Array;
  try {
    signature = fromBase64Url(token.slice(TOKEN_PREFIX.length));
  } catch {
    return false;
  }
  return crypto.subtle.verify("HMAC", key, signature, message(snapshotId, sequence));
}
