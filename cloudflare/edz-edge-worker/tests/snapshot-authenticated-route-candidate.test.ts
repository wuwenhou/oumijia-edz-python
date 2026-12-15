import { describe, expect, it, vi } from "vitest";
import sessionVector from "./fixtures/session_token_v1_golden.json";
import {
  createAuthenticatedSnapshotRouteCandidate,
} from "../src/snapshot/authenticated-route-candidate";
import type { SessionClaims } from "../src/auth/session";
import type { SnapshotRegistryReadRow, SnapshotShardReadRow } from "../src/snapshot/registry-wire-adapter";

const nowSeconds = 1_800_000_100;
const sessionKey = "public-test-only-session-signing-key-32-bytes-minimum";
const claims: SessionClaims = {
  sub: "lic_opaque_12345678",
  dev: "device-hash-12345678",
  aud: "edz-catalog",
  iat: 1_800_000_000,
  exp: 1_800_003_600,
  jti: "session-opaque-12345678",
  plan: "basic",
  kid: "test-kid-01",
};

function base64Url(bytes: Uint8Array): string {
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/=/g, "").replace(/\+/g, "-").replace(/\//g, "_");
}

async function signToken(value: SessionClaims, key = sessionKey): Promise<string> {
  const payload = base64Url(new TextEncoder().encode(JSON.stringify(value)));
  const cryptoKey = await crypto.subtle.importKey(
    "raw",
    new TextEncoder().encode(key),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"],
  );
  const signature = await crypto.subtle.sign(
    "HMAC",
    cryptoKey,
    new TextEncoder().encode("oumj1." + payload),
  );
  return "oumj1." + payload + "." + base64Url(new Uint8Array(signature));
}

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
  object_key: "private/internal/shards/shard-00000.zip",
};

function request(path: string, token: string, clientVersion = "1.0.0.0"): Request {
  return new Request("https://worker.example" + path, {
    method: "GET",
    headers: {
      Authorization: "Bearer " + token,
      "X-OUMIJIA-Catalog-Client-Version": clientVersion,
    },
  });
}

function makeHandler(options: {
  signingKey?: string | null;
  keyResolver?: (kid: string) => string | Uint8Array | null | Promise<string | Uint8Array | null>;
} = {}) {
  const authenticateKeyCalls: string[] = [];
  const loadShardResolverContext = vi.fn(async (payloadRef: string) => ({
    snapshot,
    parentShards: [shard],
    payloadRefMatches: payloadRef === shard.payload_ref ? [shard] : [],
  }));
  const signer = vi.fn(async (_objectKey: string, ttl: number) => ({
    url: "https://storage.example/short-lived",
    url_expires_at: new Date((nowSeconds + ttl) * 1000).toISOString(),
    required_headers: { "x-object-sha": shard.sha256 },
  }));
  const handler = createAuthenticatedSnapshotRouteCandidate({
    resolveKey: options.keyResolver ?? ((kid) => {
      authenticateKeyCalls.push(kid);
      return options.signingKey === undefined ? sessionKey : options.signingKey;
    }),
    nowSeconds: () => nowSeconds,
    registry: {
      loadLatestReadySnapshot: async () => ({ snapshot, shards: [shard] }),
      loadShardResolverContext,
    },
    signer,
    allowedStorageHosts: ["storage.example"],
    now: () => new Date(nowSeconds * 1000),
    requestId: () => "request-authenticated-0001",
  });
  return { handler, authenticateKeyCalls, loadShardResolverContext, signer };
}

async function json(response: Response) {
  return await response.json() as Record<string, any>;
}

