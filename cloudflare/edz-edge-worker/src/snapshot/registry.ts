import type { D1Result, D1Statement } from "../catalog/repository";
import { snapshotShardObjectKey } from "../storage/object-key";
import { verifyStoredObject, type R2BucketReader } from "../storage/r2";
import {
  verifySnapshotManifest,
  type SnapshotManifest,
} from "./manifest";

export interface SnapshotD1Statement extends D1Statement {
  bind(...values: Array<string | number | null>): SnapshotD1Statement;
  all<T>(): Promise<D1Result<T>>;
}
export interface SnapshotD1Database {
  prepare(sql: string): SnapshotD1Statement;
  batch<T = unknown>(statements: SnapshotD1Statement[]): Promise<Array<D1Result<T>>>;
}

export class SnapshotRegistryError extends Error {
  readonly code: string;
  constructor(code: string, message: string) {
    super(message);
    this.name = "SnapshotRegistryError";
    this.code = code;
  }
}

type SnapshotRow = {
  snapshot_id: string;
  schema_version: number;
  generated_at: string;
  record_count: number;
  previous_snapshot_id: string | null;
  data_watermark_seq: number;
  total_bytes: number;
  manifest_sha256: string;
  minimum_client_version: string;
  snapshot_state: "BUILDING" | "READY" | "RETIRED" | "FAILED";
};
type ShardRow = {
  shard_number: number;
  object_key: string;
  sha256: string;
  size_bytes: number;
  row_count: number;
};

const MAX_SHARD_INSERT_BATCH = 40;

function assertWatermark(value: number): void {
  if (!Number.isSafeInteger(value) || value < 0) {
    throw new SnapshotRegistryError("INVALID_WATERMARK", "The internal D1 watermark must be a non-negative safe integer.");
  }
}

function sameSnapshot(row: SnapshotRow, manifest: SnapshotManifest, watermark: number): boolean {
  return row.snapshot_id === manifest.snapshot_id &&
    row.schema_version === manifest.catalog_schema_version &&
    row.generated_at === manifest.generated_at &&
    row.record_count === manifest.record_count &&
    row.previous_snapshot_id === manifest.previous_snapshot_id &&
    row.data_watermark_seq === watermark &&
    row.total_bytes === manifest.total_bytes &&
    row.manifest_sha256 === manifest.manifest_sha256 &&
    row.minimum_client_version === manifest.minimum_client_version;
}

async function createOrResumeBuilding(
  db: SnapshotD1Database,
  manifest: SnapshotManifest,
  dataWatermarkSequence: number,
): Promise<SnapshotRow> {
  const insert = db.prepare(
    "INSERT OR IGNORE INTO catalog_snapshots (" +
      "snapshot_id, schema_version, generated_at, record_count, previous_snapshot_id, " +
      "data_watermark_seq, total_bytes, manifest_sha256, minimum_client_version, snapshot_state" +
    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'BUILDING')",
  ).bind(
    manifest.snapshot_id,
    manifest.catalog_schema_version,
    manifest.generated_at,
    manifest.record_count,
    manifest.previous_snapshot_id,
    dataWatermarkSequence,
    manifest.total_bytes,
    manifest.manifest_sha256,
    manifest.minimum_client_version,
  );

  const insertResult = await db.batch([insert]);
  if (!insertResult[0]?.success) {
    throw new SnapshotRegistryError("SNAPSHOT_CREATE_FAILED", "The snapshot BUILDING record could not be created.");
  }

  const query = await db.prepare(
    "SELECT snapshot_id, schema_version, generated_at, record_count, previous_snapshot_id, " +
      "data_watermark_seq, total_bytes, manifest_sha256, minimum_client_version, snapshot_state " +
    "FROM catalog_snapshots WHERE snapshot_id = ? LIMIT 1",
  ).bind(manifest.snapshot_id).all<SnapshotRow>();

  if (!query.success || query.results.length !== 1) {
    throw new SnapshotRegistryError("SNAPSHOT_NOT_FOUND", "The snapshot BUILDING record could not be read back.");
  }

  const row = query.results[0];
  if (!sameSnapshot(row, manifest, dataWatermarkSequence)) {
    throw new SnapshotRegistryError("SNAPSHOT_ID_CONFLICT", "The snapshot ID already exists with different immutable metadata.");
  }
  if (row.snapshot_state === "FAILED" || row.snapshot_state === "RETIRED") {
    throw new SnapshotRegistryError("SNAPSHOT_TERMINAL", "A FAILED or RETIRED snapshot cannot be resumed.");
  }
  return row;
}

