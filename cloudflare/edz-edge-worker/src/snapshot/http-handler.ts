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
import type { SnapshotShardResolverReadContext } from "./resolver";
import { assertSnapshotPayloadRef } from "./payload-ref";

export type LatestSnapshotReadModel = {
  snapshot: SnapshotRegistryReadRow | null;
  shards: readonly SnapshotShardReadRow[];
};

export type SnapshotHttpDependencies = {
  /** Validates the bearer token against the License-Key-backed session store. */
  authenticateSession: (sessionToken: string) => Promise<boolean>;
  /** Returns the newest immutable READY snapshot candidate and all of its bounded shard rows. */
  loadLatestSnapshot: () => Promise<LatestSnapshotReadModel | null>;
  /** Must perform an indexed global payload_ref lookup (LIMIT 2), then fetch only that parent's bounded shard rows. */
  lookupPayloadRef: (payloadRef: string) => Promise<SnapshotShardResolverReadContext>;
  /** Injected R2 signer; the handler never implements signing itself. */
  signObject: SnapshotObjectSigner;
  /** Exact storage hostname allow-list, with no wildcard support. */
  allowedStorageHosts: readonly string[];
  requestId?: () => string;
  now?: () => Date;
};

type ApiError = {
  code: string;
  message: string;
  retryable: boolean;
  details: Record<string, unknown> | null;
};

function jsonResponse(
  status: number,
  requestId: string,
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

function errorResponse(
  status: number,
  requestId: string,
  code: string,
  message: string,
  retryable = false,
): Response {
  return jsonResponse(status, requestId, null, {
    code,
    message,
    retryable,
    details: null,
  });
}

function requestIdFrom(deps: SnapshotHttpDependencies): string {
  const value = deps.requestId ? deps.requestId() : crypto.randomUUID();
  return typeof value === "string" && value.length > 0 && value.length <= 128
    ? value
    : crypto.randomUUID();
}

function readBearerToken(request: Request): string | null {
  const value = request.headers.get("authorization");
  if (!value || !value.startsWith("Bearer ")) return null;
  const token = value.slice("Bearer ".length);
  if (!token || token.length > 8192 || /[\r\n]/.test(token)) return null;
  return token;
}

function snapshotPath(url: URL): { kind: "latest" } | { kind: "shard"; payloadRef: string } | null {
  if (url.pathname === "/api/v1/catalog/snapshot/latest") return { kind: "latest" };
  const prefix = "/api/v1/catalog/snapshot/shards/";
  if (!url.pathname.startsWith(prefix)) return null;
  const raw = url.pathname.slice(prefix.length);
  if (!raw || raw.includes("/")) return null;
  let payloadRef: string;
  try {
    payloadRef = decodeURIComponent(raw);
  } catch {
    return null;
  }
  return { kind: "shard", payloadRef };
}

/**
 * HTTP adapter candidate for the Windows HttpSnapshotTransport contract.
 *
 * This module is intentionally not imported by src/index.ts. Its data/auth/
 * signing operations are supplied as dependencies so tests can verify the
 * complete envelope and resolver behavior without enabling a customer route,
 * connecting to D1/R2, or provisioning a License Server secret.
 */
export async function handleSnapshotHttpRequest(
  request: Request,
  deps: SnapshotHttpDependencies,
): Promise<Response> {
  const requestId = requestIdFrom(deps);
  if (request.method !== "GET") {
    return errorResponse(405, requestId, "METHOD_NOT_ALLOWED", "Snapshot endpoints support GET only.");
  }
  const route = snapshotPath(new URL(request.url));
  if (!route) {
    return errorResponse(404, requestId, "NOT_FOUND", "Snapshot route was not found.");
  }

  const token = readBearerToken(request);
  if (!token) {
    return errorResponse(401, requestId, "UNAUTHORIZED", "A bearer session token is required.");
  }
  const clientVersion = request.headers.get("x-oumijia-catalog-client-version") ?? "";
  if (!clientVersion) {
    return errorResponse(400, requestId, "CLIENT_VERSION_REQUIRED", "The catalogue client version header is required.");
  }

  let authenticated = false;
  try {
    authenticated = await deps.authenticateSession(token);
  } catch {
    return errorResponse(503, requestId, "SESSION_AUTH_UNAVAILABLE", "The customer session verifier is unavailable.", true);
  }
  if (!authenticated) {
    return errorResponse(401, requestId, "UNAUTHORIZED", "The bearer session token is not valid.");
  }

  const authContext = { authenticated: true, client_version: clientVersion };
  try {
    if (route.kind === "latest") {
      const latest = await deps.loadLatestSnapshot();
      if (!latest) {
        throw new SnapshotResolverError("SNAPSHOT_NOT_FOUND", 404, "No READY customer snapshot is available.");
      }
      const data = await resolveLatestSnapshotManifest(
        authContext,
        latest.snapshot,
        latest.shards,
      );
      return jsonResponse(200, requestId, data, null);
    }

    try {
      assertSnapshotPayloadRef(route.payloadRef);
    } catch {
      throw new SnapshotResolverError("PAYLOAD_REF_INVALID", 400, "Opaque payload_ref is invalid.");
    }
    const registry = await deps.lookupPayloadRef(route.payloadRef);
    const data = await resolveSnapshotShard(
      authContext,
      registry,
      route.payloadRef,
      deps.signObject,
      {
        allowedStorageHosts: deps.allowedStorageHosts,
        now: deps.now ? deps.now() : new Date(),
      },
    );
    return jsonResponse(200, requestId, data, null);
  } catch (error) {
    if (error instanceof SnapshotResolverError) {
      return errorResponse(
        error.status,
        requestId,
        error.code,
        error.message,
        error.retryable,
      );
    }
    return errorResponse(503, requestId, "SNAPSHOT_DEPENDENCY_UNAVAILABLE", "The snapshot service is temporarily unavailable.", true);
  }
}
