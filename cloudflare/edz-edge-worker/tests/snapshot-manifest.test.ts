import { describe, expect, it } from "vitest";
import {
  createSnapshotManifest,
  verifySnapshotManifest,
  type SnapshotManifestDraft,
} from "../src/snapshot/manifest";

const base: SnapshotManifestDraft = {
  catalog_schema_version: 3,
  snapshot_id: "snapshot_20261212_01",
  generated_at: "2026-12-12T10:00:00.000Z",
  record_count: 3,
  previous_snapshot_id: null,
  data_watermark: "opaque-watermark-token-20261212",
  total_bytes: 300,
  minimum_client_version: "0.8.0.8",
  asset_format: "sqlite",
  compression: "zstd",
  shards: [
    { shard_number: 1, sha256: "b".repeat(64), size_bytes: 200, row_count: 2 },
    { shard_number: 0, sha256: "a".repeat(64), size_bytes: 100, row_count: 1 },
  ],
};

describe("snapshot manifest integrity", () => {
  it("sorts shard entries and creates a verifiable canonical manifest", async () => {
    const manifest = await createSnapshotManifest(base);
    expect(manifest.shards.map((shard) => shard.shard_number)).toEqual([0, 1]);
    expect(await verifySnapshotManifest(manifest)).toEqual(manifest);
  });

  it("rejects a changed shard hash/size after manifest signing", async () => {
    const manifest = await createSnapshotManifest(base);
    const tampered = {
      ...manifest,
      total_bytes: manifest.total_bytes + 1,
      shards: manifest.shards.map((shard, index) =>
        index === 0 ? { ...shard, size_bytes: shard.size_bytes + 1 } : shard
      ),
    };
    await expect(verifySnapshotManifest(tampered)).rejects.toThrow(/SHA-256 verification failed/);
  });

  it("rejects inconsistent shard row totals", async () => {
    await expect(createSnapshotManifest({
      ...base,
      record_count: 99,
    })).rejects.toThrow(/record_count/);
  });

  it("rejects raw event sequence watermarks", async () => {
    await expect(createSnapshotManifest({
      ...base,
      data_watermark: "12345",
    })).rejects.toThrow(/opaque/);
  });
});
