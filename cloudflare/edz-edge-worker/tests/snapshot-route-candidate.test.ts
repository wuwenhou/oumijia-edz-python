import { describe, expect, it, vi } from "vitest";
import {
  createSnapshotRouteCandidate,
  type SnapshotRouteCandidateDependencies,
} from "../src/snapshot/route-candidate";
import type {
  SnapshotRegistryReadRow,
  SnapshotShardReadRow,
} from "../src/snapshot/registry-wire-adapter";

const snapshot: SnapshotRegistryReadRow = {
  snapshot_id: "snapshot_golden_01",
  schema_version: 3,
  generation: 12,
  generated_at: "2026-12-14T00:00:00.000Z",
  record_count: 1,
  previous_snapshot_id: null,
  total_bytes: 123,
  minimum_client_version: "0.8.0.8",
  data_watermark_token: "w1_iR2wGBGtOo3s6hbtSKsbT4V1I_MyHbVQZUxTFrGssc4",
  snapshot_state: "READY",
  compression: "zip",
};
const shard: SnapshotShardReadRow = {
  snapshot_id: snapshot.snapshot_id,
  shard_number: 0,
  sha256: "a".repeat(64),
  size_bytes: 123,
  row_count: 1,
  payload_ref: "pr1_AAAAAAAAAAAAAAAAAAAAAA",
  object_key: "private/internal/snapshots/snapshot_golden_01/shard-00000.zip",
};

function makeRequest(
  path: string,
  options: { method?: string; authorization?: string; clientVersion?: string } = {},
): Request {
  const headers = new Headers();
  if (options.authorization !== undefined) headers.set("authorization", options.authorization);
  if (options.clientVersion !== undefined) {
    headers.set("X-OUMIJIA-Catalog-Client-Version", options.clientVersion);
  }
  return new Request("https://worker.example" + path, {
    method: options.method ?? "GET",
    headers,
  });
}

function dependencies(): SnapshotRouteCandidateDependencies {
  return {
    authenticate: vi.fn(async (_token: string, clientVersion: string) => ({
      authenticated: true,
      client_version: clientVersion,
    })),
    registry: {
      loadLatestReadySnapshot: vi.fn(async () => ({ snapshot, shards: [shard] })),
      loadShardResolverContext: vi.fn(async (payloadRef: string) => ({
        snapshot,
        parentShards: [shard],
        payloadRefMatches: payloadRef === shard.payload_ref ? [shard] : [],
      })),
    },
    signer: vi.fn(async (_objectKey: string, ttl: number) => ({
      url: "https://storage.example/short-lived-shard",
      url_expires_at: new Date(Date.now() + ttl * 1000).toISOString(),
      required_headers: { "x-oumijia-object-sha": shard.sha256 },
    })),
    allowedStorageHosts: ["storage.example"],
    requestId: () => "request-golden-0001",
  };
}

async function body(response: Response): Promise<Record<string, any>> {
  return await response.json() as Record<string, any>;
}

