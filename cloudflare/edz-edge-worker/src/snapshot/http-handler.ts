import { isSnapshotPayloadRef } from "./payload-ref";
import { compareCanonicalClientVersions } from "../protocol/version";
import {
  resolveLatestSnapshotManifest,
  resolveSnapshotShard,
  SnapshotResolverError,
  type SnapshotObjectSigner,
} from "./resolver";
import type {
  SnapshotRegistryReadRow,
  SnapshotShardReadRow,
} from "./registry-wire-adapter";

const API_VERSION = 1;
const LATEST_PATH = "/api/v1/catalog/snapshot/latest";
const SHARD_PREFIX = "/api/v1/catalog/snapshot/shards/";
const MAX_PARENT_SHARDS = 2048;
const MAX_BEARER_LENGTH = 4096;

export type SnapshotHttpRepository = {
  /** Must return at most one latest READY snapshot row, or null. */
  findLatestReadySnapshot(): Promise<SnapshotRegistryReadRow | null>;
  /** Fetch only the requested snapshot's shard rows, ordered by shard_number. */
  listSnapshotShards(snapshotId: string, limit: number): Promise<readonly SnapshotShardReadRow[]>;
  /** Indexed global payload_ref lookup; return at most limit rows. */
  findShardsByPayloadRef(payloadRef: string, limit: 2): Promise<readonly SnapshotShardReadRow[]>;
  /** Return one snapshot by primary key, or null. */
  findSnapshotById(snapshotId: string): Promise<SnapshotRegistryReadRow | null>;
};

export type SnapshotHttpDependencies = {
  repository: SnapshotHttpRepository;
  /** Inject the real License-Key session verifier only after its contract is approved. */
  verifySession: (bearerToken: string) => Promise<boolean>;
  signer: SnapshotObjectSigner;
  allowedStorageHosts: readonly string[];
  signedUrlTtlSeconds?: number;
  now?: () => Date;
  requestId?: () => string;
};

type ApiError = {
  code: string;
  message: string;
  retryable: boolean;
  details: null;
};

function responseHeaders(requestId: string): Headers {
  return new Headers({
    "content-type": "application/json; charset=utf-8",
    "cache-control": "no-store",
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
    "x-request-id": requestId,
  });
}

function envelope(
  status: number,
  requestId: string,
  data: unknown,
  error: ApiError | null,
): Response {
  return new Response(
    JSON.stringify({ api_version: API_VERSION, request_id: requestId, data, error }),
    { status, headers: responseHeaders(requestId) },
  );
}

function errorResponse(
  status: number,
  requestId: string,
  code: string,
  message: string,
  retryable = false,
): Response {
  return envelope(status, requestId, null, { code, message, retryable, details: null });
}

function getBearerToken(request: Request): string | null {
  const value = request.headers.get("authorization");
  if (!value || value.length > MAX_BEARER_LENGTH + 7) return null;
  const match = /^Bearer ([^\s]+)$/.exec(value);
  return match && match[1].length <= MAX_BEARER_LENGTH ? match[1] : null;
}

function getClientVersion(request: Request): string | null {
  const value = request.headers.get("x-oumijia-catalog-client-version");
  if (!value || value.length > 64) return null;
  try {
    compareCanonicalClientVersions(value, value);
    return value;
  } catch {
    return null;
  }
}

function parseShardRef(pathname: string): string | null {
  if (!pathname.startsWith(SHARD_PREFIX)) return null;
  const encoded = pathname.slice(SHARD_PREFIX.length);
  if (!encoded || encoded.includes("/")) return null;
  let value: string;
  try {
    value = decodeURIComponent(encoded);
  } catch {
    return null;
  }
  return isSnapshotPayloadRef(value) ? value : null;
}

/**
 * Candidate HTTP handler for the two customer snapshot GET routes.
 *
 * It is intentionally not imported by src/index.ts. A production route must
 * separately approve and provide the actual License-Key session verifier,
 * D1 repository queries, R2 signer and allow-listed storage host configuration.
 */
