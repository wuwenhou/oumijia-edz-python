import { parseCanonicalClientVersion } from "../protocol/version";

export type SnapshotCompression = "zstd" | "zip" | "none";

export type SnapshotShardDescriptor = {
  shard_number: number;
  sha256: string;
  size_bytes: number;
  row_count: number;
};

export type SnapshotManifest = {
  catalog_schema_version: number;
  snapshot_id: string;
  generated_at: string;
  record_count: number;
  previous_snapshot_id: string | null;
  data_watermark: string;
  total_bytes: number;
  minimum_client_version: string;
  asset_format: "sqlite";
  compression: SnapshotCompression;
  shards: SnapshotShardDescriptor[];
  manifest_sha256: string;
};

export type SnapshotManifestDraft = Omit<SnapshotManifest, "manifest_sha256">;

export class SnapshotManifestError extends Error {
  readonly code: string;
  constructor(code: string, message: string) {
    super(message);
    this.name = "SnapshotManifestError";
    this.code = code;
  }
}

const SHA256 = /^[0-9a-f]{64}$/;
const SNAPSHOT_ID = /^[A-Za-z0-9_-]{8,80}$/;
const OPAQUE_WATERMARK = /^[A-Za-z0-9._-]{16,2048}$/;
const encoder = new TextEncoder();

function assertInteger(value: number, field: string, minimum = 0): void {
  if (!Number.isSafeInteger(value) || value < minimum) {
    throw new SnapshotManifestError("INVALID_MANIFEST", field + " must be a non-negative safe integer.");
  }
}

function canonicalDraft(draft: SnapshotManifestDraft): SnapshotManifestDraft {
  if (!draft || typeof draft !== "object" || !Array.isArray(draft.shards)) {
    throw new SnapshotManifestError("INVALID_MANIFEST", "shards must be an array.");
  }
  if (draft.shards.some((shard) => !shard || typeof shard !== "object" || Array.isArray(shard))) {
    throw new SnapshotManifestError("INVALID_MANIFEST", "Each shard descriptor must be an object.");
  }
  return {
    catalog_schema_version: draft.catalog_schema_version,
    snapshot_id: draft.snapshot_id,
    generated_at: draft.generated_at,
    record_count: draft.record_count,
    previous_snapshot_id: draft.previous_snapshot_id,
    data_watermark: draft.data_watermark,
    total_bytes: draft.total_bytes,
    minimum_client_version: draft.minimum_client_version,
    asset_format: draft.asset_format,
    compression: draft.compression,
    shards: [...draft.shards]
      .sort((left, right) => left.shard_number - right.shard_number)
      .map((shard) => ({
        shard_number: shard.shard_number,
        sha256: shard.sha256,
        size_bytes: shard.size_bytes,
        row_count: shard.row_count,
      })),
  };
}

