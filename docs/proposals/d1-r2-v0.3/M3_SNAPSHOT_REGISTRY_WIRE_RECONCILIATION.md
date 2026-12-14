# M3 Snapshot Registry ↔ Windows Wire Manifest Reconciliation

**Status: DESIGN BLOCKER / PROPOSED MAPPING ONLY / NO MIGRATION OR ROUTE IMPLEMENTED.**

This note records the schema gap found while comparing the existing Cloudflare snapshot publisher/registry with the Windows HTTP transport and schema-v3 wire-manifest contract.

## 1. Existing internal D1 registry

The M1 D1 migration currently defines `catalog_snapshots` with: `snapshot_id`, `schema_version`, `generated_at`, `record_count`, `previous_snapshot_id`, `data_watermark_seq` (internal integer), `total_bytes`, `manifest_sha256`, `minimum_client_version`, `snapshot_state`.

`catalog_snapshot_shards` has: `snapshot_id`, `shard_number`, `object_key` (internal/private), `sha256`, `size_bytes`, `row_count`.

The current Cloudflare internal `snapshot/manifest.ts` model differs from the wire manifest. It includes `catalog_schema_version`, `generated_at`, internal `data_watermark`, `asset_format`, compression (`zstd | zip | none`), and an internal `manifest_sha256`. `createSnapshotManifest()` calculates that internal checksum over canonical JSON of the draft fields (excluding the checksum itself). `publishSnapshot()` validates uploaded R2 object checksums, registers private object keys, and changes BUILDING → READY under the snapshot build fence.

## 2. Windows / customer wire manifest

The schema-v3 wire manifest in `snapshot/wire-manifest.ts` and the Windows parser expects these exact top-level properties, in fixed order:

`schema_version, contract_version, snapshot_id, generation, generated_at_utc, record_count, total_bytes, previous_snapshot_id, min_client_version, data_watermark, shards`.

Each wire shard requires: `number, sha256, size_bytes, row_count, codec, payload_ref`.

The external `manifest_sha256` is SHA-256 over the **exact canonical UTF-8 wire bytes**. It is not an embedded manifest field.

## 3. Concrete mismatch

| Wire field | Possible internal source | Finding / required decision |
|---|---|---|
| `schema_version` | `catalog_snapshots.schema_version` | Direct mapping; verify it equals supported wire schema v3. |
| `contract_version` | Constant | Candidate constant `m3-snapshot-v1`; freeze with the DTO. |
| `snapshot_id` | `catalog_snapshots.snapshot_id` | Direct opaque mapping. |
| `generation` | None | **Missing from D1 registry.** Add a monotonic stored generation in an approved migration, or define and prove an unambiguous chain-derived value. Do not silently invent `1`. |
| `generated_at_utc` | `generated_at` | Normalize to canonical UTC-second wire form; freeze precision/truncation semantics. |
| `record_count`, `total_bytes`, `previous_snapshot_id` | Same D1 fields | Direct mapping after integrity checks. |
| `min_client_version` | `minimum_client_version` | Rename in wire mapping only. |
| `data_watermark` | `data_watermark_seq` | **Never expose the integer.** Use the versioned HMAC-SHA-256 token `w1_` + 43 base64url characters, bound to snapshot + internal sequence. Never persist or expose a raw sequence in the wire manifest. |
| shard `number` | `shard_number` | Direct mapping. |
| shard SHA/size/rows | Same D1 fields | Direct mapping, but re-check exact object bytes before READY/publication. |
| shard `codec` | Snapshot compression | Only map ZIP to `zip-deflate`; zstd is disabled for the first integration. |
| shard `payload_ref` | None | **Missing from D1 registry.** Add an opaque resolver reference (unique per shard) or define a cryptographically authenticated deterministic reference format. Never expose `object_key`. |
| out-of-band `manifest_sha256` | Existing `manifest_sha256` | **Do not reuse blindly.** Current stored value is the internal manifest checksum; wire SHA is over exact serialized wire bytes. Compute from the exact canonical wire bytes and either persist separately or deterministically regenerate and compare. |

## 4. Recommended closure design (not authorized for migration)

