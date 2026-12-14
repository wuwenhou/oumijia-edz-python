import { describe, expect, it, vi } from "vitest";
import {
  handleSnapshotHttpRequest,
  type SnapshotHttpDependencies,
} from "../src/snapshot/http-handler";
import type {
  SnapshotRegistryReadRow,
  SnapshotShardReadRow,
} from "../src/snapshot/registry-wire-adapter";
import type { SnapshotShardResolverReadContext } from "../src/snapshot/resolver";

const snapshot: SnapshotRegistryReadRow = {
  snapshot_id: "snapshot_http_20261214",
  schema_version: 3,
  generation: 14,
  generated_at: "2026-12-14T06:00:00.000Z",
  record_count: 1,
  previous_snapshot_id: null,
  total_bytes: 321,
  minimum_client_version: "0.8.0.8",
  data_watermark_token: "w1_iR2wGBGtOo3s6hbtSKsbT4V1I_MyHbVQZUxTFrGssc4",
  snapshot_state: "READY",
  compression: "zip",
  internal_manifest_sha256: "f".repeat(64),
};

const payloadRef = "pr1_AAAAAAAAAAAAAAAAAAAAAA";
const shard: SnapshotShardReadRow = {
  snapshot_id: snapshot.snapshot_id,
  shard_number: 0,
  sha256: "a".repeat(64),
  size_bytes: 321,
  row_count: 1,
  payload_ref: payloadRef,
  object_key: "private/internal/snapshot_http_20261214/shard-00000.zip",
};

function registryContext(): SnapshotShardResolverReadContext {
  return {
    snapshot,
    parentShards: [shard],
    payloadRefMatches: [shard],
  };
}

function dependencies(overrides: Partial<SnapshotHttpDependencies> = {}): SnapshotHttpDependencies {
  return {
    authenticateSession: vi.fn(async (token: string) => token === "valid-session-token"),
    loadLatestSnapshot: vi.fn(async () => ({ snapshot, shards: [shard] })),
    lookupPayloadRef: vi.fn(async () => registryContext()),
    signObject: vi.fn(async () => ({
      url: "https://storage.example/signed-object",
      url_expires_at: "2026-12-14T06:02:00.000Z",
      required_headers: { "x-storage-proof": "required-v1" },
    })),
    allowedStorageHosts: ["storage.example"],
    requestId: () => "req-snapshot-http-test-01",
    now: () => new Date("2026-12-14T06:00:00.000Z"),
    ...overrides,
  };
}

function makeRequest(
  path: string,
  options: { method?: string; token?: string | null; version?: string | null } = {},
): Request {
  const headers = new Headers();
  if (options.token !== null) {
    headers.set("Authorization", "Bearer " + (options.token ?? "valid-session-token"));
  }
  if (options.version !== null) {
    headers.set("X-OUMIJIA-Catalog-Client-Version", options.version ?? "1.0.0.0");
  }
  return new Request("https://edge.test" + path, {
    method: options.method ?? "GET",
    headers,
  });
}

async function body(response: Response): Promise<Record<string, unknown>> {
  return await response.json() as Record<string, unknown>;
}

async function sha256Hex(bytes: Uint8Array): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", bytes);
  return [...new Uint8Array(digest)].map((value) => value.toString(16).padStart(2, "0")).join("");
}

