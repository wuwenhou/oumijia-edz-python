import { describe, expect, it } from "vitest";
import {
  acquireSnapshotBuildLock,
  assertSnapshotBuildLock,
  releaseSnapshotBuildLock,
  renewSnapshotBuildLock,
  type SnapshotLockDatabase,
  type SnapshotLockStatement,
  type SnapshotBuildLease,
} from "../src/snapshot/lock";
import type { D1Result } from "../src/catalog/repository";

class FakeStatement implements SnapshotLockStatement {
  private values: Array<string | number | null> = [];
  constructor(private readonly sql: string, private readonly execute: (sql: string, values: Array<string | number | null>) => unknown[]) {}
  bind(...values: Array<string | number | null>): SnapshotLockStatement {
    this.values = values;
    return this;
  }
  async all<T>(): Promise<D1Result<T>> {
    return { success: true, results: this.execute(this.sql, this.values) as T[] };
  }
}

class FakeLockDb implements SnapshotLockDatabase {
  fence = 0;
  lock: SnapshotBuildLease | null = null;
  watermark = 57;

  prepare(sql: string): SnapshotLockStatement {
    return new FakeStatement(sql, (query, values) => {
      if (query.startsWith("DELETE FROM catalog_snapshot_build_lock")) {
        if (this.lock && this.lock.expires_at <= String(values[0])) this.lock = null;
        return [];
      }
      if (query.startsWith("UPDATE catalog_snapshot_build_fence")) {
        if (!this.lock) {
          this.fence += 1;
          return [{ last_fence_token: this.fence }];
        }
        return [];
      }
      if (query.startsWith("INSERT INTO catalog_snapshot_build_lock")) {
        if (this.lock) return [];
        this.lock = {
          build_id: String(values[0]),
          lease_owner: String(values[1]),
          fence_token: this.fence,
          snapshot_watermark_seq: this.watermark,
          acquired_at: String(values[2]),
          expires_at: String(values[3]),
        };
        return [this.lock];
      }
      if (query.startsWith("UPDATE catalog_snapshot_build_lock")) {
        if (
          this.lock &&
          this.lock.build_id === values[1] &&
          this.lock.lease_owner === values[2] &&
          this.lock.fence_token === values[3] &&
          this.lock.snapshot_watermark_seq === values[4] &&
          this.lock.expires_at > String(values[5])
        ) {
          this.lock.expires_at = String(values[0]);
          return [this.lock];
        }
        return [];
      }
      if (query.startsWith("SELECT build_id FROM catalog_snapshot_build_lock")) {
        if (this.lock &&
          this.lock.build_id === values[0] &&
          this.lock.lease_owner === values[1] &&
          this.lock.fence_token === values[2] &&
          this.lock.snapshot_watermark_seq === values[3] &&
          this.lock.expires_at > String(values[4])) {
          return [{ build_id: this.lock.build_id }];
        }
        return [];
      }
      if (query.startsWith("DELETE FROM catalog_snapshot_build_lock")) {
        return [];
      }
      return [];
    });
  }

  async batch<T = unknown>(statements: SnapshotLockStatement[]): Promise<Array<D1Result<T>>> {
    return Promise.all(statements.map((statement) => statement.all<T>()));
  }
}

describe("fenced snapshot build lock", () => {
  it("captures watermark and prevents a second concurrent builder", async () => {
    const db = new FakeLockDb();
    const first = await acquireSnapshotBuildLock(
      { buildId: "snapshot-build-0001", leaseOwner: "snapshot-builder" },
      { db, now: new Date("2026-12-12T10:00:00.000Z") },
    );
    expect(first.snapshot_watermark_seq).toBe(57);
    await expect(acquireSnapshotBuildLock(
      { buildId: "snapshot-build-0002", leaseOwner: "snapshot-builder-2" },
      { db, now: new Date("2026-12-12T10:00:10.000Z") },
    )).rejects.toThrow(/Another snapshot builder/);
  });

  it("renews only the current lease and rejects expired or stale holders", async () => {
    const db = new FakeLockDb();
    const lease = await acquireSnapshotBuildLock(
      { buildId: "snapshot-build-0001", leaseOwner: "snapshot-builder" },
      { db, now: new Date("2026-12-12T10:00:00.000Z") },
    );
    await assertSnapshotBuildLock(lease, { db, now: new Date("2026-12-12T10:01:00.000Z") });
    const renewed = await renewSnapshotBuildLock(lease, {
      db, now: new Date("2026-12-12T10:01:00.000Z"), leaseTtlSeconds: 600,
    });
    expect(renewed.fence_token).toBe(lease.fence_token);
    await expect(assertSnapshotBuildLock(lease, {
      db, now: new Date("2026-12-12T10:20:00.000Z"),
    })).rejects.toThrow(/no longer current/);
  });

  it("increments the fencing token when an expired lease is taken over", async () => {
    const db = new FakeLockDb();
    const first = await acquireSnapshotBuildLock(
      { buildId: "snapshot-build-0001", leaseOwner: "old-builder", leaseTtlSeconds: 60 },
      { db, now: new Date("2026-12-12T10:00:00.000Z") },
    );
    const second = await acquireSnapshotBuildLock(
      { buildId: "snapshot-build-0002", leaseOwner: "new-builder" },
      { db, now: new Date("2026-12-12T10:02:00.000Z") },
    );
    expect(second.fence_token).toBeGreaterThan(first.fence_token);
    await expect(releaseSnapshotBuildLock(first, { db })).rejects.toThrow(/stale snapshot builder/);
  });
});
