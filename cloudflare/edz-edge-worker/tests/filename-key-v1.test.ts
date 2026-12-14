import { describe, expect, it } from "vitest";
import contract from "../../../contracts/filename_key_v1_unicode_15_1.json";
import { lexicographicPrefixSuccessor, normalizeFilenamePrefix } from "../src/catalog/normalization";
import {
  FILENAME_KEY_V1_PREFIX,
  filenameKeyV1D1IndexToWire,
  filenameKeyV1FromPath,
  filenameKeyV1SearchPrefixToD1Index,
  filenameKeyV1StoredFromPath,
  filenameKeyV1WireToD1Index,
} from "../src/catalog/filename-key-v1";

describe("filename_key_v1 Unicode 15.1 candidate", () => {
  it("uses the pinned contract and mapping table checksum", () => {
    expect(contract.unicode_version).toBe("15.1.0");
    expect(contract.vectors).toHaveLength(21);
    expect(contract.lowercase_ranges_sha256).toBe("6b5d676001ecf42bc03fb53af7335fe29c076be2bdee6b000f646f2efdf12d6e");
    expect(contract.notes.some((note) => note.includes("Historical compatibility is NOT proven"))).toBe(true);
  });

  it.each(contract.vectors)(
    "normalizes $input to its shared wire and stored values",
    (vector) => {
      expect(filenameKeyV1FromPath(vector.input)).toBe(vector.wire_key);
      expect(filenameKeyV1StoredFromPath(vector.input)).toBe(vector.stored_key);
    },
  );

  it("retains the prefixless index representation without rewriting storage", () => {
    expect(filenameKeyV1D1IndexToWire("part.edz")).toBe("@edz-file:part.edz");
    expect(filenameKeyV1WireToD1Index("@edz-file:part.edz")).toBe("part.edz");
  });

  it("maps bare and sentinel-bearing query prefixes with the same Unicode table", () => {
    expect(filenameKeyV1SearchPrefixToD1Index("Part")).toBe("part");
    expect(filenameKeyV1SearchPrefixToD1Index("@edz-file:ĐỘNG")).toBe("động");
    expect(filenameKeyV1SearchPrefixToD1Index("Ma\u0301y")).toBe("máy");
  });

  it("rejects noncanonical wire keys and path-bearing query prefixes", () => {
    expect(() => filenameKeyV1WireToD1Index("part.edz")).toThrow(/start with @edz-file:/);
    expect(() => filenameKeyV1WireToD1Index("@edz-file:Dir/Part.edz")).toThrow(/not canonical/);
    expect(() => filenameKeyV1SearchPrefixToD1Index("dir/part")).toThrow(/not a path/);
  });

  it("routes API filename-prefix normalization through the pinned Unicode table", () => {
    expect(normalizeFilenamePrefix("@edz-file:ĐỘNG")).toBe("động");
    expect(normalizeFilenamePrefix("Máy")).toBe("máy");
    expect(normalizeFilenamePrefix(" Istanbul")).toBe(" istanbul");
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
