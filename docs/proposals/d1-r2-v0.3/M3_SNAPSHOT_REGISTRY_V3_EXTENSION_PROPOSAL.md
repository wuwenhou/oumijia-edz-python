# M3 Snapshot Registry v3 Extension — Migration Proposal

**Status: PROPOSAL ONLY / NOT AN EXECUTABLE MIGRATION / OWNER + WORKSTREAM APPROVAL REQUIRED.**

This proposal supplies a concrete schema evolution for the registry gaps documented in `M3_SNAPSHOT_REGISTRY_WIRE_RECONCILIATION.md`. No migration file was created or applied.

## 1. Proposed fields

| Table | Field | Proposed type | Purpose |
|---|---|---|---|
| `catalog_snapshots` | `generation` | `INTEGER NULL` during compatibility period | Positive monotonically increasing generation for the new v3 customer-wire cohort. |
| `catalog_snapshot_shards` | `payload_ref` | `TEXT NULL` during compatibility period | Random opaque API resolver ID; unique across shard rows. Never an R2 key. |

Existing historical rows remain NULL and are not backfilled automatically. A READY snapshot with missing generation or any shard with missing payload_ref is not eligible for the new customer snapshot endpoint. This makes rollout fail closed.

## 2. Proposed migration shape (illustrative SQL only)

```sql
ALTER TABLE catalog_snapshots ADD COLUMN generation INTEGER;
ALTER TABLE catalog_snapshot_shards ADD COLUMN payload_ref TEXT;

CREATE UNIQUE INDEX idx_snapshot_generation_v3
  ON catalog_snapshots(schema_version, generation)
  WHERE generation IS NOT NULL;

CREATE UNIQUE INDEX idx_snapshot_shard_payload_ref_v3
  ON catalog_snapshot_shards(payload_ref)
  WHERE payload_ref IS NOT NULL;

CREATE TRIGGER trg_snapshot_v3_ready_requires_generation
BEFORE UPDATE OF snapshot_state ON catalog_snapshots
WHEN NEW.snapshot_state='READY' AND OLD.snapshot_state='BUILDING'
 AND (NEW.generation IS NULL OR NEW.generation<=0)
BEGIN SELECT RAISE(ABORT,'v3 READY snapshot requires positive generation'); END;

CREATE TRIGGER trg_snapshot_v3_ready_requires_payload_refs
BEFORE UPDATE OF snapshot_state ON catalog_snapshots
WHEN NEW.snapshot_state='READY' AND OLD.snapshot_state='BUILDING'
 AND EXISTS (SELECT 1 FROM catalog_snapshot_shards s
             WHERE s.snapshot_id=NEW.snapshot_id
               AND (s.payload_ref IS NULL OR length(s.payload_ref)<16))
BEGIN SELECT RAISE(ABORT,'v3 READY snapshot requires opaque shard payload_refs'); END;
```

This is a design sketch only. Exact D1-supported trigger/index syntax and migration-copy tests must be verified in local Miniflare. It must not be applied to a remote database without separate approval.

## 3. Generation assignment

- Assign only while the existing global snapshot build fence is held.
- Compute `MAX(generation) + 1` within the same `schema_version` cohort; insert the new BUILDING snapshot with that generation.
- A unique index prevents duplicate generations in one schema cohort.
- Generation is immutable once set; no generation may be silently changed or reused.
- Existing READY rows with generation NULL are not upgraded in place. A new v3 generation is built from a valid source watermark. The exact `previous_snapshot_id` rule for the first v3 snapshot must be agreed.

## 4. Opaque payload_ref

- Generate at build time with a cryptographically secure random source (at least 128 random bits), exactly `pr1_` + base64url(16 random bytes) (22 URL-safe characters).
- A pure generator/validator now exists in `snapshot/payload-ref.ts` (`createSnapshotPayloadRef`, `isSnapshotPayloadRef`, `assertSnapshotPayloadRef`; commit `a90f847`). The registry→wire adapter now enforces this exact format (commit `97246d0`).
- The generator/validator is local candidate code only; persist the generated value on `catalog_snapshot_shards.payload_ref` under an approved migration and enforce global uniqueness. The registry-to-wire adapter enforces this exact `pr1_` format (commit `97246d0`); the adapter suite contains an invalid-format rejection test (commit `a503b3d`).
- The customer receives only this reference. The resolver queries by payload_ref, joins to its parent snapshot, and requires parent state READY plus matching schema/client/session policy.
- Keep `object_key` private. Never encode an object key or presigned URL inside payload_ref.
- Make payload_ref immutable after the shard is registered. Do not regenerate it on repeated GETs.

