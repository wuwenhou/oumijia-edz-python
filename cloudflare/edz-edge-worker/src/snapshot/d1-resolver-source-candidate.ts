import { createSnapshotWatermarkToken } from "./watermark-token";
import { snapshotShardObjectKey } from "../storage/object-key";
import type {
  SnapshotRegistryReadRow,
  SnapshotShardReadRow,
} from "./registry-wire-adapter";
import type {
  SnapshotRegistrySourceCandidate,
} from "./route-candidate";
import type { SnapshotShardResolverReadContext } from "./resolver";

export interface SnapshotResolverD1Statement {
  bind(...values: Array<string | number | null>): SnapshotResolverD1Statement;
  all<T>(): Promise<{ success: boolean; results: T[] }>;
}

export interface SnapshotResolverD1Database {
  prepare(sql: string): SnapshotResolverD1Statement;
}

type SnapshotD1Row = {
  snapshot_id: string;
  schema_version: number;
  generation: number | null;
  generated_at: string;
  record_count: number;
  previous_snapshot_id: string | null;
  data_watermark_seq: number;
  total_bytes: number;
  manifest_sha256?: string;
  minimum_client_version: string;
  snapshot_state: "BUILDING" | "READY" | "RETIRED" | "FAILED";
};

type ShardD1Row = {
  snapshot_id: string;
  shard_number: number;
  payload_ref: string | null;
  object_key: string;
  sha256: string;
  size_bytes: number;
  row_count: number;
};

const MAX_SNAPSHOT_SHARDS = 2048;
const LATEST_READY_SQL = `
SELECT snapshot_id, schema_version, generation, generated_at, record_count,
       previous_snapshot_id, data_watermark_seq, total_bytes, manifest_sha256,
       minimum_client_version, snapshot_state
FROM catalog_snapshots
WHERE snapshot_state = 'READY' AND generation IS NOT NULL
ORDER BY generation DESC, snapshot_id DESC
LIMIT 1
`;
const SHARDS_BY_SNAPSHOT_SQL = `
SELECT snapshot_id, shard_number, payload_ref, object_key, sha256, size_bytes, row_count
FROM catalog_snapshot_shards
WHERE snapshot_id = ?
ORDER BY shard_number
LIMIT 2049
`;
const SHARD_BY_PAYLOAD_REF_SQL = `
SELECT snapshot_id, shard_number, payload_ref, object_key, sha256, size_bytes, row_count
FROM catalog_snapshot_shards
WHERE payload_ref = ?
LIMIT 2
`;
const SNAPSHOT_BY_ID_SQL = `
SELECT snapshot_id, schema_version, generation, generated_at, record_count,
       previous_snapshot_id, data_watermark_seq, total_bytes, manifest_sha256,
       minimum_client_version, snapshot_state
FROM catalog_snapshots
WHERE snapshot_id = ?
LIMIT 1
`;

export class SnapshotResolverRepositoryError extends Error {
  readonly code: string;
  constructor(code: string, message: string) {
    super(message);
    this.name = "SnapshotResolverRepositoryError";
    this.code = code;
  }
}

async function query<T>(
  db: SnapshotResolverD1Database,
  sql: string,
  bindings: Array<string | number | null> = [],
): Promise<T[]> {
  try {
    const statement = db.prepare(sql);
    const result = await statement.bind(...bindings).all<T>();
    if (!result.success || !Array.isArray(result.results)) {
      throw new Error("D1 query returned an unsuccessful result.");
    }
    return result.results;
  } catch {
    // Never include SQL, bound values, key material or private object locators
    // in the response-facing error.
    throw new SnapshotResolverRepositoryError(
      "SNAPSHOT_REGISTRY_QUERY_FAILED",
      "Snapshot registry data is unavailable or the approved v3 schema is not present.",
    );
  }
}

function asShard(row: ShardD1Row): SnapshotShardReadRow {
  return {
    snapshot_id: typeof row.snapshot_id === "string" ? row.snapshot_id : "",
    shard_number: row.shard_number,
    payload_ref: typeof row.payload_ref === "string" ? row.payload_ref : "",
    object_key: typeof row.object_key === "string" ? row.object_key : "",
    sha256: typeof row.sha256 === "string" ? row.sha256 : "",
    size_bytes: row.size_bytes,
    row_count: row.row_count,
  };
}

