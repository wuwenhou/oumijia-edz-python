import { describe, expect, it } from "vitest";
import { publishSnapshot, type SnapshotD1Database, type SnapshotD1Statement } from "../src/snapshot/registry";
import type { D1Result } from "../src/catalog/repository";
import type { SnapshotBuildLease } from "../src/snapshot/lock";
import { createSnapshotManifest, type SnapshotManifestDraft } from "../src/snapshot/manifest";

class FakeStatement implements SnapshotD1Statement {
  private values: Array<string | number | null> = [];
  constructor(
    private readonly sql: string,
    private readonly execute: (sql: string, values: Array<string | number | null>) => unknown[],
  ) {}
  bind(...values: Array<string | number | null>): SnapshotD1Statement {
    this.values = values;
    return this;
  }
  async all<T>(): Promise<D1Result<T>> {
    return { success: true, results: this.execute(this.sql, this.values) as T[] };
  }
}

const lease: SnapshotBuildLease = {
  build_id: "snapshot-build-123456",
  lease_owner: "snapshot-builder-ci",
  fence_token: 7,
  snapshot_watermark_seq: 101,
  acquired_at: "2026-12-12T10:00:00.000Z",
  expires_at: "2026-12-12T10:10:00.000Z",
};

class FakeSnapshotDb implements SnapshotD1Database {
  snapshot: Record<string, unknown> | null = null;
  shards: Array<Record<string, unknown>> = [];
  lastGeneration = 0;
  liveLease: SnapshotBuildLease | null = { ...lease };

  prepare(sql: string): SnapshotD1Statement {
    return new FakeStatement(sql, (query, values) => {
      if (query.startsWith("UPDATE catalog_snapshot_generation_state")) {
        this.lastGeneration += 1;
        return [{ last_generation: this.lastGeneration }];
      }
      if (query.startsWith("SELECT build_id FROM catalog_snapshot_build_lock")) {
        return this.liveLease &&
          this.liveLease.build_id === values[0] &&
          this.liveLease.lease_owner === values[1] &&
          this.liveLease.fence_token === values[2] &&
          this.liveLease.snapshot_watermark_seq === values[3]
          ? [{ build_id: this.liveLease.build_id }]
          : [];
      }
      if (query.startsWith("DELETE FROM catalog_snapshot_build_lock")) {
        if (
          this.liveLease &&
          this.liveLease.build_id === values[0] &&
          this.liveLease.lease_owner === values[1] &&
          this.liveLease.fence_token === values[2]
        ) {
          const released = this.liveLease.build_id;
          this.liveLease = null;
          return [{ build_id: released }];
        }
        return [];
      }
      if (query.startsWith("INSERT OR IGNORE INTO catalog_snapshots")) {
        if (!this.snapshot) {
          this.snapshot = {
            snapshot_id: values[0], generation: values[1], schema_version: values[2], generated_at: values[3],
            record_count: values[4], previous_snapshot_id: values[5], data_watermark_seq: values[6],
            total_bytes: values[7], manifest_sha256: values[8], minimum_client_version: values[9],
            snapshot_state: "BUILDING",
          };
        }
        return [];
      }
      if (query.startsWith("UPDATE catalog_snapshots SET generation")) {
        if (this.snapshot && this.snapshot.snapshot_state === "BUILDING" && this.snapshot.generation == null) {
          this.snapshot.generation = values[0];
          return [{ generation: values[0] }];
        }
        return [];
      }
      if (query.startsWith("SELECT snapshot_id, generation")) {
        return this.snapshot ? [this.snapshot] : [];
      }
      if (query.startsWith("INSERT OR IGNORE INTO catalog_snapshot_shards")) {
        const row = {
          snapshot_id: values[0], shard_number: values[1], payload_ref: values[2], object_key: values[3],
          sha256: values[4], size_bytes: values[5], row_count: values[6],
        };
        if (!this.shards.some((shard) => shard.shard_number === row.shard_number)) this.shards.push(row);
        return [];
      }
      if (query.startsWith("UPDATE catalog_snapshot_shards SET payload_ref")) {
        const row = this.shards.find((shard) => shard.snapshot_id === values[1] && shard.shard_number === values[2]);
        if (row && row.payload_ref == null) row.payload_ref = values[0];
        return [];
      }
      if (query.startsWith("SELECT shard_number, payload_ref")) {
        return [...this.shards].sort((a, b) => Number(a.shard_number) - Number(b.shard_number));
      }
      if (query.startsWith("UPDATE catalog_snapshots SET snapshot_state = 'READY'")) {
        if (
          this.snapshot?.snapshot_state === "BUILDING" &&
          this.snapshot.data_watermark_seq === values[1] &&
          this.liveLease?.build_id === values[2] &&
          this.liveLease?.lease_owner === values[3] &&
          this.liveLease?.fence_token === values[4] &&
          this.liveLease?.snapshot_watermark_seq === values[5]
        ) {
          this.snapshot.snapshot_state = "READY";
          return [{ snapshot_id: values[0] }];
        }
        return [];
      }
      if (query.startsWith("SELECT snapshot_state, schema_version")) {
        return this.snapshot ? [this.snapshot] : [];
      }
      return [];
    });
  }

