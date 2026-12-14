import { describe, expect, it } from "vitest";
import { decodeCatalogCursor, digestCatalogFilters, encodeCatalogCursor } from "../src/catalog/cursor";
import { lexicographicPrefixSuccessor, normalizeFilenamePrefix } from "../src/catalog/normalization";
import { searchCatalog, type D1Result, type D1Statement, type CatalogD1Database } from "../src/catalog/repository";
import { StaleCatalogCursorError } from "../src/catalog/cursor";

const secret = "local-test-cursor-secret-with-at-least-32-chars";

describe("filename normalization and prefix ranges", () => {
  it("uses pinned NFC + Unicode 15.1 mapping without sentinel or trimming", () => {
    expect(normalizeFilenamePrefix("  MÔ-TƠ.edz  ")).toBe("  mô-tơ.edz  ");
    expect(normalizeFilenamePrefix("điện")).toBe("điện");
  });
  it("computes strict exclusive upper bounds for ASCII and Unicode", () => {
    expect(lexicographicPrefixSuccessor("motor")).toBe("motos");
    expect(lexicographicPrefixSuccessor("điện")).toBe("điệo");
  });
  it("rejects paths", () => {
    expect(() => normalizeFilenamePrefix("../private.edz")).toThrow();
    expect(() => normalizeFilenamePrefix("folder\\file.edz")).toThrow();
  });
});

describe("signed pagination cursor", () => {
  it("round-trips and binds the cursor to filters, schema and watermark", async () => {
    const digest = await digestCatalogFilters({
      partKey: "SIE.3RV-1", filenamePrefixKey: null, manufacturer: null, limit: 20,
    });
    const token = await encodeCatalogCursor({
      schemaVersion: 3,
      filters: digest,
      watermark: 12,
      afterFilenameKey: "motor.edz",
      afterArtifactId: "artifact-01",
      expiresAt: Date.now() + 60_000,
    }, secret);
    const decoded = await decodeCatalogCursor(token, secret, digest);
    expect(decoded.afterArtifactId).toBe("artifact-01");
    expect(decoded.watermark).toBe(12);
    await expect(decodeCatalogCursor(token, secret, "different-filters")).rejects.toThrow();
  });
  it("rejects a modified signature byte", async () => {
    const digest = await digestCatalogFilters({
      partKey: null, filenamePrefixKey: "x", manufacturer: null, limit: 10,
    });
    const token = await encodeCatalogCursor({
      schemaVersion: 3,
      filters: digest,
      watermark: 5,
      afterFilenameKey: "x.edz",
      afterArtifactId: "artifact-01",
      expiresAt: Date.now() + 60_000,
    }, secret);
    const separator = token.indexOf(".");
    const signatureStart = separator + 1;
    const original = token[signatureStart];
    const tampered = token.slice(0, signatureStart) + (original === "A" ? "B" : "A") + token.slice(signatureStart + 1);
    await expect(decodeCatalogCursor(tampered, secret, digest)).rejects.toThrow();
  });
});

class FakeStatement implements D1Statement {
  values: Array<string | number | null> = [];
  constructor(readonly sql: string, private readonly rows: unknown[]) {}
  bind(...values: Array<string | number | null>): D1Statement {
    this.values = values;
    return this;
  }
  async all<T>(): Promise<D1Result<T>> {
    return { success: true, results: this.rows as T[] };
  }
}
class FakeDatabase implements CatalogD1Database {
  prepared: FakeStatement[] = [];
  constructor(private readonly pageRows: unknown[], private readonly watermark = 7) {}
  prepare(sql: string): D1Statement {
    const rows = sql.includes("catalog_sync_state")
      ? [{ high_watermark_seq: this.watermark }]
      : this.pageRows;
    const statement = new FakeStatement(sql, rows);
    this.prepared.push(statement);
    return statement;
  }
  async batch<T = unknown>(statements: D1Statement[]): Promise<Array<D1Result<T>>> {
    const results: Array<D1Result<T>> = [];
    for (const statement of statements) {
      results.push(await statement.all<T>());
    }
    return results;
  }
}

