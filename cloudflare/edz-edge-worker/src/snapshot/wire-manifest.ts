import { parseCanonicalClientVersion } from "../protocol/version";

export type SnapshotWireCodec = "zip-deflate";

export type SnapshotWireShard = {
  number: number;
  sha256: string;
  size_bytes: number;
  row_count: number;
  codec: SnapshotWireCodec;
  payload_ref: string;
};

export type SnapshotWireManifest = {
  schema_version: number;
  contract_version: string;
  snapshot_id: string;
  generation: number;
  generated_at_utc: string;
  record_count: number;
  total_bytes: number;
  previous_snapshot_id: string | null;
  min_client_version: string;
  data_watermark: string;
  shards: SnapshotWireShard[];
};

export class SnapshotWireManifestError extends Error {
  readonly code: string;
  constructor(code: string, message: string) {
    super(message);
    this.name = "SnapshotWireManifestError";
    this.code = code;
  }
}

const SHA256 = /^[0-9a-f]{64}$/;
const SNAPSHOT_ID = /^[A-Za-z0-9_-]{8,80}$/;
const CONTRACT_VERSION = /^[A-Za-z0-9._-]{1,48}$/;
const WATERMARK = /^[A-Za-z0-9._~-]{16,2048}$/;
const PAYLOAD_REF = /^[A-Za-z0-9._~:/-]{1,512}$/;
const encoder = new TextEncoder();
const MAX_JSON_NESTING_DEPTH = 32;
const SNAPSHOT_SCHEMA_VERSION = 3;
// Candidate resource ceilings; subject to Backend/Windows review before contract freeze.
const MAX_SNAPSHOT_MANIFEST_BYTES = 2 * 1024 * 1024;
const MAX_SNAPSHOT_SHARDS = 2048;

function fail(message: string, code = "INVALID_MANIFEST"): never {
  throw new SnapshotWireManifestError(code, message);
}

function assertObject(value: unknown, field: string): asserts value is Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    fail(field + " must be an object.");
  }
}

function assertExactKeys(
  value: Record<string, unknown>,
  required: readonly string[],
  field: string,
): void {
  const actual = Object.keys(value);
  const allowed = new Set(required);
  const unknown = actual.find((key) => !allowed.has(key));
  if (unknown) fail(field + " contains unknown property: " + unknown + ".");
  const missing = required.find((key) => !Object.prototype.hasOwnProperty.call(value, key));
  if (missing) fail(field + " is missing required property: " + missing + ".");
}

function assertInteger(value: unknown, field: string, minimum = 0): asserts value is number {
  if (typeof value !== "number" || !Number.isSafeInteger(value) || value < minimum) {
    fail(field + " must be an integer in the permitted range.");
  }
}

function assertString(value: unknown, field: string, maximum: number): asserts value is string {
  if (typeof value !== "string" || value.length === 0 || value.length > maximum) {
    fail(field + " must be a non-empty string of at most " + maximum + " characters.");
  }
}

/**
 * JSON.parse silently accepts duplicate object member names. Scan the JSON
 * structure first so duplicate names are rejected at every nesting level.
 * JSON.parse remains responsible for the complete JSON grammar.
 */
function assertNoDuplicateJsonKeys(source: string): void {
  let offset = 0;

  const skipWhitespace = (): void => {
    while (offset < source.length && /[\t\n\r ]/.test(source[offset])) offset += 1;
  };

  const parseStringToken = (): string => {
    if (source[offset] !== '"') fail("Manifest contains invalid JSON string syntax.");
    const start = offset;
    offset += 1;
    while (offset < source.length) {
      const character = source[offset];
      if (character === '"') {
        offset += 1;
        try {
          return JSON.parse(source.slice(start, offset)) as string;
        } catch {
          fail("Manifest contains an invalid JSON string.");
        }
      }
      if (character === "\\") {
        offset += 2;
      } else {
        offset += 1;
      }
    }
    fail("Manifest contains an unterminated JSON string.");
  };

  const parseValue = (depth = 0): void => {
    if (depth > MAX_JSON_NESTING_DEPTH) {
      fail("Manifest JSON exceeds the maximum nesting depth.");
    }
    skipWhitespace();
    const character = source[offset];
    if (character === '"') {
      parseStringToken();
      return;
    }
    if (character === "{") {
      offset += 1;
      skipWhitespace();
      const names = new Set<string>();
      if (source[offset] === "}") {
        offset += 1;
        return;
      }
      while (offset < source.length) {
        skipWhitespace();
        const name = parseStringToken();
        if (names.has(name)) fail("Manifest contains duplicate property: " + name + ".");
        names.add(name);
        skipWhitespace();
        if (source[offset] !== ":") fail("Manifest contains invalid JSON object syntax.");
        offset += 1;
        parseValue(depth + 1);
        skipWhitespace();
        if (source[offset] === "}") {
          offset += 1;
          return;
        }
        if (source[offset] !== ",") fail("Manifest contains invalid JSON object syntax.");
        offset += 1;
      }
      fail("Manifest contains an unterminated JSON object.");
    }
    if (character === "[") {
      offset += 1;
      skipWhitespace();
      if (source[offset] === "]") {
        offset += 1;
        return;
      }
      while (offset < source.length) {
        parseValue(depth + 1);
        skipWhitespace();
        if (source[offset] === "]") {
          offset += 1;
          return;
        }
        if (source[offset] !== ",") fail("Manifest contains invalid JSON array syntax.");
        offset += 1;
      }
      fail("Manifest contains an unterminated JSON array.");
    }

    const start = offset;
    while (
      offset < source.length &&
      !/[\t\n\r ,\]}]/.test(source[offset])
    ) offset += 1;
    if (offset === start) fail("Manifest contains invalid JSON value syntax.");
  };

  parseValue();
  skipWhitespace();
  if (offset !== source.length) fail("Manifest contains trailing JSON content.");
}

