import { compareCanonicalClientVersions } from "../protocol/version";
import {
  buildSnapshotWireArtifact,
  SnapshotRegistryWireError,
  type SnapshotRegistryReadRow,
  type SnapshotShardReadRow,
} from "./registry-wire-adapter";
import { assertSnapshotPayloadRef } from "./payload-ref";

export type SnapshotResolverAuthContext = {
  /** Must be set only after the upstream License-Key session verifier succeeds. */
  authenticated: boolean;
  client_version: string;
};

export type SnapshotSignedObject = {
  url: string;
  url_expires_at: string;
  required_headers: Record<string, string>;
};

export type SnapshotObjectSigner = (
  objectKey: string,
  expiresInSeconds: number,
) => Promise<SnapshotSignedObject>;

export class SnapshotResolverError extends Error {
  readonly code: string;
  readonly status: number;
  readonly retryable: boolean;
  constructor(code: string, status: number, message: string, retryable = false) {
    super(message);
    this.name = "SnapshotResolverError";
    this.code = code;
    this.status = status;
    this.retryable = retryable;
  }
}

const SHA256 = /^[0-9a-f]{64}$/;
const HEADER_NAME = /^[!#$%&'*+.^_`|~0-9A-Za-z-]+$/;
const RESERVED_STORAGE_HEADERS = new Set([
  "authorization",
  "proxy-authorization",
  "cookie",
  "set-cookie",
  "host",
  "connection",
  "transfer-encoding",
  "content-length",
  "keep-alive",
  "proxy-connection",
  "te",
  "trailer",
  "upgrade",
  "__proto__",
  "prototype",
  "constructor",
]);

function validateStorageUrl(
  value: string,
  allowedHosts: readonly string[],
): string {
  let url: URL;
  try {
    url = new URL(value);
  } catch {
    throw new SnapshotResolverError("SIGNED_URL_INVALID", 503, "Storage signer returned an invalid URL.", true);
  }
  const allowed = new Set(allowedHosts.map((host) => host.toLowerCase().replace(/\.$/, "")));
  if (
    url.protocol !== "https:" ||
    url.username !== "" ||
    url.password !== "" ||
    url.hash !== "" ||
    !allowed.has(url.hostname.toLowerCase().replace(/\.$/, "")) ||
    (url.port !== "" && url.port !== "443")
  ) {
    throw new SnapshotResolverError("STORAGE_HOST_NOT_ALLOWED", 503, "Storage URL must use HTTPS on an exact allow-listed host.", true);
  }
  return url.toString();
}

function validateRequiredHeaders(
  value: Record<string, string>,
): Record<string, string> {
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw new SnapshotResolverError("SIGNED_URL_HEADERS_INVALID", 503, "Storage signer returned invalid required headers.", true);
  }
  const entries = Object.entries(value);
  if (entries.length > 32) {
    throw new SnapshotResolverError("SIGNED_URL_HEADERS_INVALID", 503, "Storage signer returned too many required headers.", true);
  }
  const validated = Object.create(null) as Record<string, string>;
  for (const [name, rawValue] of entries) {
    const normalizedName = name.toLowerCase();
    if (
      !HEADER_NAME.test(name) ||
      RESERVED_STORAGE_HEADERS.has(normalizedName) ||
      typeof rawValue !== "string" ||
      rawValue.length > 8192 ||
      /[\r\n]/.test(rawValue)
    ) {
      throw new SnapshotResolverError("SIGNED_URL_HEADERS_INVALID", 503, "Storage signer returned an unsafe required header.", true);
    }
    if (Object.prototype.hasOwnProperty.call(validated, normalizedName)) {
      throw new SnapshotResolverError("SIGNED_URL_HEADERS_INVALID", 503, "Storage signer returned duplicate required headers.", true);
    }
    validated[normalizedName] = rawValue;
  }
  return validated;
}

function requireAuthorized(context: SnapshotResolverAuthContext): void {
  if (!context || context.authenticated !== true) {
    throw new SnapshotResolverError("UNAUTHORIZED", 401, "An authenticated catalogue session is required.");
  }
  try {
    compareCanonicalClientVersions(context.client_version, context.client_version);
  } catch {
    throw new SnapshotResolverError("CLIENT_VERSION_INVALID", 400, "Client version is not canonical.");
  }
}