  async batch<T = unknown>(statements: SnapshotD1Statement[]): Promise<Array<D1Result<T>>> {
    return Promise.all(statements.map((statement) => statement.all<T>()));
  }
}

const shaA = "a".repeat(64);
const shaB = "b".repeat(64);
const draft: SnapshotManifestDraft = {
  catalog_schema_version: 3,
  snapshot_id: "snapshot_20261212_02",
  generated_at: "2026-12-12T10:10:00.000Z",
  record_count: 3,
  previous_snapshot_id: null,
  data_watermark: "opaque-snapshot-watermark-20261212",
  total_bytes: 300,
  minimum_client_version: "0.8.0.8",
  asset_format: "sqlite",
  compression: "zstd",
  shards: [
    { shard_number: 0, sha256: shaA, size_bytes: 100, row_count: 1 },
    { shard_number: 1, sha256: shaB, size_bytes: 200, row_count: 2 },
  ],
};

describe("snapshot D1 registry", () => {
  it("verifies every R2 shard then publishes BUILDING -> READY under the current fence", async () => {
    const manifest = await createSnapshotManifest(draft);
    const db = new FakeSnapshotDb();
    const bucket = {
      head: async (key: string) => ({
        size: key.includes("00000") ? 100 : 200,
        checksums: {
          sha256: key.includes("00000")
            ? new Uint8Array(32).fill(0xaa).buffer
            : new Uint8Array(32).fill(0xbb).buffer,
        },
      }),
    };
    const result = await publishSnapshot({ manifest, buildLease: lease, db, bucket });
    expect(result.state).toBe("READY");
    expect(db.snapshot?.snapshot_state).toBe("READY");
    expect(db.shards).toHaveLength(2);
    expect(db.liveLease).toBeNull();
  });

  it("does not publish if an R2 shard is missing its provider checksum", async () => {
    const manifest = await createSnapshotManifest(draft);
    const db = new FakeSnapshotDb();
    const bucket = {
      head: async () => ({ size: 100, checksums: {}, customMetadata: { sha256: shaA } }),
    };
    await expect(publishSnapshot({ manifest, buildLease: lease, db, bucket }))
      .rejects.toThrow(/SHA-256 checksum/);
    expect(db.snapshot?.snapshot_state).toBe("BUILDING");
    expect(db.shards).toHaveLength(0);
    expect(db.liveLease).not.toBeNull();
  });

  it("refuses to publish when the snapshot builder has lost its fence token", async () => {
    const manifest = await createSnapshotManifest(draft);
    const db = new FakeSnapshotDb();
    db.liveLease = { ...lease, fence_token: lease.fence_token + 1 };
    const bucket = { head: async () => ({ size: 100, checksums: { sha256: new Uint8Array(32).fill(0xaa).buffer } }) };
    await expect(publishSnapshot({ manifest, buildLease: lease, db, bucket }))
      .rejects.toThrow(/lease is no longer current/);
    expect(db.snapshot).toBeNull();
  });
});
