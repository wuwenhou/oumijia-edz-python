import { verifySessionToken, SessionTokenError } from "./session";
import { signInternalRequest } from "./internal-hmac";
import { compareCanonicalClientVersions, InvalidClientVersionError } from "../protocol/version";

export type CustomerActivationEnv = {
  LICENSE_SERVER_BASE_URL?: string;
  LICENSE_SERVER_HMAC_SECRET?: string;
  SESSION_SIGNING_KEYS_JSON?: string;
  SUPPORTED_CATALOG_CLIENT_VERSIONS_JSON?: string;
};

type ActivationDto = {
  license_ref: string;
  session_token: string;
  expires_at: string;
  plan: string;
};

const encoder = new TextEncoder();

async function readBoundedText(
  stream: ReadableStream<Uint8Array> | null,
  maxBytes: number,
): Promise<string> {
  if (!stream) return "";
  const reader = stream.getReader();
  const chunks: Uint8Array[] = [];
  let total = 0;
  try {
    while (true) {
      const next = await reader.read();
      if (next.done) break;
      total += next.value.byteLength;
      if (total > maxBytes) {
        await reader.cancel();
        throw Object.assign(new Error("INVALID_REQUEST"), { code: "INVALID_REQUEST", status: 413 });
      }
      chunks.push(next.value);
    }
  } finally {
    reader.releaseLock();
  }
  const bytes = new Uint8Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, offset);
    offset += chunk.byteLength;
  }
  try {
    return new TextDecoder("utf-8", { fatal: true }).decode(bytes);
  } catch {
    throw Object.assign(new Error("INVALID_REQUEST"), { code: "INVALID_REQUEST", status: 400 });
  }
}

function jsonResponse(status: number, data: unknown, code: string | null = null, retryable = false): Response {
  const id = crypto.randomUUID();
  const ok = status >= 200 && status < 300;
  return new Response(JSON.stringify({
    api_version: 1,
    request_id: id,
    data: ok ? data : null,
    error: ok ? null : { code: code ?? "INTERNAL", message: code ?? "INTERNAL", retryable, details: null },
  }), {
    status,
    headers: {
      "content-type": "application/json; charset=utf-8",
      "cache-control": "no-store",
      "x-content-type-options": "nosniff",
      "referrer-policy": "no-referrer",
      "x-request-id": id,
    },
  });
}

function parseKeyRing(raw: string | undefined): Record<string, string> {
  if (!raw || raw.length > 16384) throw new Error("SESSION_KEYS_NOT_CONFIGURED");
  let value: unknown;
  try { value = JSON.parse(raw); } catch { throw new Error("SESSION_KEYS_NOT_CONFIGURED"); }
  if (!value || typeof value !== "object" || Array.isArray(value)) throw new Error("SESSION_KEYS_NOT_CONFIGURED");
  const keys: Record<string, string> = {};
  for (const [kid, secret] of Object.entries(value as Record<string, unknown>)) {
    if (!/^[A-Za-z0-9_-]{1,64}$/.test(kid) || typeof secret !== "string" || encoder.encode(secret).length < 32) {
      throw new Error("SESSION_KEYS_NOT_CONFIGURED");
    }
    keys[kid] = secret;
  }
  return keys;
}

function parseSupportedVersions(raw: string | undefined): Set<string> {
  if (!raw || raw.length > 8192) throw new Error("CLIENT_VERSION_POLICY_NOT_CONFIGURED");
  let value: unknown;
  try { value = JSON.parse(raw); } catch { throw new Error("CLIENT_VERSION_POLICY_INVALID"); }
  if (!Array.isArray(value) || value.length < 1 || value.length > 256 ||
      value.some((item) => typeof item !== "string")) {
    throw new Error("CLIENT_VERSION_POLICY_INVALID");
  }
  const versions = new Set<string>();
  for (const version of value as string[]) {
    try { compareCanonicalClientVersions(version, version); }
    catch { throw new Error("CLIENT_VERSION_POLICY_INVALID"); }
    if (versions.has(version)) throw new Error("CLIENT_VERSION_POLICY_INVALID");
    versions.add(version);
  }
  return versions;
}

