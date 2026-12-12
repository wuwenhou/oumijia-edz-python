import { describe, expect, it } from "vitest";
import { handleCatalogSearch } from "../src/catalog/http";
import type { CatalogD1Database, D1Result, D1Statement } from "../src/catalog/repository";

class UnusedStatement implements D1Statement {
  bind(): D1Statement { return this; }
  async all<T>(): Promise<D1Result<T>> { return { success: true, results: [] }; }
}
const unusedDb: CatalogD1Database = {
  prepare: () => new UnusedStatement(),
  async batch<T = unknown>(statements: D1Statement[]): Promise<Array<D1Result<T>>> {
    return Promise.all(statements.map((statement) => statement.all<T>()));
  },
};

describe("catalog HTTP input boundary", () => {
  it("returns a bounded-query error when no filter is supplied", async () => {
    const response = await handleCatalogSearch(
      new Request("https://edge.test/api/v1/catalog"),
      { DB: unusedDb },
    );
    expect(response.status).toBe(400);
    expect(response.error?.code).toBe("FILTER_REQUIRED");
  });

  it("does not enable a full-table free-text scan", async () => {
    const response = await handleCatalogSearch(
      new Request("https://edge.test/api/v1/catalog?q=motor"),
      { DB: unusedDb },
    );
    expect(response.status).toBe(400);
    expect(response.error?.code).toBe("UNSUPPORTED_QUERY_MODE");
  });

  it("rejects duplicate query parameters", async () => {
    const response = await handleCatalogSearch(
      new Request("https://edge.test/api/v1/catalog?part_key=A&part_key=B"),
      { DB: unusedDb },
    );
    expect(response.status).toBe(400);
    expect(response.error?.code).toBe("INVALID_QUERY");
  });

  it("fails closed when D1 is missing", async () => {
    const response = await handleCatalogSearch(
      new Request("https://edge.test/api/v1/catalog?part_key=A"),
      {},
    );
    expect(response.status).toBe(503);
    expect(response.error?.code).toBe("DEPENDENCY_UNAVAILABLE");
  });
});
