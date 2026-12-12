import { verifyStoredBlob, type R2BucketReader } from "./r2";
import type { D1Result, D1Statement } from "../catalog/repository";

export interface FillJobD1Statement extends D1Statement {
  bind(...values: Array<string | number | null>): FillJobD1Statement;
  all<T>(): Promise<D1Result<T>>;
}

export interface FillJobD1Database {
  prepare(sql: string): FillJobD1Statement;
  batch<T = unknown>(statements: FillJobD1Statement[]): Promise<Array<D1Result<T>>>;
}

export type FillJobClaim = {
  fill_job_id: string;
  blob_id: string;
  sha256: string;
  size_bytes: number;
  object_key: string;
  lease_owner: string;
  lease_expires_at: string;
};

export class FillJobError extends Error {
  readonly code: string;
  constructor(code: string, message: string) {
    super(message);
    this.name = "FillJobError";
    this.code = code;
  }
}

type ClaimRow = { fill_job_id: string; blob_id: string; lease_expires_at: string };
type BlobRow = { blob_id: string; sha256: string; size_bytes: number; object_key: string };

function iso(value: Date): string {
  if (!Number.isFinite(value.getTime())) {
    throw new FillJobError("INVALID_TIME", "Lease timestamp is invalid.");
  }
  return value.toISOString();
}

function validateToken(value: string, field: string): void {
  if (!value || value.length > 200 || /[\r\n\0]/.test(value)) {
    throw new FillJobError("INVALID_REQUEST", field + " is invalid.");
  }
}

function expiry(now: Date, ttlSeconds: number): string {
  if (!Number.isInteger(ttlSeconds) || ttlSeconds < 30 || ttlSeconds > 900) {
    throw new FillJobError("INVALID_LEASE_TTL", "Lease TTL must be between 30 and 900 seconds.");
  }
  return iso(new Date(now.getTime() + ttlSeconds * 1000));
}

/**
 * Claim one recoverable blob. Job, upload lease and UPLOAD_PENDING blob state
 * are committed as one D1 batch. The unique partial index is the final
 * concurrency guard for one active fill job per blob.
 */
export async function claimR2FillJob(
  input: { fillJobId: string; blobId: string; leaseOwner: string; leaseTtlSeconds?: number },
  options: { db: FillJobD1Database; now?: Date },
): Promise<FillJobClaim> {
  validateToken(input.fillJobId, "fill_job_id");
  validateToken(input.blobId, "blob_id");
  validateToken(input.leaseOwner, "lease_owner");

  const now = options.now ?? new Date();
  const nowIso = iso(now);
  const leaseExpiresAt = expiry(now, input.leaseTtlSeconds ?? 300);

  const insertJob = options.db.prepare(
    "INSERT INTO r2_fill_jobs (" +
      "fill_job_id, blob_id, job_state, lease_owner, lease_expires_at, attempt_count, created_at, updated_at" +
    ") " +
    "SELECT ?, b.blob_id, 'CLAIMED', ?, ?, " +
      "COALESCE((SELECT MAX(attempt_count) + 1 FROM r2_fill_jobs WHERE blob_id = b.blob_id), 1), ?, ? " +
    "FROM blob_objects b " +
    "WHERE b.blob_id = ? " +
      "AND b.object_state IN ('ABSENT','UPLOAD_PENDING','VERIFY_FAILED') " +
      "AND EXISTS (SELECT 1 FROM source_locations sl " +
        "JOIN artifact_versions av ON av.version_id = sl.version_id " +
        "WHERE av.blob_id = b.blob_id AND sl.availability_state = 'AVAILABLE') " +
      "AND NOT EXISTS (SELECT 1 FROM r2_fill_jobs j WHERE j.blob_id = b.blob_id " +
        "AND j.job_state IN ('CLAIMED','UPLOADING','VERIFYING')) " +
    "RETURNING fill_job_id, blob_id, lease_expires_at",
  ).bind(input.fillJobId, input.leaseOwner, leaseExpiresAt, nowIso, nowIso, input.blobId);

  const insertLease = options.db.prepare(
    "INSERT INTO blob_leases (lease_id, blob_id, lease_type, holder_ref, expires_at, created_at) " +
    "SELECT ?, blob_id, 'UPLOAD', ?, ?, ? FROM r2_fill_jobs " +
    "WHERE fill_job_id = ? AND job_state = 'CLAIMED' AND lease_owner = ?",
  ).bind(input.fillJobId, input.leaseOwner, leaseExpiresAt, nowIso, input.fillJobId, input.leaseOwner);

  const updateBlob = options.db.prepare(
    "UPDATE blob_objects SET object_state = 'UPLOAD_PENDING', updated_at = ? " +
    "WHERE blob_id = ? AND object_state IN ('ABSENT','UPLOAD_PENDING','VERIFY_FAILED') " +
    "AND EXISTS (SELECT 1 FROM r2_fill_jobs j WHERE j.fill_job_id = ? " +
      "AND j.blob_id = blob_objects.blob_id AND j.job_state = 'CLAIMED' " +
      "AND j.lease_owner = ? AND j.lease_expires_at = ?) " +
    "RETURNING blob_id",
  ).bind(nowIso, input.blobId, input.fillJobId, input.leaseOwner, leaseExpiresAt);

  const results = await options.db.batch([insertJob, insertLease, updateBlob]);
  const claimed = results[0]?.results?.[0] as ClaimRow | undefined;
  if (!claimed || !results[1]?.success || !results[2]?.success || !results[2]?.results?.length) {
    throw new FillJobError(
      "FILL_NOT_CLAIMABLE",
      "The blob is already available, its source is not confirmed recoverable, or another fill job owns it.",
    );
  }

  const blobResult = await options.db.prepare(
    "SELECT blob_id, sha256, size_bytes, object_key FROM blob_objects WHERE blob_id = ? LIMIT 1",
  ).bind(input.blobId).all<BlobRow>();

  if (!blobResult.success || blobResult.results.length !== 1) {
    throw new FillJobError("BLOB_NOT_FOUND", "The claimed blob metadata could not be loaded.");
  }

  const blob = blobResult.results[0];
  return {
    fill_job_id: claimed.fill_job_id,
    blob_id: blob.blob_id,
    sha256: blob.sha256,
    size_bytes: blob.size_bytes,
    object_key: blob.object_key,
    lease_owner: input.leaseOwner,
    lease_expires_at: claimed.lease_expires_at,
  };
}