Preferred candidate:
1. Keep the existing private `object_key` column internal.
2. Add a monotonic `generation` value to the snapshot registry, with a uniqueness/monotonicity rule within the supported schema cohort.
3. Add a non-numeric opaque `payload_ref` per registered shard, unique across READY snapshots; only the resolver maps it to the internal `snapshot_id + shard_number + object_key`.
4. Generate an opaque watermark token using a server-held HMAC key over the domain-separated bytes `oumijia.snapshot-watermark.v1\0` + snapshot ID + `\0` + decimal data_watermark_seq; emit exactly `w1_` + 43 base64url characters. Never serialize the raw sequence.
5. Construct the wire object from the verified READY registry row and shard rows, using only `zip-deflate`.
6. Serialize through `serializeSnapshotWireManifest()`; calculate SHA-256 over those exact bytes; return the base64 bytes and the external digest in the standard API envelope. Do not expose the internal checksum as if it were the wire checksum.
7. Resolver accepts `payload_ref` only after authenticating the session and client version, confirming its snapshot is READY, and checking that the resolved shard is part of that exact manifest. It returns a short-lived GET URL plus matching SHA/size/required headers. Object storage never receives the API bearer token.

Alternative deterministic payload_ref/HMAC schemes are acceptable only with a clear versioned token format, key rotation, anti-enumeration properties and bounded lookup tests.

## 5. Required local/mock test gates

Before any customer route is connected:
- round-trip an internal READY snapshot row + shard rows into the exact Windows wire manifest;
- verify exact byte order/serialization and the out-of-band digest;
- ensure payload_ref cannot resolve a BUILDING/FAILED/RETIRED snapshot or a shard from another snapshot;
- ensure data_watermark is opaque and does not leak the D1 sequence;
- ensure ZIP is mapped only to zip-deflate, with zstd rejected;
- verify storage URL expiry, allowed host and no bearer forwarding;
- verify missing generation/payload_ref or wrong internal checksum fails closed;
- cross-test the same bytes with Windows SnapshotManifest.Parse and Backend wire fixture parsing.

## 6. Pure adapter candidate and test evidence

The Cloudflare branch now includes `snapshot/registry-wire-adapter.ts` and `tests/snapshot-registry-wire-adapter.test.ts` (adapter commit `5a6a3bd`, strict payload-ref validation `97246d0`, tests `8bb7af9` / `a503b3d`). It enforces the exact 128-bit `pr1_` payload-ref format generated by `snapshot/payload-ref.ts`. The adapter is intentionally pure: it accepts a normalized READY registry row plus shard rows that already contain a positive `generation`, opaque `data_watermark_token`, and opaque `payload_ref`; it does not query D1, use `object_key`, sign URLs, or serve routes. It maps only internal `zip` compression to wire `zip-deflate`, ignores the legacy internal manifest checksum, serializes through `serializeSnapshotWireManifest()`, and hashes the exact canonical bytes. It fails closed for non-READY snapshots, missing/invalid generation or watermark, unsupported compression, missing/duplicate payload refs, parent mismatch, invalid shard sequence, and totals/hash errors.

Cloudflare Actions run [49285201760](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49285201760) SUCCESS: **18/18 Vitest files, 161/161 tests**, TypeScript typecheck, migration-copy verification, local Miniflare migration application, and snapshot write-barrier/internal nonce conformance PASS. The 8 adapter tests use synthetic normalized registry rows and do not prove that the present D1 schema can supply the required values. The HMAC watermark helper is also tested (5 cases) but is not wired to a Worker secret or route. The D1 migration still lacks `generation` and `payload_ref`; no route or migration was added.

## 7. Current execution boundary

The shared HMAC known-answer fixture `snapshot_watermark_v1_golden.json` is committed in all three repositories. It fixes `snapshot_golden_01`, sequence `123`, test-only key hex `303132...6466`, and token `w1_iR2wGBGtOo3s6hbtSKsbT4V1I_MyHbVQZUxTFrGssc4`; Backend [49285833924](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49285833924), Cloudflare [49285201760](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49285201760) and Windows [49285417971](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/actions/runs/49285417971) independently compute it. The test key is public conformance data only.

The pure HMAC helper now lives at `snapshot/watermark-token.ts`; it creates/verifies a versioned `w1_` token from a domain-separated HMAC-SHA-256 over snapshot ID + internal sequence, without serializing the sequence. Its test file is `tests/snapshot-watermark-token.test.ts`. No HMAC key has been provisioned/configured in Worker secrets, and the helper is not wired to a route.

No D1 migration, schema write, remote D1/R2 operation, Worker route, secrets, deployment, customer activation or publication action is implemented by this document. The existing customer catalogue routes remain fail-closed. This is a review/design gate only.
