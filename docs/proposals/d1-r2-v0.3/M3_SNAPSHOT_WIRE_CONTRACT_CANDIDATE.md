# M3 Snapshot Wire Contract — Windows Candidate

**Status: CANDIDATE / NOT FROZEN.** This document turns AGENT-01's Windows contract note into a Cloudflare-side parser and conformance-test candidate. It does not authorize Worker routes, D1/R2 resources, deployment or Tool runtime integration.

Source proposal:
- Windows branch: `agent/m3-windows-catalog-client`
- Commit: `7876be8e4ab0d59c1e823cf842e69ef5fab5d000`
- Note: `docs/research/M3_WINDOWS_INTEGRATION_CONTRACT.md`

## 1. Wire manifest candidate

The Cloudflare candidate validator is implemented in `src/snapshot/wire-manifest.ts`. The candidate JSON object has exactly these top-level properties, in this order:

1. `schema_version`
2. `contract_version`
3. `snapshot_id`
4. `generation`
5. `generated_at_utc`
6. `record_count`
7. `total_bytes`
8. `previous_snapshot_id`
9. `min_client_version`
10. `data_watermark`
11. `shards`

Each shard object has exactly these properties, in this order:

1. `number`
2. `sha256`
3. `size_bytes`
4. `row_count`
5. `codec`
6. `payload_ref`

Serialization candidate: compact JSON, fixed property order, UTF-8 without BOM, no trailing whitespace/newline. Integers only; timestamps are RFC3339 UTC seconds with a literal Z. Unknown and missing properties are rejected. This validator accepts schema version 3 only. Its current candidate resource ceilings are 2 MiB for the full manifest and 2,048 shard descriptors; these are defensive implementation limits, not yet jointly approved contract values.

There is **no manifest self-hash field**. The trusted transport supplies the expected manifest SHA-256 separately. The verifier calculates SHA-256 over the exact received bytes **before** UTF-8 decode or JSON parsing; it does not reserialize and hash a reconstructed object. Duplicate JSON member names are rejected before JSON.parse because standard JSON.parse silently accepts duplicate names. The duplicate-key scanner also enforces a maximum JSON nesting depth of 32 so malformed deeply nested input fails with a controlled manifest error rather than exhausting the Worker call stack.

## 2. Shard candidate

- Stable shard sequence: zero-based contiguous `number`.
- `sha256` and `size_bytes` describe the exact served payload bytes (ZIP archive).
- `row_count` describes rows in the SQLite database contained by that ZIP.
- First-integrator codec candidate: `zip-deflate`; Zstandard is rejected/disabled.
- ZIP archive candidate: one entry named `shard-{number:D5}.sqlite`, Deflate method 8, no encryption, no directory entries. For numbers above 99999, D5 formatting naturally widens; there is no truncation.
- `payload_ref` is an opaque API reference; numeric-only sequence values, URLs, query strings and fragments are rejected. It is not an R2 key, bucket path, signed URL or credential. The endpoint that resolves it remains to be agreed.
- A snapshot manifest must contain at least one shard, even when a zero-row/zero-byte object would otherwise be arithmetically consistent.
- Each integer and the accumulated `record_count` / `total_bytes` sums must remain within JavaScript's safe-integer range (`Number.MAX_SAFE_INTEGER`).

## 3. Snapshot projection and filename key

The source of truth for the proposed customer SQLite projection and filename vectors is the Windows note above. Cloudflare/Backend still need to approve:
- the exact `catalog_records` projection and whether `record_id` maps to an existing stable catalogue artifact ID;
- shard range semantics (membership by disjoint record_id ranges vs global sort order);
- the canonical `filename_key_v1` wire value. Windows proposes `@edz-file:` + NFC(basename).lower(); existing D1 storage was previously documented without the prefix. A backwards-compatible wire transform is possible without rewriting historical D1 values, but Backend must explicitly approve the physical-storage/wire-projection distinction before implementation.
- `payload_ref` resolution, snapshot auth, export page DTO and opaque watermark semantics.

## 4. Filename-key compatibility candidate\n\nCloudflare added `src/catalog/filename-key-v1.ts` with the Windows-proposed golden vectors. The proposed mapping is:\n\n- **Wire/API value:** `@edz-file:` + NFC(basename).lower().\n- **Existing D1 indexed value:** NFC(basename).lower() without a prefix (unchanged historical storage).\n- **Read projection:** add the sentinel when emitting `filename_key_v1` to a customer.\n- **Search:** strip the sentinel before binding the prefix range against the existing prefixless D1 index.\n\nThis preserves existing M1 values and allows the public wire contract to use the Windows representation. It is only a compatibility candidate; Backend must approve that D1's prefixless column is an internal storage representation and the wire DTO is canonical. The helpers are intentionally not connected to repository SQL yet.\n\n## 5. Implementation boundary

The new parser is a parallel candidate and does not replace the existing `manifest.ts` / registry flow. Existing registry calls still consume the earlier M3 draft manifest. No production/public route uses either schema. The candidate test file now has 28 cases and validates strict UTF-8, exact bytes, external digest, duplicate/unknown/missing properties, types, timestamps, safe-integer totals, non-empty shard lists, opaque non-numeric payload references, ZIP entry naming and rejection of legacy raw `deflate` wire codec. The 28-case candidate suite is covered by Actions run `49136485569` (SUCCESS) on code/test commit `ee69056`.

## 5. Acceptance gates

1. Backend and Windows approve the field names, field order, codec literal and exact timestamp format.
2. Backend and Cloudflare agree the manifest SHA-256 is transport metadata and specify its authenticated binding to the manifest bytes.
3. Backend + Cloudflare approve the SQLite projection, record identity, sort/shard boundaries and filename-key storage/wire mapping.
4. Windows adds duplicate/unknown/missing-property parser tests and passes the same malformed corpus.
5. Only after the above may the candidate replace the old manifest registry interface; public routes remain disabled until token/revocation/reservation DTOs and supported-client policy are approved.
