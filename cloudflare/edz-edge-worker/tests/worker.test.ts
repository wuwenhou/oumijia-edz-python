import { describe, expect, it } from "vitest";
import worker from "../src/index";

type TestEnv = {
  APP_ENV?: string;
  ALLOWED_ORIGIN?: string;
  DB?: { prepare: (sql: string) => { first: <T>() => Promise<T | null> } };
};

function request(path: string, method = "GET", headers?: HeadersInit): Request {
  return new Request(`https://edge.test${path}`, { method, headers });
}

describe("Worker foundation routes", () => {
  it("returns non-sensitive process health", async () => {
    const response = await worker.fetch(request("/healthz"), {
      APP_ENV: "test",
    } as TestEnv as never);
    const body = await response.json() as { data: { status: string; service: string } };

    expect(response.status).toBe(200);
    expect(body.data.status).toBe("ok");
    expect(body.data.service).toBe("oumijia-edz-edge-api");
  });

  it("fails readiness closed when D1 is not bound", async () => {
    const response = await worker.fetch(request("/readyz"), {} as TestEnv as never);
    const body = await response.json() as { error: { code: string; message: string } };

    expect(response.status).toBe(503);
    expect(body.error.code).toBe("DEPENDENCY_UNAVAILABLE");
    expect(body.error.message).not.toContain("SQL");
  });

  it("does not expose unfinished catalogue endpoints", async () => {
    const response = await worker.fetch(
      request("/api/v1/catalog?part_key=ABC"),
      {} as TestEnv as never,
    );
    const body = await response.json() as { error: { code: string } };

    expect(response.status).toBe(503);
    expect(body.error.code).toBe("SESSION_AUTH_NOT_CONFIGURED");
  });

  it("keeps customer download authorization and retrieval routes disabled", async () => {
    const post = await worker.fetch(
      request("/api/v1/downloads", "POST", {
        Authorization: "Bearer synthetic-test-token",
        "Idempotency-Key": "idem-disabled-route-01",
        "Content-Type": "application/json",
      }),
      {} as TestEnv as never,
    );
    const postBody = await post.json() as { error: { code: string } };
    expect(post.status).toBe(405);
    expect(postBody.error.code).toBe("METHOD_NOT_ALLOWED");

    const get = await worker.fetch(
      request("/api/v1/downloads/download-opaque-01"),
      {} as TestEnv as never,
    );
    const getBody = await get.json() as { error: { code: string } };
    expect(get.status).toBe(404);
    expect(getBody.error.code).toBe("NOT_FOUND");
  });

  it("does not enable wildcard or unconfigured CORS", async () => {
    const response = await worker.fetch(
      request("/readyz", "OPTIONS", { Origin: "https://untrusted.example" }),
      {} as TestEnv as never,
    );

    expect(response.status).toBe(403);
    expect(response.headers.get("access-control-allow-origin")).toBeNull();
  });

  it("keeps D1 readiness probe read-only", async () => {
    let executedSql = "";
    const env: TestEnv = {
      DB: {
        prepare: (sql: string) => ({
          first: async <T>() => {
            executedSql = sql;
            return { ok: 1 } as T;
          },
        }),
      },
    };
    const response = await worker.fetch(request("/readyz"), env as never);

    expect(response.status).toBe(200);
    expect(executedSql).toBe("SELECT 1 AS ok");
  });
});
