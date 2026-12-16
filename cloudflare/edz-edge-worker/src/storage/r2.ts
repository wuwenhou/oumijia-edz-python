import { AwsClient } from "aws4fetch";
import { assertCanonicalBlobObjectKey, blobObjectKey, normalizeSha256 } from "./object-key";

export type R2SignedMethod = "GET" | "PUT";

export interface R2SigningEnv {
  R2_ACCOUNT_ID?: string;
  R2_BUCKET_NAME?: string;
  R2_ACCESS_KEY_ID?: string;
  R2_SECRET_ACCESS_KEY?: string;
}

export interface SignedR2Url {
  url: string;
  method: R2SignedMethod;
  expires_at: string;
  required_headers: Record<string, string>;
}

export interface R2ObjectMetadata {
  size: number;
  checksums?: { sha256?: ArrayBuffer | Uint8Array };
  customMetadata?: Record<string, string>;
}

export interface R2BucketReader {
  head(key: string): Promise<R2ObjectMetadata | null>;
}

export class R2ConfigurationError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "R2ConfigurationError";
  }
}
export class R2IntegrityError extends Error {
  readonly code: string;
  constructor(code: string, message: string) {
    super(message);
    this.name = "R2IntegrityError";
    this.code = code;
  }
}

function hexToBase64(hex: string): string {
  const bytes = new Uint8Array(hex.match(/.{2}/g)!.map((part) => parseInt(part, 16)));
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary);
}
function bytesToHex(value: ArrayBuffer | Uint8Array): string {
  const bytes = value instanceof Uint8Array ? value : new Uint8Array(value);
  return [...bytes].map((byte) => byte.toString(16).padStart(2, "0")).join("");
}
function getR2Config(env: R2SigningEnv) {
  const accountId = env.R2_ACCOUNT_ID;
  const bucketName = env.R2_BUCKET_NAME;
  const accessKeyId = env.R2_ACCESS_KEY_ID;
  const secretAccessKey = env.R2_SECRET_ACCESS_KEY;
  if (!accountId || !/^[0-9a-f]{32}$/.test(accountId)) {
    throw new R2ConfigurationError("R2_ACCOUNT_ID is not configured.");
  }
  if (!bucketName || !/^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$/.test(bucketName)) {
    throw new R2ConfigurationError("R2_BUCKET_NAME is not configured.");
  }
  if (!accessKeyId || !secretAccessKey) {
    throw new R2ConfigurationError("R2 S3 credentials are not configured.");
  }
  return { accountId, bucketName, accessKeyId, secretAccessKey };
}

/**
 * Creates an S3 SigV4 URL without making an R2 request.
 * The returned URL is a bearer credential: never persist or log it.
 */
export async function createBlobPresignedUrl(
  env: R2SigningEnv,
  sha256: string,
  method: R2SignedMethod,
  expiresInSeconds = 300,
): Promise<SignedR2Url> {
  const key = blobObjectKey(sha256);
  const { accountId, bucketName, accessKeyId, secretAccessKey } = getR2Config(env);
  if (!Number.isInteger(expiresInSeconds) || expiresInSeconds < 30 || expiresInSeconds > 300) {
    throw new R2ConfigurationError("Presigned URL lifetime must be between 30 and 300 seconds.");
  }

  const path = key.split("/").map(encodeURIComponent).join("/");
  const endpoint = `https://${accountId}.r2.cloudflarestorage.com/${encodeURIComponent(bucketName)}/${path}`;
  const headers = new Headers();
  const requiredHeaders: Record<string, string> = {};

  if (method === "PUT") {
    const checksum = hexToBase64(sha256);
    headers.set("content-type", "application/octet-stream");
    headers.set("x-amz-checksum-sha256", checksum);
    requiredHeaders["content-type"] = "application/octet-stream";
    requiredHeaders["x-amz-checksum-sha256"] = checksum;
  }

  const signer = new AwsClient({
    accessKeyId,
    secretAccessKey,
    service: "s3",
    region: "auto",
    retries: 0,
  });
  const request = new Request(`${endpoint}?X-Amz-Expires=${expiresInSeconds}`, {
    method,
    headers,
  });
  const signed = await signer.sign(request, {
    aws: { signQuery: true, allHeaders: method === "PUT" },
  });

  const signedUrl = new URL(signed.url);
  if (signedUrl.protocol !== "https:" ||
      signedUrl.hostname !== `${accountId}.r2.cloudflarestorage.com`) {
    throw new R2ConfigurationError("Generated URL did not match the expected HTTPS R2 endpoint.");
  }
  return {
    url: signedUrl.toString(),
    method,
    expires_at: new Date(Date.now() + expiresInSeconds * 1000).toISOString(),
    required_headers: requiredHeaders,
  };
}

export interface SnapshotR2SigningEnv extends R2SigningEnv {
  R2_NONPROD_SIGNING_ENABLED?: string;
  R2_NONPROD_BUCKET_CONFIRMATION?: string;
}

