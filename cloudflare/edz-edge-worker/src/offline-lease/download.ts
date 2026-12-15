import { OfflineLeaseError, verifyOfflineLease, type OfflineLeaseKeyResolver } from "./protocol";
import {
  OfflineStoreError, claimOfflineDownloadStream, commitOfflineDownload, releaseOfflineDownload, reserveOfflineDownload,
  type OfflineD1Database, type OfflineDownloadRow,
} from "./store";

export type OfflineR2Object = {
  size: number; checksums?: { sha256?: ArrayBuffer | Uint8Array }; body: ReadableStream<Uint8Array>;
};
export interface OfflineR2Bucket { get(key: string): Promise<OfflineR2Object | null> }
export class OfflineDownloadError extends Error {
  readonly code: string; readonly status: number; readonly retryable: boolean;
  constructor(code: string, status = 409, retryable = false) {
    super(code); this.name = "OfflineDownloadError"; this.code = code; this.status = status; this.retryable = retryable;
  }
}
function bytesToHex(value: ArrayBuffer | Uint8Array): string {
  const bytes = value instanceof Uint8Array ? value : new Uint8Array(value);
  return [...bytes].map((b) => b.toString(16).padStart(2, "0")).join("");
}
function mapError(error: unknown): OfflineDownloadError {
  if (error instanceof OfflineDownloadError) return error;
  if (error instanceof OfflineStoreError) return new OfflineDownloadError(error.code,error.status,error.retryable);
  if (error instanceof OfflineLeaseError) return new OfflineDownloadError(error.code,error.code === "LEASE_EXPIRED" ? 401 : 403);
  return new OfflineDownloadError("OFFLINE_DOWNLOAD_FAILED",503,true);
}
/** Object metadata/key must come from a trusted server-side catalogue lookup, never the request body. */
export async function authorizeAndReserveOfflineDownload(input: {
  db: OfflineD1Database; leaseToken: string; resolvePublicKey: OfflineLeaseKeyResolver;
  downloadId: string; objectKey: string; expectedSha256: string; expectedSizeBytes: number;
  proof: { nonce: string; timestamp: string; signature: string }; nowSeconds?: number;
}): Promise<{ claims: Awaited<ReturnType<typeof verifyOfflineLease>>; reservation: OfflineDownloadRow }> {
  try {
    const now = input.nowSeconds ?? Math.floor(Date.now()/1000);
    const claims = await verifyOfflineLease(input.leaseToken, { resolveKey: input.resolvePublicKey, nowSeconds: now });
    const reservation = await reserveOfflineDownload(input.db, {
      claims, downloadId: input.downloadId, objectKey: input.objectKey,
      expectedSha256: input.expectedSha256, expectedSizeBytes: input.expectedSizeBytes,
      proof: input.proof, nowSeconds: now,
    });
    return { claims, reservation };
  } catch (error) { throw mapError(error); }
}
/** Worker proxy: no reusable R2 URL is returned; commit occurs only after all expected bytes are read. */
export async function streamReservedOfflineDownload(input: {
  db: OfflineD1Database; bucket: OfflineR2Bucket; reservation: OfflineDownloadRow; nowSeconds?: number;
}): Promise<Response> {
  const { db, bucket, reservation } = input;
  const now = input.nowSeconds ?? Math.floor(Date.now() / 1000);
  const claimed = await claimOfflineDownloadStream(db, reservation.download_id, now);
  let object: OfflineR2Object | null;
  try { object = await bucket.get(claimed.object_key); }
  catch {
    await releaseOfflineDownload(db,claimed.download_id,"R2_UNAVAILABLE");
    throw new OfflineDownloadError("UPSTREAM_UNAVAILABLE",503,true);
  }
  if (!object) {
    await releaseOfflineDownload(db,claimed.download_id,"OBJECT_MISSING");
    throw new OfflineDownloadError("OBJECT_MISSING",404);
  }
  const checksum = object.checksums?.sha256 ? bytesToHex(object.checksums.sha256) : null;
  if (object.size !== claimed.expected_size_bytes) {
    await releaseOfflineDownload(db,claimed.download_id,"SIZE_MISMATCH");
    throw new OfflineDownloadError("SIZE_MISMATCH",502,true);
  }
  if (!checksum) {
    await releaseOfflineDownload(db,claimed.download_id,"CHECKSUM_NOT_VERIFIED");
    throw new OfflineDownloadError("CHECKSUM_NOT_VERIFIED",502,true);
  }
  if (checksum !== claimed.expected_sha256) {
    await releaseOfflineDownload(db,claimed.download_id,"SHA256_MISMATCH");
    throw new OfflineDownloadError("SHA256_MISMATCH",502);
  }

  const reader = object.body.getReader();
  let sent = 0;
  let settled = false;
  const stream = new ReadableStream<Uint8Array>({
    async pull(controller) {
      try {
        const part = await reader.read();
        if (part.done) {
          if (sent !== claimed.expected_size_bytes) {
            if (!settled) await releaseOfflineDownload(db,claimed.download_id,"TRUNCATED_STREAM");
            settled = true;
            controller.error(new OfflineDownloadError("TRUNCATED_STREAM",502,true));
            return;
          }
          controller.close(); return;
        }
        sent += part.value.byteLength;
        if (sent > claimed.expected_size_bytes) {
          if (!settled) await releaseOfflineDownload(db,claimed.download_id,"SIZE_MISMATCH");
          settled = true;
          controller.error(new OfflineDownloadError("SIZE_MISMATCH",502)); return;
        }
        if (sent === claimed.expected_size_bytes && !settled) {
          await commitOfflineDownload(db,{
            downloadId: claimed.download_id,sha256: checksum,sizeBytes: sent,nowSeconds: input.nowSeconds,
          });
          settled = true;
        }
        controller.enqueue(part.value);
        if (sent === claimed.expected_size_bytes) controller.close();
      } catch {
        if (!settled) {
          try { await releaseOfflineDownload(db,claimed.download_id,"STREAM_FAILED"); } catch { /* fail closed */ }
        }
        settled = true;
        controller.error(new OfflineDownloadError("STREAM_FAILED",503,true));
      }
    },
    async cancel(reason) {
      try { await reader.cancel(reason); }
      finally {
        if (!settled) { await releaseOfflineDownload(db,claimed.download_id,"CLIENT_CANCELLED"); settled = true; }
      }
    },
  });
  return new Response(stream,{
    status:200,
    headers:{
      "content-type":"application/octet-stream",
      "content-length":String(claimed.expected_size_bytes),
      "cache-control":"private, no-store",
      "x-content-type-options":"nosniff",
      "accept-ranges":"none",
    },
  });
}
export function offlineErrorResponse(error: unknown): Response {
  const e = mapError(error);
  const requestId = crypto.randomUUID();
  return new Response(JSON.stringify({
    api_version: 1,
    request_id: requestId,
    data: null,
    error: { code: e.code, message: e.code, retryable: e.retryable, details: null },
  }), {
    status: e.status,
    headers: {
      "content-type": "application/json; charset=utf-8",
      "cache-control": "no-store",
      "x-content-type-options": "nosniff",
      "x-request-id": requestId,
    },
  });
}
