import type { D1Result, D1Statement } from "../catalog/repository";

export interface SnapshotLockStatement extends D1Statement {
  bind(...values: Array<string | number | null>): SnapshotLockStatement;
  all<T>(): Promise<D1Result<T>>;
}
export interface SnapshotLockDatabase {
  prepare(sql: string): SnapshotLockStatement;
  batch<T = unknown>(statements: SnapshotLockStatement[]): Promise<Array<D1Result<T>>>;
}

export type SnapshotBuildLease = {
  build_id: string;
  lease_owner: string;
  fence_token: number;
  snapshot_watermark_seq: number;
  acquired_at: string;
  expires_at: string;
};

export class SnapshotBuildLockError extends Error {
  readonly code: string;
  constructor(code: string, message: string) {
    super(message);
    this.name = "SnapshotBuildLockError";
    this.code = code;
  }
}

function validateIdentifier(value: string, field: string): void {
  if (!value || value.length > 128 || /[\\x00-\\x1f\\x7f]/.test(value)) {
    throw new SnapshotBuildLockError("INVALID_REQUEST", field + " is invalid.");
  }
}
function toIso(value: Date): string {
  if (!Number.isFinite(value.getTime())) {
    throw new SnapshotBuildLockError("INVALID_TIME", "Snapshot lock time is invalid.");
  }
  return value.toISOString();
}
function nextExpiry(now: Date, seconds: number): string {
  if (!Number.isInteger(seconds) || seconds < 60 || seconds > 3600) {
    throw new SnapshotBuildLockError("INVALID_LEASE_TTL", "Snapshot lease TTL must be between 60 and 3600 seconds.");
  }
  return toIso(new Date(now.getTime() + seconds * 1000));
}

export async function acquireSnapshotBuildLock(
  input: { buildId: string; leaseOwner: string; leaseTtlSeconds?: number },
  options: { db: SnapshotLockDatabase; now?: Date },
): Promise<SnapshotBuildLease> {
  validateIdentifier(input.buildId, "build_id");
  validateIdentifier(input.leaseOwner, "lease_owner");
  const now = options.now ?? new Date();
  const nowIso = toIso(now);
  const expiresAt = nextExpiry(now, input.leaseTtlSeconds ?? 600);

  const deleteExpired = options.db.prepare(
    "DELETE FROM catalog_snapshot_build_lock WHERE id = 1 AND expires_at <= ?",
  ).bind(nowIso);
  const incrementFence = options.db.prepare(
    "UPDATE catalog_snapshot_build_fence " +
    "SET last_fence_token = last_fence_token + 1, updated_at = ? " +
    "WHERE id = 1 AND NOT EXISTS (SELECT 1 FROM catalog_snapshot_build_lock WHERE id = 1) " +
    "RETURNING last_fence_token",
  ).bind(nowIso);
  const insertLock = options.db.prepare(
    "INSERT INTO catalog_snapshot_build_lock " +
      "(id, build_id, lease_owner, fence_token, snapshot_watermark_seq, acquired_at, expires_at) " +
    "SELECT 1, ?, ?, f.last_fence_token, s.high_watermark_seq, ?, ? " +
    "FROM catalog_snapshot_build_fence f JOIN catalog_sync_state s ON s.id = 1 " +
    "WHERE f.id = 1 AND NOT EXISTS (SELECT 1 FROM catalog_snapshot_build_lock WHERE id = 1) " +
    "RETURNING build_id, lease_owner, fence_token, snapshot_watermark_seq, acquired_at, expires_at",
  ).bind(input.buildId, input.leaseOwner, nowIso, expiresAt);

  const results = await options.db.batch([deleteExpired, incrementFence, insertLock]);
  const lease = results[2]?.results?.[0] as SnapshotBuildLease | undefined;
  if (!lease) {
    throw new SnapshotBuildLockError(
      "SNAPSHOT_BUILD_ALREADY_ACTIVE",
      "Another snapshot builder holds the catalogue write barrier.",
    );
  }
  return lease;
}

export async function renewSnapshotBuildLock(
  lease: SnapshotBuildLease,
  options: { db: SnapshotLockDatabase; now?: Date; leaseTtlSeconds?: number },
): Promise<SnapshotBuildLease> {
  const now = options.now ?? new Date();
  const nowIso = toIso(now);
  const expiresAt = nextExpiry(now, options.leaseTtlSeconds ?? 600);
  const result = await options.db.prepare(
    "UPDATE catalog_snapshot_build_lock SET expires_at = ? " +
    "WHERE id = 1 AND build_id = ? AND lease_owner = ? AND fence_token = ? " +
    "AND snapshot_watermark_seq = ? AND expires_at > ? " +
    "RETURNING build_id, lease_owner, fence_token, snapshot_watermark_seq, acquired_at, expires_at",
  ).bind(
    expiresAt, lease.build_id, lease.lease_owner, lease.fence_token,
    lease.snapshot_watermark_seq, nowIso,
  ).all<SnapshotBuildLease>();
  if (!result.success || result.results.length !== 1) {
    throw new SnapshotBuildLockError("SNAPSHOT_BUILD_LEASE_LOST", "The snapshot build lease expired or was superseded.");
  }
  return result.results[0];
}

export async function assertSnapshotBuildLock(
  lease: SnapshotBuildLease,
  options: { db: SnapshotLockDatabase; now?: Date },
): Promise<void> {
  const nowIso = toIso(options.now ?? new Date());
  const result = await options.db.prepare(
    "SELECT build_id FROM catalog_snapshot_build_lock " +
    "WHERE id = 1 AND build_id = ? AND lease_owner = ? AND fence_token = ? " +
    "AND snapshot_watermark_seq = ? AND expires_at > ? LIMIT 1",
  ).bind(
    lease.build_id, lease.lease_owner, lease.fence_token,
    lease.snapshot_watermark_seq, nowIso,
  ).all<{ build_id: string }>();
  if (!result.success || result.results.length !== 1) {
    throw new SnapshotBuildLockError("SNAPSHOT_BUILD_LEASE_LOST", "The snapshot build lease is no longer current.");
  }
}

export async function releaseSnapshotBuildLock(
  lease: SnapshotBuildLease,
  options: { db: SnapshotLockDatabase },
): Promise<void> {
  const result = await options.db.prepare(
    "DELETE FROM catalog_snapshot_build_lock " +
    "WHERE id = 1 AND build_id = ? AND lease_owner = ? AND fence_token = ? " +
    "RETURNING build_id",
  ).bind(lease.build_id, lease.lease_owner, lease.fence_token).all<{ build_id: string }>();
  if (!result.success || result.results.length !== 1) {
    throw new SnapshotBuildLockError("SNAPSHOT_BUILD_LEASE_LOST", "A stale snapshot builder cannot release the current lease.");
  }
}