export async function handleSnapshotHttpRequest(
  request: Request,
  dependencies: SnapshotHttpDependencies,
): Promise<Response> {
  const requestId = (dependencies.requestId ?? (() => crypto.randomUUID()))();
  const url = new URL(request.url);
  const pathname = url.pathname.replace(/\/+$/, "") || "/";

  if (request.method !== "GET") {
    return errorResponse(405, requestId, "METHOD_NOT_ALLOWED", "Snapshot endpoints support GET only.");
  }

  const isLatest = pathname === LATEST_PATH;
  const payloadRef = parseShardRef(pathname);
  if (!isLatest && payloadRef === null) {
    return errorResponse(404, requestId, "NOT_FOUND", "Snapshot route not found.");
  }

  const token = getBearerToken(request);
  if (!token) {
    return errorResponse(401, requestId, "UNAUTHORIZED", "An authenticated catalogue session is required.");
  }
  const version = getClientVersion(request);
  if (!version) {
    return errorResponse(400, requestId, "CLIENT_VERSION_INVALID", "A canonical catalogue client version is required.");
  }

  let authenticated = false;
  try {
    authenticated = await dependencies.verifySession(token);
  } catch {
    authenticated = false;
  }
  if (!authenticated) {
    return errorResponse(401, requestId, "UNAUTHORIZED", "The catalogue session is invalid or expired.");
  }

  const authContext = { authenticated: true, client_version: version };

  try {
    if (isLatest) {
      const snapshot = await dependencies.repository.findLatestReadySnapshot();
      if (!snapshot || snapshot.snapshot_state !== "READY") {
        return errorResponse(404, requestId, "SNAPSHOT_NOT_FOUND", "No READY customer snapshot is available.");
      }
      const shards = await dependencies.repository.listSnapshotShards(snapshot.snapshot_id, MAX_PARENT_SHARDS + 1);
      if (shards.length > MAX_PARENT_SHARDS) {
        return errorResponse(503, requestId, "SNAPSHOT_TOO_LARGE", "Snapshot shard count exceeds the supported resolver bound.", true);
      }
      const data = await resolveLatestSnapshotManifest(authContext, snapshot, shards);
      return envelope(200, requestId, data, null);
    }

    const matches = await dependencies.repository.findShardsByPayloadRef(payloadRef!, 2);
    if (matches.length > 2 || matches.some((row) => row.payload_ref !== payloadRef)) {
      return errorResponse(503, requestId, "SNAPSHOT_RESOLVER_INDEX_INVALID", "Snapshot shard index is inconsistent.", true);
    }
    const indexedShard = matches[0];
    if (!indexedShard) {
      return errorResponse(404, requestId, "SHARD_NOT_FOUND", "Snapshot shard reference was not found.");
    }
    const snapshot = await dependencies.repository.findSnapshotById(indexedShard.snapshot_id);
    const parentShards = snapshot
      ? await dependencies.repository.listSnapshotShards(snapshot.snapshot_id, MAX_PARENT_SHARDS + 1)
      : [];
    if (parentShards.length > MAX_PARENT_SHARDS) {
      return errorResponse(503, requestId, "SNAPSHOT_TOO_LARGE", "Snapshot shard count exceeds the supported resolver bound.", true);
    }

    const data = await resolveSnapshotShard(
      authContext,
      { snapshot, parentShards, payloadRefMatches: matches },
      payloadRef!,
      dependencies.signer,
      {
        expiresInSeconds: dependencies.signedUrlTtlSeconds ?? 120,
        now: dependencies.now?.() ?? new Date(),
        allowedStorageHosts: dependencies.allowedStorageHosts,
      },
    );
    return envelope(200, requestId, data, null);
  } catch (error) {
    if (error instanceof SnapshotResolverError) {
      return errorResponse(error.status, requestId, error.code, error.message, error.retryable);
    }
    return errorResponse(503, requestId, "SNAPSHOT_DEPENDENCY_UNAVAILABLE", "Snapshot service is temporarily unavailable.", true);
  }
}
