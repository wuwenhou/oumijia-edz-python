import { describe, expect, it, vi } from "vitest";
import worker from "../src/index";
import { snapshotShardObjectKey } from "../src/storage/object-key";
import type { SessionClaims } from "../src/auth/session";

const sessionKey = "local-only-test-session-signing-key-with-at-least-32-bytes";
const nowSeconds = Math.floor(Date.now() / 1000);
const claims: SessionClaims = {
  sub: "lic_opaque_12345678",
  dev: "device-hash-12345678",
  aud: "edz-catalog",
  iat: nowSeconds - 100,
  exp: nowSeconds + 3500,
  jti: "snapshot-worker-test-session",
  plan: "basic",
  kid: "test-session-key-v1",
};
const snapshot = {
  snapshot_id: "snapshot_20261216_01",
  schema_version: 3,
  generation: 1,
  generated_at: "2026-12-16T00:00:00.000Z",
  record_count: 1,
  previous_snapshot_id: null,
  data_watermark_seq: 123,
  total_bytes: 123,
  manifest_sha256: "f".repeat(64),
  minimum_client_version: "0.8.0.8",
  snapshot_state: "READY",
};
const shard = {
  snapshot_id: snapshot.snapshot_id,
  shard_number: 0,
  payload_ref: "pr1_AAAAAAAAAAAAAAAAAAAAAA",
  object_key: snapshotShardObjectKey(snapshot.snapshot_id, 0, "zip"),
  sha256: "a".repeat(64),
  size_bytes: 123,
  row_count: 1,
};

function base64Url(bytes: Uint8Array): string {
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/=/g, "").replace(/\+/g, "-").replace(/\//g, "_");
}

async function signedSessionToken(value: SessionClaims): Promise<string> {
  const payload = base64Url(new TextEncoder().encode(JSON.stringify(value)));
  const key = await crypto.subtle.importKey(
    "raw",
    new TextEncoder().encode(sessionKey),
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign"],
  );
  const signature = await crypto.subtle.sign(
    "HMAC",
    key,
    new TextEncoder().encode("oumj1." + payload),
  );
  return "oumj1." + payload + "." + base64Url(new Uint8Array(signature));
}

class FakeStatement {
  private bindings: Array<string | number | null> = [];
  constructor(private readonly sql: string) {}
  bind(...values: Array<string | number | null>): this {
    this.bindings = values;
    return this;
  }
  async all<T>(): Promise<{ success: boolean; results: T[] }> {
    let rows: unknown[] = [];
    if (this.sql.includes("FROM catalog_snapshot_shards") && this.sql.includes("WHERE payload_ref = ?")) {
      rows = this.bindings[0] === shard.payload_ref ? [shard] : [];
    } else if (this.sql.includes("FROM catalog_snapshot_shards") &&
               this.sql.includes("WHERE snapshot_id = ?") &&
               this.sql.includes("ORDER BY shard_number")) {
      rows = this.bindings[0] === snapshot.snapshot_id ? [shard] : [];
    } else if (this.sql.includes("FROM catalog_snapshots") &&
               this.sql.includes("WHERE snapshot_state = 'READY'")) {
      rows = [snapshot];
    } else if (this.sql.includes("FROM catalog_snapshots") && this.sql.includes("WHERE snapshot_id = ?")) {
      rows = this.bindings[0] === snapshot.snapshot_id ? [snapshot] : [];
    } else {
      throw new Error("Unexpected D1 query in snapshot Worker route test.");
    }
    return { success: true, results: rows as T[] };
  }
  async first<T>(): Promise<T | null> {
    return null;
  }
}

const env = {
  APP_ENV: "local",
  CUSTOMER_CATALOG_SNAPSHOT_LOCAL_ENABLED: "true",
  SESSION_SIGNING_KEYS_JSON: JSON.stringify({ [claims.kid]: sessionKey }),
  SNAPSHOT_WATERMARK_HMAC_SECRET: "local-only-watermark-hmac-secret-at-least-32-bytes",
  R2_ACCOUNT_ID: "0123456789abcdef0123456789abcdef",
  R2_BUCKET_NAME: "oumijia-edz-local",
  R2_ACCESS_KEY_ID: "local-access-key",
  R2_SECRET_ACCESS_KEY: "local-secret-key-that-is-not-a-real-cloudflare-secret",
  R2_NONPROD_SIGNING_ENABLED: "true",
  R2_NONPROD_BUCKET_CONFIRMATION: "oumijia-edz-local",
  DB: {
    prepare: (sql: string) => new FakeStatement(sql),
  },
};