function deriveCompression(
  snapshotId: string,
  shards: readonly SnapshotShardReadRow[],
): "zip" | "zstd" | "none" {
  if (shards.length === 0) return "none";
  const candidates = ["zip", "zstd", "none"] as const;
  const match = candidates.find((compression) =>
    shards.every((shard) =>
      shard.object_key === snapshotShardObjectKey(snapshotId, shard.shard_number, compression)
    ),
  );
  if (!match) {
    throw new SnapshotResolverRepositoryError(
      "SNAPSHOT_OBJECT_KEY_MAPPING_INVALID",
      "Snapshot shard object keys do not prove one supported compression format.",
    );
  }
  return match;
}

async function asSnapshot(
  row: SnapshotD1Row,
  shards: readonly SnapshotShardReadRow[],
  watermarkKey: CryptoKey,
): Promise<SnapshotRegistryReadRow> {
  if (!Number.isSafeInteger(row.generation) || (row.generation ?? 0) < 1) {
    throw new SnapshotResolverRepositoryError(
      "SNAPSHOT_GENERATION_MISSING",
      "Only snapshots with a positive persisted v3 generation are eligible for serving.",
    );
  }
  let watermark: string;
  try {
    watermark = await createSnapshotWatermarkToken(
      row.snapshot_id,
      row.data_watermark_seq,
      watermarkKey,
    );
  } catch {
    throw new SnapshotResolverRepositoryError(
      "SNAPSHOT_WATERMARK_UNAVAILABLE",
      "The snapshot watermark token could not be derived.",
    );
  }
  return {
    snapshot_id: row.snapshot_id,
    schema_version: row.schema_version,
    generation: row.generation!,
    generated_at: row.generated_at,
    record_count: row.record_count,
    previous_snapshot_id: row.previous_snapshot_id,
    total_bytes: row.total_bytes,
    minimum_client_version: row.minimum_client_version,
    data_watermark_token: watermark,
    snapshot_state: row.snapshot_state,
    compression: deriveCompression(row.snapshot_id, shards),
    internal_manifest_sha256: row.manifest_sha256,
  };
}

/**
 * D1 repository candidate for SnapshotRouteCandidateDependencies.
 *
 * It expects the additive v3 columns generation and payload_ref from migration
 * 0007. Legacy READY rows retain NULL generation and are deliberately excluded.
 * Compression is accepted only when every private
 * object_key exactly matches snapshotShardObjectKey() for one encoding.
 */
export function createD1SnapshotResolverSourceCandidate(input: {
  db: SnapshotResolverD1Database;
  watermarkKey: CryptoKey;
}): SnapshotRegistrySourceCandidate {
  if (!input?.db || typeof input.db.prepare !== "function") {
    throw new Error("A D1 database binding is required.");
  }
  if (!input.watermarkKey) {
    throw new Error("A trusted snapshot watermark HMAC key is required.");
  }

  return {
    async loadLatestReadySnapshot() {
      const rows = await query<SnapshotD1Row>(input.db, LATEST_READY_SQL);
      if (rows.length === 0) return { snapshot: null, shards: [] };
      if (rows.length !== 1) {
        throw new SnapshotResolverRepositoryError(
          "SNAPSHOT_REGISTRY_AMBIGUOUS",
          "The latest READY snapshot query did not return exactly one row.",
        );
      }
      const row = rows[0];
      const rawShards = await query<ShardD1Row>(
        input.db,
        SHARDS_BY_SNAPSHOT_SQL,
        [row.snapshot_id],
      );
      const shards = rawShards.map(asShard);
      const snapshot = await asSnapshot(row, shards, input.watermarkKey);
      return { snapshot, shards };
    },

    async loadShardResolverContext(payloadRef: string): Promise<SnapshotShardResolverReadContext> {
      const matches = await query<ShardD1Row>(
        input.db,
        SHARD_BY_PAYLOAD_REF_SQL,
        [payloadRef],
      );
      const payloadRefMatches = matches.map(asShard);
      if (matches.length !== 1) {
        return {
          snapshot: null,
          parentShards: [],
          payloadRefMatches,
        };
      }

      const parentId = matches[0].snapshot_id;
      const snapshotRows = await query<SnapshotD1Row>(
        input.db,
        SNAPSHOT_BY_ID_SQL,
        [parentId],
      );
      if (snapshotRows.length !== 1) {
        return {
          snapshot: null,
          parentShards: [],
          payloadRefMatches,
        };
      }
      const rawParentShards = await query<ShardD1Row>(
        input.db,
        SHARDS_BY_SNAPSHOT_SQL,
        [parentId],
      );
      const parentShards = rawParentShards.map(asShard);
      const snapshot = await asSnapshot(
        snapshotRows[0],
        parentShards,
        input.watermarkKey,
      );
      return {
        snapshot,
        parentShards,
        payloadRefMatches,
      };
    },
  };
}
