import { describe, expect, it } from "vitest";
import {
  assertSnapshotPayloadRef,
  createSnapshotPayloadRef,
  isSnapshotPayloadRef,
  SnapshotPayloadRefError,
} from "../src/snapshot/payload-ref";

describe("opaque snapshot payload_ref", () => {
  it("generates unique versioned 128-bit URL-safe references", () => {
    const values = Array.from({ length: 100 }, () => createSnapshotPayloadRef());
    expect(values.every((value) => /^pr1_[A-Za-z0-9_-]{22}$/.test(value))).toBe(true);
    expect(new Set(values).size).toBe(values.length);
    expect(values.every((value) => !value.includes("://") && !/^\d+$/.test(value))).toBe(true);
  });

  it("recognizes only the supported payload reference version and length", () => {
    expect(isSnapshotPayloadRef("pr1_A".repeat(23))).toBe(false);
    expect(isSnapshotPayloadRef("pr1_" + "A".repeat(22))).toBe(true);
    expect(isSnapshotPayloadRef("pr2_" + "A".repeat(22))).toBe(false);
    expect(isSnapshotPayloadRef("1234567890123456789012")).toBe(false);
  });

  it("asserts resolver input with a typed fail-closed error", () => {
    const valid = createSnapshotPayloadRef();
    expect(() => assertSnapshotPayloadRef(valid)).not.toThrow();
    try {
      assertSnapshotPayloadRef("https://bucket.example/file");
      throw new Error("expected assertion to fail");
    } catch (error) {
      expect(error).toBeInstanceOf(SnapshotPayloadRefError);
      expect(error).toMatchObject({ code: "SNAPSHOT_PAYLOAD_REF_INVALID" });
    }
  });
});
