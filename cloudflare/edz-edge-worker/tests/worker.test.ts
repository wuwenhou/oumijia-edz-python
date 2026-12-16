import { describe, expect, it } from "vitest";
import worker from "../src/index";

type TestEnv = {
  APP_ENV?: string;
  ALLOWED_ORIGIN?: string;
  OFFLINE_LEASE_LOCAL_ENABLED?: string;
  CUSTOMER_SESSION_LOCAL_ENABLED?: string;
  CUSTOMER_DOWNLOADS_LOCAL_ENABLED?: string;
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
    const body = await response.json() as {
      api_version: number;
      request_id: string;
      data: { status: string; service: string };
      error: null;
    };

    expect(response.status).toBe(200);
    expect(body.api_version).toBe(1);
    expect(body.request_id).toBeTypeOf("string");
    expect(body.request_id.length).toBeGreaterThan(0);
    expect(body.error).toBeNull();
    expect(body.data.status).toBe("ok");
    expect(body.data.service).toBe("oumijia-edz-edge-api");
  });

  it("fails readiness closed when D1 is not bound", async () => {
    const response = await worker.fetch(request("/readyz"), {} as TestEnv as never);
    const body = await response.json() as {
      api_version: number;
      request_id: string;
      data: null;
      error: { code: string; message: string; retryable: boolean };
    };

    expect(response.status).toBe(503);
    expect(body.api_version).toBe(1);
    expect(body.request_id).toBeTypeOf("string");
    expect(body.request_id.length).toBeGreaterThan(0);
    expect(body.data).toBeNull();
    expect(body.error.code).toBe("DEPENDENCY_UNAVAILABLE");
    expect(body.error.retryable).toBe(true);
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

  it("keeps snapshot candidate paths fail-closed in the production entrypoint", async () => {
    const latest = await worker.fetch(
      request("/api/v1/catalog/snapshot/latest"),
      {} as TestEnv as never,
    );
    const latestBody = await latest.json() as { error: { code: string } };
    expect(latest.status).toBe(503);
    expect(latestBody.error.code).toBe("CANDIDATE_ROUTE_DISABLED");

    const shard = await worker.fetch(
      request("/api/v1/catalog/snapshot/shards/pr1_AAAAAAAAAAAAAAAAAAAAAA"),
      {} as TestEnv as never,
    );
    const shardBody = await shard.json() as { error: { code: string } };
    expect(shard.status).toBe(503);
    expect(shardBody.error.code).toBe("CANDIDATE_ROUTE_DISABLED");

    const productionEvenWithFlag = await worker.fetch(
      request("/api/v1/catalog/snapshot/latest"),
      { APP_ENV: "production", CUSTOMER_CATALOG_SNAPSHOT_LOCAL_ENABLED: "true" } as TestEnv as never,
    );
    const productionBody = await productionEvenWithFlag.json() as { error: { code: string } };
    expect(productionEvenWithFlag.status).toBe(503);
    expect(productionBody.error.code).toBe("CANDIDATE_ROUTE_DISABLED");

    const localWithoutDependencies = await worker.fetch(
      request("/api/v1/catalog/snapshot/latest"),
      { APP_ENV: "local", CUSTOMER_CATALOG_SNAPSHOT_LOCAL_ENABLED: "true" } as TestEnv as never,
    );
    const localBody = await localWithoutDependencies.json() as { error: { code: string } };
    expect(localWithoutDependencies.status).toBe(503);
    expect(localBody.error.code).toBe("SNAPSHOT_DEPENDENCIES_UNAVAILABLE");
  });

  it("keeps customer activation and download routes disabled", async () => {
    const activation = await worker.fetch(
      request("/api/v1/session/activate", "POST", { "Content-Type": "application/json" }),
      {} as TestEnv as never,
    );
    const activationBody = await activation.json() as { error: { code: string } };
    expect(activation.status).toBe(503);
    expect(activationBody.error.code).toBe("CANDIDATE_ROUTE_DISABLED");

    const productionActivationWithLocalFlag = await worker.fetch(
      request("/api/v1/session/activate", "POST", { "Content-Type": "application/json" }),
      { APP_ENV: "production", CUSTOMER_SESSION_LOCAL_ENABLED: "true" } as TestEnv as never,
    );
    const productionActivationBody = await productionActivationWithLocalFlag.json() as { error: { code: string } };
    expect(productionActivationWithLocalFlag.status).toBe(503);
    expect(productionActivationBody.error.code).toBe("CANDIDATE_ROUTE_DISABLED");

    const post = await worker.fetch(
      request("/api/v1/downloads", "POST", {
        Authorization: "Bearer synthetic-test-token",
        "Idempotency-Key": "idem-disabled-route-01",
        "Content-Type": "application/json",
      }),
      {} as TestEnv as never,
    );
    const postBody = await post.json() as { error: { code: string } };
    expect(post.status).toBe(503);
    expect(postBody.error.code).toBe("CANDIDATE_ROUTE_DISABLED");

    const productionWithLocalFlag = await worker.fetch(
      request("/api/v1/downloads", "POST", {
        Authorization: "Bearer synthetic-test-token",
        "Idempotency-Key": "idem-production-guard-01",
        "Content-Type": "application/json",
      }),
      { APP_ENV: "production", CUSTOMER_DOWNLOADS_LOCAL_ENABLED: "true" } as TestEnv as never,
    );
    const productionBody = await productionWithLocalFlag.json() as { error: { code: string } };
    expect(productionWithLocalFlag.status).toBe(503);
    expect(productionBody.error.code).toBe("CANDIDATE_ROUTE_DISABLED");

    const get = await worker.fetch(
      request("/api/v1/downloads/download-opaque-01"),
      {} as TestEnv as never,
    );
    const getBody = await get.json() as { error: { code: string } };
    expect(get.status).toBe(503);
    expect(getBody.error.code).toBe("CANDIDATE_ROUTE_DISABLED");
  });


  it("keeps the legacy Offline Lease stream-proxy candidate disabled outside explicit local mode", async () => {
    const response = await worker.fetch(
      request("/api/v1/offline/download", "POST", { "Content-Type": "application/json" }),
      { APP_ENV: "production", OFFLINE_LEASE_LOCAL_ENABLED: "true" } as TestEnv as never,
    );
    const body = await response.json() as { error: { code: string } };
    expect(response.status).toBe(503);
    expect(body.error.code).toBe("CANDIDATE_ROUTE_DISABLED");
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
