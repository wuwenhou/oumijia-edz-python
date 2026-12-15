import { describe, expect, it, vi } from "vitest";
import { createD1SnapshotResolverSourceCandidate } from "../src/snapshot/d1-resolver-source-candidate";
import type {
  SnapshotResolverD1Database,
  SnapshotResolverD1Statement,
} from "../src/snapshot/d1-resolver-source-candidate";
import { snapshotShardObjectKey } from "../src/storage/object-key";

const snapshotRow = {
  snapshot_id: "snapshot_golden_01",
  schema_version: 3,
  generation: 12,
  generated_at: "2026-12-14T00:00:00.000Z",
  record_count: 1,
  previous_snapshot_id: null,
  data_watermark_seq: 123,
  total_bytes: 123,
  manifest_sha256: "f".repeat(64),
  minimum_client_version: "0.8.0.8",
  snapshot_state: "READY" as const,
};
const shardRow = {
  snapshot_id: snapshotRow.snapshot_id,
  shard_number: 0,
  payload_ref: "pr1_AAAAAAAAAAAAAAAAAAAAAA",
  object_key: snapshotShardObjectKey(snapshotRow.snapshot_id, 0, "zip"),
  sha256: "a".repeat(64),
  size_bytes: 123,
  row_count: 1,
};
const testKeyHex = "3031323334353637383961626364656630313233343536373839616263646566";

async function hmacKey(): Promise<CryptoKey> {
  const bytes = Uint8Array.from(
    testKeyHex.match(/.{2}/g)!.map((byte) => parseInt(byte, 16)),
  );
  return crypto.subtle.importKey(
    "raw",
    bytes,
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign", "verify"],
  );
}

class FakeStatement implements SnapshotResolverD1Statement {
  readonly values: Array<string | number | null> = [];
  constructor(
    readonly sql: string,
    private readonly query: (sql: string, values: Array<string | number | null>) => Promise<unknown[]>,
  ) {}
  bind(...values: Array<string | number | null>): SnapshotResolverD1Statement {
    this.values.splice(0, this.values.length, ...values);
    return this;
  }
  async all<T>(): Promise<{ success: boolean; results: T[] }> {
    const results = await this.query(this.sql, this.values);
    return { success: true, results: results as T[] };
  }
}

function fakeDb(options: {
  snapshots?: unknown[];
  shards?: unknown[];
  onQuery?: (sql: string, values: Array<string | number | null>) => void;
  failForM1Schema?: boolean;
} = {}): SnapshotResolverD1Database {
  return {
    prepare(sql: string): SnapshotResolverD1Statement {
      return new FakeStatement(sql, async (query, values) => {
        options.onQuery?.(query, values);
        if (options.failForM1Schema && /generation|payload_ref/.test(query)) {
          throw new Error("no such column");
        }
        if (query.includes("WHERE payload_ref = ?")) {
          return (options.shards ?? [shardRow])
            .filter((row: any) => row.payload_ref === values[0])
            .slice(0, 2);
        }
        if (query.includes("WHERE snapshot_id = ?") && query.includes("LIMIT 1")) {
          return (options.snapshots ?? [snapshotRow])
            .filter((row: any) => row.snapshot_id === values[0])
            .slice(0, 1);
        }
        if (query.includes("WHERE snapshot_id = ?") && query.includes("ORDER BY shard_number")) {
          return (options.shards ?? [shardRow])
            .filter((row: any) => row.snapshot_id === values[0])
            .slice(0, 2049);
        }
        if (query.includes("WHERE snapshot_state = 'READY'")) {
          return options.snapshots ?? [snapshotRow];
        }
        throw new Error("Unexpected SQL in fake D1: " + query);
      });
    },
  };
}

