import type { D1Result, D1Statement } from "../catalog/repository";
import { snapshotShardObjectKey } from "../storage/object-key";
import { createSnapshotPayloadRef, isSnapshotPayloadRef } from "./payload-ref";
import { verifyStoredObject, type R2BucketReader } from "../storage/r2";
import {
  verifySnapshotManifest,
  type SnapshotManifest,
} from "./manifest";
import {
  assertSnapshotBuildLock,
  releaseSnapshotBuildLock,
  type SnapshotBuildLease,
  type SnapshotLockDatabase,
} from "./lock";

export interface SnapshotD1Statement extends D1Statement {
  bind(...values: Array<string | number | null>): SnapshotD1Statement;
  all<T>(): Promise<D1Result<T>>;
}
export interface SnapshotD1Database extends SnapshotLockDatabase {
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
  generation: number | null;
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
  payload_ref: string | null;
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

async function allocateSnapshotGeneration(db: SnapshotD1Database): Promise<number> {
  const result = await db.prepare(
    "UPDATE catalog_snapshot_generation_state " +
    "SET last_generation = last_generation + 1 WHERE id = 1 " +
    "RETURNING last_generation",
  ).all<{ last_generation: number }>();
  const generation = result.results[0]?.last_generation;
  if (!result.success || result.results.length !== 1 ||
      !Number.isSafeInteger(generation) || generation! < 1) {
    throw new SnapshotRegistryError(
      "SNAPSHOT_GENERATION_ALLOCATION_FAILED",
      "A positive monotonic snapshot generation could not be allocated under the current build lease.",
    );
  }
  return generation!;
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
  // Allocate before INSERT so the database trigger can prove that the row uses
  // the current global sequence. A retry may leave a harmless generation gap.
  const generation = await allocateSnapshotGeneration(db);
  const insert = db.prepare(
    "INSERT OR IGNORE INTO catalog_snapshots (" +
      "snapshot_id, generation, schema_version, generated_at, record_count, previous_snapshot_id, " +
      "data_watermark_seq, total_bytes, manifest_sha256, minimum_client_version, snapshot_state" +
    ") VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'BUILDING')",
  ).bind(
    manifest.snapshot_id,
    generation,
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

  // A BUILDING row created before migration 0007 can be resumed by assigning a
  // fresh generation once. Existing READY/terminal rows are never backfilled.
  const assignLegacyBuilding = await db.prepare(
    "UPDATE catalog_snapshots SET generation = ? " +
    "WHERE snapshot_id = ? AND snapshot_state = 'BUILDING' AND generation IS NULL " +
    "RETURNING generation",
  ).bind(generation, manifest.snapshot_id).all<{ generation: number }>();
  if (!assignLegacyBuilding.success) {
    throw new SnapshotRegistryError("SNAPSHOT_GENERATION_ASSIGN_FAILED", "The BUILDING snapshot generation could not be assigned.");
  }

  const query = await db.prepare(
    "SELECT snapshot_id, generation, schema_version, generated_at, record_count, previous_snapshot_id, " +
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
  if (!Number.isSafeInteger(row.generation) || (row.generation ?? 0) < 1) {
    throw new SnapshotRegistryError("SNAPSHOT_GENERATION_MISSING", "The BUILDING snapshot has no positive generation.");
  }
  return row;
}

async function registerShardRows(
  db: SnapshotD1Database,
  manifest: SnapshotManifest,
): Promise<void> {
  const planned = manifest.shards.map((shard) => ({
    shard,
    payloadRef: createSnapshotPayloadRef(),
    objectKey: snapshotShardObjectKey(
      manifest.snapshot_id,
      shard.shard_number,
      manifest.compression,
    ),
  }));
  const statements = planned.map(({ shard, payloadRef, objectKey }) =>
    db.prepare(
      "INSERT OR IGNORE INTO catalog_snapshot_shards " +
        "(snapshot_id, shard_number, payload_ref, object_key, sha256, size_bytes, row_count) " +
      "VALUES (?, ?, ?, ?, ?, ?, ?)",
    ).bind(
      manifest.snapshot_id,
      shard.shard_number,
      payloadRef,
      objectKey,
      shard.sha256,
      shard.size_bytes,
      shard.row_count,
    ),
  );

  for (let offset = 0; offset < statements.length; offset += MAX_SHARD_INSERT_BATCH) {
    const chunk = statements.slice(offset, offset + MAX_SHARD_INSERT_BATCH);
    const results = await db.batch(chunk);
    if (results.length !== chunk.length || results.some((result) => !result.success)) {
      throw new SnapshotRegistryError("SNAPSHOT_SHARD_REGISTER_FAILED", "One or more shard records could not be registered.");
    }
  }

  // A BUILDING shard row created before migration 0007 may still have NULL
  // payload_ref. Assign a fresh opaque reference once; never derive it from
  // object_key. Retries preserve any reference already stored on that row.
  const fillMissingRefs = planned.map(({ shard, payloadRef }) =>
    db.prepare(
      "UPDATE catalog_snapshot_shards SET payload_ref = ? " +
      "WHERE snapshot_id = ? AND shard_number = ? AND payload_ref IS NULL",
    ).bind(payloadRef, manifest.snapshot_id, shard.shard_number),
  );
  for (let offset = 0; offset < fillMissingRefs.length; offset += MAX_SHARD_INSERT_BATCH) {
    const chunk = fillMissingRefs.slice(offset, offset + MAX_SHARD_INSERT_BATCH);
    const results = await db.batch(chunk);
    if (results.length !== chunk.length || results.some((result) => !result.success)) {
      throw new SnapshotRegistryError("SNAPSHOT_SHARD_REF_ASSIGN_FAILED", "One or more BUILDING shards could not receive an opaque payload reference.");
    }
  }

  const stored = await db.prepare(
    "SELECT shard_number, payload_ref, object_key, sha256, size_bytes, row_count " +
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
      !isSnapshotPayloadRef(actual.payload_ref) ||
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
  lease: SnapshotBuildLease,
  now: Date,
): Promise<void> {
  const nowIso = now.toISOString();
  const update = await db.prepare(
    "UPDATE catalog_snapshots SET snapshot_state = 'READY' " +
    "WHERE snapshot_id = ? AND snapshot_state = 'BUILDING' " +
    "AND data_watermark_seq = ? " +
    "AND EXISTS (SELECT 1 FROM catalog_snapshot_build_lock l " +
      "WHERE l.id = 1 AND l.build_id = ? AND l.lease_owner = ? " +
      "AND l.fence_token = ? AND l.snapshot_watermark_seq = ? AND l.expires_at > ?) " +
    "RETURNING snapshot_id",
  ).bind(
    manifest.snapshot_id,
    lease.snapshot_watermark_seq,
    lease.build_id,
    lease.lease_owner,
    lease.fence_token,
    lease.snapshot_watermark_seq,
    nowIso,
  ).all<{ snapshot_id: string }>();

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
    current.results[0].data_watermark_seq === lease.snapshot_watermark_seq &&
    current.results[0].manifest_sha256 === manifest.manifest_sha256
  ) {
    return;
  }

  throw new SnapshotRegistryError(
    "SNAPSHOT_READY_REJECTED",
    "D1 refused to publish the snapshot. The build lease may have expired or been superseded.",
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
    buildLease: SnapshotBuildLease;
    db: SnapshotD1Database;
    bucket: R2BucketReader;
    now?: Date;
  },
): Promise<{ snapshot_id: string; state: "READY"; manifest_sha256: string }> {
  const manifest = await verifySnapshotManifest(input.manifest);
  const now = input.now ?? new Date();
  const dataWatermarkSequence = input.buildLease.snapshot_watermark_seq;
  assertWatermark(dataWatermarkSequence);
  await assertSnapshotBuildLock(input.buildLease, { db: input.db, now });

  const existing = await createOrResumeBuilding(
    input.db,
    manifest,
    dataWatermarkSequence,
  );

  if (existing.snapshot_state !== "READY") {
    for (const shard of manifest.shards) {
      const key = snapshotShardObjectKey(
        manifest.snapshot_id,
        shard.shard_number,
        manifest.compression,
      );
      await verifyStoredObject(input.bucket, key, shard.sha256, shard.size_bytes);
    }
    await registerShardRows(input.db, manifest);
    await assertSnapshotBuildLock(input.buildLease, { db: input.db, now: input.now ?? new Date() });
    await markReady(input.db, manifest, input.buildLease, input.now ?? new Date());
  }

  // Release separately after READY. A crash here leaves a READY snapshot and
  // a lease that expires naturally; a stale builder can never remove a newer lease.
  await releaseSnapshotBuildLock(input.buildLease, { db: input.db });

  return {
    snapshot_id: manifest.snapshot_id,
    state: "READY",
    manifest_sha256: manifest.manifest_sha256,
  };
}
