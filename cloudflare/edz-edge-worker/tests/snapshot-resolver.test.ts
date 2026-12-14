import { describe, expect, it, vi } from "vitest";
import {
  resolveLatestSnapshotManifest,
  resolveSnapshotShard,
  SnapshotResolverError,
} from "../src/snapshot/resolver";
import type {
  SnapshotRegistryReadRow,
  SnapshotShardReadRow,
} from "../src/snapshot/registry-wire-adapter";

const readySnapshot: SnapshotRegistryReadRow = {
  snapshot_id: "snapshot_20261214_01",
  schema_version: 3,
  generation: 9,
  generated_at: "2026-12-14T05:00:00.000Z",
  record_count: 1,
  previous_snapshot_id: null,
  total_bytes: 123,
  minimum_client_version: "0.8.0.8",
  data_watermark_token: "w1_AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
  snapshot_state: "READY",
  compression: "zip",
  internal_manifest_sha256: "f".repeat(64),
};

const payloadRef = "pr1_AAAAAAAAAAAAAAAAAAAAAA";
const shard: SnapshotShardReadRow = {
  snapshot_id: readySnapshot.snapshot_id,
  shard_number: 0,
  sha256: "a".repeat(64),
  size_bytes: 123,
  row_count: 1,
  payload_ref: payloadRef,
  object_key: "private-internal/r2/snapshots/snapshot_20261214_01/shard-00000.zip",
};
const authenticated = { authenticated: true, client_version: "1.0.0.0" };
const unauthenticated = { authenticated: false, client_version: "1.0.0.0" };

function resolverContext(
  snapshotRow: SnapshotRegistryReadRow | null = readySnapshot,
  parentShards: readonly SnapshotShardReadRow[] = [shard],
  payloadRefMatches: readonly SnapshotShardReadRow[] = [shard],
) {
  return { snapshot: snapshotRow, parentShards, payloadRefMatches };
}

async function sha256Hex(value: Uint8Array): Promise<string> {
  const digest = await crypto.subtle.digest("SHA-256", value);
  return [...new Uint8Array(digest)].map((byte) => byte.toString(16).padStart(2, "0")).join("");
}

function decodeBase64(value: string): Uint8Array {
  return Uint8Array.from(atob(value), (character) => character.charCodeAt(0));
}