function validateDraft(draft: SnapshotManifestDraft): void {
  assertInteger(draft.catalog_schema_version, "catalog_schema_version", 1);
  if (!SNAPSHOT_ID.test(draft.snapshot_id)) {
    throw new SnapshotManifestError("INVALID_MANIFEST", "snapshot_id is invalid.");
  }
  if (draft.previous_snapshot_id !== null && !SNAPSHOT_ID.test(draft.previous_snapshot_id)) {
    throw new SnapshotManifestError("INVALID_MANIFEST", "previous_snapshot_id is invalid.");
  }
  const generated = new Date(draft.generated_at);
  if (!Number.isFinite(generated.getTime()) || generated.toISOString() !== draft.generated_at) {
    throw new SnapshotManifestError("INVALID_MANIFEST", "generated_at must be canonical ISO-8601 UTC.");
  }
  assertInteger(draft.record_count, "record_count");
  assertInteger(draft.total_bytes, "total_bytes");
  if (!OPAQUE_WATERMARK.test(draft.data_watermark) || /^\d+$/.test(draft.data_watermark)) {
    throw new SnapshotManifestError("INVALID_MANIFEST", "data_watermark must be opaque; raw event sequence numbers are forbidden.");
  }
  try {
    parseCanonicalClientVersion(draft.minimum_client_version);
  } catch {
    throw new SnapshotManifestError("INVALID_MANIFEST", "minimum_client_version is not canonical MAJOR.MINOR.PATCH.BUILD.");
  }
  if (draft.asset_format !== "sqlite") {
    throw new SnapshotManifestError("INVALID_MANIFEST", "asset_format must be sqlite.");
  }
  if (!["zstd", "zip", "none"].includes(draft.compression)) {
    throw new SnapshotManifestError("INVALID_MANIFEST", "compression is unsupported.");
  }

  const shards = [...draft.shards].sort((a, b) => a.shard_number - b.shard_number);
  let rows = 0;
  let bytes = 0;
  for (let index = 0; index < shards.length; index += 1) {
    const shard = shards[index];
    if (shard.shard_number !== index) {
      throw new SnapshotManifestError("INVALID_MANIFEST", "shard_number values must be unique and contiguous from zero.");
    }
    if (!SHA256.test(shard.sha256)) {
      throw new SnapshotManifestError("INVALID_MANIFEST", "Each shard SHA-256 must be 64 lowercase hexadecimal characters.");
    }
    assertInteger(shard.size_bytes, "shard.size_bytes");
    assertInteger(shard.row_count, "shard.row_count");
    rows += shard.row_count;
    bytes += shard.size_bytes;
    if (!Number.isSafeInteger(rows) || !Number.isSafeInteger(bytes)) {
      throw new SnapshotManifestError("INVALID_MANIFEST", "Shard totals exceed safe integer bounds.");
    }
  }
  if (rows !== draft.record_count) {
    throw new SnapshotManifestError("ROW_COUNT_MISMATCH", "Manifest record_count does not equal the sum of shard row_count values.");
  }
  if (bytes !== draft.total_bytes) {
    throw new SnapshotManifestError("SIZE_MISMATCH", "Manifest total_bytes does not equal the sum of shard size_bytes values.");
  }
  if (draft.shards.length === 0 && (draft.record_count !== 0 || draft.total_bytes !== 0)) {
    throw new SnapshotManifestError("INVALID_MANIFEST", "A non-empty snapshot must contain at least one shard.");
  }
}

async function sha256Hex(value: string): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", encoder.encode(value));
  return [...new Uint8Array(digest)]
    .map((byte) => byte.toString(16).padStart(2, "0"))
    .join("");
}

/**
 * The manifest checksum is calculated over canonical JSON of all fields except
 * manifest_sha256 itself. Shard descriptors are sorted by shard_number first.
 */
export async function createSnapshotManifest(
  input: SnapshotManifestDraft,
): Promise<SnapshotManifest> {
  const canonical = canonicalDraft(input);
  validateDraft(canonical);
  const manifest_sha256 = await sha256Hex(JSON.stringify(canonical));
  return { ...canonical, manifest_sha256 };
}

export async function verifySnapshotManifest(
  input: unknown,
): Promise<SnapshotManifest> {
  if (!input || typeof input !== "object" || Array.isArray(input)) {
    throw new SnapshotManifestError("INVALID_MANIFEST", "Manifest must be a JSON object.");
  }
  const candidate = input as Partial<SnapshotManifest>;
  if (!Array.isArray(candidate.shards) || typeof candidate.manifest_sha256 !== "string") {
    throw new SnapshotManifestError("INVALID_MANIFEST", "Manifest fields are incomplete.");
  }
  if (!SHA256.test(candidate.manifest_sha256)) {
    throw new SnapshotManifestError("INVALID_MANIFEST", "manifest_sha256 must be 64 lowercase hexadecimal characters.");
  }

  const draft = canonicalDraft(candidate as SnapshotManifestDraft);
  validateDraft(draft);
  const expected = await sha256Hex(JSON.stringify(draft));
  if (expected !== candidate.manifest_sha256) {
    throw new SnapshotManifestError("MANIFEST_HASH_MISMATCH", "Manifest SHA-256 verification failed.");
  }
  return { ...draft, manifest_sha256: expected };
}