function request(path: string, token?: string): Request {
  const headers = new Headers({
    "X-OUMIJIA-Catalog-Client-Version": "1.0.0.0",
  });
  if (token) headers.set("Authorization", "Bearer " + token);
  return new Request("https://worker.local" + path, { headers });
}

describe("Worker entrypoint local-only snapshot v3 routes", () => {
  it("serves the canonical manifest and a short-lived R2 shard URL through the registered entrypoint", async () => {
    const token = await signedSessionToken(claims);
    const manifestResponse = await worker.fetch(
      request("/api/v1/catalog/snapshot/latest", token),
      env as never,
    );
    expect(manifestResponse.status).toBe(200);
    const manifestEnvelope = await manifestResponse.json() as {
      data: { manifest_bytes_base64: string; manifest_sha256: string };
      error: unknown;
    };
    expect(manifestEnvelope.error).toBeNull();
    const manifestBytes = Uint8Array.from(
      atob(manifestEnvelope.data.manifest_bytes_base64),
      (character) => character.charCodeAt(0),
    );
    const digest = await crypto.subtle.digest("SHA-256", manifestBytes);
    const actualSha = [...new Uint8Array(digest)]
      .map((byte) => byte.toString(16).padStart(2, "0"))
      .join("");
    expect(actualSha).toBe(manifestEnvelope.data.manifest_sha256);
    const manifest = JSON.parse(new TextDecoder().decode(manifestBytes));
    expect(manifest).toMatchObject({
      snapshot_id: snapshot.snapshot_id,
      generation: snapshot.generation,
      shards: [{ payload_ref: shard.payload_ref, codec: "zip-deflate" }],
    });

    const shardResponse = await worker.fetch(
      request("/api/v1/catalog/snapshot/shards/" + shard.payload_ref, token),
      env as never,
    );
    expect(shardResponse.status).toBe(200);
    const shardEnvelope = await shardResponse.json() as {
      data: { url: string; url_expires_at: string; sha256: string; size_bytes: number; required_headers: Record<string, string> };
      error: unknown;
    };
    expect(shardEnvelope.error).toBeNull();
    const url = new URL(shardEnvelope.data.url);
    expect(url.protocol).toBe("https:");
    expect(url.hostname).toBe("0123456789abcdef0123456789abcdef.r2.cloudflarestorage.com");
    expect(url.pathname).toContain("/oumijia-edz-local/catalog-snapshots/v3/");
    expect(shardEnvelope.data).toMatchObject({
      sha256: shard.sha256,
      size_bytes: shard.size_bytes,
      required_headers: {},
    });
    expect(Date.parse(shardEnvelope.data.url_expires_at)).toBeGreaterThan(Date.now());
    // The object locator is necessarily present inside the time-limited presigned URL.
    // It must not be returned as a separate DTO field, and the session token must never leak.
    expect(shardEnvelope.data.url).toContain(shard.object_key);
    expect(shardEnvelope.data).not.toHaveProperty("object_key");
    expect(JSON.stringify(shardEnvelope)).not.toContain(token);
  });

  it("activates a License-Key session, then fetches the manifest and shard through the same Worker entrypoint", async () => {
    const activationClaims: SessionClaims = {
      ...claims,
      exp: nowSeconds + 1800,
      jti: "snapshot-worker-activation-e2e-session",
    };
    const issuedToken = await signedSessionToken(activationClaims);
    const activationEnv = {
      ...env,
      CUSTOMER_SESSION_LOCAL_ENABLED: "true",
      LICENSE_SERVER_BASE_URL: "http://127.0.0.1:8787",
      LICENSE_SERVER_HMAC_SECRET: "local-only-backend-hmac-secret-at-least-32-bytes",
      SUPPORTED_CATALOG_CLIENT_VERSIONS_JSON: JSON.stringify(["1.0.0.0"]),
    };

    const upstreamCalls: Array<{ url: string; method: string; body: unknown; signed: boolean }> = [];
    vi.stubGlobal("fetch", async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = new URL(input instanceof Request ? input.url : String(input));
      const body = typeof init?.body === "string" ? JSON.parse(init.body) : null;
      upstreamCalls.push({
        url: url.toString(),
        method: init?.method ?? "GET",
        body,
        signed: new Headers(init?.headers).has("X-OUMIJIA-Signature"),
      });
      if (url.pathname !== "/internal/v1/licenses/activate") {
        return new Response("unexpected upstream path", { status: 404 });
      }
      return new Response(JSON.stringify({
        license_ref: activationClaims.sub,
        session_token: issuedToken,
        expires_at: new Date(activationClaims.exp * 1000).toISOString(),
        plan: activationClaims.plan,
        quota_limit: 999999,
        quota_window_seconds: 1,
        internal_note: "must-not-be-forwarded",
      }), {
        status: 200,
        headers: { "content-type": "application/json" },
      });
    });

    try {
      const activationResponse = await worker.fetch(
        new Request("https://worker.local/api/v1/session/activate", {
          method: "POST",
          headers: {
            "content-type": "application/json",
            "X-OUMIJIA-Catalog-Client-Version": "1.0.0.0",
          },
          body: JSON.stringify({
            license_key: "TEST-ONLY-KEY-0001",
            device_id: "test-device-00000001",
            client_version: "1.0.0.0",
          }),
        }),
        activationEnv as never,
      );
      expect(activationResponse.status).toBe(200);
      const activationEnvelope = await activationResponse.json() as {
        data: { license_ref: string; session_token: string; expires_at: string; plan: string; [key: string]: unknown };
        error: unknown;
      };
      expect(activationEnvelope.error).toBeNull();
      expect(activationEnvelope.data).toMatchObject({
        license_ref: activationClaims.sub,
        session_token: issuedToken,
        expires_at: new Date(activationClaims.exp * 1000).toISOString(),
        plan: activationClaims.plan,
      });
      expect(activationEnvelope.data).not.toHaveProperty("quota_limit");
      expect(activationEnvelope.data).not.toHaveProperty("quota_window_seconds");
      expect(activationEnvelope.data).not.toHaveProperty("internal_note");
      expect(upstreamCalls).toHaveLength(1);
      expect(upstreamCalls[0]).toMatchObject({
        method: "POST",
        body: {
          license_key: "TEST-ONLY-KEY-0001",
          device_id: "test-device-00000001",
          client_version: "1.0.0.0",
        },
        signed: true,
      });
      expect(new URL(upstreamCalls[0].url).pathname).toBe("/internal/v1/licenses/activate");

      const sessionToken = activationEnvelope.data.session_token;
      const manifestResponse = await worker.fetch(
        request("/api/v1/catalog/snapshot/latest", sessionToken),
        activationEnv as never,
      );
      expect(manifestResponse.status).toBe(200);
      const manifestEnvelope = await manifestResponse.json() as {
        data: { manifest_bytes_base64: string; manifest_sha256: string };
        error: unknown;
      };
      expect(manifestEnvelope.error).toBeNull();
      const manifestBytes = Uint8Array.from(
        atob(manifestEnvelope.data.manifest_bytes_base64),
        (character) => character.charCodeAt(0),
      );
      const digest = await crypto.subtle.digest("SHA-256", manifestBytes);
      const actualSha = [...new Uint8Array(digest)]
        .map((byte) => byte.toString(16).padStart(2, "0"))
        .join("");
      expect(actualSha).toBe(manifestEnvelope.data.manifest_sha256);
      const manifest = JSON.parse(new TextDecoder().decode(manifestBytes)) as {
        snapshot_id: string;
        generation: number;
        shards: Array<{ payload_ref: string }>;
      };
      expect(manifest.generation).toBeGreaterThan(0);
      expect(manifest.shards.map((entry) => entry.payload_ref)).toContain(shard.payload_ref);

      const shardResponse = await worker.fetch(
        request("/api/v1/catalog/snapshot/shards/" + shard.payload_ref, sessionToken),
        activationEnv as never,
      );
      expect(shardResponse.status).toBe(200);
      const shardEnvelope = await shardResponse.json() as {
        data: { url: string; url_expires_at: string; sha256: string; size_bytes: number; [key: string]: unknown };
        error: unknown;
      };
      expect(shardEnvelope.error).toBeNull();
      expect(shardEnvelope.data).toMatchObject({
        sha256: shard.sha256,
        size_bytes: shard.size_bytes,
      });
      const expiresInSeconds = (Date.parse(shardEnvelope.data.url_expires_at) - Date.now()) / 1000;
      expect(expiresInSeconds).toBeGreaterThanOrEqual(30);
      expect(expiresInSeconds).toBeLessThanOrEqual(300);
      expect(shardEnvelope.data).not.toHaveProperty("object_key");
      expect(JSON.stringify(manifestEnvelope)).not.toContain(sessionToken);
      expect(JSON.stringify(shardEnvelope)).not.toContain(sessionToken);
      expect(upstreamCalls).toHaveLength(1);
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("rejects missing session credentials without touching the D1 resolver", async () => {
    const response = await worker.fetch(
      request("/api/v1/catalog/snapshot/latest"),
      env as never,
    );
    expect(response.status).toBe(401);
    const body = await response.json() as { error: { code: string } };
    expect(body.error.code).toBe("UNAUTHORIZED");
  });
});