function requireClientVersion(
  clientVersion: string,
  minimumClientVersion: string,
): void {
  let comparison: -1 | 0 | 1;
  try {
    comparison = compareCanonicalClientVersions(clientVersion, minimumClientVersion);
  } catch {
    throw new SnapshotResolverError("CLIENT_VERSION_INVALID", 400, "Client version is not canonical.");
  }
  if (comparison < 0) {
    throw new SnapshotResolverError(
      "CLIENT_VERSION_UNSUPPORTED",
      426,
      "This snapshot requires a newer catalogue client.",
    );
  }
}

function base64(bytes: Uint8Array): string {
  let binary = "";
  for (let offset = 0; offset < bytes.length; offset += 0x8000) {
    binary += String.fromCharCode(...bytes.subarray(offset, offset + 0x8000));
  }
  return btoa(binary);
}

/**
 * Pure route-service candidate. Authentication and registry rows are supplied
 * by the eventual Worker handler; this module does not query D1, sign R2 URLs,
 * construct envelopes, or register a route.
 */
export async function resolveLatestSnapshotManifest(
  context: SnapshotResolverAuthContext,
  snapshot: SnapshotRegistryReadRow | null,
  shards: readonly SnapshotShardReadRow[],
): Promise<{ manifest_bytes_base64: string; manifest_sha256: string }> {
  requireAuthorized(context);
  if (!snapshot || snapshot.snapshot_state !== "READY") {
    throw new SnapshotResolverError("SNAPSHOT_NOT_FOUND", 404, "No READY customer snapshot is available.");
  }
  requireClientVersion(context.client_version, snapshot.minimum_client_version);

  try {
    const artifact = await buildSnapshotWireArtifact(snapshot, shards);
    return {
      manifest_bytes_base64: base64(artifact.manifest_bytes),
      manifest_sha256: artifact.manifest_sha256,
    };
  } catch (error) {
    if (error instanceof SnapshotRegistryWireError) {
      throw new SnapshotResolverError(error.code, 503, error.message, true);
    }
    throw error;
  }
}

export type SnapshotShardResolverReadContext = {
  /** Exactly one parent snapshot row loaded by the matched shard's snapshot_id. */
  snapshot: SnapshotRegistryReadRow | null;
  /** All shard descriptors for that one snapshot only; bounded by the wire contract. */
  parentShards: readonly SnapshotShardReadRow[];
  /** Global exact payload_ref lookup with SQL LIMIT 2; >1 means a uniqueness violation. */
  payloadRefMatches: readonly SnapshotShardReadRow[];
};

function sameShardDescriptor(
  left: SnapshotShardReadRow,
  right: SnapshotShardReadRow,
): boolean {
  return left.snapshot_id === right.snapshot_id &&
    left.shard_number === right.shard_number &&
    left.sha256 === right.sha256 &&
    left.size_bytes === right.size_bytes &&
    left.row_count === right.row_count &&
    left.payload_ref === right.payload_ref &&
    left.object_key === right.object_key;
}

