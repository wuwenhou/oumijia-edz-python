import { describe, expect, it } from "vitest";
import {
  compareCanonicalClientVersions,
  parseCanonicalClientVersion,
} from "../src/protocol/version";

describe("parseCanonicalClientVersion", () => {
  it("accepts exactly four bounded canonical components", () => {
    expect(parseCanonicalClientVersion("0.8.0.8")).toEqual([0, 8, 0, 8]);
    expect(parseCanonicalClientVersion("2147483647.0.0.0")).toEqual([
      2147483647, 0, 0, 0,
    ]);
    expect(parseCanonicalClientVersion("0.0.0.2147483647")).toEqual([
      0, 0, 0, 2147483647,
    ]);
  });

  it.each([
    "",
    "1.2.3",
    "1.2.3.4.5",
    "01.2.3.4",
    "1.02.3.4",
    "1.2.3.04",
    "-1.2.3.4",
    "+1.2.3.4",
    "1.2.3.2147483648",
    "١.2.3.4",
    "１.2.3.4",
    " 1.2.3.4",
    "1.2.3.4 ",
  ])("rejects invalid version %j", (value) => {
    expect(() => parseCanonicalClientVersion(value)).toThrow();
  });

  it("rejects non-string values", () => {
    expect(() => parseCanonicalClientVersion(null)).toThrow();
    expect(() => parseCanonicalClientVersion(1)).toThrow();
  });
});

describe("compareCanonicalClientVersions", () => {
  it("compares numeric components, not lexical strings", () => {
    expect(compareCanonicalClientVersions("1.10.0.0", "1.9.99.99")).toBe(1);
    expect(compareCanonicalClientVersions("1.2.0.0", "1.2.0.1")).toBe(-1);
    expect(compareCanonicalClientVersions("1.2.3.4", "1.2.3.4")).toBe(0);
  });
});