export async function renewR2FillJobLease(
  input: { fillJobId: string; leaseOwner: string; leaseTtlSeconds?: number },
  options: { db: FillJobD1Database; now?: Date },
): Promise<string> {
  validateToken(input.fillJobId, "fill_job_id");
  validateToken(input.leaseOwner, "lease_owner");
  const now = options.now ?? new Date();
  const nowIso = iso(now);
  const leaseExpiresAt = expiry(now, input.leaseTtlSeconds ?? 300);

  const updateJob = options.db.prepare(
    "UPDATE r2_fill_jobs SET lease_expires_at = ?, updated_at = ? " +
    "WHERE fill_job_id = ? AND lease_owner = ? " +
    "AND job_state IN ('CLAIMED','UPLOADING','VERIFYING') AND lease_expires_at > ? " +
    "AND EXISTS (SELECT 1 FROM blob_leases l WHERE l.lease_id = r2_fill_jobs.fill_job_id " +
      "AND l.holder_ref = r2_fill_jobs.lease_owner AND l.lease_type = 'UPLOAD' AND l.expires_at > ?) " +
    "RETURNING fill_job_id",
  ).bind(leaseExpiresAt, nowIso, input.fillJobId, input.leaseOwner, nowIso, nowIso);

  const updateLease = options.db.prepare(
    "UPDATE blob_leases SET expires_at = ? WHERE lease_id = ? AND holder_ref = ? " +
    "AND lease_type = 'UPLOAD' AND expires_at > ? RETURNING lease_id",
  ).bind(leaseExpiresAt, input.fillJobId, input.leaseOwner, nowIso);

  const results = await options.db.batch([updateJob, updateLease]);
  if (
    !results[0]?.success || !results[0]?.results?.length ||
    !results[1]?.success || !results[1]?.results?.length
  ) {
    throw new FillJobError("FILL_LEASE_LOST", "The fill lease expired or is no longer owned by this worker.");
  }
  return leaseExpiresAt;
}

async function transitionFillJob(
  input: { fillJobId: string; leaseOwner: string; next: "UPLOADING" | "VERIFYING" },
  options: { db: FillJobD1Database; now?: Date },
): Promise<void> {
  validateToken(input.fillJobId, "fill_job_id");
  validateToken(input.leaseOwner, "lease_owner");
  const now = iso(options.now ?? new Date());
  const previous = input.next === "UPLOADING" ? "CLAIMED" : "UPLOADING";

  const updateJob = options.db.prepare(
    "UPDATE r2_fill_jobs SET job_state = ?, updated_at = ? " +
    "WHERE fill_job_id = ? AND lease_owner = ? AND job_state = ? AND lease_expires_at > ? " +
    "AND EXISTS (SELECT 1 FROM blob_leases l WHERE l.lease_id = r2_fill_jobs.fill_job_id " +
      "AND l.holder_ref = r2_fill_jobs.lease_owner AND l.lease_type = 'UPLOAD' AND l.expires_at > ?) " +
    "AND EXISTS (SELECT 1 FROM blob_objects b WHERE b.blob_id = r2_fill_jobs.blob_id " +
      "AND b.object_state IN ('UPLOAD_PENDING','UPLOADING')) " +
    "RETURNING blob_id",
  ).bind(input.next, now, input.fillJobId, input.leaseOwner, previous, now, now);

  const updateBlob = options.db.prepare(
    "UPDATE blob_objects SET object_state = ?, updated_at = ? WHERE blob_id = " +
    "(SELECT blob_id FROM r2_fill_jobs WHERE fill_job_id = ? AND lease_owner = ? " +
      "AND job_state = ? AND lease_expires_at > ?) " +
    "AND object_state IN ('UPLOAD_PENDING','UPLOADING') RETURNING blob_id",
  ).bind(input.next, now, input.fillJobId, input.leaseOwner, input.next, now);

  const results = await options.db.batch([updateJob, updateBlob]);
  if (
    !results[0]?.success || !results[0]?.results?.length ||
    !results[1]?.success || !results[1]?.results?.length
  ) {
    throw new FillJobError("FILL_LEASE_LOST", "The fill job could not transition under its current lease.");
  }
}