/**
 * Presign a snapshot shard only when the caller explicitly confirms a
 * non-production bucket. This endpoint must remain behind the Worker local-only
 * route gate; the additional bucket-name and confirmation checks reduce the
 * chance of accidentally using production R2 credentials during local tests.
 */
export async function createSnapshotShardPresignedUrl(
  env: SnapshotR2SigningEnv,
  objectKey: string,
  expiresInSeconds = 120,
): Promise<SignedR2Url> {
  const expectedBucket = env.R2_BUCKET_NAME;
  if (
    env.R2_NONPROD_SIGNING_ENABLED !== "true" ||
    !expectedBucket ||
    env.R2_NONPROD_BUCKET_CONFIRMATION !== expectedBucket ||
    !/(?:^|[-_])(local|dev|staging|sandbox|nonprod)(?:[-_]|$)/i.test(expectedBucket)
  ) {
    throw new R2ConfigurationError("Snapshot signing requires an explicitly confirmed non-production R2 bucket.");
  }
  if (
    typeof objectKey !== "string" ||
    !/^catalog-snapshots\/v3\/[A-Za-z0-9_-]{8,80}\/shard-[0-9]{5}\.sqlite\.zip$/.test(objectKey)
  ) {
    throw new R2ConfigurationError("The snapshot object key is not a canonical ZIP shard locator.");
  }
  const { accountId, bucketName, accessKeyId, secretAccessKey } = getR2Config(env);
  if (!Number.isInteger(expiresInSeconds) || expiresInSeconds < 30 || expiresInSeconds > 300) {
    throw new R2ConfigurationError("Snapshot URL lifetime must be between 30 and 300 seconds.");
  }

  const path = objectKey.split("/").map(encodeURIComponent).join("/");
  const endpoint = `https://${accountId}.r2.cloudflarestorage.com/${encodeURIComponent(bucketName)}/${path}`;
  const signer = new AwsClient({
    accessKeyId,
    secretAccessKey,
    service: "s3",
    region: "auto",
    retries: 0,
  });
  const request = new Request(`${endpoint}?X-Amz-Expires=${expiresInSeconds}`, {
    method: "GET",
  });
  const signed = await signer.sign(request, {
    aws: { signQuery: true, allHeaders: false },
  });
  const signedUrl = new URL(signed.url);
  if (
    signedUrl.protocol !== "https:" ||
    signedUrl.hostname !== `${accountId}.r2.cloudflarestorage.com`
  ) {
    throw new R2ConfigurationError("Generated URL did not match the expected HTTPS R2 endpoint.");
  }
  return {
    url: signedUrl.toString(),
    method: "GET",
    expires_at: new Date(Date.now() + expiresInSeconds * 1000).toISOString(),
    required_headers: {},
  };
}


/**
 * D1 may mark a blob AVAILABLE only after the object metadata returns both
 * the expected size and a provider-validated SHA-256. ETag/customMetadata alone
 * are deliberately not accepted as proof of content integrity.
 */
export async function verifyStoredObject(
  bucket: R2BucketReader,
  key: string,
  sha256: string,
  expectedSize: number,
): Promise<{ key: string; size: number; sha256: string }> {
  normalizeSha256(sha256);
  const segments = key.split("/");
  if (
    !key || key.length > 1024 || key.startsWith("/") || key.endsWith("/") ||
    key.includes("\\") || segments.some((segment) => !segment || segment === "." || segment === "..") ||
    /[\x00-\x1f\x7f]/.test(key)
  ) {
    throw new R2IntegrityError("INVALID_OBJECT_KEY", "The internal R2 object key is invalid.");
  }
  const object = await bucket.head(key);
  if (!object) throw new R2IntegrityError("OBJECT_MISSING", "The expected R2 object does not exist.");
  if (!Number.isSafeInteger(expectedSize) || expectedSize <= 0 || object.size !== expectedSize) {
    throw new R2IntegrityError("SIZE_MISMATCH", "The stored object size does not match the catalogue.");
  }
  const actualSha = object.checksums?.sha256 ? bytesToHex(object.checksums.sha256) : null;
  if (!actualSha) {
    throw new R2IntegrityError(
      "CHECKSUM_NOT_VERIFIED",
      "R2 did not return a stored SHA-256 checksum; the object must remain non-downloadable.",
    );
  }
  if (actualSha !== sha256) {
    throw new R2IntegrityError("SHA256_MISMATCH", "The stored object SHA-256 does not match the catalogue.");
  }
  return { key, size: object.size, sha256: actualSha };
}

/**
 * EDZ blobs use the canonical content-addressed namespace. Verification is
 * shared with snapshot/delta objects but additionally checks their key format.
 */
export async function verifyStoredBlob(
  bucket: R2BucketReader,
  sha256: string,
  expectedSize: number,
): Promise<{ key: string; size: number; sha256: string }> {
  const key = blobObjectKey(sha256);
  const verified = await verifyStoredObject(bucket, key, sha256, expectedSize);
  assertCanonicalBlobObjectKey(key, verified.sha256);
  return verified;
}
