import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, resolve } from "node:path";

const projectDir = dirname(fileURLToPath(import.meta.url));
const canonicalPath = resolve(projectDir, "../../../migrations/d1/0001_catalog_m1.sql");
const workerCopyPath = resolve(projectDir, "../migrations/0001_catalog_m1.sql");
const snapshotLockPath = resolve(projectDir, "../migrations/0002_snapshot_consistency_lock.sql");
const internalNoncePath = resolve(projectDir, "../migrations/0003_internal_request_nonces.sql");
const offlineLeasePath = resolve(projectDir, "../migrations/0004_offline_lease.sql");
const deviceKeyEventsPath = resolve(projectDir, "../migrations/0005_device_key_events.sql");
const customerDownloadsPath = resolve(projectDir, "../migrations/0006_customer_download_reservations.sql");
const snapshotV3Path = resolve(projectDir, "../migrations/0007_snapshot_wire_v3_identity.sql");

const canonical = readFileSync(canonicalPath);
const workerCopy = readFileSync(workerCopyPath);
const snapshotLockMigration = readFileSync(snapshotLockPath, "utf8");
const internalNonceMigration = readFileSync(internalNoncePath, "utf8");
const offlineLeaseMigration = readFileSync(offlineLeasePath, "utf8");
const deviceKeyEventsMigration = readFileSync(deviceKeyEventsPath, "utf8");
const customerDownloadsMigration = readFileSync(customerDownloadsPath, "utf8");
const snapshotV3Migration = readFileSync(snapshotV3Path, "utf8");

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
  } else if (
    !offlineLeaseMigration.includes("CREATE TABLE IF NOT EXISTS offline_device_keys") ||
    !deviceKeyEventsMigration.includes("CREATE TABLE IF NOT EXISTS offline_device_key_sync_events") ||
    !deviceKeyEventsMigration.includes("ALTER TABLE offline_device_keys ADD COLUMN revision") ||
    !customerDownloadsMigration.includes("CREATE TABLE IF NOT EXISTS customer_download_reservations") ||
    !customerDownloadsMigration.includes("UNIQUE(license_ref,idempotency_key)") ||
    !snapshotV3Migration.includes("ADD COLUMN generation INTEGER") ||
    !snapshotV3Migration.includes("ADD COLUMN payload_ref TEXT") ||
    !snapshotV3Migration.includes("trg_snapshot_ready_requires_v3_identity") ||
    !snapshotV3Migration.includes("trg_snapshot_generation_state_update") ||
    !snapshotV3Migration.includes("trg_snapshot_shard_insert_requires_payload_ref") ||
    !snapshotV3Migration.includes("trg_snapshot_shard_payload_ref_immutable")
  ) {
    console.error("M3 device-key event, customer-download or additive snapshot-v3 migration is incomplete.");
    process.exitCode = 1;
  } else {
    console.log("M2 base migration copy is byte-identical; M3 snapshot lock has 69 write-gate triggers; internal replay protection, Offline Lease, device-key event, customer-download and additive snapshot-v3 identity migrations are present.");
  }
}