describe("oumj1-authenticated HTTP snapshot route candidate", () => {
  it("accepts the exact oumj1 token emitted by the Backend Python issuer", async () => {
    const keyBytes = Uint8Array.from(
      sessionVector.secret_hex.match(/.{2}/g)!.map((byte) => parseInt(byte, 16)),
    );
    const handler = createAuthenticatedSnapshotRouteCandidate({
      resolveKey: (kid) => kid === sessionVector.kid ? keyBytes : null,
      nowSeconds: () => sessionVector.now_seconds,
      now: () => new Date(sessionVector.now_seconds * 1000),
      registry: {
        loadLatestReadySnapshot: async () => ({ snapshot, shards: [shard] }),
        loadShardResolverContext: async (payloadRef: string) => ({
          snapshot,
          parentShards: [shard],
          payloadRefMatches: payloadRef === shard.payload_ref ? [shard] : [],
        }),
      },
      signer: async (_objectKey, ttl) => ({
        url: "https://storage.example/backend-session-vector",
        url_expires_at: new Date((sessionVector.now_seconds + ttl) * 1000).toISOString(),
        required_headers: {},
      }),
      allowedStorageHosts: ["storage.example"],
      requestId: () => "request-backend-session-vector",
    });
    const response = await handler(new Request(
      "https://worker.example/api/v1/catalog/snapshot/latest",
      {
        headers: {
          Authorization: "Bearer " + sessionVector.token,
          "X-OUMIJIA-Catalog-Client-Version": "1.0.0.0",
        },
      },
    ));
    expect(response?.status).toBe(200);
    const envelope = await json(response!);
    expect(envelope.request_id).toBe("request-backend-session-vector");
    expect(envelope.data.manifest_sha256).toMatch(/^[0-9a-f]{64}$/);
  });

  it("verifies a License Server-signed read-only session before returning a manifest", async () => {
    const token = await signToken(claims);
    const { handler, authenticateKeyCalls } = makeHandler();
    const response = await handler(request("/api/v1/catalog/snapshot/latest", token));
    expect(response?.status).toBe(200);
    const envelope = await json(response!);
    expect(envelope).toMatchObject({
      api_version: 1,
      request_id: "request-authenticated-0001",
      error: null,
    });
    const bytes = Uint8Array.from(
      atob(envelope.data.manifest_bytes_base64),
      (char) => char.charCodeAt(0),
    );
    const digest = await crypto.subtle.digest("SHA-256", bytes);
    const sha = [...new Uint8Array(digest)].map(x => x.toString(16).padStart(2, "0")).join("");
    expect(sha).toBe(envelope.data.manifest_sha256);
    expect(authenticateKeyCalls).toEqual(["test-kid-01"]);
  });

  it("uses the locally verified session for the shard resolver without exposing the token", async () => {
    const token = await signToken(claims);
    const { handler, loadShardResolverContext, signer } = makeHandler();
    const response = await handler(request("/api/v1/catalog/snapshot/shards/" + shard.payload_ref, token));
    expect(response?.status).toBe(200);
    const envelope = await json(response!);
    expect(envelope.data).toMatchObject({
      url: "https://storage.example/short-lived",
      sha256: shard.sha256,
      size_bytes: shard.size_bytes,
    });
    expect(JSON.stringify(envelope)).not.toContain(token);
    expect(JSON.stringify(envelope)).not.toContain(shard.object_key);
    expect(loadShardResolverContext).toHaveBeenCalledWith(shard.payload_ref);
    expect(signer).toHaveBeenCalledWith(shard.object_key, 120);
    expect(signer.mock.calls[0]).toHaveLength(2);
  });

  it("rejects tampered signature, wrong audience, expired token and unknown signing key", async () => {
    const valid = await signToken(claims);
    const parts = valid.split(".");
    const tampered = parts[0] + "." + parts[1] + "." +
      (parts[2][0] === "A" ? "B" : "A") + parts[2].slice(1);
    const wrongAudience = await signToken({ ...claims, aud: "other-service" });
    const expired = await signToken({ ...claims, exp: nowSeconds - 1, iat: nowSeconds - 3601 });

    const cases = [
      { token: tampered, expected: "INVALID_SESSION" },
      { token: wrongAudience, expected: "SESSION_AUDIENCE_INVALID" },
      { token: expired, expected: "SESSION_EXPIRED" },
    ];
    for (const item of cases) {
      const { handler } = makeHandler();
      const response = await handler(request("/api/v1/catalog/snapshot/latest", item.token));
      expect(response?.status).toBe(401);
      expect((await json(response!)).error.code).toBe(item.expected);
    }

    const unknownKeyToken = await signToken(claims);
    const { handler: unknownKeyHandler } = makeHandler({ signingKey: null });
    const unknown = await unknownKeyHandler(request("/api/v1/catalog/snapshot/latest", unknownKeyToken));
    expect(unknown?.status).toBe(401);
    expect((await json(unknown!)).error.code).toBe("INVALID_SESSION");
  });

  it("rejects malformed or non-pr1 shard references before repository lookup", async () => {
    const token = await signToken(claims);
    const { handler, loadShardResolverContext } = makeHandler();

    const wrongVersion = await handler(request(
      "/api/v1/catalog/snapshot/shards/pr2_AAAAAAAAAAAAAAAAAAAAAA",
      token,
    ));
    expect(wrongVersion?.status).toBe(400);
    expect((await json(wrongVersion!)).error.code).toBe("PAYLOAD_REF_INVALID");

    const encodedSlash = await handler(request(
      "/api/v1/catalog/snapshot/shards/pr1_AAAAAAAAAAAAAAAAAAAAAA%2Fextra",
      token,
    ));
    expect(encodedSlash?.status).toBe(400);
    expect((await json(encodedSlash!)).error.code).toBe("PAYLOAD_REF_INVALID");

    expect(loadShardResolverContext).not.toHaveBeenCalled();
  });

  it("rejects malformed client versions before attempting key resolution", async () => {
    const token = await signToken(claims);
    const resolver = vi.fn(() => sessionKey);
    const { handler } = makeHandler({ keyResolver: resolver });
    const response = await handler(request("/api/v1/catalog/snapshot/latest", token, "01.0.0.0"));
    expect(response?.status).toBe(400);
    expect((await json(response!)).error.code).toBe("CLIENT_VERSION_INVALID");
    expect(resolver).not.toHaveBeenCalled();
  });

  it("fails closed when the signing-key source is unavailable", async () => {
    const token = await signToken(claims);
    const { handler } = makeHandler({
      keyResolver: async () => { throw new Error("key store offline"); },
    });
    const response = await handler(request("/api/v1/catalog/snapshot/latest", token));
    expect(response?.status).toBe(503);
    expect((await json(response!)).error).toMatchObject({
      code: "SESSION_AUTH_UNAVAILABLE",
      retryable: true,
    });
  });

  it("fails at composition time when no trusted key resolver is supplied", () => {
    expect(() => createAuthenticatedSnapshotRouteCandidate({
      resolveKey: undefined as never,
      registry: {
        loadLatestReadySnapshot: async () => ({ snapshot, shards: [shard] }),
      loadShardResolverContext: async (payloadRef: string) => ({
        snapshot,
        parentShards: [shard],
        payloadRefMatches: payloadRef === shard.payload_ref ? [shard] : [],
      }),
      },
      signer: async () => ({
        url: "https://storage.example/object",
        url_expires_at: "2026-12-14T01:00:00Z",
        required_headers: {},
      }),
      allowedStorageHosts: ["storage.example"],
    })).toThrow(/trusted session signing-key resolver/);
  });
});
