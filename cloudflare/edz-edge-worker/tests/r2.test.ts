import { describe, expect, it } from "vitest";
import { blobObjectKey, snapshotShardObjectKey } from "../src/storage/object-key";
import { createBlobPresignedUrl, createSnapshotShardPresignedUrl, verifyStoredBlob } from "../src/storage/r2";

const hash = "a".repeat(64);
const env = {
  R2_ACCOUNT_ID: "0123456789abcdef0123456789abcdef",
  R2_BUCKET_NAME: "oumijia-edz-local",
  R2_ACCESS_KEY_ID: "local-access-key",
  R2_SECRET_ACCESS_KEY: "local-secret-key-that-is-not-a-real-cloudflare-secret",
};

describe("R2 object keys", () => {
  it("uses deterministic content-addressed EDZ keys", () => {
    expect(blobObjectKey(hash)).toBe(`edz/sha256/aa/${hash}.edz`);
  });
});

describe("R2 presigning", () => {
  it("creates an HTTPS GET URL for the expected bucket and object", async () => {
    const signed = await createBlobPresignedUrl(env, hash, "GET", 120);
    const url = new URL(signed.url);
    expect(url.protocol).toBe("https:");
    expect(url.hostname).toBe(`${env.R2_ACCOUNT_ID}.r2.cloudflarestorage.com`);
    expect(url.pathname).toContain(`/${env.R2_BUCKET_NAME}/edz/sha256/aa/`);
    expect(url.searchParams.get("X-Amz-Expires")).toBe("120");
    expect(signed.required_headers).toEqual({});
  });
  it("binds PUT URLs to the supplied SHA-256 checksum", async () => {
    const signed = await createBlobPresignedUrl(env, hash, "PUT", 120);
    expect(signed.required_headers["x-amz-checksum-sha256"]).toBeTruthy();
    expect(signed.required_headers["content-type"]).toBe("application/octet-stream");
  });

  it("signs only canonical snapshot ZIP shards in an explicitly confirmed non-production bucket", async () => {
    const nonprodEnv = {
      ...env,
      R2_NONPROD_SIGNING_ENABLED: "true",
      R2_NONPROD_BUCKET_CONFIRMATION: env.R2_BUCKET_NAME,
    };
    const objectKey = snapshotShardObjectKey("snapshot_20261216_01", 0, "zip");
    const signed = await createSnapshotShardPresignedUrl(nonprodEnv, objectKey, 120);
    const url = new URL(signed.url);
    expect(signed.method).toBe("GET");
    expect(url.hostname).toBe(`${env.R2_ACCOUNT_ID}.r2.cloudflarestorage.com`);
    expect(url.pathname).toContain(`/${env.R2_BUCKET_NAME}/catalog-snapshots/v3/snapshot_20261216_01/shard-00000.sqlite.zip`);
    expect(url.searchParams.get("X-Amz-Expires")).toBe("120");
    expect(signed.required_headers).toEqual({});
  });

  it("refuses snapshot signing unless the bucket is explicitly confirmed and non-production", async () => {
    const productionLike = {
      ...env,
      R2_BUCKET_NAME: "oumijia-edz-production",
      R2_NONPROD_SIGNING_ENABLED: "true",
      R2_NONPROD_BUCKET_CONFIRMATION: "oumijia-edz-production",
    };
    await expect(createSnapshotShardPresignedUrl(
      productionLike,
      snapshotShardObjectKey("snapshot_20261216_01", 0, "zip"),
      120,
    )).rejects.toThrow(/non-production R2 bucket/);

    await expect(createSnapshotShardPresignedUrl(
      { ...env, R2_NONPROD_SIGNING_ENABLED: "true" },
      snapshotShardObjectKey("snapshot_20261216_01", 0, "zip"),
      120,
    )).rejects.toThrow(/non-production R2 bucket/);
  });
});

describe("R2 object verification", () => {
  it("requires size and provider SHA-256 checksum", async () => {
    const bucket = {
      head: async () => ({ size: 256, checksums: { sha256: new Uint8Array(32).fill(0xaa).buffer } }),
    };
    const result = await verifyStoredBlob(bucket, hash, 256);
    expect(result.sha256).toBe(hash);
    expect(result.key).toBe(blobObjectKey(hash));
  });
  it("does not treat ETag/custom metadata as a checksum", async () => {
    const bucket = {
      head: async () => ({ size: 256, checksums: {}, customMetadata: { sha256: hash } }),
    };
    await expect(verifyStoredBlob(bucket, hash, 256)).rejects.toThrow(/SHA-256 checksum/);
  });
  it("rejects a size mismatch", async () => {
    const bucket = {
      head: async () => ({ size: 257, checksums: { sha256: new Uint8Array(32).fill(0xaa).buffer } }),
    };
    await expect(verifyStoredBlob(bucket, hash, 256)).rejects.toThrow(/size/);
  });
});
