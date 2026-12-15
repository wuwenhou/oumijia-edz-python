import { describe, expect, it } from "vitest";
import {
  claimR2FillJob,
  completeR2FillJob,
  markR2FillUploading,
  markR2FillVerifying,
  renewR2FillJobLease,
  type FillJobD1Database,
  type FillJobD1Statement,
} from "../src/storage/fill-jobs";
import type { D1Result, D1Statement } from "../src/catalog/repository";

class FakeStatement implements D1Statement {
  readonly sql: string;
  private readonly rows: unknown[];
  constructor(sql: string, rows: unknown[] = []) {
    this.sql = sql;
    this.rows = rows;
  }
  bind(): D1Statement { return this; }
  async all<T>(): Promise<D1Result<T>> {
    return { success: true, results: this.rows as T[] };
  }
}

describe("R2 fill job lease state machine", () => {
  it("claims a recoverable blob atomically and returns canonical checksum data", async () => {
    const db: FillJobD1Database = {
      prepare: (sql) => {
        if (sql.startsWith("INSERT INTO r2_fill_jobs")) {
          return new FakeStatement(sql, [{
            fill_job_id: "job-12345678",
            blob_id: "blob-12345678",
            lease_expires_at: "2026-12-12T10:05:00.000Z",
          }]) as never;
        }
        if (sql.startsWith("SELECT blob_id, sha256")) {
          return new FakeStatement(sql, [{
            blob_id: "blob-12345678",
            sha256: "a".repeat(64),
            size_bytes: 1234,
            object_key: "edz/sha256/aa/" + "a".repeat(64) + ".edz",
          }]) as never;
        }
        return new FakeStatement(sql, [{ blob_id: "blob-12345678" }]) as never;
      },
      async batch<T = unknown>(statements: FillJobD1Statement[]): Promise<Array<D1Result<T>>> {
        return Promise.all(statements.map((statement) => statement.all<T>()));
      },
    };
    const claim = await claimR2FillJob({
      fillJobId: "job-12345678",
      blobId: "blob-12345678",
      leaseOwner: "sync-agent-01",
    }, { db, now: new Date("2026-12-12T10:00:00Z") });
    expect(claim.sha256).toBe("a".repeat(64));
    expect(claim.size_bytes).toBe(1234);
    expect(claim.object_key).toContain("/aa/");
  });

  it("uses lease-conditional transitions and renewal", async () => {
    const seen: string[] = [];
    const db: FillJobD1Database = {
      prepare: (sql) => {
        seen.push(sql);
        return new FakeStatement(sql, [{ blob_id: "blob-12345678" }]) as never;
      },
      async batch<T = unknown>(statements: FillJobD1Statement[]): Promise<Array<D1Result<T>>> {
        return Promise.all(statements.map((statement) => statement.all<T>()));
      },
    };
    const options = { db, now: new Date("2026-12-12T10:00:00Z") };
    await renewR2FillJobLease({ fillJobId: "job-12345678", leaseOwner: "sync-agent-01" }, options);
    await markR2FillUploading({ fillJobId: "job-12345678", leaseOwner: "sync-agent-01" }, options);
    await markR2FillVerifying({ fillJobId: "job-12345678", leaseOwner: "sync-agent-01" }, options);
    expect(seen.some((sql) => sql.includes("lease_expires_at > ?"))).toBe(true);
  });

  it("does not mark a blob AVAILABLE without a provider checksum", async () => {
    const db: FillJobD1Database = {
      prepare: (sql) => new FakeStatement(sql, [{ blob_id: "blob-12345678" }]) as never,
      async batch<T = unknown>(statements: FillJobD1Statement[]): Promise<Array<D1Result<T>>> {
        return Promise.all(statements.map((statement) => statement.all<T>()));
      },
    };
    const bucket = {
      head: async () => ({
        size: 1234,
        checksums: {},
        customMetadata: { sha256: "a".repeat(64) },
      }),
    };
    await expect(completeR2FillJob({
      fillJobId: "job-12345678",
      leaseOwner: "sync-agent-01",
      sha256: "a".repeat(64),
      expectedSize: 1234,
      bucket,
    }, { db })).rejects.toThrow(/SHA-256 checksum/);
  });
});