function validateTimestamp(value: string): void {
  if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$/.test(value)) {
    fail("generated_at_utc must use RFC3339 UTC seconds with a Z suffix.");
  }
  const parsed = new Date(value);
  if (!Number.isFinite(parsed.getTime()) || parsed.toISOString().slice(0, 19) + "Z" !== value) {
    fail("generated_at_utc is not a valid canonical timestamp.");
  }
}

function canonicalObject(input: SnapshotWireManifest): SnapshotWireManifest {
  return {
    schema_version: input.schema_version,
    contract_version: input.contract_version,
    snapshot_id: input.snapshot_id,
    generation: input.generation,
    generated_at_utc: input.generated_at_utc,
    record_count: input.record_count,
    total_bytes: input.total_bytes,
    previous_snapshot_id: input.previous_snapshot_id,
    min_client_version: input.min_client_version,
    data_watermark: input.data_watermark,
    shards: input.shards.map((shard) => ({
      number: shard.number,
      sha256: shard.sha256,
      size_bytes: shard.size_bytes,
      row_count: shard.row_count,
      codec: shard.codec,
      payload_ref: shard.payload_ref,
    })),
  };
}

export function validateSnapshotWireManifest(value: unknown): SnapshotWireManifest {
  assertObject(value, "manifest");
  const manifestKeys = [
    "schema_version",
    "contract_version",
    "snapshot_id",
    "generation",
    "generated_at_utc",
    "record_count",
    "total_bytes",
    "previous_snapshot_id",
    "min_client_version",
    "data_watermark",
    "shards",
  ] as const;
  assertExactKeys(value, manifestKeys, "manifest");

  assertInteger(value.schema_version, "schema_version", 1);
  if (value.schema_version !== SNAPSHOT_SCHEMA_VERSION) {
    fail("schema_version is not supported by this validator.");
  }
  assertString(value.contract_version, "contract_version", 48);
  if (!CONTRACT_VERSION.test(value.contract_version)) fail("contract_version has invalid characters.");
  assertString(value.snapshot_id, "snapshot_id", 80);
  if (!SNAPSHOT_ID.test(value.snapshot_id)) fail("snapshot_id has invalid format.");
  assertInteger(value.generation, "generation", 1);
  assertString(value.generated_at_utc, "generated_at_utc", 20);
  validateTimestamp(value.generated_at_utc);
  assertInteger(value.record_count, "record_count");
  assertInteger(value.total_bytes, "total_bytes");

  if (value.previous_snapshot_id !== null) {
    assertString(value.previous_snapshot_id, "previous_snapshot_id", 80);
    if (!SNAPSHOT_ID.test(value.previous_snapshot_id)) fail("previous_snapshot_id has invalid format.");
  }

  assertString(value.min_client_version, "min_client_version", 64);
  try {
    parseCanonicalClientVersion(value.min_client_version);
  } catch {
    fail("min_client_version is not canonical MAJOR.MINOR.PATCH.BUILD.");
  }

  assertString(value.data_watermark, "data_watermark", 2048);
  if (!WATERMARK.test(value.data_watermark) || /^\d+$/.test(value.data_watermark)) {
    fail("data_watermark must be an opaque token, not a raw sequence number.");
  }

  if (!Array.isArray(value.shards)) fail("shards must be an array.");
  if (value.shards.length === 0) fail("Snapshot manifest must contain at least one shard.");
  if (value.shards.length > MAX_SNAPSHOT_SHARDS) {
    fail("shards exceeds the maximum supported shard count.");
  }
  const shardKeys = ["number", "sha256", "size_bytes", "row_count", "codec", "payload_ref"] as const;
  let totalRows = 0;
  let totalBytes = 0;
  const shards: SnapshotWireShard[] = [];

  for (let index = 0; index < value.shards.length; index += 1) {
    const shard = value.shards[index];
    assertObject(shard, "shards[" + index + "]");
    assertExactKeys(shard, shardKeys, "shards[" + index + "]");
    assertInteger(shard.number, "shards[" + index + "].number");
    if (shard.number !== index) fail("Shard numbers must be unique and contiguous from zero.");
    assertString(shard.sha256, "shards[" + index + "].sha256", 64);
    if (!SHA256.test(shard.sha256)) fail("Shard SHA-256 must be 64 lowercase hexadecimal characters.");
    assertInteger(shard.size_bytes, "shards[" + index + "].size_bytes");
    assertInteger(shard.row_count, "shards[" + index + "].row_count");
    if (shard.codec !== "zip-deflate") fail("Only the proposed zip-deflate codec is accepted; Zstd is disabled.");
    assertString(shard.payload_ref, "shards[" + index + "].payload_ref", 512);
    if (
      !PAYLOAD_REF.test(shard.payload_ref) ||
      /^\d+$/.test(shard.payload_ref) ||
      shard.payload_ref.includes("://") ||
      /[?#]/.test(shard.payload_ref)
    ) {
      fail("payload_ref must be an opaque API reference, not a numeric sequence, URL, query or fragment.");
    }

    totalRows += shard.row_count;
    totalBytes += shard.size_bytes;
    if (!Number.isSafeInteger(totalRows) || !Number.isSafeInteger(totalBytes)) {
      fail("Shard totals exceed safe integer bounds.");
    }
    shards.push({
      number: shard.number,
      sha256: shard.sha256,
      size_bytes: shard.size_bytes,
      row_count: shard.row_count,
      codec: shard.codec,
      payload_ref: shard.payload_ref,
    });
  }

  if (totalRows !== value.record_count) fail("record_count does not equal the sum of shard row_count values.", "ROW_COUNT_MISMATCH");
  if (totalBytes !== value.total_bytes) fail("total_bytes does not equal the sum of shard size_bytes values.", "SIZE_MISMATCH");
  return canonicalObject({
    schema_version: value.schema_version,
    contract_version: value.contract_version,
    snapshot_id: value.snapshot_id,
    generation: value.generation,
    generated_at_utc: value.generated_at_utc,
    record_count: value.record_count,
    total_bytes: value.total_bytes,
    previous_snapshot_id: value.previous_snapshot_id,
    min_client_version: value.min_client_version,
    data_watermark: value.data_watermark,
    shards,
  });
}

/** Exact canonical UTF-8 JSON bytes; the manifest has no embedded self-hash. */
export function serializeSnapshotWireManifest(input: SnapshotWireManifest): Uint8Array {
  const manifest = validateSnapshotWireManifest(input);
  return encoder.encode(JSON.stringify(manifest));
}

async function sha256Hex(bytes: Uint8Array): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  return [...new Uint8Array(digest)]
    .map((byte) => byte.toString(16).padStart(2, "0"))
    .join("");
}