describe("bounded D1 snapshot resolver source candidate", () => {
  it("uses an indexed exact payload_ref lookup with LIMIT 2, then reads only its parent rows", async () => {
    const queries: Array<{ sql: string; values: Array<string | number | null> }> = [];
    const source = createD1SnapshotResolverSourceCandidate({
      db: fakeDb({
        onQuery: (sql, values) => queries.push({ sql, values: [...values] }),
      }),
      watermarkKey: await hmacKey(),
    });
    const context = await source.loadShardResolverContext(shardRow.payload_ref);

    expect(context.snapshot).toMatchObject({
      snapshot_id: snapshotRow.snapshot_id,
      generation: 12,
      data_watermark_token: "w1_iR2wGBGtOo3s6hbtSKsbT4V1I_MyHbVQZUxTFrGssc4",
      compression: "zip",
      snapshot_state: "READY",
    });
    expect(context.payloadRefMatches).toHaveLength(1);
    expect(context.parentShards).toHaveLength(1);
    expect(context.parentShards[0]).toMatchObject({
      payload_ref: shardRow.payload_ref,
      object_key: shardRow.object_key,
    });
    expect(queries[0].sql).toContain("WHERE payload_ref = ?");
    expect(queries[0].sql).toContain("LIMIT 2");
    expect(queries[0].values).toEqual([shardRow.payload_ref]);
    expect(queries.some((item) => item.sql.includes("WHERE snapshot_id = ?") &&
      item.sql.includes("ORDER BY shard_number") && item.sql.includes("LIMIT 2049"))).toBe(true);
    expect(queries.every((item) => !/SELECT \* FROM catalog_snapshot_shards/i.test(item.sql))).toBe(true);
  });

  it("returns two global matches for the pure resolver to reject as ambiguous", async () => {
    const duplicate = {
      ...shardRow,
      snapshot_id: "snapshot_other_0001",
    };
    const source = createD1SnapshotResolverSourceCandidate({
      db: fakeDb({ shards: [shardRow, duplicate] }),
      watermarkKey: await hmacKey(),
    });
    const context = await source.loadShardResolverContext(shardRow.payload_ref);
    expect(context.payloadRefMatches).toHaveLength(2);
    expect(context.snapshot).toBeNull();
    expect(context.parentShards).toEqual([]);
  });

  it("derives ZIP only from exact canonical object-key mapping", async () => {
    const wrongKey = { ...shardRow, object_key: "private/snapshots/shard-00000.zip" };
    const source = createD1SnapshotResolverSourceCandidate({
      db: fakeDb({ shards: [wrongKey] }),
      watermarkKey: await hmacKey(),
    });
    await expect(source.loadShardResolverContext(shardRow.payload_ref))
      .rejects.toMatchObject({ code: "SNAPSHOT_OBJECT_KEY_MAPPING_INVALID" });
  });

  it("rejects the current M1 schema when the approved v3 columns are absent", async () => {
    const source = createD1SnapshotResolverSourceCandidate({
      db: fakeDb({ failForM1Schema: true }),
      watermarkKey: await hmacKey(),
    });
    await expect(source.loadShardResolverContext(shardRow.payload_ref))
      .rejects.toMatchObject({ code: "SNAPSHOT_REGISTRY_QUERY_FAILED" });
  });

  it("loads the latest READY snapshot and computes the matching opaque HMAC watermark", async () => {
    const source = createD1SnapshotResolverSourceCandidate({
      db: fakeDb(),
      watermarkKey: await hmacKey(),
    });
    const loaded = await source.loadLatestReadySnapshot();
    expect(loaded.snapshot).toMatchObject({
      snapshot_id: snapshotRow.snapshot_id,
      data_watermark_token: "w1_iR2wGBGtOo3s6hbtSKsbT4V1I_MyHbVQZUxTFrGssc4",
      compression: "zip",
    });
    expect(loaded.shards).toHaveLength(1);
  });

  it("rejects source composition without a database or trusted HMAC key", async () => {
    const key = await hmacKey();
    expect(() => createD1SnapshotResolverSourceCandidate({
      db: undefined as never,
      watermarkKey: key,
    })).toThrow(/D1 database binding/);
    expect(() => createD1SnapshotResolverSourceCandidate({
      db: fakeDb(),
      watermarkKey: undefined as never,
    })).toThrow(/trusted snapshot watermark HMAC key/);
  });
});
