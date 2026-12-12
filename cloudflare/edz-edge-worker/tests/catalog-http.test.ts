import { describe, expect, it } from "vitest";
import { handleCatalogSearch } from "../src/catalog/http";

describe("catalog HTTP input boundary", () => {
  it("returns a bounded-query error when no filter is supplied", async () => {
    const response = await handleCatalogSearch(
      new Request("https://edge.test/api/v1/catalog"),
      { DB: { prepare: () => ({ bind() { return this; }, async all() { return { success: true, results: [] }; } }) } },
    );
    expect(response.status).toBe(400);
    expect(response.error?.code).toBe("FILTER_REQUIRED");
  });

  it("does not enable a full-table free-text scan", async () => {
    const response = await handleCatalogSearch(
      new Request("https://edge.test/api/v1/catalog?q=motor"),
      { DB: { prepare: () => ({ bind() { return this; }, async all() { return { success: true, results: [] }; } }) } },
    );
    expect(response.status).toBe(400);
    expect(response.error?.code).toBe("UNSUPPORTED_QUERY_MODE");
  });

  it("rejects duplicate query parameters", async () => {
    const response = await handleCatalogSearch(
      new Request("https://edge.test/api/v1/catalog?part_key=A&part_key=B"),
      { DB: { prepare: () => ({ bind() { return this; }, async all() { return { success: true, results: [] }; } }) } },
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
