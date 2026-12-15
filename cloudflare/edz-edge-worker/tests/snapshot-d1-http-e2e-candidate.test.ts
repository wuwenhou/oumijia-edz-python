import { describe, expect, it, vi } from "vitest";
import { createAuthenticatedSnapshotRouteCandidate } from "../src/snapshot/authenticated-route-candidate";
import type { SessionClaims } from "../src/auth/session";
import {
  createD1SnapshotResolverSourceCandidate,
  type SnapshotResolverD1Database,
  type SnapshotResolverD1Statement,
} from "../src/snapshot/d1-resolver-source-candidate";
import { snapshotShardObjectKey } from "../src/storage/object-key";

const nowSeconds = 1_800_000_100;
const sessionKey = "public-test-only-session-signing-key-32-bytes-minimum";
const sessionClaims: SessionClaims = {
  sub: "lic_opaque_12345678",
  dev: "device-hash-12345678",
  aud: "edz-catalog",
  iat: nowSeconds - 100,
  exp: nowSeconds + 3500,
  jti: "session-e2e-opaque-123456",
  plan: "basic",
  kid: "test-session-key-v1",
};
const snapshotRow = {
  snapshot_id: "snapshot_golden_01",
  schema_version: 3,
  generation: 12,
  generated_at: "2026-12-14T00:00:00.000Z",
  record_count: 1,
  previous_snapshot_id: null,
  data_watermark_seq: 123,
  total_bytes: 123,
  manifest_sha256: "f".repeat(64),
  minimum_client_version: "0.8.0.8",
  snapshot_state: "READY" as const,
};
const shardRow = {
  snapshot_id: snapshotRow.snapshot_id,
  shard_number: 0,
  payload_ref: "pr1_AAAAAAAAAAAAAAAAAAAAAA",
  object_key: snapshotShardObjectKey(snapshotRow.snapshot_id, 0, "zip"),
  sha256: "a".repeat(64),
  size_bytes: 123,
  row_count: 1,
};
const watermarkKeyHex = "3031323334353637383961626364656630313233343536373839616263646566";

function base64Url(bytes: Uint8Array): string {
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/=/g, "").replace(/\+/g, "-").replace(/\//g, "_");
}

