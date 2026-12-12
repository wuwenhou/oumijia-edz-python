interface D1PreparedStatement {
  first<T = Record<string, unknown>>(): Promise<T | null>;
}

interface D1Database {
  prepare(query: string): D1PreparedStatement;
}

interface Env {
  APP_ENV?: string;
  ALLOWED_ORIGIN?: string;
  DB?: D1Database;
  EDZ_BUCKET?: unknown;
}

type ApiError = {
  code: string;
  message: string;
  retryable: boolean;
  details: Record<string, unknown> | null;
};

function responseHeaders(requestId: string, origin: string | null, env: Env): Headers {
  const headers = new Headers({
    "content-type": "application/json; charset=utf-8",
    "cache-control": "no-store",
    "x-content-type-options": "nosniff",
    "referrer-policy": "no-referrer",
    "x-request-id": requestId,
    vary: "Origin",
  });

  if (origin && env.ALLOWED_ORIGIN && origin === env.ALLOWED_ORIGIN) {
    headers.set("access-control-allow-origin", origin);
    headers.set("access-control-allow-methods", "GET, HEAD, OPTIONS");
    headers.set(
      "access-control-allow-headers",
      "Content-Type, X-OUMIJIA-Catalog-Client-Version, Idempotency-Key, Authorization",
    );
    headers.set("access-control-max-age", "600");
  }
  return headers;
}

function jsonResponse(
  request: Request,
  env: Env,
  status: number,
  data: unknown,
  error: ApiError | null = null,
): Response {
  const requestId = crypto.randomUUID();
  const headers = responseHeaders(requestId, request.headers.get("origin"), env);
  const body =
    request.method === "HEAD"
      ? null
      : JSON.stringify({ api_version: 1, request_id: requestId, data, error });
  return new Response(body, { status, headers });
}

function errorResponse(
  request: Request,
  env: Env,
  status: number,
  code: string,
  message: string,
  retryable = false,
  details: Record<string, unknown> | null = null,
): Response {
  return jsonResponse(request, env, status, null, {
    code,
    message,
    retryable,
    details,
  });
}

async function handleReady(request: Request, env: Env): Promise<Response> {
  if (!env.DB) {
    return errorResponse(
      request,
      env,
      503,
      "DEPENDENCY_UNAVAILABLE",
      "The catalogue database binding is not configured.",
      true,
    );
  }

  try {
    const result = await env.DB.prepare("SELECT 1 AS ok").first<{ ok: number }>();
    if (!result || result.ok !== 1) {
      throw new Error("D1 readiness query returned an unexpected result.");
    }
    return jsonResponse(request, env, 200, {
      status: "ready",
      dependencies: { d1: "ready" },
    });
  } catch {
    // Do not return SQL errors, binding details or environment data to callers.
    return errorResponse(
      request,
      env,
      503,
      "DEPENDENCY_UNAVAILABLE",
      "The catalogue database is not ready.",
      true,
    );
  }
}

function handleOptions(request: Request, env: Env): Response {
  const origin = request.headers.get("origin");
  if (!origin || !env.ALLOWED_ORIGIN || origin !== env.ALLOWED_ORIGIN) {
    return errorResponse(
      request,
      env,
      403,
      "FORBIDDEN",
      "This origin is not allowed.",
    );
  }
  return new Response(null, {
    status: 204,
    headers: responseHeaders(crypto.randomUUID(), origin, env),
  });
}

async function handleRequest(request: Request, env: Env): Promise<Response> {
  const url = new URL(request.url);
  const path = url.pathname.replace(/\/+$/, "") || "/";

  if (request.method === "OPTIONS") {
    return handleOptions(request, env);
  }

  if (request.method !== "GET" && request.method !== "HEAD") {
    return errorResponse(
      request,
      env,
      405,
      "METHOD_NOT_ALLOWED",
      "This endpoint does not support the requested method.",
    );
  }

  if (path === "/healthz") {
    return jsonResponse(request, env, 200, {
      status: "ok",
      service: "oumijia-edz-edge-api",
      environment: env.APP_ENV ?? "unknown",
    });
  }

  if (path === "/readyz") {
    return handleReady(request, env);
  }

  if (path.startsWith("/api/v1")) {
    // Explicitly fail closed until the D1/API contract implementation is ready.
    return errorResponse(
      request,
      env,
      501,
      "NOT_IMPLEMENTED",
      "The OUMIJIA catalogue API is not enabled in this build.",
    );
  }

  return errorResponse(request, env, 404, "NOT_FOUND", "Route not found.");
}

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    try {
      return await handleRequest(request, env);
    } catch {
      // Never expose SQL, binding or other internal exception details.
      return errorResponse(
        request,
        env,
        500,
        "INTERNAL",
        "An unexpected internal error occurred.",
        true,
      );
    }
  },
};
