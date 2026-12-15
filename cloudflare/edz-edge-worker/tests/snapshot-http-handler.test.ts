import { describe, expect, it, vi } from "vitest";
import {
  handleSnapshotHttpRequest,
  type SnapshotHttpDependencies,
  type SnapshotHttpRepository,
} from "../src/snapshot/http-handler";
import type {
  SnapshotRegistryReadRow,
  SnapshotShardReadRow,
} from "../src/snapshot/registry-wire-adapter";

const snapshot: SnapshotRegistryReadRow = {
  snapshot_id: "snapshot_http_20261214",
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
  internal_manifest_sha256: "f".repeat(64),
};
const payloadRef = "pr1_AAAAAAAAAAAAAAAAAAAAAA";
const shard: SnapshotShardReadRow = {
  snapshot_id: snapshot.snapshot_id,
  shard_number: 0,
  sha256: "a".repeat(64),
  size_bytes: 123,
  row_count: 1,
  payload_ref: payloadRef,
  object_key: "private/r2/object-key-not-for-customer.zip",
};

function makeRepository(overrides: Partial<SnapshotHttpRepository> = {}) {
  const repository: SnapshotHttpRepository = {
    findLatestReadySnapshot: vi.fn(async () => snapshot),
    listSnapshotShards: vi.fn(async (snapshotId: string) =>
      snapshotId === snapshot.snapshot_id ? [shard] : []),
    findShardsByPayloadRef: vi.fn(async (value: string) =>
      value === payloadRef ? [shard] : []),
    findSnapshotById: vi.fn(async (snapshotId: string) =>
      snapshotId === snapshot.snapshot_id ? snapshot : null),
    ...overrides,
  };
  return repository;
}

function makeDependencies(
  repository = makeRepository(),
  verifySession = vi.fn(async (token: string) => token === "synthetic-session"),
): SnapshotHttpDependencies {
  return {
    repository,
    verifySession,
    signer: vi.fn(async (objectKey: string, ttl: number) => {
      expect(objectKey).toBe(shard.object_key);
      expect(ttl).toBe(120);
      return {
        url: "https://storage.example/signed-object?signature=mock",
        url_expires_at: "2026-12-14T00:02:00.000Z",
        required_headers: { "x-object-check": "sha256-bound" },
      };
    }),
    allowedStorageHosts: ["storage.example"],
    now: () => new Date("2026-12-14T00:00:00.000Z"),
    requestId: () => "snapshot-http-test-request",
  };
}

function makeRequest(
  path: string,
  options: { method?: string; token?: string; clientVersion?: string } = {},
): Request {
  const headers = new Headers();
  if (options.token !== undefined) headers.set("Authorization", "Bearer " + options.token);
  if (options.clientVersion !== undefined) {
    headers.set("X-OUMIJIA-Catalog-Client-Version", options.clientVersion);
  }
  return new Request("https://edge.test" + path, {
    method: options.method ?? "GET",
    headers,
  });
}

async function json(response: Response): Promise<Record<string, any>> {
  return await response.json() as Record<string, any>;
}

