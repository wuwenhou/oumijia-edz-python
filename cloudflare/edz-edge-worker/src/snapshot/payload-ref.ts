const PREFIX = "pr1_";
const TOKEN_BODY = /^[A-Za-z0-9_-]{22}$/;

export class SnapshotPayloadRefError extends Error {
  readonly code = "SNAPSHOT_PAYLOAD_REF_INVALID";
  constructor(message: string) {
    super(message);
    this.name = "SnapshotPayloadRefError";
  }
}

/** Generate a cryptographically random, non-numeric, URL-safe opaque shard reference. */
export function createSnapshotPayloadRef(): string {
  const bytes = new Uint8Array(16);
  crypto.getRandomValues(bytes);
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  const encoded = btoa(binary)
    .replace(/\+/g, "-")
    .replace(/\//g, "_")
    .replace(/=+$/g, "");
  return PREFIX + encoded;
}

/** Validate the versioned opaque payload reference stored in the shard registry. */
export function isSnapshotPayloadRef(value: unknown): value is string {
  return typeof value === "string" &&
    value.startsWith(PREFIX) &&
    TOKEN_BODY.test(value.slice(PREFIX.length));
}

/** Fail-closed validator for API resolver inputs. */
export function assertSnapshotPayloadRef(value: unknown): asserts value is string {
  if (!isSnapshotPayloadRef(value)) {
    throw new SnapshotPayloadRefError("payload_ref must be a versioned opaque 128-bit reference.");
  }
}