describe("isolated v1 snapshot HTTP route candidate", () => {
  it("returns the Windows-compatible v1 envelope with exact manifest bytes and trusted digest", async () => {
    const deps = dependencies();
    const handler = createSnapshotRouteCandidate(deps);
    const response = await handler(makeRequest("/api/v1/catalog/snapshot/latest", {
      authorization: "Bearer session-token-for-tests-123456",
      clientVersion: "1.0.0.0",
    }));
    expect(response?.status).toBe(200);
    const envelope = await body(response!);
    expect(envelope).toMatchObject({
      api_version: 1,
      request_id: "request-golden-0001",
      error: null,
    });
    const bytes = Uint8Array.from(
      atob(envelope.data.manifest_bytes_base64),
      (value) => value.charCodeAt(0),
    );
    const digest = await crypto.subtle.digest("SHA-256", bytes);
    const actualSha = [...new Uint8Array(digest)]
      .map((value) => value.toString(16).padStart(2, "0"))
      .join("");
    expect(actualSha).toBe(envelope.data.manifest_sha256);
    const manifest = JSON.parse(new TextDecoder().decode(bytes));
    expect(manifest.snapshot_id).toBe(snapshot.snapshot_id);
    expect(manifest.data_watermark).toBe(snapshot.data_watermark_token);
    expect(manifest.shards[0].payload_ref).toBe(shard.payload_ref);
    expect(deps.authenticate).toHaveBeenCalledWith(
      "session-token-for-tests-123456",
      "1.0.0.0",
    );
  });

  it("returns a short-lived shard resolver envelope without object_key or bearer token", async () => {
    const deps = dependencies();
    const handler = createSnapshotRouteCandidate(deps);
    const response = await handler(makeRequest(
      "/api/v1/catalog/snapshot/shards/" + shard.payload_ref,
      {
        authorization: "Bearer session-token-for-tests-123456",
        clientVersion: "1.0.0.0",
      },
    ));
    expect(response?.status).toBe(200);
    const envelope = await body(response!);
    expect(envelope).toMatchObject({
      api_version: 1,
      request_id: "request-golden-0001",
      error: null,
      data: {
        url: "https://storage.example/short-lived-shard",
        sha256: shard.sha256,
        size_bytes: shard.size_bytes,
        required_headers: { "x-oumijia-object-sha": shard.sha256 },
      },
    });
    expect(JSON.stringify(envelope)).not.toContain(shard.object_key);
    expect(JSON.stringify(envelope)).not.toContain("session-token-for-tests-123456");
    expect(deps.registry.loadShardResolverContext).toHaveBeenCalledWith(shard.payload_ref);
    expect(deps.signer).toHaveBeenCalledTimes(1);
    expect(deps.signer).toHaveBeenCalledWith(shard.object_key, 120);
  });

  it("rejects missing or malformed bearer authorization before registry access", async () => {
    for (const authorization of [undefined, "Basic abc", "Bearer short"]) {
      const deps = dependencies();
      const handler = createSnapshotRouteCandidate(deps);
      const response = await handler(makeRequest("/api/v1/catalog/snapshot/latest", {
        authorization,
        clientVersion: "1.0.0.0",
      }));
      expect(response?.status).toBe(401);
      const envelope = await body(response!);
      expect(envelope).toMatchObject({
        api_version: 1,
        error: { code: "UNAUTHORIZED" },
        data: null,
      });
      expect(deps.registry.loadLatestReadySnapshot).not.toHaveBeenCalled();
    }
  });

  it("rejects missing client-version header before registry access", async () => {
    const deps = dependencies();
    const handler = createSnapshotRouteCandidate(deps);
    const response = await handler(makeRequest("/api/v1/catalog/snapshot/latest", {
      authorization: "Bearer session-token-for-tests-123456",
    }));
    expect(response?.status).toBe(400);
    expect((await body(response!)).error.code).toBe("CLIENT_VERSION_INVALID");
    expect(deps.authenticate).not.toHaveBeenCalled();
  });

  it("surfaces authentication errors in the common API envelope", async () => {
    const deps = dependencies();
    deps.authenticate = vi.fn(async () => {
      throw new Error("session invalid");
    });
    const handler = createSnapshotRouteCandidate(deps);
    const response = await handler(makeRequest("/api/v1/catalog/snapshot/latest", {
      authorization: "Bearer session-token-for-tests-123456",
      clientVersion: "1.0.0.0",
    }));
    expect(response?.status).toBe(401);
    expect((await body(response!)).error.code).toBe("UNAUTHORIZED");
  });

  it("returns a typed error envelope when a resolver dependency is unavailable", async () => {
    const deps = dependencies();
    deps.registry.loadLatestReadySnapshot = vi.fn(async () => {
      throw new Error("local registry unavailable");
    });
    const handler = createSnapshotRouteCandidate(deps);
    const response = await handler(makeRequest("/api/v1/catalog/snapshot/latest", {
      authorization: "Bearer session-token-for-tests-123456",
      clientVersion: "1.0.0.0",
    }));
    expect(response?.status).toBe(503);
    expect((await body(response!))).toMatchObject({
      api_version: 1,
      error: { code: "SNAPSHOT_DEPENDENCY_UNAVAILABLE", retryable: true },
      data: null,
    });
  });

  it("does not claim unrelated paths and rejects non-GET methods", async () => {
    const handler = createSnapshotRouteCandidate(dependencies());
    expect(await handler(makeRequest("/healthz"))).toBeNull();
    const response = await handler(makeRequest("/api/v1/catalog/snapshot/latest", {
      method: "POST",
      authorization: "Bearer session-token-for-tests-123456",
      clientVersion: "1.0.0.0",
    }));
    expect(response?.status).toBe(405);
    expect((await body(response!)).error.code).toBe("METHOD_NOT_ALLOWED");
  });

  it("rejects encoded path traversal before registry/signing", async () => {
    const deps = dependencies();
    const handler = createSnapshotRouteCandidate(deps);
    const response = await handler(makeRequest(
      "/api/v1/catalog/snapshot/shards/pr1_AAAAAAAAAAAAAAAAAAAAAA%2F..%2Fsecret",
      {
        authorization: "Bearer session-token-for-tests-123456",
        clientVersion: "1.0.0.0",
      },
    ));
    expect(response?.status).toBe(400);
    expect((await body(response!)).error.code).toBe("PAYLOAD_REF_INVALID");
    expect(deps.registry.loadShardResolverContext).not.toHaveBeenCalled();
    expect(deps.signer).not.toHaveBeenCalled();
  });
});