describe("candidate snapshot HTTP handler", () => {
  it("serves the exact-byte latest manifest in the standard API envelope", async () => {
    const repository = makeRepository();
    const dependencies = makeDependencies(repository);
    const response = await handleSnapshotHttpRequest(
      makeRequest("/api/v1/catalog/snapshot/latest", {
        token: "synthetic-session",
        clientVersion: "1.0.0.0",
      }),
      dependencies,
    );
    const body = await json(response);
    const manifestBytes = Uint8Array.from(
      atob(body.data.manifest_bytes_base64),
      (character) => character.charCodeAt(0),
    );
    const digest = await crypto.subtle.digest("SHA-256", manifestBytes);
    const actualSha = [...new Uint8Array(digest)]
      .map((byte) => byte.toString(16).padStart(2, "0")).join("");

    expect(response.status).toBe(200);
    expect(body).toMatchObject({
      api_version: 1,
      request_id: "snapshot-http-test-request",
      error: null,
    });
    expect(actualSha).toBe(body.data.manifest_sha256);
    expect(JSON.parse(new TextDecoder().decode(manifestBytes)).snapshot_id).toBe(snapshot.snapshot_id);
    expect(vi.mocked(repository.findLatestReadySnapshot)).toHaveBeenCalledTimes(1);
    expect(vi.mocked(repository.listSnapshotShards)).toHaveBeenCalledWith(snapshot.snapshot_id, 2049);
    expect(response.headers.get("cache-control")).toBe("no-store");
  });

  it("rejects missing or invalid bearer tokens before querying the registry", async () => {
    const repository = makeRepository();
    const dependencies = makeDependencies(repository);
    const response = await handleSnapshotHttpRequest(
      makeRequest("/api/v1/catalog/snapshot/latest", { clientVersion: "1.0.0.0" }),
      dependencies,
    );
    const body = await json(response);

    expect(response.status).toBe(401);
    expect(body.error.code).toBe("UNAUTHORIZED");
    expect(repository.findLatestReadySnapshot).not.toHaveBeenCalled();
    expect(dependencies.verifySession).not.toHaveBeenCalled();
  });

  it("rejects an expired/unknown session without querying the registry", async () => {
    const repository = makeRepository();
    const dependencies = makeDependencies(repository, vi.fn(async () => false));
    const response = await handleSnapshotHttpRequest(
      makeRequest("/api/v1/catalog/snapshot/latest", {
        token: "expired-session",
        clientVersion: "1.0.0.0",
      }),
      dependencies,
    );
    const body = await json(response);

    expect(response.status).toBe(401);
    expect(body.error.code).toBe("UNAUTHORIZED");
    expect(repository.findLatestReadySnapshot).not.toHaveBeenCalled();
  });

  it("requires a canonical client-version header", async () => {
    const dependencies = makeDependencies();
    const response = await handleSnapshotHttpRequest(
      makeRequest("/api/v1/catalog/snapshot/latest", {
        token: "synthetic-session",
        clientVersion: "1.0",
      }),
      dependencies,
    );
    const body = await json(response);

    expect(response.status).toBe(400);
    expect(body.error.code).toBe("CLIENT_VERSION_INVALID");
    expect(dependencies.verifySession).not.toHaveBeenCalled();
  });

  it("serves a shard through the opaque payload_ref and standard resolver DTO", async () => {
    const repository = makeRepository();
    const dependencies = makeDependencies(repository);
    const response = await handleSnapshotHttpRequest(
      makeRequest("/api/v1/catalog/snapshot/shards/" + payloadRef, {
        token: "synthetic-session",
        clientVersion: "1.0.0.0",
      }),
      dependencies,
    );
    const body = await json(response);

    expect(response.status).toBe(200);
    expect(body.api_version).toBe(1);
    expect(body.error).toBeNull();
    expect(body.data).toEqual({
      url: "https://storage.example/signed-object?signature=mock",
      url_expires_at: "2026-12-14T00:02:00.000Z",
      sha256: shard.sha256,
      size_bytes: shard.size_bytes,
      required_headers: { "x-object-check": "sha256-bound" },
    });
    expect(JSON.stringify(body)).not.toContain(shard.object_key);
    expect(repository.findShardsByPayloadRef).toHaveBeenCalledWith(payloadRef, 2);
    expect(repository.findSnapshotById).toHaveBeenCalledWith(snapshot.snapshot_id);
    expect(repository.listSnapshotShards).toHaveBeenCalledWith(snapshot.snapshot_id, 2049);
  });

  it("fails closed on a globally duplicated payload_ref", async () => {
    const duplicate: SnapshotShardReadRow = {
      ...shard,
      snapshot_id: "snapshot_other_20261214",
    };
    const repository = makeRepository({
      findShardsByPayloadRef: vi.fn(async () => [shard, duplicate]),
    });
    const dependencies = makeDependencies(repository);
    const response = await handleSnapshotHttpRequest(
      makeRequest("/api/v1/catalog/snapshot/shards/" + payloadRef, {
        token: "synthetic-session",
        clientVersion: "1.0.0.0",
      }),
      dependencies,
    );
    const body = await json(response);

    expect(response.status).toBe(503);
    expect(body.error.code).toBe("PAYLOAD_REF_AMBIGUOUS");
    expect(dependencies.signer).not.toHaveBeenCalled();
  });

  it("rejects malformed and encoded-path references before repository lookup", async () => {
    const repository = makeRepository();
    const dependencies = makeDependencies(repository);
    for (const ref of ["bad-ref", "pr1_AAAAAAAAAAAAAAAAAAAAAA%2Fextra"]) {
      const response = await handleSnapshotHttpRequest(
        makeRequest("/api/v1/catalog/snapshot/shards/" + ref, {
          token: "synthetic-session",
          clientVersion: "1.0.0.0",
        }),
        dependencies,
      );
      expect(response.status).toBe(404);
    }
    expect(repository.findShardsByPayloadRef).not.toHaveBeenCalled();
  });

  it("queries the bounded index for a well-formed but unknown payload_ref", async () => {
    const repository = makeRepository();
    const dependencies = makeDependencies(repository);
    const unknownRef = "pr1_BBBBBBBBBBBBBBBBBBBBBB";
    const response = await handleSnapshotHttpRequest(
      makeRequest("/api/v1/catalog/snapshot/shards/" + unknownRef, {
        token: "synthetic-session",
        clientVersion: "1.0.0.0",
      }),
      dependencies,
    );
    expect(response.status).toBe(404);
    expect(repository.findShardsByPayloadRef).toHaveBeenCalledWith(unknownRef, 2);
    expect(repository.findSnapshotById).not.toHaveBeenCalled();
  });

  it("does not serve a below-minimum client version", async () => {
    const dependencies = makeDependencies();
    const response = await handleSnapshotHttpRequest(
      makeRequest("/api/v1/catalog/snapshot/latest", {
        token: "synthetic-session",
        clientVersion: "0.8.0.7",
      }),
      dependencies,
    );
    const body = await json(response);

    expect(response.status).toBe(426);
    expect(body.error.code).toBe("CLIENT_VERSION_UNSUPPORTED");
  });

  it("rejects non-GET methods and unknown snapshot paths", async () => {
    const dependencies = makeDependencies();
    const method = await handleSnapshotHttpRequest(
      makeRequest("/api/v1/catalog/snapshot/latest", { method: "POST" }),
      dependencies,
    );
    expect(method.status).toBe(405);
    const missing = await handleSnapshotHttpRequest(
      makeRequest("/api/v1/catalog/snapshot/not-a-route", {
        token: "synthetic-session",
        clientVersion: "1.0.0.0",
      }),
      dependencies,
    );
    expect(missing.status).toBe(404);
  });
});