describe("catalog query repository", () => {
  it("uses parameterized exact, prefix-range and manufacturer filters", async () => {
    const db = new FakeDatabase([]);
    const page = await searchCatalog({
      partKey: "SIE.3RV-1", filenamePrefix: "Motor", manufacturer: "Siemens", limit: 20,
    }, { db, cursorSecret: secret });
    const pageQuery = db.prepared[1];
    expect(pageQuery.sql).toContain("p.eplan_part_key = ?");
    expect(pageQuery.sql).toContain("ca.filename_key_v1 >= ?");
    expect(pageQuery.sql).toContain("ca.filename_key_v1 < ?");
    expect(pageQuery.sql).toContain("m.normalized_name = ?");
    expect(pageQuery.sql).toContain("ORDER BY ca.filename_key_v1 ASC, ca.catalog_artifact_id ASC");
    expect(page.items).toEqual([]);
    expect(page.next_cursor).toBeNull();
    expect(pageQuery.values).toContain("SIE.3RV-1");
    expect(pageQuery.values).toContain("motor");
    expect(pageQuery.values).toContain("siemens");
    expect(pageQuery.values.at(-1)).toBe(21);
  });
  it("rejects catalogue rows with size_bytes outside JavaScript's safe-integer range", async () => {
    const invalidSizes = [0, -1, 1.5, true, Number.MAX_SAFE_INTEGER + 1];
    for (const size of invalidSizes) {
      const db = new FakeDatabase([
        { filename_key_v1: "a.edz", catalog_artifact_id: "a1", size_bytes: size },
      ]);
      await expect(searchCatalog({ filenamePrefix: "a" }, { db, cursorSecret: secret }))
        .rejects.toMatchObject({ code: "CATALOG_QUERY_FAILED" });
    }
  });

  it("accepts the maximum JavaScript safe-integer catalogue size", async () => {
    const db = new FakeDatabase([
      { filename_key_v1: "a.edz", catalog_artifact_id: "a1", size_bytes: Number.MAX_SAFE_INTEGER },
    ]);
    const page = await searchCatalog({ filenamePrefix: "a" }, { db, cursorSecret: secret });
    expect(page.items[0].size_bytes).toBe(Number.MAX_SAFE_INTEGER);
  });

  it("rejects unbounded query and missing cursor secret", async () => {
    const db = new FakeDatabase([]);
    await expect(searchCatalog({}, { db, cursorSecret: secret })).rejects.toThrow();
    await expect(searchCatalog({ partKey: "X" }, { db })).rejects.toThrow(/pagination/);
  });
  it("creates a signed next cursor tied to the D1 watermark", async () => {
    const rows = [
      { filename_key_v1: "a.edz", catalog_artifact_id: "a1", size_bytes: 100 },
      { filename_key_v1: "b.edz", catalog_artifact_id: "a2", size_bytes: 200 },
    ];
    const db = new FakeDatabase(rows, 21);
    const page = await searchCatalog({ filenamePrefix: "a", limit: 1 }, { db, cursorSecret: secret });
    expect(page.items).toHaveLength(1);
    expect(page.next_cursor).toBeTypeOf("string");
    const cursor = await decodeCatalogCursor(
      page.next_cursor!,
      secret,
      await digestCatalogFilters({
        partKey: null, filenamePrefixKey: "a", manufacturer: null, limit: 1,
      }),
    );
    expect(cursor.watermark).toBe(21);
    expect(db.prepared[1].sql).toContain("catalog_artifacts");
  });
  it("forces a new search if the catalogue watermark has changed", async () => {
    const rows = [
      { filename_key_v1: "a.edz", catalog_artifact_id: "a1", size_bytes: 100 },
      { filename_key_v1: "b.edz", catalog_artifact_id: "a2", size_bytes: 200 },
    ];
    const first = new FakeDatabase(rows, 21);
    const page = await searchCatalog({ filenamePrefix: "a", limit: 1 }, { db: first, cursorSecret: secret });
    const changed = new FakeDatabase([], 22);
    await expect(searchCatalog({
      filenamePrefix: "a",
      limit: 1,
      cursor: page.next_cursor!,
    }, { db: changed, cursorSecret: secret })).rejects.toBeInstanceOf(StaleCatalogCursorError);
  });
});
