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
