import { describe, expect, it } from "vitest";
import { decodeCatalogCursor, digestCatalogFilters, encodeCatalogCursor } from "../src/catalog/cursor";
import { lexicographicPrefixSuccessor, normalizeFilenamePrefix } from "../src/catalog/normalization";
import { searchCatalog, type D1Result, type D1Statement } from "../src/catalog/repository";

const secret = "local-test-cursor-secret-with-at-least-32-chars";

describe("filename normalization and prefix ranges", () => {
  it("uses the frozen filename key prefix and NFC + lower normalization", () => {
    expect(normalizeFilenamePrefix("  MÔ-TƠ.edz  ")).toBe("@edz-file:mô-tơ.edz");
    expect(normalizeFilenamePrefix("điện")).toBe("@edz-file:điện");
  });
  it("computes strict exclusive upper bounds for ASCII and Unicode", () => {
    expect(lexicographicPrefixSuccessor("@edz-file:motor")).toBe("@edz-file:motos");
    expect(lexicographicPrefixSuccessor("@edz-file:điện")).toBe("@edz-file:điệo");
  });
  it("rejects paths", () => {
    expect(() => normalizeFilenamePrefix("../private.edz")).toThrow();
    expect(() => normalizeFilenamePrefix("folder\\file.edz")).toThrow();
  });
});

describe("signed pagination cursor", () => {
  it("round-trips and binds the cursor to its filter set", async () => {
    const digest = await digestCatalogFilters({
      partKey: "SIE.3RV-1", filenamePrefixKey: null, manufacturer: null, limit: 20,
    });
    const token = await encodeCatalogCursor({
      filters: digest,
      afterFilenameKey: "@edz-file:motor.edz",
      afterArtifactId: "artifact-01",
      expiresAt: Date.now() + 60_000,
    }, secret);
    const decoded = await decodeCatalogCursor(token, secret, digest);
    expect(decoded.afterArtifactId).toBe("artifact-01");
    await expect(decodeCatalogCursor(token, secret, "different-filters")).rejects.toThrow();
  });
  it("rejects a modified cursor signature", async () => {
    const digest = await digestCatalogFilters({
      partKey: null, filenamePrefixKey: "@edz-file:x", manufacturer: null, limit: 10,
    });
    const token = await encodeCatalogCursor({
      filters: digest,
      afterFilenameKey: "@edz-file:x.edz",
      afterArtifactId: "artifact-01",
      expiresAt: Date.now() + 60_000,
    }, secret);
    const tampered = token.slice(0, -1) + (token.endsWith("a") ? "b" : "a");
    await expect(decodeCatalogCursor(tampered, secret, digest)).rejects.toThrow();
  });
});

class FakeStatement implements D1Statement {
  values: Array<string | number | null> = [];
  constructor(private readonly rows: unknown[]) {}
  bind(...values: Array<string | number | null>): D1Statement {
    this.values = values;
    return this;
  }
  async all<T>(): Promise<D1Result<T>> {
    return { success: true, results: this.rows as T[] };
  }
}

describe("catalog query repository", () => {
  it("uses parameterized exact, prefix-range and manufacturer filters", async () => {
    const statement = new FakeStatement([]);
    const db = { prepare: (sql: string) => {
      expect(sql).toContain("p.eplan_part_key = ?");
      expect(sql).toContain("ca.filename_key_v1 >= ?");
      expect(sql).toContain("ca.filename_key_v1 < ?");
      expect(sql).toContain("m.normalized_name = ?");
      expect(sql).toContain("ORDER BY ca.filename_key_v1 ASC, ca.catalog_artifact_id ASC");
      return statement;
    } };
    const page = await searchCatalog({
      partKey: "SIE.3RV-1", filenamePrefix: "Motor", manufacturer: "Siemens", limit: 20,
    }, { db, cursorSecret: secret });
    expect(page.items).toEqual([]);
    expect(page.next_cursor).toBeNull();
    expect(statement.values).toContain("SIE.3RV-1");
    expect(statement.values).toContain("@edz-file:motor");
    expect(statement.values).toContain("siemens");
    expect(statement.values.at(-1)).toBe(21);
  });
  it("rejects an unbounded query", async () => {
    const db = { prepare: () => new FakeStatement([]) };
    await expect(searchCatalog({}, { db, cursorSecret: secret })).rejects.toThrow();
  });
  it("creates a signed next cursor when one extra row is returned", async () => {
    const rows = [
      { filename_key_v1: "@edz-file:a.edz", catalog_artifact_id: "a1" },
      { filename_key_v1: "@edz-file:b.edz", catalog_artifact_id: "a2" },
    ];
    const statement = new FakeStatement(rows);
    const db = { prepare: () => statement };
    const page = await searchCatalog(
      { filenamePrefix: "a", limit: 1 },
      { db, cursorSecret: secret },
    );
    expect(page.items).toHaveLength(1);
    expect(page.next_cursor).toBeTypeOf("string");
  });
});
