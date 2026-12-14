import { describe, expect, it } from "vitest";
import goldenManifest from "./fixtures/snapshot_wire_v3_golden.json";
import {
  expectedSnapshotZipEntryName,
  serializeSnapshotWireManifest,
  verifySnapshotWireManifest,
  type SnapshotWireManifest,
} from "../src/snapshot/wire-manifest";

const base: SnapshotWireManifest = {
  schema_version: 3,
  contract_version: "m3-snapshot-v1",
  snapshot_id: "snapshot_20261213_01",
  generation: 1,
  generated_at_utc: "2026-12-13T15:00:00Z",
  record_count: 3,
  total_bytes: 300,
  previous_snapshot_id: null,
  min_client_version: "0.8.0.8",
  data_watermark: "w1_AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
  shards: [
    {
      number: 0,
      sha256: "a".repeat(64),
      size_bytes: 100,
      row_count: 1,
      codec: "zip-deflate",
      payload_ref: "pr1_AAAAAAAAAAAAAAAAAAAAAA",
    },
    {
      number: 1,
      sha256: "b".repeat(64),
      size_bytes: 200,
      row_count: 2,
      codec: "zip-deflate",
      payload_ref: "pr1_BBBBBBBBBBBBBBBBBBBBBB",
    },
  ],
};

async function digest(bytes: Uint8Array): Promise<string> {
  const hash = await crypto.subtle.digest("SHA-256", bytes);
  return [...new Uint8Array(hash)].map((byte) => byte.toString(16).padStart(2, "0")).join("");
}

function rawFrom(change: (value: Record<string, unknown>) => void): Uint8Array {
  const value = JSON.parse(JSON.stringify(base)) as Record<string, unknown>;
  change(value);
  return new TextEncoder().encode(JSON.stringify(value));
}

