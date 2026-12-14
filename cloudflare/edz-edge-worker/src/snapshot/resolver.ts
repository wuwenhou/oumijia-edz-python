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
  options: { expiresInSeconds?: number; now?: Date } = {},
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

  const shard = shards.find((row) => row.payload_ref === payloadRef);
  if (!shard) {
    throw new SnapshotResolverError("SHARD_NOT_FOUND", 404, "Snapshot shard reference was not found.");
  }
  const snapshot = snapshots.find((row) => row.snapshot_id === shard.snapshot_id);
  if (!snapshot || snapshot.snapshot_state !== "READY") {
    throw new SnapshotResolverError("SNAPSHOT_NOT_READY", 404, "The shard does not belong to a READY snapshot.");
  }
  requireClientVersion(context.client_version, snapshot.minimum_client_version);
  if (!shard.object_key) {
    throw new SnapshotResolverError("SHARD_STORAGE_REFERENCE_MISSING", 503, "Private shard storage reference is unavailable.", true);
  }
  if (typeof signer !== "function") {
    throw new SnapshotResolverError("STORAGE_SIGNER_UNAVAILABLE", 503, "Snapshot storage signer is unavailable.", true);
  }

  const signed = await signer(shard.object_key, expiresInSeconds);
  const expiresAt = new Date(signed.url_expires_at);
  if (!signed.url || !Number.isFinite(expiresAt.getTime()) || expiresAt.getTime() <= now.getTime()) {
    throw new SnapshotResolverError("SIGNED_URL_INVALID", 503, "Storage signer returned an invalid or expired URL.", true);
  }
  if (!signed.required_headers || typeof signed.required_headers !== "object" ||
      Array.isArray(signed.required_headers)) {
    throw new SnapshotResolverError("SIGNED_URL_HEADERS_INVALID", 503, "Storage signer returned invalid required headers.", true);
  }

  // The API bearer/session token and the private object key are never returned.
  return {
    url: signed.url,
    url_expires_at: expiresAt.toISOString(),
    sha256: shard.sha256,
    size_bytes: shard.size_bytes,
    required_headers: signed.required_headers,
  };
}