export function markR2FillUploading(
  input: { fillJobId: string; leaseOwner: string },
  options: { db: FillJobD1Database; now?: Date },
): Promise<void> {
  return transitionFillJob({ ...input, next: "UPLOADING" }, options);
}

export function markR2FillVerifying(
  input: { fillJobId: string; leaseOwner: string },
  options: { db: FillJobD1Database; now?: Date },
): Promise<void> {
  return transitionFillJob({ ...input, next: "VERIFYING" }, options);
}

/**
 * Verify the R2 provider checksum and size before making the D1 blob downloadable.
 * The D1 state transition is conditional on the same live lease and exact blob.
 */
export async function completeR2FillJob(
  input: {
    fillJobId: string;
    leaseOwner: string;
    sha256: string;
    expectedSize: number;
    bucket: R2BucketReader;
  },
  options: { db: FillJobD1Database; now?: Date },
): Promise<{ key: string; size: number; sha256: string }> {
  validateToken(input.fillJobId, "fill_job_id");
  validateToken(input.leaseOwner, "lease_owner");
  const verified = await verifyStoredBlob(input.bucket, input.sha256, input.expectedSize);
  const now = iso(options.now ?? new Date());

  const updateBlob = options.db.prepare(
    "UPDATE blob_objects SET object_state = 'AVAILABLE', verified_sha256 = ?, " +
    "verified_size_bytes = ?, verified_at = ?, updated_at = ? " +
    "WHERE sha256 = ? AND size_bytes = ? AND object_state IN ('UPLOAD_PENDING','UPLOADING','VERIFYING') " +
    "AND EXISTS (SELECT 1 FROM r2_fill_jobs j WHERE j.fill_job_id = ? " +
      "AND j.blob_id = blob_objects.blob_id AND j.job_state = 'VERIFYING' " +
      "AND j.lease_owner = ? AND j.lease_expires_at > ? " +
      "AND EXISTS (SELECT 1 FROM blob_leases l WHERE l.lease_id = j.fill_job_id " +
        "AND l.holder_ref = j.lease_owner AND l.lease_type = 'UPLOAD' AND l.expires_at > ?)) " +
    "RETURNING blob_id",
  ).bind(
    verified.sha256, verified.size, now, now,
    verified.sha256, verified.size,
    input.fillJobId, input.leaseOwner, now, now,
  );

  const completeJob = options.db.prepare(
    "UPDATE r2_fill_jobs SET job_state = 'COMPLETED', lease_owner = NULL, " +
    "lease_expires_at = NULL, updated_at = ? " +
    "WHERE fill_job_id = ? AND lease_owner = ? AND job_state = 'VERIFYING' AND lease_expires_at > ? " +
    "AND EXISTS (SELECT 1 FROM blob_objects b WHERE b.blob_id = r2_fill_jobs.blob_id " +
      "AND b.sha256 = ? AND b.size_bytes = ? AND b.object_state = 'AVAILABLE' " +
      "AND EXISTS (SELECT 1 FROM blob_leases l WHERE l.lease_id = r2_fill_jobs.fill_job_id " +
        "AND l.holder_ref = r2_fill_jobs.lease_owner AND l.lease_type = 'UPLOAD' AND l.expires_at > ?)) " +
    "RETURNING blob_id",
  ).bind(now, input.fillJobId, input.leaseOwner, now, verified.sha256, verified.size, now);

  const deleteLease = options.db.prepare(
    "DELETE FROM blob_leases WHERE lease_id = ? AND holder_ref = ? AND lease_type = 'UPLOAD' RETURNING lease_id",
  ).bind(input.fillJobId, input.leaseOwner);

  const results = await options.db.batch([updateBlob, completeJob, deleteLease]);
  if (
    !results[0]?.success || !results[0]?.results?.length ||
    !results[1]?.success || !results[1]?.results?.length ||
    !results[2]?.success || !results[2]?.results?.length
  ) {
    throw new FillJobError("FILL_LEASE_LOST", "The object was verified but the fill lease no longer owns the D1 blob state.");
  }
  return verified;
}
