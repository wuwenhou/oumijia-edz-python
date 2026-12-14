import {
  serializeSnapshotWireManifest,
  type SnapshotWireManifest,
  type SnapshotWireShard,
  validateSnapshotWireManifest,
} from "./wire-manifest";

export type SnapshotRegistryReadRow = {
  snapshot_id: string;
  schema_version: number;
  generation: number;
  generated_at: string;
  record_count: number;
  previous_snapshot_id: string | null;
  total_bytes: number;
  minimum_client_version: string;
  data_watermark_token: string;
  snapshot_state: "BUILDING" | "READY" | "RETIRED" | "FAILED";
  compression: "zip" | "zstd" | "none";
  /** Existing internal checksum; it is intentionally not used as the wire checksum. */
  internal_manifest_sha256?: string;
};

export type SnapshotShardReadRow = {
  snapshot_id: string;
  shard_number: number;
  sha256: string;
  size_bytes: number;
  row_count: number;
  payload_ref: string;
  /** Private storage locator; accepted as input for repository joins but never serialized. */
  object_key?: string;
};

export type SnapshotWireArtifact = {
  manifest: SnapshotWireManifest;
  manifest_bytes: Uint8Array;
  manifest_sha256: string;
};

export class SnapshotRegistryWireError extends Error {
  readonly code: string;
  constructor(code: string, message: string) {
    super(message);
    this.name = "SnapshotRegistryWireError";
    this.code = code;
  }
}

const CONTRACT_VERSION = "m3-snapshot-v1";
const SHA256 = /^[0-9a-f]{64}$/;
const encoder = new TextEncoder();

function fail(code: string, message: string): never {
  throw new SnapshotRegistryWireError(code, message);
}

function sha256Hex(bytes: Uint8Array): Promise<string> {
  return crypto.subtle.digest("SHA-256", bytes).then((digest) =>
    [...new Uint8Array(digest)]
      .map((byte) => byte.toString(16).padStart(2, "0"))
      .join(""),
  );
}

function canonicalUtcSecond(value: string): string {
  const parsed = new Date(value);
  if (!Number.isFinite(parsed.getTime())) {
    return fail("SNAPSHOT_GENERATED_AT_INVALID", "Snapshot generated_at is not a valid timestamp.");
  }
  return parsed.toISOString().replace(/\.\d{3}Z$/, "Z");
}

/**
 * Pure mapping from a READY D1 registry projection to the customer wire model.
 *
 * The caller must supply generation, an opaque authenticated watermark token,
 * and opaque payload_ref values. They are deliberately required here because
 * the current M1 registry schema does not yet persist all of them. This adapter
 * is not a D1 query, migration, route, signer, or publication operation.
 */
export async function buildSnapshotWireArtifact(
  snapshot: SnapshotRegistryReadRow,
  shardRows: readonly SnapshotShardReadRow[],
): Promise<SnapshotWireArtifact> {
  if (!snapshot || typeof snapshot !== "object") {
    return fail("SNAPSHOT_ROW_INVALID", "Snapshot registry row is missing.");
  }
  if (snapshot.snapshot_state !== "READY") {
    return fail("SNAPSHOT_NOT_READY", "Only READY snapshots can be represented in the customer wire manifest.");
  }
  if (!Number.isSafeInteger(snapshot.generation) || snapshot.generation < 1) {
    return fail("SNAPSHOT_GENERATION_MISSING", "A positive monotonic snapshot generation is required.");
  }
  if (
    typeof snapshot.data_watermark_token !== "string" ||
    !snapshot.data_watermark_token ||
    /^\d+$/.test(snapshot.data_watermark_token)
  ) {
    return fail("SNAPSHOT_WATERMARK_NOT_OPAQUE", "The public watermark must be an opaque token, never the D1 sequence.");
  }
  if (snapshot.compression !== "zip") {
    return fail("SNAPSHOT_CODEC_UNSUPPORTED", "The first-integration wire contract accepts ZIP-Deflate only.");
  }
  if (!Array.isArray(shardRows) || shardRows.length === 0) {
    return fail("SNAPSHOT_SHARDS_MISSING", "A READY customer snapshot must have at least one shard.");
  }

  const ordered = [...shardRows].sort((a, b) => a.shard_number - b.shard_number);
  const seenRefs = new Set<string>();
  const shards: SnapshotWireShard[] = ordered.map((row, index) => {
    if (row.snapshot_id !== snapshot.snapshot_id) {
      return fail("SNAPSHOT_SHARD_PARENT_MISMATCH", "A shard belongs to a different snapshot.");
    }
    if (row.shard_number !== index) {
      return fail("SNAPSHOT_SHARD_SEQUENCE_INVALID", "Shard numbers must be contiguous from zero.");
    }
    if (!row.payload_ref || typeof row.payload_ref !== "string" || /^\d+$/.test(row.payload_ref) ||
        row.payload_ref.includes("://") || /[?#]/.test(row.payload_ref)) {
      return fail("SNAPSHOT_PAYLOAD_REF_INVALID", "Each shard requires an opaque API payload_ref.");
    }
    if (seenRefs.has(row.payload_ref)) {
      return fail("SNAPSHOT_PAYLOAD_REF_DUPLICATE", "payload_ref values must be unique within a snapshot.");
    }
    seenRefs.add(row.payload_ref);
    if (!SHA256.test(row.sha256)) {
      return fail("SNAPSHOT_SHARD_SHA_INVALID", "Shard SHA-256 must be 64 lowercase hexadecimal characters.");
    }
    if (!Number.isSafeInteger(row.size_bytes) || row.size_bytes < 0 ||
        !Number.isSafeInteger(row.row_count) || row.row_count < 0) {
      return fail("SNAPSHOT_SHARD_TOTAL_INVALID", "Shard size and row count must be non-negative safe integers.");
    }
    return {
      number: row.shard_number,
      sha256: row.sha256,
      size_bytes: row.size_bytes,
      row_count: row.row_count,
      codec: "zip-deflate",
      payload_ref: row.payload_ref,
    };
  });

  const manifest = validateSnapshotWireManifest({
    schema_version: snapshot.schema_version,
    contract_version: CONTRACT_VERSION,
    snapshot_id: snapshot.snapshot_id,
    generation: snapshot.generation,
    generated_at_utc: canonicalUtcSecond(snapshot.generated_at),
    record_count: snapshot.record_count,
    total_bytes: snapshot.total_bytes,
    previous_snapshot_id: snapshot.previous_snapshot_id,
    min_client_version: snapshot.minimum_client_version,
    data_watermark: snapshot.data_watermark_token,
    shards,
  });

  const manifestBytes = serializeSnapshotWireManifest(manifest);
  const externalDigest = await sha256Hex(manifestBytes);
  if (!SHA256.test(externalDigest)) {
    return fail("SNAPSHOT_WIRE_DIGEST_FAILED", "The canonical wire manifest digest could not be calculated.");
  }

  // The internal checksum is deliberately not compared or copied: the wire
  // digest is defined over the exact schema-v3 serialized bytes above.
  void snapshot.internal_manifest_sha256;
  void encoder;
  return {
    manifest,
    manifest_bytes: manifestBytes,
    manifest_sha256: externalDigest,
  };
}