async function signSessionToken(claims: SessionClaims): Promise<string> {
  const payload = base64Url(new TextEncoder().encode(JSON.stringify(claims)));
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

async function watermarkKey(): Promise<CryptoKey> {
  const bytes = Uint8Array.from(
    watermarkKeyHex.match(/.{2}/g)!.map((byte) => parseInt(byte, 16)),
  );
  return crypto.subtle.importKey(
    "raw",
    bytes,
    { name: "HMAC", hash: "SHA-256" },
    false,
    ["sign", "verify"],
  );
}

class FakeStatement implements SnapshotResolverD1Statement {
  private bindings: Array<string | number | null> = [];
  constructor(
    private readonly sql: string,
    private readonly queries: Array<{ sql: string; bindings: Array<string | number | null> }>,
  ) {}
  bind(...values: Array<string | number | null>): SnapshotResolverD1Statement {
    this.bindings = values;
    return this;
  }
  async all<T>(): Promise<{ success: boolean; results: T[] }> {
    this.queries.push({ sql: this.sql, bindings: [...this.bindings] });
    let rows: unknown[];
    if (this.sql.includes("WHERE payload_ref = ?")) {
      rows = this.bindings[0] === shardRow.payload_ref ? [shardRow] : [];
    } else if (this.sql.includes("WHERE snapshot_id = ?") && this.sql.includes("ORDER BY shard_number")) {
      rows = this.bindings[0] === snapshotRow.snapshot_id ? [shardRow] : [];
    } else if (this.sql.includes("WHERE snapshot_id = ?") && this.sql.includes("LIMIT 1")) {
      rows = this.bindings[0] === snapshotRow.snapshot_id ? [snapshotRow] : [];
    } else if (this.sql.includes("WHERE snapshot_state = 'READY'")) {
      rows = [snapshotRow];
    } else {
      throw new Error("Unexpected SQL in fake D1.");
    }
    return { success: true, results: rows as T[] };
  }
}

function fakeDatabase(queries: Array<{ sql: string; bindings: Array<string | number | null> }>): SnapshotResolverD1Database {
  return {
    prepare(sql: string): SnapshotResolverD1Statement {
      return new FakeStatement(sql, queries);
    },
  };
}

async function envelope(response: Response): Promise<Record<string, any>> {
  return await response.json() as Record<string, any>;
}

describe("authenticated HTTP → bounded D1 repository → resolver → signer candidate", () => {
  it("serves a golden manifest and a resolved shard through the same v1 contract as Windows", async () => {
    const queries: Array<{ sql: string; bindings: Array<string | number | null> }> = [];
    const source = createD1SnapshotResolverSourceCandidate({
      db: fakeDatabase(queries),
      watermarkKey: await watermarkKey(),
    });
    const signer = vi.fn(async (_objectKey: string, ttl: number) => ({
      url: "https://storage.example/e2e-short-lived-shard",
      url_expires_at: new Date((nowSeconds + ttl) * 1000).toISOString(),
      required_headers: { "x-oumijia-object-sha": shardRow.sha256 },
    }));
    let requestNumber = 0;
    const handler = createAuthenticatedSnapshotRouteCandidate({
      resolveKey: (kid) => kid === sessionClaims.kid ? sessionKey : null,
      nowSeconds: () => nowSeconds,
      now: () => new Date(nowSeconds * 1000),
      registry: source,
      signer,
      allowedStorageHosts: ["storage.example"],
      requestId: () => "snapshot-e2e-" + (++requestNumber),
    });
    const token = await signSessionToken(sessionClaims);

    const manifestResponse = await handler(new Request(
      "https://worker.example/api/v1/catalog/snapshot/latest",
      {
        headers: {
          Authorization: "Bearer " + token,
          "X-OUMIJIA-Catalog-Client-Version": "1.0.0.0",
        },
      },
    ));
    expect(manifestResponse?.status).toBe(200);
    const manifestEnvelope = await envelope(manifestResponse!);
    expect(manifestEnvelope).toMatchObject({
      api_version: 1,
      request_id: "snapshot-e2e-1",
      error: null,
    });
    const manifestBytes = Uint8Array.from(
      atob(manifestEnvelope.data.manifest_bytes_base64),
      (character) => character.charCodeAt(0),
    );
    const manifestDigest = await crypto.subtle.digest("SHA-256", manifestBytes);
    const manifestSha = [...new Uint8Array(manifestDigest)]
      .map((byte) => byte.toString(16).padStart(2, "0"))
      .join("");
    expect(manifestSha).toBe(manifestEnvelope.data.manifest_sha256);
    const manifest = JSON.parse(new TextDecoder().decode(manifestBytes));
    expect(manifest).toMatchObject({
      snapshot_id: snapshotRow.snapshot_id,
      generation: snapshotRow.generation,
      data_watermark: "w1_iR2wGBGtOo3s6hbtSKsbT4V1I_MyHbVQZUxTFrGssc4",
      shards: [{ payload_ref: shardRow.payload_ref, codec: "zip-deflate" }],
    });

    const shardResponse = await handler(new Request(
      "https://worker.example/api/v1/catalog/snapshot/shards/" + shardRow.payload_ref,
      {
        headers: {
          Authorization: "Bearer " + token,
          "X-OUMIJIA-Catalog-Client-Version": "1.0.0.0",
        },
      },
    ));
    expect(shardResponse?.status).toBe(200);
    const shardEnvelope = await envelope(shardResponse!);
    expect(shardEnvelope).toMatchObject({
      api_version: 1,
      request_id: "snapshot-e2e-2",
      error: null,
      data: {
        url: "https://storage.example/e2e-short-lived-shard",
        sha256: shardRow.sha256,
        size_bytes: shardRow.size_bytes,
        required_headers: { "x-oumijia-object-sha": shardRow.sha256 },
      },
    });
    expect(JSON.stringify(shardEnvelope)).not.toContain(token);
    expect(JSON.stringify(shardEnvelope)).not.toContain(shardRow.object_key);
    expect(signer).toHaveBeenCalledWith(shardRow.object_key, 120);
    expect(signer.mock.calls[0]).toHaveLength(2);

    expect(queries.some((query) =>
      query.sql.includes("WHERE payload_ref = ?") && query.sql.includes("LIMIT 2") &&
      query.bindings[0] === shardRow.payload_ref,
    )).toBe(true);
    expect(queries.some((query) =>
      query.sql.includes("WHERE snapshot_id = ?") && query.sql.includes("ORDER BY shard_number") &&
      query.sql.includes("LIMIT 2049") && query.bindings[0] === snapshotRow.snapshot_id,
    )).toBe(true);
  });
});
