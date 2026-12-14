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

export async function resolveSnapshotShard(
  context: SnapshotResolverAuthContext,
  snapshots: readonly SnapshotRegistryReadRow[],
  shards: readonly SnapshotShardReadRow[],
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

  const matchingShards = shards.filter((row) => row.payload_ref === payloadRef);
  if (matchingShards.length === 0) {
    throw new SnapshotResolverError("SHARD_NOT_FOUND", 404, "Snapshot shard reference was not found.");
  }
  if (matchingShards.length !== 1) {
    throw new SnapshotResolverError("PAYLOAD_REF_AMBIGUOUS", 503, "Opaque payload_ref is not unique in the registry.", true);
  }
  const shard = matchingShards[0];
  const matchingSnapshots = snapshots.filter((row) => row.snapshot_id === shard.snapshot_id);
  if (matchingSnapshots.length > 1) {
    throw new SnapshotResolverError("SNAPSHOT_REGISTRY_AMBIGUOUS", 503, "Snapshot registry contains duplicate snapshot IDs.", true);
  }
  const snapshot = matchingSnapshots[0];
  if (!snapshot || snapshot.snapshot_state !== "READY") {
    throw new SnapshotResolverError("SNAPSHOT_NOT_READY", 404, "The shard does not belong to a READY snapshot.");
  }
  requireClientVersion(context.client_version, snapshot.minimum_client_version);

  // Validate the complete parent snapshot and reject reference collisions
  // across snapshots before asking the storage signer for any URL.
  const parentShards = shards.filter((row) => row.snapshot_id === snapshot.snapshot_id);
  try {
    await buildSnapshotWireArtifact(snapshot, parentShards);
  } catch (error) {
    if (error instanceof SnapshotRegistryWireError) {
      throw new SnapshotResolverError(error.code, 503, error.message, true);
    }
    throw error;
  }
  if (shards.some((row) => row.snapshot_id !== snapshot.snapshot_id && row.payload_ref === payloadRef)) {
    throw new SnapshotResolverError("PAYLOAD_REF_AMBIGUOUS", 503, "Opaque payload_ref collides with another snapshot.", true);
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