export async function resolveSnapshotShard(
  context: SnapshotResolverAuthContext,
  registry: SnapshotShardResolverReadContext,
  payloadRef: string,
  signer: SnapshotObjectSigner,
  options: { expiresInSeconds?: number; now?: Date; allowedStorageHosts?: readonly string[] } = {},
): Promise<{
  url: string;
  url_expires_at: string;
  sha256: string;
  size_bytes: number;
  required_headers: Record<string, string>;
}> {
  requireAuthorized(context);
  const expiresInSeconds = options.expiresInSeconds ?? 120;
  const now = options.now ?? new Date();
  try {
    assertSnapshotPayloadRef(payloadRef);
  } catch {
    throw new SnapshotResolverError("PAYLOAD_REF_INVALID", 400, "Opaque payload_ref is invalid.");
  }
  if (!Number.isSafeInteger(expiresInSeconds) || expiresInSeconds < 30 || expiresInSeconds > 900) {
    throw new SnapshotResolverError("URL_TTL_INVALID", 500, "Snapshot object URL TTL is outside the allowed range.");
  }
  if (!registry || !Array.isArray(registry.payloadRefMatches) ||
      !Array.isArray(registry.parentShards) || registry.payloadRefMatches.length > 2 ||
      registry.parentShards.length > 2048 ||
      registry.payloadRefMatches.some((row) =>
        !row || typeof row !== "object" || row.payload_ref !== payloadRef
      )) {
    throw new SnapshotResolverError("SNAPSHOT_RESOLVER_INDEX_INVALID", 503, "Snapshot resolver index is incomplete, inconsistent or unbounded.", true);
  }

  // The repository must perform an indexed global lookup (WHERE payload_ref = ? LIMIT 2).
  // It must not fetch every shard row in the catalogue into Worker memory.
  const matchingShards = registry.payloadRefMatches;
  if (matchingShards.length === 0) {
    throw new SnapshotResolverError("SHARD_NOT_FOUND", 404, "Snapshot shard reference was not found.");
  }
  if (matchingShards.length !== 1) {
    throw new SnapshotResolverError("PAYLOAD_REF_AMBIGUOUS", 503, "Opaque payload_ref is not unique in the registry.", true);
  }

  const indexedShard = matchingShards[0];
  const snapshot = registry.snapshot;
  if (!snapshot || snapshot.snapshot_id !== indexedShard.snapshot_id ||
      snapshot.snapshot_state !== "READY") {
    throw new SnapshotResolverError("SNAPSHOT_NOT_READY", 404, "The shard does not belong to a READY snapshot.");
  }
  requireClientVersion(context.client_version, snapshot.minimum_client_version);

  // Load only the matched parent snapshot's complete (bounded) shard set and
  // make sure the global index row agrees byte-for-byte on identity fields.
  const parentMatches = registry.parentShards.filter((row) => row.payload_ref === payloadRef);
  if (parentMatches.length !== 1 || !sameShardDescriptor(parentMatches[0], indexedShard)) {
    throw new SnapshotResolverError("SNAPSHOT_SHARD_INDEX_MISMATCH", 503, "The shard lookup and parent snapshot registry disagree.", true);
  }
  const shard = parentMatches[0];
  try {
    await buildSnapshotWireArtifact(snapshot, registry.parentShards);
  } catch (error) {
    if (error instanceof SnapshotRegistryWireError) {
      throw new SnapshotResolverError(error.code, 503, error.message, true);
    }
    throw error;
  }
  if (!SHA256.test(shard.sha256) || !Number.isSafeInteger(shard.size_bytes) || shard.size_bytes <= 0) {
    throw new SnapshotResolverError("SHARD_METADATA_INVALID", 503, "Shard integrity metadata is invalid.", true);
  }
  if (!shard.object_key) {
    throw new SnapshotResolverError("SHARD_STORAGE_REFERENCE_MISSING", 503, "Private shard storage reference is unavailable.", true);
  }
  if (typeof signer !== "function") {
    throw new SnapshotResolverError("STORAGE_SIGNER_UNAVAILABLE", 503, "Snapshot storage signer is unavailable.", true);
  }
  if (!Array.isArray(options.allowedStorageHosts) || options.allowedStorageHosts.length === 0) {
    throw new SnapshotResolverError("STORAGE_ALLOWLIST_MISSING", 503, "An exact storage hostname allow-list is required.", true);
  }

  const signed = await signer(shard.object_key, expiresInSeconds);
  const expiresAt = new Date(signed.url_expires_at);
  const latestAllowedExpiry = now.getTime() + (expiresInSeconds + 30) * 1000;
  if (
    !Number.isFinite(expiresAt.getTime()) ||
    expiresAt.getTime() <= now.getTime() ||
    expiresAt.getTime() > latestAllowedExpiry
  ) {
    throw new SnapshotResolverError("SIGNED_URL_INVALID", 503, "Storage signer returned an invalid, expired or overlong URL.", true);
  }
  const url = validateStorageUrl(signed.url, options.allowedStorageHosts);
  const requiredHeaders = validateRequiredHeaders(signed.required_headers);

  // The API bearer/session token and the private object key are never returned.
  return {
    url,
    url_expires_at: expiresAt.toISOString(),
    sha256: shard.sha256,
    size_bytes: shard.size_bytes,
    required_headers: requiredHeaders,
  };
}