describe("Windows-proposed snapshot wire manifest candidate", () => {
  it("matches the shared cross-language schema-v3 golden byte vector", async () => {
    const bytes = serializeSnapshotWireManifest(goldenManifest as SnapshotWireManifest);
    expect(new TextDecoder().decode(bytes)).toBe(JSON.stringify(goldenManifest));
    expect(await digest(bytes)).toBe("55b9c827a824c01a0fbeb4c3014def2447ce8d3ef1c8acf599c213509f2e6ce7");
    const verified = await verifySnapshotWireManifest(
      bytes,
      "55b9c827a824c01a0fbeb4c3014def2447ce8d3ef1c8acf599c213509f2e6ce7",
    );
    expect(verified.manifest).toEqual(goldenManifest);
  });

  it("serializes the fixed property template without an embedded self-hash", async () => {
    const bytes = serializeSnapshotWireManifest(base);
    const text = new TextDecoder().decode(bytes);
    expect(text.startsWith('{"schema_version":3,"contract_version":"m3-snapshot-v1"')).toBe(true);
    expect(text).not.toContain("manifest_sha256");
    const result = await verifySnapshotWireManifest(bytes, await digest(bytes));
    expect(result.manifest).toEqual(base);
  });

  it("checks the external digest over exact bytes before parsing", async () => {
    const invalid = new TextEncoder().encode("{not-json");
    await expect(verifySnapshotWireManifest(invalid, "0".repeat(64)))
      .rejects.toMatchObject({ code: "MANIFEST_HASH_MISMATCH" });
  });

  it("rejects a UTF-8 BOM", async () => {
    const bytes = new Uint8Array([0xef, 0xbb, 0xbf, ...serializeSnapshotWireManifest(base)]);
    await expect(verifySnapshotWireManifest(bytes, await digest(bytes))).rejects.toThrow(/BOM/);
  });

  it("rejects duplicate top-level properties", async () => {
    const valid = new TextDecoder().decode(serializeSnapshotWireManifest(base));
    const duplicate = valid.replace('"schema_version":3,', '"schema_version":3,"schema_version":3,');
    const bytes = new TextEncoder().encode(duplicate);
    await expect(verifySnapshotWireManifest(bytes, await digest(bytes))).rejects.toThrow(/duplicate property/);
  });

  it("rejects duplicate properties when one member name uses a JSON Unicode escape", async () => {
    const valid = new TextDecoder().decode(serializeSnapshotWireManifest(base));
    const duplicate = valid.replace(
      '"schema_version":3,',
      '"schema_version":3,"\\u0073chema_version":3,',
    );
    const bytes = new TextEncoder().encode(duplicate);
    await expect(verifySnapshotWireManifest(bytes, await digest(bytes)))
      .rejects.toThrow(/duplicate property/);
  });

  it("rejects excessive JSON nesting with a controlled manifest error", async () => {
    const valid = new TextDecoder().decode(serializeSnapshotWireManifest(base));
    const nested = valid.replace(
      ',"shards":[',
      ',"unexpected":' + "[".repeat(40) + "0" + "]".repeat(40) + ',"shards":[',
    );
    const bytes = new TextEncoder().encode(nested);
    await expect(verifySnapshotWireManifest(bytes, await digest(bytes)))
      .rejects.toThrow(/maximum nesting depth/);
  });

  it("rejects invalid UTF-8 after checking the exact-byte digest", async () => {
    const bytes = new Uint8Array([0x7b, 0xff, 0x7d]);
    await expect(verifySnapshotWireManifest(bytes, await digest(bytes)))
      .rejects.toThrow(/valid UTF-8/);
  });

  it("rejects duplicate shard properties", async () => {
    const valid = new TextDecoder().decode(serializeSnapshotWireManifest(base));
    const duplicate = valid.replace('"number":0,', '"number":0,"number":0,');
    const bytes = new TextEncoder().encode(duplicate);
    await expect(verifySnapshotWireManifest(bytes, await digest(bytes))).rejects.toThrow(/duplicate property/);
  });

  it("rejects unknown top-level properties", async () => {
    const valid = new TextDecoder().decode(serializeSnapshotWireManifest(base));
    const unknown = valid.replace(',"shards":[', ',"unexpected":true,"shards":[');
    const bytes = new TextEncoder().encode(unknown);
    await expect(verifySnapshotWireManifest(bytes, await digest(bytes))).rejects.toThrow(/unknown property/);
  });

  it("rejects unknown shard properties", async () => {
    const valid = new TextDecoder().decode(serializeSnapshotWireManifest(base));
    const unknown = valid.replace('"codec":"zip-deflate",', '"unexpected":true,"codec":"zip-deflate",');
    const bytes = new TextEncoder().encode(unknown);
    await expect(verifySnapshotWireManifest(bytes, await digest(bytes))).rejects.toThrow(/unknown property/);
  });

  it("rejects missing required properties", async () => {
    const valid = new TextDecoder().decode(serializeSnapshotWireManifest(base));
    const missing = valid.replace('"generation":1,', "");
    const bytes = new TextEncoder().encode(missing);
    await expect(verifySnapshotWireManifest(bytes, await digest(bytes))).rejects.toThrow(/missing required property/);
  });

  it("rejects an embedded self-hash field", async () => {
    const valid = new TextDecoder().decode(serializeSnapshotWireManifest(base));
    const withSelfHash = valid.replace(',"shards":[', ',"manifest_sha256":"' + "a".repeat(64) + '","shards":[');
    const bytes = new TextEncoder().encode(withSelfHash);
    await expect(verifySnapshotWireManifest(bytes, await digest(bytes))).rejects.toThrow(/unknown property/);
  });

  it("rejects schema versions this candidate does not implement", async () => {
    const bytes = rawFrom((value) => { value.schema_version = 4; });
    await expect(verifySnapshotWireManifest(bytes, await digest(bytes)))
      .rejects.toThrow(/schema_version is not supported/);
  });

  it("rejects manifests larger than the candidate byte ceiling before parsing", async () => {
    const bytes = new Uint8Array(2 * 1024 * 1024 + 1);
    await expect(verifySnapshotWireManifest(bytes, "a".repeat(64)))
      .rejects.toMatchObject({ code: "MANIFEST_TOO_LARGE" });
  });

  it("rejects shard arrays above the candidate shard ceiling", async () => {
    const bytes = rawFrom((value) => {
      const shards = Array.from({ length: 2049 }, (_, number) => ({
        ...(base.shards[0]),
        number,
        payload_ref: "pr1_" + String(number).padStart(22, "0"),
      }));
      value.shards = shards;
      value.record_count = shards.length;
      value.total_bytes = shards.length * 100;
    });
    await expect(verifySnapshotWireManifest(bytes, await digest(bytes)))
      .rejects.toThrow(/maximum supported shard count/);
  });

  it("rejects wrong JSON types", async () => {
    const bytes = rawFrom((value) => { value.record_count = "3"; });
    await expect(verifySnapshotWireManifest(bytes, await digest(bytes))).rejects.toThrow(/record_count must be an integer/);
  });

  it("rejects fractional numeric values", async () => {
    const valid = new TextDecoder().decode(serializeSnapshotWireManifest(base));
    const fractional = valid.replace('"record_count":3', '"record_count":3.5');
    const bytes = new TextEncoder().encode(fractional);
    await expect(verifySnapshotWireManifest(bytes, await digest(bytes))).rejects.toThrow(/record_count must be an integer/);
  });

  it("rejects exponent-form numeric values as non-canonical bytes", async () => {
    const valid = new TextDecoder().decode(serializeSnapshotWireManifest(base));
    const exponent = valid.replace('"record_count":3', '"record_count":3e0');
    const bytes = new TextEncoder().encode(exponent);
    await expect(verifySnapshotWireManifest(bytes, await digest(bytes))).rejects.toThrow(/fixed canonical property order/);
  });

  it("rejects data watermarks outside the w1 HMAC token format", async () => {
    const wrongVersion = rawFrom((value) => {
      value.data_watermark = "w2_" + "A".repeat(43);
    });
    await expect(verifySnapshotWireManifest(wrongVersion, await digest(wrongVersion)))
      .rejects.toThrow(/w1_/);

    const wrongLength = rawFrom((value) => {
      value.data_watermark = "w1_short";
    });
    await expect(verifySnapshotWireManifest(wrongLength, await digest(wrongLength)))
      .rejects.toThrow(/w1_/);
  });

  it("rejects an invalid timestamp", async () => {
    const bytes = rawFrom((value) => { value.generated_at_utc = "2026-13-40T25:61:61Z"; });
    await expect(verifySnapshotWireManifest(bytes, await digest(bytes))).rejects.toThrow(/timestamp/);
  });

  it("rejects trailing JSON content", async () => {
    const bytes = new TextEncoder().encode(new TextDecoder().decode(serializeSnapshotWireManifest(base)) + "{}");
    await expect(verifySnapshotWireManifest(bytes, await digest(bytes))).rejects.toThrow(/trailing JSON content/);
  });

  it("rejects non-opaque URL payload references", async () => {
    const bytes = rawFrom((value) => {
      const shards = value.shards as Array<Record<string, unknown>>;
      shards[0].payload_ref = "https://example.invalid/object";
    });
    await expect(verifySnapshotWireManifest(bytes, await digest(bytes))).rejects.toThrow(/pr1_/);
  });

  it("rejects payload references with the wrong pr1 version or length", async () => {
    const bytes = rawFrom((value) => {
      const shards = value.shards as Array<Record<string, unknown>>;
      shards[0].payload_ref = "pr2_" + "A".repeat(22);
    });
    await expect(verifySnapshotWireManifest(bytes, await digest(bytes))).rejects.toThrow(/pr1_/);
  });

  it("rejects numeric-only payload references", async () => {
    const bytes = rawFrom((value) => {
      const shards = value.shards as Array<Record<string, unknown>>;
      shards[0].payload_ref = "00017";
    });
    await expect(verifySnapshotWireManifest(bytes, await digest(bytes))).rejects.toThrow(/pr1_/);
  });

  it("rejects an empty snapshot even when totals are zero", async () => {
    const bytes = rawFrom((value) => {
      value.shards = [];
      value.record_count = 0;
      value.total_bytes = 0;
    });
    await expect(verifySnapshotWireManifest(bytes, await digest(bytes))).rejects.toThrow(/at least one shard/);
  });

  it("rejects shard totals above JavaScript's safe-integer range", async () => {
    const bytes = rawFrom((value) => {
      const shards = value.shards as Array<Record<string, unknown>>;
      shards[0].row_count = Number.MAX_SAFE_INTEGER;
      shards[1].row_count = Number.MAX_SAFE_INTEGER;
      value.record_count = Number.MAX_SAFE_INTEGER;
    });
    await expect(verifySnapshotWireManifest(bytes, await digest(bytes))).rejects.toThrow(/safe integer bounds/);
  });

  it("rejects non-ZIP codecs and does not enable Zstandard", async () => {
    const bytes = rawFrom((value) => {
      const shards = value.shards as Array<Record<string, unknown>>;
      shards[0].codec = "zstd";
    });
    await expect(verifySnapshotWireManifest(bytes, await digest(bytes))).rejects.toThrow(/Zstd is disabled/);
  });

  it("rejects raw deflate as a legacy-only codec, not a wire codec", async () => {
    const bytes = rawFrom((value) => {
      const shards = value.shards as Array<Record<string, unknown>>;
      shards[0].codec = "deflate";
    });
    await expect(verifySnapshotWireManifest(bytes, await digest(bytes)))
      .rejects.toThrow(/Only the proposed zip-deflate codec is accepted/);
  });

  it("rejects row and payload total mismatches", async () => {
    const badRows = rawFrom((value) => { value.record_count = 4; });
    await expect(verifySnapshotWireManifest(badRows, await digest(badRows))).rejects.toMatchObject({ code: "ROW_COUNT_MISMATCH" });
    const badBytes = rawFrom((value) => { value.total_bytes = 301; });
    await expect(verifySnapshotWireManifest(badBytes, await digest(badBytes))).rejects.toMatchObject({ code: "SIZE_MISMATCH" });
  });

  it("uses the agreed five-digit ZIP entry naming candidate", () => {
    expect(expectedSnapshotZipEntryName(0)).toBe("shard-00000.sqlite");
    expect(expectedSnapshotZipEntryName(12)).toBe("shard-00012.sqlite");
    expect(expectedSnapshotZipEntryName(100000)).toBe("shard-100000.sqlite");
  });
});
