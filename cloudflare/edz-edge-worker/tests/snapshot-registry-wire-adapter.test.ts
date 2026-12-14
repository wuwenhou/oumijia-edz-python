import { describe, expect, it } from "vitest";
import {
  buildSnapshotWireArtifact,
  SnapshotRegistryWireError,
  type SnapshotRegistryReadRow,
  type SnapshotShardReadRow,
} from "../src/snapshot/registry-wire-adapter";
import { verifySnapshotWireManifest } from "../src/snapshot/wire-manifest";

const snapshot: SnapshotRegistryReadRow = {
  snapshot_id: "snapshot_20261214_01",
  schema_version: 3,
  generation: 7,
  generated_at: "2026-12-14T04:00:01.123Z",
  record_count: 3,
  previous_snapshot_id: "snapshot_20261213_01",
  total_bytes: 300,
  minimum_client_version: "0.8.0.8",
  data_watermark_token: "w1_AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
  snapshot_state: "READY",
  compression: "zip",
  internal_manifest_sha256: "f".repeat(64),
};

const shardRows: SnapshotShardReadRow[] = [
  {
    snapshot_id: snapshot.snapshot_id,
    shard_number: 1,
    sha256: "b".repeat(64),
    size_bytes: 200,
    row_count: 2,
    payload_ref: "pr1_BBBBBBBBBBBBBBBBBBBBBB",
    object_key: "private/r2/object/path/shard-00001.zip",
  },
  {
    snapshot_id: snapshot.snapshot_id,
    shard_number: 0,
    sha256: "a".repeat(64),
    size_bytes: 100,
    row_count: 1,
    payload_ref: "pr1_AAAAAAAAAAAAAAAAAAAAAA",
    object_key: "private/r2/object/path/shard-00000.zip",
  },
];

async function expectAdapterError(
  promise: Promise<unknown>,
  code: string,
): Promise<void> {
  await expect(promise).rejects.toMatchObject({ code });
}

describe("snapshot registry → schema-v3 wire adapter candidate", () => {
  it("maps only public fields and computes the digest over exact canonical wire bytes", async () => {
    const artifact = await buildSnapshotWireArtifact(snapshot, shardRows);
    expect(artifact.manifest.generation).toBe(7);
    expect(artifact.manifest.generated_at_utc).toBe("2026-12-14T04:00:01Z");
    expect(artifact.manifest.data_watermark).toBe("w1_AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA");
    expect(artifact.manifest.shards.map((shard) => shard.number)).toEqual([0, 1]);
    expect(artifact.manifest.shards.map((shard) => shard.codec)).toEqual(["zip-deflate", "zip-deflate"]);

    const raw = new TextDecoder().decode(artifact.manifest_bytes);
    expect(raw).not.toContain("private/r2/object/path");
    expect(raw).not.toContain("data_watermark_seq");
    expect(raw).not.toContain("manifest_sha256");
    expect(artifact.manifest_sha256).not.toBe(snapshot.internal_manifest_sha256);

    const verified = await verifySnapshotWireManifest(
      artifact.manifest_bytes,
      artifact.manifest_sha256,
    );
    expect(verified.manifest).toEqual(artifact.manifest);
    expect(verified.manifest_sha256).toBe(artifact.manifest_sha256);
  });

  it("rejects a snapshot that is not READY", async () => {
    await expectAdapterError(
      buildSnapshotWireArtifact({ ...snapshot, snapshot_state: "BUILDING" }, shardRows),
      "SNAPSHOT_NOT_READY",
    );
  });

  it("rejects a missing/non-positive generation", async () => {
    await expectAdapterError(
      buildSnapshotWireArtifact({ ...snapshot, generation: 0 }, shardRows),
      "SNAPSHOT_GENERATION_MISSING",
    );
  });

  it("rejects a raw numeric D1 watermark", async () => {
    await expectAdapterError(
      buildSnapshotWireArtifact({ ...snapshot, data_watermark_token: "123456" }, shardRows),
      "SNAPSHOT_WATERMARK_NOT_OPAQUE",
    );
  });

  it("rejects an unsupported watermark version or length", async () => {
    await expectAdapterError(
      buildSnapshotWireArtifact({ ...snapshot, data_watermark_token: "w2_" + "A".repeat(43) }, shardRows),
      "SNAPSHOT_WATERMARK_NOT_OPAQUE",
    );
    await expectAdapterError(
      buildSnapshotWireArtifact({ ...snapshot, data_watermark_token: "w1_short" }, shardRows),
      "SNAPSHOT_WATERMARK_NOT_OPAQUE",
    );
  });

  it("rejects unsupported internal compression instead of mapping it to ZIP", async () => {
    await expectAdapterError(
      buildSnapshotWireArtifact({ ...snapshot, compression: "zstd" }, shardRows),
      "SNAPSHOT_CODEC_UNSUPPORTED",
    );
  });

  it("rejects payload refs that do not match the versioned 128-bit token format", async () => {
    await expectAdapterError(
      buildSnapshotWireArtifact(snapshot, [{ ...shardRows[1], payload_ref: "opaque-but-not-pr1" }]),
      "SNAPSHOT_PAYLOAD_REF_INVALID",
    );
  });

  it("rejects missing payload refs and duplicate payload refs", async () => {
    await expectAdapterError(
      buildSnapshotWireArtifact(snapshot, [{ ...shardRows[1], payload_ref: "" }]),
      "SNAPSHOT_PAYLOAD_REF_INVALID",
    );
    await expectAdapterError(
      buildSnapshotWireArtifact(snapshot, [
        { ...shardRows[1], shard_number: 0 },
        { ...shardRows[0], shard_number: 1, payload_ref: shardRows[1].payload_ref },
      ]),
      "SNAPSHOT_PAYLOAD_REF_DUPLICATE",
    );
  });

  it("rejects a shard that belongs to a different snapshot", async () => {
    await expectAdapterError(
      buildSnapshotWireArtifact(snapshot, [
        { ...shardRows[0], snapshot_id: "snapshot_other_01", shard_number: 0 },
      ]),
      "SNAPSHOT_SHARD_PARENT_MISMATCH",
    );
  });

  it("rejects manifest totals that do not match the registry shard rows", async () => {
    await expectAdapterError(
      buildSnapshotWireArtifact({ ...snapshot, total_bytes: 301 }, shardRows),
      "SIZE_MISMATCH",
    );
  });
});