describe("candidate snapshot resolver", () => {
  it("returns exact schema-v3 manifest bytes and out-of-band SHA only for authenticated supported clients", async () => {
    const data = await resolveLatestSnapshotManifest(
      authenticated,
      readySnapshot,
      [shard],
    );
    const bytes = decodeBase64(data.manifest_bytes_base64);
    expect(await sha256Hex(bytes)).toBe(data.manifest_sha256);
    const manifest = JSON.parse(new TextDecoder().decode(bytes));
    expect(manifest.snapshot_id).toBe(readySnapshot.snapshot_id);
    expect(manifest.shards[0].payload_ref).toBe(payloadRef);
    expect(manifest.data_watermark).toBe(readySnapshot.data_watermark_token);
    expect(new TextDecoder().decode(bytes)).not.toContain("private-internal/r2");
  });

  it("rejects unauthenticated manifest requests", async () => {
    await expect(resolveLatestSnapshotManifest(unauthenticated, readySnapshot, [shard]))
      .rejects.toMatchObject({ code: "UNAUTHORIZED", status: 401 });
  });

  it("rejects a client below the snapshot minimum", async () => {
    await expect(resolveLatestSnapshotManifest(
      { authenticated: true, client_version: "0.8.0.7" },
      readySnapshot,
      [shard],
    )).rejects.toMatchObject({ code: "CLIENT_VERSION_UNSUPPORTED", status: 426 });
  });

  it("does not serve a snapshot that is not READY", async () => {
    await expect(resolveLatestSnapshotManifest(
      authenticated,
      { ...readySnapshot, snapshot_state: "BUILDING" },
      [shard],
    )).rejects.toMatchObject({ code: "SNAPSHOT_NOT_FOUND", status: 404 });
  });

  it("resolves only the opaque payload_ref and returns a short-lived URL without private object key", async () => {
    const signer = vi.fn(async (objectKey: string, ttl: number) => {
      expect(objectKey).toBe(shard.object_key);
      expect(ttl).toBe(120);
      return {
        url: "https://storage.example/short-lived-object-url",
        url_expires_at: "2026-12-14T05:02:00.000Z",
        required_headers: { "x-object-check": "sha256-bound" },
      };
    });
    const response = await resolveSnapshotShard(
      authenticated,
      resolverContext(),
      payloadRef,
      signer,
      { now: new Date("2026-12-14T05:00:00.000Z"), allowedStorageHosts: ["storage.example"] },
    );
    expect(signer).toHaveBeenCalledTimes(1);
    expect(response).toEqual({
      url: "https://storage.example/short-lived-object-url",
      url_expires_at: "2026-12-14T05:02:00.000Z",
      sha256: shard.sha256,
      size_bytes: shard.size_bytes,
      required_headers: { "x-object-check": "sha256-bound" },
    });
    expect(JSON.stringify(response)).not.toContain(shard.object_key!);
  });

  it("rejects invalid or unknown payload refs before signing", async () => {
    const signer = vi.fn();
    await expect(resolveSnapshotShard(
      authenticated, resolverContext(), "not-a-payload-ref", signer,
    )).rejects.toMatchObject({ code: "PAYLOAD_REF_INVALID", status: 400 });
    await expect(resolveSnapshotShard(
      authenticated, resolverContext(readySnapshot, [shard], []), "pr1_BBBBBBBBBBBBBBBBBBBBBB", signer,
    )).rejects.toMatchObject({ code: "SHARD_NOT_FOUND", status: 404 });
    expect(signer).not.toHaveBeenCalled();
  });

  it("rejects shard refs for a non-READY or unknown parent snapshot", async () => {
    await expect(resolveSnapshotShard(
      authenticated,
      resolverContext({ ...readySnapshot, snapshot_state: "BUILDING" }, [shard], [shard]),
      payloadRef,
      async () => ({
        url: "https://storage.example/object",
        url_expires_at: "2026-12-14T05:02:00.000Z",
        required_headers: {},
      }),
    )).rejects.toMatchObject({ code: "SNAPSHOT_NOT_READY", status: 404 });
  });

  it("rejects expired or malformed signer results", async () => {
    const signer = async () => ({
      url: "https://storage.example/object",
      url_expires_at: "2026-12-14T04:59:59.000Z",
      required_headers: {},
    });
    await expect(resolveSnapshotShard(
      authenticated, resolverContext(), payloadRef, signer,
      { now: new Date("2026-12-14T05:00:00.000Z"), allowedStorageHosts: ["storage.example"] },
    )).rejects.toMatchObject({ code: "SIGNED_URL_INVALID", status: 503 });
  });

  it("rejects a payload_ref collision across snapshot rows before signing", async () => {
    const signer = vi.fn();
    const duplicateShard = {
      ...shard,
      snapshot_id: "snapshot_other_20261214",
    };
    await expect(resolveSnapshotShard(
      authenticated,
      resolverContext(readySnapshot, [shard], [shard, duplicateShard]),
      payloadRef,
      signer,
      { allowedStorageHosts: ["storage.example"] },
    )).rejects.toMatchObject({ code: "PAYLOAD_REF_AMBIGUOUS", status: 503 });
    expect(signer).not.toHaveBeenCalled();
  });

  it("requires HTTPS and an exact allow-listed storage hostname", async () => {
    const signer = async (url: string) => ({
      url,
      url_expires_at: "2026-12-14T05:02:00.000Z",
      required_headers: {},
    });
    await expect(resolveSnapshotShard(
      authenticated, resolverContext(), payloadRef,
      () => signer("http://storage.example/object"),
      { now: new Date("2026-12-14T05:00:00.000Z"), allowedStorageHosts: ["storage.example"] },
    )).rejects.toMatchObject({ code: "STORAGE_HOST_NOT_ALLOWED" });
    await expect(resolveSnapshotShard(
      authenticated, resolverContext(), payloadRef,
      () => signer("https://evil.example/object"),
      { now: new Date("2026-12-14T05:00:00.000Z"), allowedStorageHosts: ["storage.example"] },
    )).rejects.toMatchObject({ code: "STORAGE_HOST_NOT_ALLOWED" });
  });

  it("rejects reserved authorization/cookie headers and CRLF header injection", async () => {
    await expect(resolveSnapshotShard(
      authenticated, resolverContext(), payloadRef,
      async () => ({
        url: "https://storage.example/object",
        url_expires_at: "2026-12-14T05:02:00.000Z",
        required_headers: { Authorization: "Bearer secret" },
      }),
      { now: new Date("2026-12-14T05:00:00.000Z"), allowedStorageHosts: ["storage.example"] },
    )).rejects.toMatchObject({ code: "SIGNED_URL_HEADERS_INVALID" });
    await expect(resolveSnapshotShard(
      authenticated, resolverContext(), payloadRef,
      async () => ({
        url: "https://storage.example/object",
        url_expires_at: "2026-12-14T05:02:00.000Z",
        required_headers: { "x-test": "ok\r\nAuthorization: injected" },
      }),
      { now: new Date("2026-12-14T05:00:00.000Z"), allowedStorageHosts: ["storage.example"] },
    )).rejects.toMatchObject({ code: "SIGNED_URL_HEADERS_INVALID" });
  });

  it("rejects prototype and case-insensitive duplicate storage headers", async () => {
    await expect(resolveSnapshotShard(
      authenticated, resolverContext(), payloadRef,
      async () => ({
        url: "https://storage.example/object",
        url_expires_at: "2026-12-14T05:02:00.000Z",
        required_headers: JSON.parse('{"__proto__":"pollute"}'),
      }),
      { now: new Date("2026-12-14T05:00:00.000Z"), allowedStorageHosts: ["storage.example"] },
    )).rejects.toMatchObject({ code: "SIGNED_URL_HEADERS_INVALID" });

    const duplicateHeaders: Record<string, string> = {
      "X-Object-Key": "first",
      "x-object-key": "second",
    };
    await expect(resolveSnapshotShard(
      authenticated, resolverContext(), payloadRef,
      async () => ({
        url: "https://storage.example/object",
        url_expires_at: "2026-12-14T05:02:00.000Z",
        required_headers: duplicateHeaders,
      }),
      { now: new Date("2026-12-14T05:00:00.000Z"), allowedStorageHosts: ["storage.example"] },
    )).rejects.toMatchObject({ code: "SIGNED_URL_HEADERS_INVALID" });
  });

  it("rejects a signed URL that exceeds the requested TTL", async () => {
    await expect(resolveSnapshotShard(
      authenticated, resolverContext(), payloadRef,
      async () => ({
        url: "https://storage.example/object",
        url_expires_at: "2026-12-14T05:20:00.000Z",
        required_headers: {},
      }),
      { now: new Date("2026-12-14T05:00:00.000Z"), allowedStorageHosts: ["storage.example"], expiresInSeconds: 120 },
    )).rejects.toMatchObject({ code: "SIGNED_URL_INVALID" });
  });

  it("rejects unbounded global lookup results and inconsistent parent index rows", async () => {
    const signer = vi.fn();
    await expect(resolveSnapshotShard(
      authenticated,
      resolverContext(readySnapshot, [shard], [shard, shard, shard]),
      payloadRef,
      signer,
    )).rejects.toMatchObject({ code: "SNAPSHOT_RESOLVER_INDEX_INVALID", status: 503 });

    const wrongGlobalLookupRow = { ...shard, payload_ref: "pr1_BBBBBBBBBBBBBBBBBBBBBB" };
    await expect(resolveSnapshotShard(
      authenticated,
      resolverContext(readySnapshot, [shard], [wrongGlobalLookupRow]),
      payloadRef,
      signer,
    )).rejects.toMatchObject({ code: "SNAPSHOT_RESOLVER_INDEX_INVALID", status: 503 });

    const differentParentRow = { ...shard, object_key: "private/other-object.zip" };
    await expect(resolveSnapshotShard(
      authenticated,
      resolverContext(readySnapshot, [differentParentRow], [shard]),
      payloadRef,
      signer,
    )).rejects.toMatchObject({ code: "SNAPSHOT_SHARD_INDEX_MISMATCH", status: 503 });
    expect(signer).not.toHaveBeenCalled();
  });

  it("rejects missing private object locator and unavailable signer", async () => {
    await expect(resolveSnapshotShard(
      authenticated, resolverContext(readySnapshot, [{ ...shard, object_key: undefined }], [{ ...shard, object_key: undefined }]), payloadRef,
      async () => ({ url: "https://storage.example/object", url_expires_at: "2026-12-14T05:02:00Z", required_headers: {} }),
    )).rejects.toMatchObject({ code: "SHARD_STORAGE_REFERENCE_MISSING", status: 503 });
    await expect(resolveSnapshotShard(
      authenticated, resolverContext(), payloadRef,
      undefined as never,
    )).rejects.toMatchObject({ code: "STORAGE_SIGNER_UNAVAILABLE", status: 503 });
  });
});