function mapActivationError(code: string): { status: number; code: string; retryable: boolean } {
  const mappings: Record<string, { status: number; code: string; retryable: boolean }> = {
    INVALID_LICENSE_KEY: { status: 403, code: "LICENSE_REQUIRED", retryable: false },
    UNKNOWN_LICENSE: { status: 403, code: "LICENSE_REQUIRED", retryable: false },
    LICENSE_EXPIRED: { status: 403, code: "LICENSE_REQUIRED", retryable: false },
    LICENSE_REVOKED: { status: 403, code: "LICENSE_REQUIRED", retryable: false },
    DEVICE_MISMATCH: { status: 403, code: "FORBIDDEN", retryable: false },
    INVALID_CLIENT_VERSION: { status: 400, code: "INVALID_CLIENT_VERSION", retryable: false },
    INVALID_DEVICE_ID: { status: 400, code: "INVALID_REQUEST", retryable: false },
    UNKNOWN_PLAN: { status: 503, code: "TEMPORARILY_UNAVAILABLE", retryable: true },
    UNAUTHORIZED: { status: 503, code: "TEMPORARILY_UNAVAILABLE", retryable: true },
    UNAUTHORIZED_STALE: { status: 503, code: "TEMPORARILY_UNAVAILABLE", retryable: true },
    UNAUTHORIZED_REPLAY: { status: 503, code: "TEMPORARILY_UNAVAILABLE", retryable: true },
  };
  return mappings[code] ?? { status: 503, code: "TEMPORARILY_UNAVAILABLE", retryable: true };
}

function parseRequest(raw: string): { license_key: string; device_id: string; client_version: string } {
  if (raw.length > 4096) throw Object.assign(new Error("INVALID_REQUEST"), { code: "INVALID_REQUEST", status: 413 });
  let value: unknown;
  try { value = JSON.parse(raw); } catch { throw Object.assign(new Error("INVALID_REQUEST"), { code: "INVALID_REQUEST", status: 400 }); }
  if (!value || typeof value !== "object" || Array.isArray(value)) {
    throw Object.assign(new Error("INVALID_REQUEST"), { code: "INVALID_REQUEST", status: 400 });
  }
  const body = value as Record<string, unknown>;
  if (Object.keys(body).length !== 3 ||
      typeof body.license_key !== "string" || body.license_key.trim().length < 8 || body.license_key.length > 200 ||
      typeof body.device_id !== "string" || body.device_id.length < 8 || body.device_id.length > 200 ||
      typeof body.client_version !== "string") {
    throw Object.assign(new Error("INVALID_REQUEST"), { code: "INVALID_REQUEST", status: 400 });
  }
  return { license_key: body.license_key, device_id: body.device_id, client_version: body.client_version };
}

