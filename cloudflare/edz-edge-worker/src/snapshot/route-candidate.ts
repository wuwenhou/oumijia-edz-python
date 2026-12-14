import {
  resolveLatestSnapshotManifest,
  resolveSnapshotShard,
  SnapshotResolverError,
  type SnapshotObjectSigner,
  type SnapshotResolverAuthContext,
  type SnapshotShardResolverReadContext,
} from "./resolver";
import { assertSnapshotPayloadRef } from "./payload-ref";
import type {
  SnapshotRegistryReadRow,
  SnapshotShardReadRow,
} from "./registry-wire-adapter";

export interface SnapshotRegistrySourceCandidate {
  loadLatestReadySnapshot(): Promise<{
    snapshot: SnapshotRegistryReadRow | null;
    shards: readonly SnapshotShardReadRow[];
  }>;
  /**
   * Must use an indexed global lookup on payload_ref with SQL LIMIT 2, then
   * load only the single parent snapshot and its bounded shard set. Never
   * materialize the complete catalogue shard index in Worker memory.
   */
  loadShardResolverContext(payloadRef: string): Promise<SnapshotShardResolverReadContext>;
}

export interface SnapshotRouteCandidateDependencies {
  /** Must validate a real License-Key-issued session in the future Worker. */
  authenticate(
    bearerToken: string,
    clientVersion: string,
  ): Promise<SnapshotResolverAuthContext>;
  registry: SnapshotRegistrySourceCandidate;
  signer: SnapshotObjectSigner;
  allowedStorageHosts: readonly string[];
  /** Test seam; production defaults to the current wall clock. */
  now?: () => Date;
  requestId?: () => string;
}

type ApiError = {
  code: string;
  message: string;
  retryable: boolean;
  details: Record<string, unknown> | null;
};

function response(
  requestId: string,
  status: number,
  data: unknown,
  error: ApiError | null,
): Response {
  return new Response(JSON.stringify({
    api_version: 1,
    request_id: requestId,
    data,
    error,
  }), {
    status,
    headers: {
      "content-type": "application/json; charset=utf-8",
      "cache-control": "no-store",
      "x-content-type-options": "nosniff",
      "referrer-policy": "no-referrer",
      "x-request-id": requestId,
    },
  });
}

function apiError(
  requestId: string,
  status: number,
  code: string,
  message: string,
  retryable = false,
): Response {
  return response(requestId, status, null, {
    code,
    message,
    retryable,
    details: null,
  });
}

function readBearer(request: Request): string {
  const header = request.headers.get("authorization") ?? "";
  const match = /^Bearer ([^\s]{16,4096})$/.exec(header);
  if (!match) {
    throw new SnapshotResolverError("UNAUTHORIZED", 401, "An authenticated catalogue session is required.");
  }
  return match[1];
}

function readClientVersion(request: Request): string {
  const value = request.headers.get("X-OUMIJIA-Catalog-Client-Version");
  if (!value || value.length > 64) {
    throw new SnapshotResolverError("CLIENT_VERSION_INVALID", 400, "A canonical catalogue client version header is required.");
  }
  return value;
}

/**
 * HTTP adapter candidate for the Windows HttpSnapshotTransport contract.
 *
 * It is deliberately not imported by src/index.ts. Authentication, registry
 * access and R2 URL signing are injected so tests can exercise the exact v1
 * envelope without configuring real License Server, D1, R2 or Worker secrets.
 */
export function createSnapshotRouteCandidate(
  dependencies: SnapshotRouteCandidateDependencies,
): (request: Request) => Promise<Response | null> {
  const requestIdFactory = dependencies.requestId ?? (() => crypto.randomUUID());

  return async (request: Request): Promise<Response | null> => {
    const url = new URL(request.url);
    const path = url.pathname.replace(/\/+$/, "") || "/";
    const latestPath = "/api/v1/catalog/snapshot/latest";
    const shardPrefix = "/api/v1/catalog/snapshot/shards/";

    const isLatest = path === latestPath;
    const isShard = path.startsWith(shardPrefix);
    if (!isLatest && !isShard) return null;

    const requestId = requestIdFactory();
    if (request.method !== "GET") {
      return apiError(requestId, 405, "METHOD_NOT_ALLOWED", "Snapshot routes support GET only.");
    }

    let authContext: SnapshotResolverAuthContext;
    try {
      const bearerToken = readBearer(request);
      const clientVersion = readClientVersion(request);
      authContext = await dependencies.authenticate(bearerToken, clientVersion);
    } catch (error) {
      if (error instanceof SnapshotResolverError) {
        return apiError(requestId, error.status, error.code, error.message, error.retryable);
      }
      return apiError(requestId, 401, "UNAUTHORIZED", "The catalogue session could not be authenticated.");
    }

    try {
      if (isLatest) {
        const source = await dependencies.registry.loadLatestReadySnapshot();
        const data = await resolveLatestSnapshotManifest(
          authContext,
          source.snapshot,
          source.shards,
        );
        return response(requestId, 200, data, null);
      }

      let payloadRef: string;
      try {
        payloadRef = decodeURIComponent(path.slice(shardPrefix.length));
      } catch {
        return apiError(requestId, 400, "PAYLOAD_REF_INVALID", "Opaque payload_ref path segment is invalid.");
      }
      if (!payloadRef || payloadRef.includes("/")) {
        return apiError(requestId, 400, "PAYLOAD_REF_INVALID", "Opaque payload_ref path segment is invalid.");
      }
      try {
        assertSnapshotPayloadRef(payloadRef);
      } catch {
        return apiError(requestId, 400, "PAYLOAD_REF_INVALID", "Opaque payload_ref does not match the versioned pr1_ contract.");
      }

      const source = await dependencies.registry.loadShardResolverContext(payloadRef);
      const data = await resolveSnapshotShard(
        authContext,
        source,
        payloadRef,
        dependencies.signer,
        { allowedStorageHosts: dependencies.allowedStorageHosts, now: dependencies.now?.() },
      );
      return response(requestId, 200, data, null);
    } catch (error) {
      if (error instanceof SnapshotResolverError) {
        return apiError(requestId, error.status, error.code, error.message, error.retryable);
      }
      return apiError(requestId, 503, "SNAPSHOT_DEPENDENCY_UNAVAILABLE", "Snapshot data or storage signing is unavailable.", true);
    }
  };
}