/**
 * Verify the transport-supplied digest over the exact bytes before decoding
 * or parsing. This preserves the wire representation and avoids hashing a
 * reserialized object.
 */
export async function verifySnapshotWireManifest(
  bytes: Uint8Array,
  expectedManifestSha256: string,
): Promise<{ manifest: SnapshotWireManifest; manifest_sha256: string }> {
  if (bytes.byteLength > MAX_SNAPSHOT_MANIFEST_BYTES) {
    fail("Manifest exceeds the maximum allowed byte size.", "MANIFEST_TOO_LARGE");
  }
  if (!SHA256.test(expectedManifestSha256)) {
    fail("The transport manifest SHA-256 must be 64 lowercase hexadecimal characters.");
  }
  const actualHash = await sha256Hex(bytes);
  if (actualHash !== expectedManifestSha256) {
    fail("Manifest SHA-256 does not match the exact received bytes.", "MANIFEST_HASH_MISMATCH");
  }

  let source: string;
  try {
    source = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(bytes);
  } catch {
    fail("Manifest is not valid UTF-8.");
  }
  if (source.charCodeAt(0) === 0xfeff) fail("Manifest must not contain a UTF-8 BOM.");

  assertNoDuplicateJsonKeys(source);
  let parsed: unknown;
  try {
    parsed = JSON.parse(source) as unknown;
  } catch {
    fail("Manifest contains invalid JSON.");
  }

  const manifest = validateSnapshotWireManifest(parsed);
  const canonical = JSON.stringify(manifest);
  if (canonical !== source) {
    fail("Manifest bytes do not match the fixed canonical property order and compact JSON template.");
  }
  return { manifest, manifest_sha256: actualHash };
}

export function expectedSnapshotZipEntryName(shardNumber: number): string {
  if (!Number.isSafeInteger(shardNumber) || shardNumber < 0) {
    fail("shard number must be a non-negative safe integer.");
  }
  return "shard-" + String(shardNumber).padStart(5, "0") + ".sqlite";
}
