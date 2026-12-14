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
| `data_watermark` | `data_watermark_seq` | **Never expose the integer.** Use an opaque authenticated token bound to snapshot + internal sequence, or persist a separately issued token. |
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
4. Generate an opaque watermark token using a server-held HMAC key over a domain-separated tuple such as `snapshot_id || data_watermark_seq`; never serialize the raw sequence.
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

## 6. Current execution boundary

No D1 migration, schema write, remote D1/R2 operation, Worker route, secrets, deployment, customer activation or publication action is implemented by this document. The existing customer catalogue routes remain fail-closed. This is a review/design gate only.
