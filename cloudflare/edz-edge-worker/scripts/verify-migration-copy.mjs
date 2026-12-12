import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, resolve } from "node:path";

const projectDir = dirname(fileURLToPath(import.meta.url));
const canonicalPath = resolve(projectDir, "../../../migrations/d1/0001_catalog_m1.sql");
const workerCopyPath = resolve(projectDir, "../migrations/0001_catalog_m1.sql");
const snapshotLockPath = resolve(projectDir, "../migrations/0002_snapshot_consistency_lock.sql");
const internalNoncePath = resolve(projectDir, "../migrations/0003_internal_request_nonces.sql");

const canonical = readFileSync(canonicalPath);
const workerCopy = readFileSync(workerCopyPath);
const snapshotLockMigration = readFileSync(snapshotLockPath, "utf8");
const internalNonceMigration = readFileSync(internalNoncePath, "utf8");

if (!canonical.equals(workerCopy)) {
  console.error("Worker migration copy differs from the accepted M2 D1-safe migration.");
  process.exitCode = 1;
} else {
  const triggerCount = (snapshotLockMigration.match(/CREATE TRIGGER IF NOT EXISTS trg_snapshot_gate_/g) ?? []).length;
  if (triggerCount !== 69) {
    console.error(`Expected 69 snapshot write-gate triggers, found ${triggerCount}.`);
    process.exitCode = 1;
  } else if (
    !internalNonceMigration.includes("CREATE TABLE IF NOT EXISTS internal_request_nonces") ||
    !internalNonceMigration.includes("PRIMARY KEY")
  ) {
    console.error("M3 internal nonce migration is incomplete.");
    process.exitCode = 1;
  } else {
    console.log("M2 base migration copy is byte-identical; M3 snapshot lock contains 69 write-gate triggers; M3 replay table is present.");
  }
}