## 5. Opaque watermark token

Do not add or expose a raw `data_watermark_seq` field in the public contract. Candidate token:

`w1_` + base64url(HMAC-SHA256(key_v1, UTF8("oumijia.snapshot-watermark.v1\0" + snapshot_id + "\0" + data_watermark_seq)))`.

- Use a dedicated Worker secret/key version and constant-time MAC construction; never use a general License Server signing key without an explicit security review.
- The prefix `w1_` supports key rotation/versioning. The token is stable for a given snapshot and committed watermark, but reveals neither the sequence nor internal event identifiers.
- The token is metadata in the manifest, not a D1 cursor and not accepted as an authorization credential.

Implementation candidate now exists in `snapshot/watermark-token.ts`: `createSnapshotWatermarkToken()` and `verifySnapshotWatermarkToken()` use Web Crypto HMAC-SHA-256 with domain separation, version prefix `w1_`, and URL-safe base64 output. `tests/snapshot-watermark-token.test.ts` verifies determinism, no clear sequence/snapshot ID in the output, cross-snapshot/sequence/key rejection, malformed token rejection and invalid sequence handling. Cloudflare run [49215575607](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49215575607) passed **17/17 Vitest files, 142/142 tests**, plus typecheck, local Miniflare migrations and snapshot write-barrier/nonce conformance. The payload_ref generator/validator adds 3 tests; adapter strict-format coverage is included.

A shared cross-language known-answer fixture also exists in each repo at `snapshot_watermark_v1_golden.json`: snapshot `snapshot_golden_01`, sequence `123`, public test key, token `w1_iR2wGBGtOo3s6hbtSKsbT4V1I_MyHbVQZUxTFrGssc4`. Backend CI [49285833924](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49285833924) and Windows CI [49285417971](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/actions/runs/49285417971) independently reproduce the same HMAC bytes. The fixture key is never for production.

This is a helper/test only. The HMAC key is not configured in Worker secrets and the helper is not wired to an API route or D1 registry. Key provisioning, key rotation and route integration remain separate review/approval gates.

## 6. Wire checksum and internal checksum separation

- Preserve current `catalog_snapshots.manifest_sha256` semantics for the internal registry manifest unless a separately approved data migration changes its meaning.
- Build `SnapshotWireManifest` from an immutable READY row + complete shard rows and opaque payload refs.
- Map internal compression `zip` to wire codec `zip-deflate`; reject `zstd` and `none` for the first integration.
- Normalize `generated_at` to the approved `generated_at_utc` second-precision canonical form.
- Serialize with `serializeSnapshotWireManifest()` and calculate the external SHA-256 over those exact bytes. Return these exact bytes (base64) and the external digest in the API envelope. Never copy the internal `manifest_sha256` into the external digest field.
- Since a READY snapshot and its shards are immutable, the wire bytes and external digest must be deterministic. Cache or persist the external digest only if its invalidation and immutability invariants are formally specified.

## 7. Release gates

1. Backend, Cloudflare and Windows ACCEPT / CHANGE REQUIRED on field names, generation semantics, payload_ref format and watermark token.
2. Local Miniflare migration-copy tests on old nullable rows and new v3 rows.
3. Tests for generation uniqueness/immutability, payload_ref uniqueness/immutability, READY eligibility, and historical READY snapshots with NULL fields remaining unservable.
4. Wire adapter tests against real D1 query result shapes, including ZIP-only, totals, canonical timestamps and exact-byte external hash.
5. Windows `HttpSnapshotTransport` + `SnapshotManifest.Parse` consumes the exact Cloudflare-generated manifest fixture byte-for-byte.
6. Resolver tests prove cross-snapshot payload_ref denial, READY-only serving, session/client-version enforcement, URL expiry, host allow-list, required headers and no bearer forwarding.
7. Only after all approvals may a migration or customer route be implemented; remote migration/deployment remains a separate approval.

## 8. Current boundary

No schema or data has been changed by this proposal. No migration has been added to the active migration chain, no remote D1/R2 has been touched, no Worker route has been enabled or deployed, and no customer traffic can use this path yet.