export async function handleCustomerActivationRequest(
  request: Request,
  env: CustomerActivationEnv,
  fetcher: typeof fetch = fetch,
): Promise<Response> {
  if (request.method !== "POST") return jsonResponse(405, null, "METHOD_NOT_ALLOWED");
  try {
    const contentLength = request.headers.get("Content-Length");
    if (contentLength && (!/^\\d+$/.test(contentLength) || Number(contentLength) > 4096)) {
      return jsonResponse(413, null, "INVALID_REQUEST");
    }
    const input = parseRequest(await readBoundedText(request.body, 4096));
    const headerVersion = request.headers.get("X-OUMIJIA-Catalog-Client-Version") ?? "";
    try { compareCanonicalClientVersions(input.client_version, input.client_version); }
    catch (error) {
      if (error instanceof InvalidClientVersionError) return jsonResponse(400, null, "INVALID_CLIENT_VERSION");
      throw error;
    }
    if (!headerVersion) return jsonResponse(400, null, "CLIENT_VERSION_REQUIRED");
    try { compareCanonicalClientVersions(headerVersion, headerVersion); }
    catch (error) {
      if (error instanceof InvalidClientVersionError) return jsonResponse(400, null, "INVALID_CLIENT_VERSION");
      throw error;
    }
    if (headerVersion !== input.client_version) return jsonResponse(400, null, "INVALID_REQUEST");

    let supported: Set<string>;
    try { supported = parseSupportedVersions(env.SUPPORTED_CATALOG_CLIENT_VERSIONS_JSON); }
    catch (error) {
      if (error instanceof Error && error.message === "CLIENT_VERSION_POLICY_NOT_CONFIGURED") {
        return jsonResponse(503, null, "CLIENT_VERSION_POLICY_NOT_CONFIGURED");
      }
      return jsonResponse(503, null, "TEMPORARILY_UNAVAILABLE", true);
    }
    if (!supported.has(input.client_version)) return jsonResponse(400, null, "CLIENT_VERSION_UNSUPPORTED");

    if (!env.LICENSE_SERVER_BASE_URL || !env.LICENSE_SERVER_HMAC_SECRET) {
      return jsonResponse(503, null, "TEMPORARILY_UNAVAILABLE", true);
    }
    let base: URL;
    try {
      base = new URL(env.LICENSE_SERVER_BASE_URL);
    } catch {
      return jsonResponse(503, null, "TEMPORARILY_UNAVAILABLE", true);
    }
    if ((base.protocol !== "https:" && !/^(localhost|127\.0\.0\.1|\[::1\])$/.test(base.hostname)) ||
        base.username || base.password || base.search || base.hash ||
        encoder.encode(env.LICENSE_SERVER_HMAC_SECRET).length < 32) {
      return jsonResponse(503, null, "TEMPORARILY_UNAVAILABLE", true);
    }

    const path = "/internal/v1/licenses/activate";
    const raw = JSON.stringify(input);
    const headers = await signInternalRequest({
      method: "POST",
      pathAndQuery: path,
      body: raw,
      secret: env.LICENSE_SERVER_HMAC_SECRET,
    });
    let upstream: Response;
    try {
      upstream = await fetcher(new URL(path, base), {
        method: "POST",
        headers,
        body: raw,
        redirect: "error",
        signal: AbortSignal.timeout(5000),
      });
    } catch {
      return jsonResponse(503, null, "TEMPORARILY_UNAVAILABLE", true);
    }

    let payload: unknown;
    try {
      const rawPayload = await readBoundedText(upstream.body, 16384);
      payload = JSON.parse(rawPayload);
    } catch (error) {
      const failure = error as { status?: number };
      if (failure?.status === 413) return jsonResponse(503, null, "TEMPORARILY_UNAVAILABLE", true);
      return jsonResponse(503, null, "TEMPORARILY_UNAVAILABLE", true);
    }
    if (!upstream.ok) {
      const code = (payload as { error?: { code?: string } })?.error?.code ?? "UPSTREAM_ERROR";
      const mapped = mapActivationError(code);
      return jsonResponse(mapped.status, null, mapped.code, mapped.retryable);
    }

    const dto = payload as Partial<ActivationDto> & { quota_limit?: unknown; quota_window_seconds?: unknown };
    if (typeof dto.license_ref !== "string" || !/^lic_[A-Za-z0-9_-]{1,128}$/.test(dto.license_ref) ||
        typeof dto.session_token !== "string" || dto.session_token.length < 20 || dto.session_token.length > 4096 ||
        typeof dto.expires_at !== "string" || !dto.expires_at.endsWith("Z") || !Number.isFinite(Date.parse(dto.expires_at)) ||
        typeof dto.plan !== "string" || !/^[A-Za-z0-9_-]{1,64}$/.test(dto.plan)) {
      return jsonResponse(503, null, "TEMPORARILY_UNAVAILABLE", true);
    }

    let ring: Record<string, string>;
    try { ring = parseKeyRing(env.SESSION_SIGNING_KEYS_JSON); }
    catch { return jsonResponse(503, null, "TEMPORARILY_UNAVAILABLE", true); }

    let claims;
    try {
      claims = await verifySessionToken(dto.session_token, {
        resolveKey: (kid) => ring[kid] ?? null,
        audience: "edz-catalog",
      });
    } catch (error) {
      if (error instanceof SessionTokenError) return jsonResponse(503, null, "TEMPORARILY_UNAVAILABLE", true);
      throw error;
    }
    if (claims.sub !== dto.license_ref || claims.plan !== dto.plan ||
        Math.floor(Date.parse(dto.expires_at) / 1000) !== claims.exp) {
      return jsonResponse(503, null, "TEMPORARILY_UNAVAILABLE", true);
    }

    // Never echo internal quota settings or any unrecognized Backend fields.
    return jsonResponse(200, {
      license_ref: dto.license_ref,
      session_token: dto.session_token,
      expires_at: dto.expires_at,
      plan: dto.plan,
    });
  } catch (error) {
    const code = error as { code?: string; status?: number };
    if (code?.code === "INVALID_REQUEST") return jsonResponse(code.status ?? 400, null, "INVALID_REQUEST");
    if (error instanceof InvalidClientVersionError) return jsonResponse(400, null, "INVALID_CLIENT_VERSION");
    return jsonResponse(503, null, "TEMPORARILY_UNAVAILABLE", true);
  }
}