describe("isolated snapshot HTTP handler candidate", () => {
  it("matches the Windows latest-manifest envelope and exact-byte digest contract", async () => {
    const deps = dependencies();
    const response = await handleSnapshotHttpRequest(
      makeRequest("/api/v1/catalog/snapshot/latest"),
      deps,
    );
    const envelope = await body(response);
    const data = envelope.data as { manifest_bytes_base64: string; manifest_sha256: string };

    const bytes = Uint8Array.from(atob(data.manifest_bytes_base64), (v) => v.charCodeAt(0));
    expect(response.status).toBe(200);
    expect(response.headers.get("content-type")).toContain("application/json");
    expect(response.headers.get("cache-control")).toBe("no-store");
    expect(envelope).toMatchObject({
      api_version: 1,
      request_id: "req-snapshot-http-test-01",
      error: null,
    });
    expect(await sha256Hex(bytes)).toBe(data.manifest_sha256);
    const manifest = JSON.parse(new TextDecoder().decode(bytes));
    expect(manifest.snapshot_id).toBe(snapshot.snapshot_id);
    expect(manifest.shards[0].payload_ref).toBe(payloadRef);
    expect(deps.authenticateSession).toHaveBeenCalledWith("valid-session-token");
    expect(deps.loadLatestSnapshot).toHaveBeenCalledTimes(1);
  });

  it("matches the Windows shard-resolver envelope without exposing object_key or bearer token", async () => {
    const deps = dependencies();
    const response = await handleSnapshotHttpRequest(
      makeRequest("/api/v1/catalog/snapshot/shards/" + payloadRef),
      deps,
    );
    const envelope = await body(response);
    const data = envelope.data as Record<string, unknown>;
    expect(response.status).toBe(200);
    expect(envelope.api_version).toBe(1);
    expect(envelope.error).toBeNull();
    expect(data).toEqual({
      url: "https://storage.example/signed-object",
      url_expires_at: "2026-12-14T06:02:00.000Z",
      sha256: shard.sha256,
      size_bytes: shard.size_bytes,
      required_headers: { "x-storage-proof": "required-v1" },
    });
    expect(JSON.stringify(envelope)).not.toContain(shard.object_key!);
    expect(JSON.stringify(envelope)).not.toContain("valid-session-token");
    expect(deps.lookupPayloadRef).toHaveBeenCalledWith(payloadRef);
  });

  it("rejects missing or invalid bearer tokens before consulting the session store", async () => {
    const missingDeps = dependencies();
    const missing = await handleSnapshotHttpRequest(
      makeRequest("/api/v1/catalog/snapshot/latest", { token: null }),
      missingDeps,
    );
    expect(missing.status).toBe(401);
    expect((await body(missing)).error).toMatchObject({ code: "UNAUTHORIZED" });
    expect(missingDeps.authenticateSession).not.toHaveBeenCalled();

    const invalidDeps = dependencies();
    const invalid = await handleSnapshotHttpRequest(
      makeRequest("/api/v1/catalog/snapshot/latest", { token: "invalid-token" }),
      invalidDeps,
    );
    expect(invalid.status).toBe(401);
    expect((await body(invalid)).error).toMatchObject({ code: "UNAUTHORIZED" });
    expect(invalidDeps.loadLatestSnapshot).not.toHaveBeenCalled();
  });

  it("fails closed when the session verifier is unavailable", async () => {
    const deps = dependencies({
      authenticateSession: vi.fn(async () => { throw new Error("test verifier unavailable"); }),
    });
    const response = await handleSnapshotHttpRequest(makeRequest("/api/v1/catalog/snapshot/latest"), deps);
    expect(response.status).toBe(503);
    expect((await body(response)).error).toMatchObject({
      code: "SESSION_AUTH_UNAVAILABLE",
      retryable: true,
    });
  });

  it("requires a canonical client-version header and enforces snapshot minimum", async () => {
    const missing = await handleSnapshotHttpRequest(
      makeRequest("/api/v1/catalog/snapshot/latest", { version: null }),
      dependencies(),
    );
    expect(missing.status).toBe(400);
    expect((await body(missing)).error).toMatchObject({ code: "CLIENT_VERSION_REQUIRED" });

    const oldVersion = await handleSnapshotHttpRequest(
      makeRequest("/api/v1/catalog/snapshot/latest", { version: "0.8.0.7" }),
      dependencies(),
    );
    expect(oldVersion.status).toBe(426);
    expect((await body(oldVersion)).error).toMatchObject({ code: "CLIENT_VERSION_UNSUPPORTED" });
  });

  it("returns a stable fail-closed envelope when there is no READY snapshot", async () => {
    const deps = dependencies({
      loadLatestSnapshot: vi.fn(async () => null),
    });
    const response = await handleSnapshotHttpRequest(makeRequest("/api/v1/catalog/snapshot/latest"), deps);
    expect(response.status).toBe(404);
    expect((await body(response)).error).toMatchObject({ code: "SNAPSHOT_NOT_FOUND" });
  });

  it("does not follow or expose malformed shard references", async () => {
    const deps = dependencies();
    const response = await handleSnapshotHttpRequest(
      makeRequest("/api/v1/catalog/snapshot/shards/pr2_AAAAAAAAAAAAAAAAAAAAAA"),
      deps,
    );
    expect(response.status).toBe(400);
    expect((await body(response)).error).toMatchObject({ code: "PAYLOAD_REF_INVALID" });
    expect(deps.lookupPayloadRef).not.toHaveBeenCalled();
  });

  it("rejects non-GET methods and unknown paths before authentication", async () => {
    const deps = dependencies();
    const post = await handleSnapshotHttpRequest(
      makeRequest("/api/v1/catalog/snapshot/latest", { method: "POST" }),
      deps,
    );
    expect(post.status).toBe(405);
    expect((await body(post)).error).toMatchObject({ code: "METHOD_NOT_ALLOWED" });

    const notFound = await handleSnapshotHttpRequest(
      makeRequest("/api/v1/catalog/snapshot/latest/extra"),
      deps,
    );
    expect(notFound.status).toBe(404);
    expect((await body(notFound)).error).toMatchObject({ code: "NOT_FOUND" });
    expect(deps.authenticateSession).not.toHaveBeenCalled();
  });

  it("maps registry and signer failures into non-sensitive versioned errors", async () => {
    const registryFailure = dependencies({
      lookupPayloadRef: vi.fn(async () => { throw new Error("private D1 query details"); }),
    });
    const failedRegistry = await handleSnapshotHttpRequest(
      makeRequest("/api/v1/catalog/snapshot/shards/" + payloadRef),
      registryFailure,
    );
    expect(failedRegistry.status).toBe(503);
    const failedRegistryBody = await body(failedRegistry);
    expect(failedRegistryBody.error).toMatchObject({
      code: "SNAPSHOT_DEPENDENCY_UNAVAILABLE",
      retryable: true,
    });
    expect(JSON.stringify(failedRegistryBody)).not.toContain("private D1");

    const badSigner = dependencies({
      signObject: vi.fn(async () => ({
        url: "https://evil.example/signed-object",
        url_expires_at: "2026-12-14T06:02:00.000Z",
        required_headers: {},
      })),
    });
    const failedSigner = await handleSnapshotHttpRequest(
      makeRequest("/api/v1/catalog/snapshot/shards/" + payloadRef),
      badSigner,
    );
    expect(failedSigner.status).toBe(503);
    expect((await body(failedSigner)).error).toMatchObject({ code: "STORAGE_HOST_NOT_ALLOWED" });
  });
});
