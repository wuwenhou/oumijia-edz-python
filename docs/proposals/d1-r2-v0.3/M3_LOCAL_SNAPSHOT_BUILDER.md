# Local M1 → Windows catalog snapshot builder

**Status: LOCAL CANDIDATE / SYNTHETICALLY TESTED / NOT A PRODUCTION EXPORTER.**

The builder prepares the Windows catalog_records SQLite shards from a **local copy** of the M1 SQLite database. It exists to make the data-projection and Windows shard format executable before any D1 exporter or Worker route is authorized.

It does not connect to Cloudflare, D1, R2, a Worker, Telegram or the License Server. It never writes to the source M1 database. It does not upload or publish its output.

## Command

Run the separate historical-key audit first when reviewing the database:

\`\`\`bash
python -m edzbot.filename_key_audit --database ./catalog-m1-copy.sqlite
\`\`\`

Then create a new output directory:

\`\`\`bash
python -m edzbot.catalog_snapshot_builder \\
  --database ./catalog-m1-copy.sqlite \\
  --output ./local-catalog-snapshot \\
  --snapshot-id local-snapshot-20261214-01 \\
  --generation 1 \\
  --min-client-version 0.8.0.8 \\
  --data-watermark w1_iR2wGBGtOo3s6hbtSKsbT4V1I_MyHbVQZUxTFrGssc4 \\
  --max-rows 500
\`\`\`

--max-rows is mandatory and is a caller-selected local test/build parameter, not a production capacity limit. The output directory must not already exist. --data-watermark is required and must match `w1_` + 43 base64url characters. Obtain it from the trusted HMAC watermark helper; do not use a raw database sequence or invent a production token.

## Output

- manifest.json: schema v3, canonical compact UTF-8 JSON with exact manifest fields.
- shard-NNNNN.zip: one ZIP-Deflate archive per shard, containing exactly shard-NNNNN.sqlite.
- build-report.json: row/shard/byte totals, manifest SHA-256, historical-key audit digest and explicit empty arrays for remote operations, database mutations and production actions.

The ZIP payload SHA-256 and byte length are calculated after final archive bytes are written. The manifest contains an opaque payload_ref, not an R2 key or URL. The builder now requires an externally supplied `w1_` watermark token with exactly 43 base64url characters after the prefix; the CLI `--data-watermark` argument is mandatory. The local builder validates format only and does not possess the HMAC secret or authenticate token contents. The sample token above comes from the public conformance vector and is not an authenticated production watermark. Never reuse its test key/token for a real snapshot. The builder now emits random `pr1_` references made from 128 cryptographically random bits (base64url, 22 characters after the prefix), matching the Cloudflare helper and strict wire adapter. The Python API accepts an optional caller-supplied `payload_refs` list for deterministic test/rebuild scenarios; normal builds generate fresh references and validate count, format and uniqueness. It does not contain an embedded self-hash; the report carries the SHA-256 over exact manifest.json bytes for local verification.

## Projection and fail-closed rules

1. The builder opens a local SQLite file in read-only mode, sets PRAGMA query_only=ON, and starts a read transaction.
2. It runs the historical filename-key audit and proceeds only on MATCH. An empty catalogue, any mismatch, missing schema/view, invalid value or ambiguous projection aborts.
3. v_catalog_searchable is reduced to distinct artifact/publication/version anchors; artifact_product_links is then expanded to PRIMARY and RELATED rows.
4. record_id = version_id + ':' + product_id. Duplicate IDs fail closed.
5. PRIMARY product quarantine is rejected; unresolved RELATED product quarantine is marked is_conflict_hidden=1 and is never downloadable.
6. Download capability is matched by version_id, because v_catalog_downloadable is derived from the PRIMARY-only v_catalog_searchable view.
7. C8 availability maps blob state plus boolean recoverable-source / queued-refill facts. No Telegram source references, R2 object keys, blob IDs, job IDs or lease IDs are projected.
8. Rows are sorted by UTF-8/BINARY record_id and partitioned into contiguous row-count shards. No capacity ceiling is asserted by the builder.
9. The customer shard table contains only the Windows-approved catalog_records fields. The Windows client finalizes its local indexes and FTS5 tables after installing the snapshot.

## Candidate fields still awaiting acceptance

- part_key_norm, manufacturer_norm and description_norm use the Python Unicode 15.1 candidate search normalizer in this builder. Cross-runtime normalization is not yet frozen; the Windows/.NET and Worker compatibility evidence remains a gate.
- eplan_version_build is intentionally NULL until its exact public rendering is agreed.
- updated_at currently takes the maximum of artifact, publication, product and artifact-metadata update timestamps. The exact public timestamp source set remains a review item.
- Description/EAN fallback currently prefers non-empty artifact metadata, then the linked product field; this is a candidate mapping, not a workstream approval.

The builder output is therefore a local integration artifact for review/testing. Do not publish it to customers until IA-09/IA-10 are accepted, historical-key compatibility is verified on the owner-provided local copy, the final manifest/codec/payload-ref contract is approved, and the snapshot is built from an approved consistent source cut.

## Test evidence

tests/test_catalog_snapshot_builder.py uses only a synthetic SQLite fixture. It checks:
- read-only source preservation;
- PRIMARY/RELATED expansion and stable record identity;
- RELATED quarantine hiding and download denial;
- ZIP member names, SHA-256, exact sizes and manifest totals;
- refusal to build when historical filename keys mismatch;
- refusal to build duplicate record identities or overwrite an existing output directory.

Backend Actions run [49285833924](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49285833924) passed **97 tests + 71 subtests** on CPython 3.13.18 / Unicode 15.1.0. Tests additionally confirm random `pr1_` references are correctly shaped/unique, supplied references must have the exact format/count and be unique, and explicitly supplied references preserve byte-identical manifest + ZIP shard rebuilds. No historical or production SQLite database has been scanned; no real snapshot has been produced.