async function registerShardRows(
  db: SnapshotD1Database,
  manifest: SnapshotManifest,
): Promise<void> {
  const statements = manifest.shards.map((shard) => {
    const objectKey = snapshotShardObjectKey(
      manifest.snapshot_id,
      shard.shard_number,
      manifest.compression,
    );
    return db.prepare(
      "INSERT OR IGNORE INTO catalog_snapshot_shards " +
        "(snapshot_id, shard_number, object_key, sha256, size_bytes, row_count) " +
      "VALUES (?, ?, ?, ?, ?, ?)",
    ).bind(
      manifest.snapshot_id,
      shard.shard_number,
      objectKey,
      shard.sha256,
      shard.size_bytes,
      shard.row_count,
    );
  });

  for (let offset = 0; offset < statements.length; offset += MAX_SHARD_INSERT_BATCH) {
    const chunk = statements.slice(offset, offset + MAX_SHARD_INSERT_BATCH);
    const results = await db.batch(chunk);
    if (results.length !== chunk.length || results.some((result) => !result.success)) {
      throw new SnapshotRegistryError("SNAPSHOT_SHARD_REGISTER_FAILED", "One or more shard records could not be registered.");
    }
  }

  const stored = await db.prepare(
    "SELECT shard_number, object_key, sha256, size_bytes, row_count " +
    "FROM catalog_snapshot_shards WHERE snapshot_id = ? ORDER BY shard_number",
  ).bind(manifest.snapshot_id).all<ShardRow>();

  if (!stored.success || stored.results.length !== manifest.shards.length) {
    throw new SnapshotRegistryError("SNAPSHOT_SHARD_SET_MISMATCH", "The registered shard count differs from the manifest.");
  }

  for (let index = 0; index < manifest.shards.length; index += 1) {
    const expected = manifest.shards[index];
    const actual = stored.results[index];
    const expectedKey = snapshotShardObjectKey(
      manifest.snapshot_id,
      expected.shard_number,
      manifest.compression,
    );
    if (
      actual.shard_number !== expected.shard_number ||
      actual.object_key !== expectedKey ||
      actual.sha256 !== expected.sha256 ||
      actual.size_bytes !== expected.size_bytes ||
      actual.row_count !== expected.row_count
    ) {
      throw new SnapshotRegistryError("SNAPSHOT_SHARD_CONFLICT", "A stored shard record conflicts with the signed manifest.");
    }
  }
}

async function markReady(
  db: SnapshotD1Database,
  manifest: SnapshotManifest,
  dataWatermarkSequence: number,
): Promise<void> {
  const update = await db.prepare(
    "UPDATE catalog_snapshots SET snapshot_state = 'READY' " +
    "WHERE snapshot_id = ? AND snapshot_state = 'BUILDING' " +
    "AND data_watermark_seq = ? RETURNING snapshot_id",
  ).bind(manifest.snapshot_id, dataWatermarkSequence).all<{ snapshot_id: string }>();

  if (update.success && update.results.length === 1) return;

  const current = await db.prepare(
    "SELECT snapshot_state, schema_version, data_watermark_seq, manifest_sha256 " +
    "FROM catalog_snapshots WHERE snapshot_id = ? LIMIT 1",
  ).bind(manifest.snapshot_id).all<{
    snapshot_state: string;
    schema_version: number;
    data_watermark_seq: number;
    manifest_sha256: string;
  }>();

  if (
    current.success &&
    current.results.length === 1 &&
    current.results[0].snapshot_state === "READY" &&
    current.results[0].schema_version === manifest.catalog_schema_version &&
    current.results[0].data_watermark_seq === dataWatermarkSequence &&
    current.results[0].manifest_sha256 === manifest.manifest_sha256
  ) {
    return; // Idempotent retry after a successful READY transition.
  }

  throw new SnapshotRegistryError(
    "SNAPSHOT_READY_REJECTED",
    "D1 refused to publish the snapshot. Check watermark and shard aggregate guards.",
  );
}

/**
 * Registers an immutable snapshot only after every already-uploaded R2 shard
 * passes provider SHA-256 + size verification. The snapshot is inserted as
 * BUILDING, the exact shard set is verified, and D1's READY triggers enforce
 * total bytes, record count and high-watermark constraints.
 *
 * The SQLite builder is intentionally external to the Worker request. It
 * creates the local SQLite shard files and uploads them before this function
 * is called; Worker does not load the entire catalogue into memory.
 */
export async function publishSnapshot(
  input: {
    manifest: unknown;
    dataWatermarkSequence: number;
    db: SnapshotD1Database;
    bucket: R2BucketReader;
  },
): Promise<{ snapshot_id: string; state: "READY"; manifest_sha256: string }> {
  assertWatermark(input.dataWatermarkSequence);
  const manifest = await verifySnapshotManifest(input.manifest);

  const existing = await createOrResumeBuilding(
    input.db,
    manifest,
    input.dataWatermarkSequence,
  );

  if (existing.snapshot_state !== "READY") {
    for (const shard of manifest.shards) {
      const key = snapshotShardObjectKey(
        manifest.snapshot_id,
        shard.shard_number,
        manifest.compression,
      );
      await verifyStoredObject(
        input.bucket,
        key,
        shard.sha256,
        shard.size_bytes,
      );
    }
    await registerShardRows(input.db, manifest);
    await markReady(input.db, manifest, input.dataWatermarkSequence);
  }

  return {
    snapshot_id: manifest.snapshot_id,
    state: "READY",
    manifest_sha256: manifest.manifest_sha256,
  };
}
