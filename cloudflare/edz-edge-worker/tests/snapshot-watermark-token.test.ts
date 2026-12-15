import { describe, expect, it } from "vitest";
import golden from "./fixtures/snapshot_watermark_v1_golden.json";
import {
  createSnapshotWatermarkToken,
  SnapshotWatermarkTokenError,
  verifySnapshotWatermarkToken,
} from "../src/snapshot/watermark-token";

async function testKey(seed: string): Promise<CryptoKey> {
  return crypto.subtle.importKey(
    "raw",
    new TextEncoder().encode(seed.padEnd(32, "!")),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign", "verify"],
  );
}

describe("opaque snapshot watermark token", () => {
  it("matches the shared cross-language HMAC-SHA-256 known-answer vector", async () => {
    const keyBytes = Uint8Array.from(
      golden.test_key_hex.match(/.{2}/g)!.map((byte) => parseInt(byte, 16)),
    );
    const key = await crypto.subtle.importKey(
      "raw",
      keyBytes,
      { name: "HMAC", hash: "SHA-256" },
      false,
      ["sign", "verify"],
    );
    const token = await createSnapshotWatermarkToken(
      golden.snapshot_id,
      golden.data_watermark_seq,
      key,
    );
    expect(token).toBe(golden.token);
    await expect(
      verifySnapshotWatermarkToken(token, golden.snapshot_id, golden.data_watermark_seq, key),
    ).resolves.toBe(true);
  });

  it("is deterministic, versioned and does not expose the snapshot sequence", async () => {
    const key = await testKey("local-test-key");
    const sequence = 987654321;
    const token = await createSnapshotWatermarkToken("snapshot_20261214_01", sequence, key);
    const repeated = await createSnapshotWatermarkToken("snapshot_20261214_01", sequence, key);

    expect(token).toBe(repeated);
    expect(token.startsWith("w1_")).toBe(true);
    expect(token).not.toContain(String(sequence));
    expect(token).not.toContain("snapshot_20261214_01");
    expect(token).toMatch(/^w1_[A-Za-z0-9_-]{43}$/);
    await expect(
      verifySnapshotWatermarkToken(token, "snapshot_20261214_01", sequence, key),
    ).resolves.toBe(true);
  });

  it("cannot be replayed for a different snapshot or sequence", async () => {
    const key = await testKey("local-test-key");
    const token = await createSnapshotWatermarkToken("snapshot_20261214_01", 1001, key);

    await expect(
      verifySnapshotWatermarkToken(token, "snapshot_20261214_02", 1001, key),
    ).resolves.toBe(false);
    await expect(
      verifySnapshotWatermarkToken(token, "snapshot_20261214_01", 1002, key),
    ).resolves.toBe(false);
  });

  it("cannot be verified with a different key", async () => {
    const keyA = await testKey("local-test-key-a");
    const keyB = await testKey("local-test-key-b");
    const token = await createSnapshotWatermarkToken("snapshot_20261214_01", 1001, keyA);

    await expect(
      verifySnapshotWatermarkToken(token, "snapshot_20261214_01", 1001, keyB),
    ).resolves.toBe(false);
  });

  it("returns false for malformed tokens", async () => {
    const key = await testKey("local-test-key");
    await expect(
      verifySnapshotWatermarkToken("w1_not-a-mac", "snapshot_20261214_01", 1001, key),
    ).resolves.toBe(false);
    await expect(
      verifySnapshotWatermarkToken("not-versioned", "snapshot_20261214_01", 1001, key),
    ).resolves.toBe(false);
  });

  it("rejects invalid snapshot IDs and unsafe sequences", async () => {
    const key = await testKey("local-test-key");
    await expect(
      createSnapshotWatermarkToken("", 1, key),
    ).rejects.toBeInstanceOf(SnapshotWatermarkTokenError);
    await expect(
      createSnapshotWatermarkToken("snapshot_20261214_01", -1, key),
    ).rejects.toMatchObject({ code: "WATERMARK_SEQUENCE_INVALID" });
    await expect(
      createSnapshotWatermarkToken("snapshot_20261214_01", Number.MAX_SAFE_INTEGER + 1, key),
    ).rejects.toMatchObject({ code: "WATERMARK_SEQUENCE_INVALID" });
  });
});
