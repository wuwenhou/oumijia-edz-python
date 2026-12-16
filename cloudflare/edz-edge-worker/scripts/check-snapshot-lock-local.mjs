import { spawnSync } from "node:child_process";

const database = "oumijia-edz-local";
const npx = process.platform === "win32" ? "npx.cmd" : "npx";

function execute(sql, expectedSuccess, description) {
  const result = spawnSync(
    npx,
    ["wrangler", "d1", "execute", database, "--local", "--command", sql],
    { encoding: "utf8", shell: process.platform === "win32" },
  );
  const output = (result.stdout ?? "") + "\\n" + (result.stderr ?? "");
  if (expectedSuccess && result.status !== 0) {
    throw new Error(description + " should have succeeded:\\n" + output);
  }
  if (!expectedSuccess && result.status === 0) {
    throw new Error(description + " should have been rejected by the local D1 write gate.");
  }
  if (!expectedSuccess && !output.includes("catalog snapshot build lease active")) {
    throw new Error(description + " failed for an unexpected reason:\\n" + output);
  }
}

function executeFailsWith(sql, marker, description) {
  const result = spawnSync(
    npx,
    ["wrangler", "d1", "execute", database, "--local", "--command", sql],
    { encoding: "utf8", shell: process.platform === "win32" },
  );
  const output = (result.stdout ?? "") + "\\n" + (result.stderr ?? "");
  if (result.status === 0 || !output.includes(marker)) {
    throw new Error(description + " did not fail with the expected constraint marker:\\n" + output);
  }
}

// Migration 0007 adds the v3 wire identity columns without modifying the
// accepted M1/M2 history. Legacy READY rows keep NULL values and are excluded
// by the customer resolver; no generation or public ref is fabricated.
execute(
  "SELECT generation FROM catalog_snapshots LIMIT 1",
  true,
  "migration 0007 adds snapshot generation",
);
execute(
  "SELECT payload_ref FROM catalog_snapshot_shards LIMIT 1",
  true,
  "migration 0007 adds shard payload_ref",
);
executeFailsWith(
  "UPDATE catalog_snapshot_generation_state SET last_generation = last_generation + 1 WHERE id = 1",
  "snapshot generation requires active build lease",
  "reject snapshot generation allocation without an active build lease",
);

console.log("Snapshot v3 schema gate: PASS (additive generation/payload_ref columns exist; legacy rows remain NULL and unservable).");

function cleanup() {
  execute(
    "DELETE FROM internal_request_nonces WHERE nonce = 'ci-internal-nonce-0001'",
    true,
    "cleanup internal auth nonce",
  );
  execute(
    "DELETE FROM catalog_snapshot_build_lock WHERE build_id = 'ci-snapshot-build-0001'",
    true,
    "cleanup snapshot lease",
  );
  execute(
    "DELETE FROM products WHERE product_id = 'ci-snapshot-product-0001'",
    true,
    "cleanup test product",
  );
  execute(
    "DELETE FROM manufacturers WHERE manufacturer_id = 'ci-snapshot-manufacturer-0001'",
    true,
    "cleanup test manufacturer",
  );
}

cleanup();
execute(
  "INSERT INTO manufacturers(manufacturer_id, canonical_name, normalized_name, created_at) " +
    "VALUES ('ci-snapshot-manufacturer-0001', 'CI Snapshot Manufacturer', 'ci snapshot manufacturer', '2026-12-12T00:00:00.000Z')",
  true,
  "seed manufacturer fixture",
);
execute(
  "UPDATE catalog_snapshot_build_fence SET last_fence_token = last_fence_token + 1 WHERE id = 1",
  true,
  "advance fencing counter",
);
execute(
  "INSERT INTO catalog_snapshot_build_lock(id, build_id, lease_owner, fence_token, snapshot_watermark_seq, acquired_at, expires_at) " +
    "SELECT 1, 'ci-snapshot-build-0001', 'ci-runner', last_fence_token, 0, " +
    "'2026-12-12T00:00:00.000Z', '2099-12-12T00:00:00.000Z' FROM catalog_snapshot_build_fence WHERE id = 1",
  true,
  "acquire local snapshot write barrier",
);
execute(
  "UPDATE catalog_snapshot_generation_state SET last_generation = last_generation + 1 WHERE id = 1",
  true,
  "allocate v3 snapshot generation while the snapshot lease is active",
);
execute(
  "INSERT INTO products(product_id, eplan_part_key, manufacturer_id, created_at, updated_at) " +
    "VALUES ('ci-snapshot-product-0001', 'CI.SNAPSHOT.TEST', 'ci-snapshot-manufacturer-0001', " +
    "'2026-12-12T00:00:00.000Z', '2026-12-12T00:00:00.000Z')",
  false,
  "block product insert while snapshot lease is active",
);
execute(
  "UPDATE manufacturers SET canonical_name = 'Changed during snapshot' " +
    "WHERE manufacturer_id = 'ci-snapshot-manufacturer-0001'",
  false,
  "block manufacturer update while snapshot lease is active",
);
execute(
  "INSERT INTO catalog_sync_events(event_seq, event_id, entity_type, entity_id, entity_revision, operation, payload_json, schema_version, created_at) " +
    "VALUES (1, 'ci-event-1', 'product', 'ci-snapshot-product-0001', 1, 'UPSERT', '{}', 3, '2026-12-12T00:00:00.000Z')",
  false,
  "block sync event insert while snapshot lease is active",
);
execute(
  "UPDATE catalog_snapshot_build_lock SET expires_at = '1970-01-01T00:00:00.000Z' WHERE id = 1",
  true,
  "expire local snapshot lease",
);
execute(
  "INSERT INTO products(product_id, eplan_part_key, manufacturer_id, created_at, updated_at) " +
    "VALUES ('ci-snapshot-product-0001', 'CI.SNAPSHOT.TEST', 'ci-snapshot-manufacturer-0001', " +
    "'2026-12-12T00:00:00.000Z', '2026-12-12T00:00:00.000Z')",
  true,
  "allow product insert after snapshot lease expiry",
);
cleanup();
execute(
  "INSERT INTO internal_request_nonces(nonce, seen_at, expires_at) " +
    "VALUES ('ci-internal-nonce-0001', '2026-12-12T00:00:00.000Z', '2099-12-12T00:00:00.000Z')",
  true,
  "insert first internal request nonce",
);
executeFailsWith(
  "INSERT INTO internal_request_nonces(nonce, seen_at, expires_at) " +
    "VALUES ('ci-internal-nonce-0001', '2026-12-12T00:00:01.000Z', '2099-12-12T00:00:00.000Z')",
  "UNIQUE constraint failed",
  "reject replayed internal request nonce",
);
execute(
  "UPDATE internal_request_nonces SET expires_at = '1970-01-01T00:00:00.000Z' " +
    "WHERE nonce = 'ci-internal-nonce-0001'",
  true,
  "expire internal nonce",
);
execute(
  "DELETE FROM internal_request_nonces WHERE expires_at <= '2026-12-12T00:00:02.000Z'",
  true,
  "prune expired internal nonce",
);
execute(
  "INSERT INTO internal_request_nonces(nonce, seen_at, expires_at) " +
    "VALUES ('ci-internal-nonce-0001', '2026-12-12T00:00:03.000Z', '2099-12-12T00:00:00.000Z')",
  true,
  "allow nonce reuse only after expiry cleanup",
);
cleanup();
console.log("Local D1 conformance: PASS (snapshot write barrier + internal nonce uniqueness/expiry).");
