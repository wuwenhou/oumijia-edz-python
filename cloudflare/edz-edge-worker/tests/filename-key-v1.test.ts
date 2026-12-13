import { describe, expect, it } from "vitest";
import { lexicographicPrefixSuccessor } from "../src/catalog/normalization";
import {
  FILENAME_KEY_V1_PREFIX,
  filenameKeyV1D1IndexToWire,
  filenameKeyV1FromPath,
  filenameKeyV1SearchPrefixToD1Index,
  filenameKeyV1StoredFromPath,
  filenameKeyV1WireToD1Index,
} from "../src/catalog/filename-key-v1";

const vectors: Array<[string, string]> = [
  ["Part.edz", "@edz-file:part.edz"],
  ["PART.EDZ", "@edz-file:part.edz"],
  ["Động cơ.edz", "@edz-file:động cơ.edz"],
  ["ĐỘNG CƠ.EDZ", "@edz-file:động cơ.edz"],
  ["Ma\u0301y.edz", "@edz-file:máy.edz"],
  ["Máy.edz", "@edz-file:máy.edz"],
  ["C:\\dir\\Part.edz", "@edz-file:part.edz"],
  ["/dir/Part.edz", "@edz-file:part.edz"],
  ["dir/sub/Part.edz", "@edz-file:part.edz"],
  [" Part.edz", "@edz-file: part.edz"],
  ["a.b.c.edz", "@edz-file:a.b.c.edz"],
  ["Đ.edz", "@edz-file:đ.edz"],
  ["ı.edz", "@edz-file:ı.edz"],
  ["ß.edz", "@edz-file:ß.edz"],
  ["電動機.edz", "@edz-file:電動機.edz"],
];

describe("filename_key_v1 prefix compatibility candidate", () => {
  it.each(vectors)("normalizes %s to the Windows-proposed wire key", (input, expected) => {
    expect(filenameKeyV1FromPath(input)).toBe(expected);
  });

  it("retains the historical prefixless D1 index value without rewriting storage", () => {
    expect(filenameKeyV1StoredFromPath("C:\\dir\\Part.edz")).toBe("part.edz");
    expect(filenameKeyV1D1IndexToWire("part.edz")).toBe("@edz-file:part.edz");
    expect(filenameKeyV1WireToD1Index("@edz-file:part.edz")).toBe("part.edz");
  });

  it("maps both bare and sentinel-bearing query prefixes to the legacy D1 range", () => {
    expect(filenameKeyV1SearchPrefixToD1Index("Part")).toBe("part");
    expect(filenameKeyV1SearchPrefixToD1Index("@edz-file:Part")).toBe("part");
  });

  it("rejects noncanonical wire keys and path-bearing query prefixes", () => {
    expect(() => filenameKeyV1WireToD1Index("part.edz")).toThrow(/start with @edz-file:/);
    expect(() => filenameKeyV1WireToD1Index("@edz-file:Dir/Part.edz")).toThrow(/not canonical/);
    expect(() => filenameKeyV1SearchPrefixToD1Index("dir/part")).toThrow(/not a path/);
  });

  it("keeps the sentinel prefix boundary separate from the underlying D1 index range", () => {
    const wirePrefix = FILENAME_KEY_V1_PREFIX + "a";
    const d1Prefix = filenameKeyV1SearchPrefixToD1Index(wirePrefix);
    expect(d1Prefix).toBe("a");
    const upper = lexicographicPrefixSuccessor(d1Prefix);
    expect("a.edz" >= d1Prefix && "a.edz" < upper).toBe(true);
    expect("ab.edz" >= d1Prefix && "ab.edz" < upper).toBe(true);
    expect("b.edz" >= upper).toBe(true);
  });
});
