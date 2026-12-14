# M3 Integration Alignment

**Coordinator status:** The three M3 workstreams have delivered prototype/candidate artifacts on their existing branches. The cross-workstream API/DTO is **NOT FROZEN**, release qualification is **NOT APPROVED**, and no runtime/production integration is authorized by this document.

Last reviewed: 2026-12-14 (UTC).

## Current remote baselines

| Workstream | Branch / verified refs | Latest verified CI result |
|---|---|---|
| Cloudflare | `agent/m3-cloudflare-d1-workers-r2`; code/test tip `ac7759c90db97d0c2d3b09a3ead2577c8d96fb53` | Run [`49284087907`](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49284087907) SUCCESS: 18/18 Vitest files, **160/160 tests**, TypeScript typecheck, local Miniflare migrations and snapshot write-barrier/nonce conformance. Includes strict `pr1_` and `w1_` token formats, registry→wire adapter, HMAC/payload-ref helpers, resolver security suite and shared v3 golden vector. Customer routes remain fail-closed. |
| Backend | `agent/m3-license-server-telegram-sync`; test/CI tip `0d91bb449cb55bf128c5d82835c208cca7a58d71` | Run [`49283963981`](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49283963981) SUCCESS: **96 passed, 71 subtests passed** on CPython 3.13.18 / Unicode 15.1.0. Includes read-only historical-key audit, IA-09 projection/C8, builder `pr1_` validation, strict `w1_` watermark validation, deterministic rebuild and shared v3 golden-byte/hash/order tests. |
| Windows | `agent/m3-windows-catalog-client`; test tip `4a0da3adda39037f31e77f50b6914a8969f86183` | Run [`49284027678`](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/actions/runs/49284027678) SUCCESS: .NET Framework 4.8 x64 **135/135 PASS, 0 FAIL, 0 SKIP**. Enforces strict `pr1_` payload-ref and `w1_` HMAC watermark formats, with unsupported-version/length negative tests. |

No branch was merged to `main`.

## Evidence and verification status

| Workstream | Verified / reported evidence | Current qualification |
|---|---|---|
| Cloudflare | GitHub Actions run [49284087907](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49284087907) SUCCESS on code/test HEAD `ac7759c`: **18/18 Vitest files, 160/160 tests**. Adds adapter/parser checks requiring exactly `w1_` + 43 URL-safe base64 characters; all strict `pr1_` parser, 9 adapter, 5 HMAC, 3 payload-ref, 14 resolver, golden-vector, TypeScript and local D1 fence/nonce tests pass. | Resolver remains a pure service with mock signer, not a Worker route. D1 still lacks generation/payload_ref; HMAC secret is not configured and refs are not persisted. No remote D1/R2 or deployment. |
| Backend | GitHub Actions run [49283963981](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49283963981) SUCCESS on test HEAD `0d91bb4`: **96 passed, 71 subtests passed**. Includes strict `w1_` watermark validation (version + 43-character HMAC body), random `pr1_` generation/validation, deterministic rebuild, read-only historical-key audit, IA-09 projection/C8 and shared golden-vector checks. | Builder remains local-copy/read-only and synthetic-test only; no historical M1 database audited and no real snapshot produced. |
| Windows | GitHub Actions run [49284027678](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/actions/runs/49284027678) SUCCESS on test HEAD `4a0da3a`: .NET Framework 4.8 x64 **TOTAL=135 PASS=135 FAIL=0 SKIP=0**. Parser now rejects unsupported `w1_` watermark versions/lengths in addition to strict `pr1_` references; shared golden manifest and previous HTTP mock E2E/security tests remain green. | Standalone library + loopback mocks only; no main Tool runtime wiring, EPLAN 2022.0.3 integration, MSI, real Worker/License Server or production E2E. |

## IA-01..IA-08 — Backend protocol correction

The Backend protocol remains **DRAFT**. The coordinator's documentation-only correction `a3e52ce` reconciles the earlier normative text with the agent's IA summary:

| ID | Current documented rule | Remaining qualification |
|---|---|---|
| IA-01 License Key refresh | Explicit License Key re-entry is default; OS-vault persistence requires an owner decision. No silent persistence. | OWNER DECISION: whether to approve optional OS-vault persistence. |
| IA-02 Revocation / outage | Activation, reserve, commit and release always call License Server. Read-only catalogue may locally validate an unexpired token (maximum 1 hour). Downloads fail closed on License Server outage; offline grace defaults to zero. | Worker is not deployed; cross-system revocation and outage tests remain mock-only. Offline grace is OWNER DECISION. |
| IA-03 Quota | `3 / 86400` is explicitly illustrative only. | Quota tiers/window remain OWNER DECISIONS. |
| IA-04 Device ID | Device identity and rebind/lost-device behavior are OWNER DECISIONS. | No device-rebind policy may be enabled without owner approval. |
| IA-05 Reservation | Terminal COMMITTED / RELEASED / EXPIRED; stale rows expire before replay; committing EXPIRED returns internal 409 `RESERVATION_EXPIRED`, RELEASED returns 409 `RESERVATION_NOT_ACTIVE`; public gateway translates only expiry to 410. URL may renew under same reservation only while RESERVED and TTL is shorter than remaining reservation lifetime. | Gateway translation/route is unimplemented. Windows uses `url_expires_at` as the explicit URL-expiry signal and never refreshes on generic 403/404/410; public route still awaits cross-workstream approval. |
| IA-06 Event identity | `ev2_` uses canonical UTF-8 JSON, ASCII object keys, JS-safe integers and a length-prefixed tuple; shared `catalog_event_v2` vector is byte-identical in Backend/Cloudflare (blob SHA `1c49a73fcaa8046ce686459224e4412f1c13acc5`) and verified by both languages. | Backend suite CI PASS includes Python vector test; Cloudflare CI PASS includes TS vector test. Worker event-ingestion endpoint remains unimplemented/disabled. |
| IA-07 Cache fill | Agent receives opaque `job_handle` + scoped one-object `upload_authorization`; no raw R2 `object_key` or bucket credentials. | Actual Worker authorization endpoint/headers/expiry remain proposed, no live R2 operation. |
| IA-08 Snapshot barrier | On `503 SNAPSHOT_BUILD_IN_PROGRESS`, outbox remains PENDING, checkpoint unchanged, Retry-After honored, same event IDs and exact payload bytes replayed; lost fence aborts and no READY. | HTTP/Worker/builder end-to-end remains unrun; prototype/mock evidence only. |

The Backend protocol no longer contains the obsolete local-token/server-call open question, the old `ev_<hash>` identity example, the raw cache-job `object_key`/URL claim DTO, or the literal quota sample. The current Backend event prototype also enforces a JSON-object shape, ASCII object keys and JavaScript safe-integer bounds to keep Python event identity reproducible by a JavaScript Worker; the Worker endpoint and matching conformance tests remain pending. The Backend and Worker require canonical ASCII decimal HMAC timestamps (`0` or 1–12 digits without leading zero), with correctly signed negative tests for `01800000000`; Worker CI run `49137286854` is SUCCESS. The shared synthetic `catalog_event_v2` vector remains byte-identical across Backend and Cloudflare (blob SHA `1c49a73fcaa8046ce686459224e4412f1c13acc5`); Cloudflare CI verifies it and Backend CI verifies it (run `49192080916`). Backend's refreshed no-deploy suite reports 65 passed + 54 subtests. Passing tests do not constitute AGENT-02 protocol acceptance or owner decisions.

## Snapshot wire-manifest candidate — Cloudflare

**Status: CANDIDATE / NOT FROZEN.** Files:
- `cloudflare/edz-edge-worker/src/snapshot/wire-manifest.ts`
- `cloudflare/edz-edge-worker/tests/snapshot-wire-manifest.test.ts`
- `docs/proposals/d1-r2-v0.3/M3_SNAPSHOT_WIRE_CONTRACT_CANDIDATE.md`

Candidate properties:
- Fixed ordered top-level and shard properties; compact UTF-8 JSON, no BOM/whitespace/trailing content.
- No embedded manifest self-hash; trusted expected SHA-256 is supplied out-of-band and checked on exact received bytes before parsing.
- Duplicate keys (including escaped-equivalent names), unknown/missing fields, wrong types, non-integer numbers, bad timestamps and invalid UTF-8 rejected.
- Schema version 3 only; JSON nesting max 32.
- Provisional ceilings: manifest 2 MiB, 2,048 shard descriptors. These are defensive implementation limits, not approved capacity commitments.
- ZIP archive / Deflate method 8; single `shard-NNNNN.sqlite` entry. Wire codec literal candidate: `zip-deflate`. Zstd remains disabled.
- `payload_ref` is an opaque API reference, not a URL, R2 key or numeric-only sequence.
- The candidate remains parallel to the old registry manifest. No Worker route, registry wiring or catalogue SQL integration is made.

A direct schema audit also confirms that the current D1 migration does **not** define a `catalog_records` table; it defines the operational catalogue model (`catalog_artifacts`, publications, versions, evidence, metadata and related tables). Therefore the Windows customer-shard DDL is a separate projection contract, not an exportable table already present in M1/D1. A deterministic projection query/materializer, stable `record_id` mapping, shard partitioning and export endpoint are still required before IA-09 can be implemented. No `catalog_records` table or export path was added.

CI evidence for the source/test follow-up is recorded above. CI does **not** validate remote D1/R2 or deploy the Worker.

## Windows IA-09..IA-11 candidate and parser correction

Windows contract source: `docs/research/M3_WINDOWS_INTEGRATION_CONTRACT.md`.

Windows proposal:
- Customer shard contains only the `catalog_records` projection, not operational M1 tables.
- `record_id` is the only unique record key; SHA remains non-unique.
- Six B-tree indexes and FTS5 unicode61/trigram; local search order `(part_key_norm, record_id)`; shard membership must be disjoint by record_id ranges.
- Manifest exact bytes/property order match the candidate above; no embedded self-hash.
- ZIP archive has exactly one `shard-NNNNN.sqlite` entry, Deflate method 8.
- Download URL stays memory-only; opaque IDs persist; HTTPS/host allow-list/redirect restrictions and size/SHA verification before atomic rename.

Coordinator parser correction was applied on the existing Windows branch:
- `5db77fd`: strict `SnapshotManifest.Parse(bytes, trustedSha256)` implementation and initial parser corpus.
- `4fda4e1`: fixes the property-order mutation regression input.
- `367319c`: updates Windows contract note.
- `d961e58`: bind ZIP entry name to manifest shard number and enforce TypeScript-compatible safe-integer ceilings.
- `a369eef`: enforce opaque payload references in the Windows parser and fixtures.
- `141386a`: finish fixture-key migration and update documentation.
- `50babbc`: align wire edge cases with Cloudflare: only `zip-deflate` is accepted by the strict manifest parser, empty shard lists are rejected, and cumulative row/byte totals must remain within the JavaScript safe-integer ceiling. S-18 now tests the raw-deflate utility directly (not as an accepted wire codec); parser tests expanded to 24.
- `f811925`: reject legacy raw `deflate` in the strict wire parser and test it explicitly.
- `4653ff1`: fix the S-18 test to use a local SQLite command instead of a missing test helper; no runtime changes.

Current parser candidate:
- Verifies trusted SHA-256 over exact received bytes **before** strict UTF-8 decode/parse; rejects BOM.
- Rejects duplicate keys (including Unicode-escaped equivalents), unknown/missing fields, wrong types, decimal/exponent numeric forms, non-canonical property order/whitespace, malformed timestamps, trailing JSON and nesting >32.
- Accepts schema version 3 only; provisional limits 2 MiB / 2,048 descriptors; numeric fields and aggregate totals stay within JavaScript safe-integer range (`9007199254740991`). It rejects empty shard lists and numeric-only `payload_ref` values.
- Requires contiguous shard numbering, matching total rows/bytes within the JavaScript safe-integer ceiling, lower-case SHA, opaque non-numeric `payload_ref`, a non-empty shard list and wire codec `zip-deflate`. Raw deflate is only a direct internal helper test, not a wire codec.
- Before extracting ZIP, checks exactly one entry, Deflate method 8, and exact member name `shard-{number:D5}.sqlite`.

**Test status:** the net48 x64 harness defines 25 strict parser cases (S-P01..S-P25) plus S-20 for ZIP-member binding, D-01..D-22 for download/API-client behavior, and filename-key/provider checks including P-29/P-30 for supplementary-plane prefix boundaries. GitHub Actions run [49192333568](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/actions/runs/49192333568) completed SUCCESS on source/test HEAD `892d039`: **125/125 PASS**, including API envelope parsing and the Unicode filename-key consistency checks. This remains standalone harness evidence; it does not include EPLAN 2022.0.3.

## IA-10 filename identity — shared Unicode 15.1 implementation candidate

**Status: IMPLEMENTED IN ISOLATED LIBRARIES / CI-VERIFIED / NOT FROZEN.**

The three workstreams now contain an identical shared JSON contract:
- Backend + Cloudflare: `contracts/filename_key_v1_unicode_15_1.json`
- Windows: `src/Oumijia.CatalogClient/filename_key_v1_unicode_15_1.json`
- Exact blob SHA in all three repositories: `89c491b3d3bf3e84d50ae691fd5d16381d1007d2` (12,588 bytes).
- Lowercase mapping table SHA-256: `6b5d676001ecf42bc03fb53af7335fe29c076be2bdee6b000f646f2efdf12d6e`.
- Unicode database: CPython 3.13.18 / Unicode 15.1.0; 21 shared golden vectors (including supplementary-plane Deseret case mapping).

Candidate algorithm:
1. Extract basename after the last `/` or `\\`, independent of host OS.
2. Normalize to NFC.
3. Apply the frozen per-scalar lowercase offset map. Only one-scalar lowercase mappings are used; if lowercase expands to multiple scalars (for example U+0130), preserve the original scalar. Mapping is context-free (`ΟΣ` → `οσ`, not contextual final sigma).
4. Do not trim, casefold, strip diacritics or apply compatibility normalization.
5. Wire value = `@edz-file:` + mapped basename. Prefixless index candidate = mapped basename without the sentinel.
6. Store and query the application-computed prefixless value with SQLite/D1 BINARY semantics. SQL `lower()` is not part of the algorithm.

**Additional normalization-runtime qualification (newly identified):** the lowercase table is version-pinned, but NFC is performed by each language runtime. Backend now checks `unicodedata.unidata_version == "15.1.0"` at module import and fails closed with `UNSUPPORTED_FILENAME_KEY_NORMALIZATION_VERSION` otherwise (commit `b83bf4d`, test commit `ac3594c`, run [`49208542096`](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49208542096), 85 passed + 65 subtests). Cloudflare currently calls JavaScript `String.normalize("NFC")`; Windows calls .NET `string.Normalize(FormC)`. Neither implementation declares or checks a Unicode normalization-data version. The 21 shared vectors verify those cases only; they do not establish full Unicode 15.1 NFC table equivalence across runtimes. IA-10 therefore retains an explicit normalization-runtime compatibility gate: either define a frozen, cross-runtime NFC implementation or document/approve a supported-runtime compatibility policy with additional conformance evidence. Do not treat the lowercase-table checksum as proof that NFC is version-pinned.

Code/test status:
- Backend: `edzbot/filename_key_v1.py` and `tests/test_filename_key_v1.py`; CI [`49192080916`](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49192080916) passed 65 tests + 54 subtests. An exhaustive table-reconstruction test on CPython 3.13.18 / UCD 15.1.0 proves the entire frozen one-scalar offset map matches exactly.
- Cloudflare: `filename-key-v1.ts` and Vitest vector/API-prefix tests; API normalization now uses the pinned table; run [`49192220389`](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49192220389) passed **125/125** with migration copy, typecheck and local Miniflare snapshot/nonce checks.
- Windows: `FilenameIdentity` loads and checksum-verifies the shared contract resource; `SqliteCatalogProvider.UpsertRecord` rejects a supplied key that does not match the filename; `SearchPrefixV1` + scalar-aware `PrefixSuccessor` fixes supplementary-plane prefix bounds. Run [`49192333568`](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/actions/runs/49192333568) passed **125/125** on net48 x64.

The migration comment now says app-computed Unicode 15.1 + BINARY; no SQL lowercase is used. The helper is not yet connected to a public customer route or production Tool runtime. Backend, Cloudflare and Windows must still explicitly ACCEPT the Unicode version, single-scalar expansion rule, whitespace behavior and prefixless-storage / sentinel-wire mapping. No data rewrite, new index or migration is authorized. Historical compatibility with stored M1 keys is also unproven: the gate requires recomputing all keys from authoritative filenames and byte-comparing; any mismatches require a separately approved versioned reindex/backfill proposal. No silent rewrite is allowed.

The Backend branch also contains `edzbot/filename_key_audit.py` and a read-only CLI (`python -m edzbot.filename_key_audit --database <local-copy.sqlite>`), documented at `M3_FILENAME_KEY_HISTORICAL_AUDIT.md`. It opens a local SQLite file with URI `mode=ro`, applies `PRAGMA query_only`, scans every `catalog_artifacts` key in BINARY ID order, classifies common historical forms and emits a deterministic digest/bounded mismatch sample. Its tests prove no write and fail-closed exits. CI #49195127277 includes these tests; **no historical or production database has been scanned yet**. Any mismatches still require a separately approved reindex plan.

## IA-09 customer projection — reference-tested candidate, not integrated

The current D1 M1 migration does not create a `catalog_records` table. The Windows shard table is a customer projection of the operational M1 model. The detailed candidate is mirrored in Backend + Cloudflare at `docs/proposals/d1-r2-v0.3/M3_CUSTOMER_CATALOG_PROJECTION_CANDIDATE.md`.

The Backend branch now contains the pure-local reference materializer `edzbot/catalog_projection.py`, its 11 synthetic tests in `tests/test_catalog_projection.py`, and `M3_IA09_PROJECTION_REFERENCE.md` (also mirrored as a document to Cloudflare). Run [49195266892](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49195266892) on current branch HEAD passed these tests as part of **84 passed + 65 subtests**. The reference helper is not connected to any database or route.

The Backend branch contains `edzbot/catalog_snapshot_builder.py`, `tests/test_catalog_snapshot_builder.py` and `M3_LOCAL_SNAPSHOT_BUILDER.md`. It reads only a local M1 SQLite copy read-only, runs the historical-key audit first and requires MATCH, expands PRIMARY/RELATED rows and emits schema-v3 Windows SQLite shards inside one-entry ZIP-Deflate archives plus a manifest/digest report. Builder `payload_ref` now matches Cloudflare's strict `pr1_` + 128-bit base64url format: normal builds generate unique random refs; the Python API accepts an explicit list for deterministic builds, with count/format/uniqueness validation. Run [49216384782](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49216384782) passed **93 tests + 68 subtests**. Tests prove read-only source preservation, RELATED quarantine, shard SHA/size, rejection of bad historical keys/duplicate identities/invalid refs, random ref generation and byte-identical manifest/ZIP rebuild with fixed refs. No real M1 copy has been supplied, no historical DB has been audited and no real customer snapshot has been produced. This is not a D1 exporter, Worker endpoint or publication pipeline.

Windows now has `src/Oumijia.CatalogClient/HttpSnapshotTransport.cs`, `ITrustedSnapshotTransport` and `SnapshotBootstrapper.ApplyLatest(...)`. The draft transport contract is documented in the Windows repository at `docs/research/M3_HTTP_SNAPSHOT_TRANSPORT_CANDIDATE.md`. The Windows doc tip is `bb45bfbb` and records the bearer-isolation, required-header and no-redirect checks. It proposes authenticated API-envelope endpoints: `GET /api/v1/catalog/snapshot/latest` returns base64 exact manifest bytes plus a trusted SHA-256; `GET /api/v1/catalog/snapshot/shards/{payload_ref}` returns a short-lived object URL and matching SHA/size; the binary object GET is streamed only after expiry and host-allow-list checks. Windows run [49212129924](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/actions/runs/49212129924) passed **130/130**, including authenticated HTTP snapshot/search → mock License Key activation → verified EDZ and negative digest/session/host tests. Backend API DTO §8 has a revised candidate at commit `3ff2f46`; it is not yet accepted by all workstreams. Cloudflare route code remains deliberately disabled and does not implement this candidate.

Windows now also has `src/Oumijia.CatalogClient/HttpSnapshotTransport.cs`, `ITrustedSnapshotTransport` and `SnapshotBootstrapper.ApplyLatest(...)`. The draft transport contract is documented in the Windows repo at `docs/research/M3_HTTP_SNAPSHOT_TRANSPORT_CANDIDATE.md`. It proposes authenticated API-envelope endpoints: `GET /api/v1/catalog/snapshot/latest` returns base64 exact manifest bytes plus trusted SHA-256; `GET /api/v1/catalog/snapshot/shards/{payload_ref}` returns a short-lived object URL and matching SHA/size; the binary object GET is streamed only after expiry and host-allow-list checks. Windows run [49212129924](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/actions/runs/49212129924) passed **130/130**, including authenticated HTTP snapshot/search → mock License Key activation → verified EDZ and negative digest/session/host tests. This is transport code/test only: Cloudflare has not implemented these routes, and Backend API DTO §8 currently describes a different manifest response and shard lookup shape. Backend/Cloudflare must resolve that DTO discrepancy before any customer route is implemented.

Important verified design corrections:
- `v_catalog_searchable` emits PRIMARY relations only. The exporter must first reduce it to distinct artifact/publication/version anchors, then join `artifact_product_links` to expand PRIMARY and RELATED links.
- `v_catalog_downloadable` is also derived from the PRIMARY-only searchable view. RELATED download capability must therefore be derived by `version_id` existence, not `version_id + product_id`; a quarantined RELATED row remains hidden and `download_capable=0`.
- C8 availability is mapped using the blob state plus only boolean source-recovery / queued-refill facts; no Telegram source reference, R2 object key, lease ID or job ID enters customer rows.
- Proposed identity remains `record_id = version_id + ':' + product_id`; duplicate IDs, multiple PRIMARY links, quarantined PRIMARY links and duplicate version IDs fail closed.
- The reference partitioner uses caller-supplied row cap, BINARY/UTF-8 record-id sort and contiguous non-overlapping ranges. The cap is a test input, not a production capacity limit.
- The proposal keeps the snapshot fence at watermark W and immutable staged projection requirements.

**Still not executable or accepted:** final SQL/materializer against D1, metadata/EAN fallback order, version-level validation/build fields, search-normalized part/manufacturer/description algorithms, `updated_at` source set, byte/shard capacity, export auth/page DTO, opaque `payload_ref` resolution and workstream acceptance remain open. No `catalog_records` table, export route, migration, remote D1 operation or customer enablement was added.

## IA-11 remaining download / snapshot transport decisions

Still not agreed across workstreams:
- Exact download URL representation (`SigV4` URL versus opaque Worker-resolved reference) and host allow-list.
- Exact URL representation (`SigV4` URL versus opaque Worker-resolved reference), allowed host set, optional required headers and exact redirect policy remain pending. The explicit URL-expiry signal is `url_expires_at`; Windows uses it to GET the same `download_id` only while the reservation is live and never infers URL expiry from generic HTTP status.
- Windows client conforms to the Backend §6 candidate and versioned envelope: POST `/api/v1/downloads` with `Idempotency-Key`; GET `/api/v1/downloads/{download_id}` for same-download renewal; parse the endpoint DTO only from envelope `data`; separate reservation `expires_at` and URL `url_expires_at`; `202 RESERVED` with no URL is not downloadable; only `DOWNLOADING` reaches R2; public 410 `RESERVATION_EXPIRED` is terminal; generic R2 403/404/410 never trigger blind renewal. Net48 x64 run `49192333568` passed 125/125 including D-22 and P-29/P-30. Cloudflare explicitly tests activation POST and download POST remain 405, GET download remains 404 until cross-workstream approval and Worker implementation.
- Authenticated transport binding of the out-of-band manifest SHA.
- Snapshot export auth, bounded page DTO, opaque watermark and `payload_ref` resolution endpoint.
- Exact Worker-scoped one-object cache-fill upload authorization DTO.

## IA-11 snapshot registry ↔ wire-manifest reconciliation — new blocker

A direct comparison of `migrations/d1/0001_catalog_m1.sql`, `snapshot/registry.ts`, `snapshot/manifest.ts`, `snapshot/wire-manifest.ts` and the Windows transport exposed a separate registry mapping gap. The detailed candidate is in `M3_SNAPSHOT_REGISTRY_WIRE_RECONCILIATION.md` (Cloudflare branch).

- `catalog_snapshots` has no `generation` field; v3 wire manifest requires a positive generation. It must not be hardcoded to `1` for successive READY snapshots.
- `catalog_snapshot_shards` has only internal `object_key`, `shard_number`, SHA/size/row_count. It has no opaque `payload_ref`; do not expose `object_key`.
- `data_watermark_seq` is an internal D1 integer; the public wire manifest requires an opaque token. Never serialize the raw sequence.
- Existing internal `manifest_sha256` is produced by `createSnapshotManifest()` over the internal canonical draft object. The Windows wire digest is calculated over exact serialized schema-v3 wire bytes. These are different hashes and must not be conflated.
- Internal compression allows `zstd | zip | none`; first-integration wire parser accepts only `zip-deflate`. The mapping must reject unsupported formats.
- `contract_version` can be a frozen constant only after approval; `generated_at_utc` needs exact canonical UTC-second conversion rules.

The follow-up migration proposal `M3_SNAPSHOT_REGISTRY_V3_EXTENSION_PROPOSAL.md` describes nullable `generation` / `payload_ref` extension fields and fail-closed READY gates, HMAC watermark construction and immutable opaque resolver IDs. It is explicitly proposal-only; old rows remain NULL and unservable until a new approved v3 snapshot is built. No schema change is implemented.

Recommended design is recorded but not implemented: persist a monotonic generation and an opaque unique payload_ref under a separately approved migration; derive an authenticated opaque watermark token without exposing `data_watermark_seq`; serialize the canonical wire manifest and compute its external SHA over exact bytes. Resolver must authenticate session/client version, require a READY snapshot, bind the payload_ref to that exact snapshot/shard and issue only a short-lived object URL. No D1 migration, route, remote R2 or deployment was performed. This is now a hard prerequisite for implementing the customer snapshot route.

The Cloudflare branch contains the pure `snapshot/registry-wire-adapter.ts` mapping candidate and `tests/snapshot-registry-wire-adapter.test.ts` (9 tests; adapter `5a6a3bd`, strict `pr1_` validation `97246d0`, tests `8bb7af9` / `a503b3d`). It maps a normalized READY registry projection to the exact schema-v3 wire object, accepts only ZIP→`zip-deflate`, requires generation and an opaque watermark/payload_ref, ignores the internal manifest checksum, serializes canonical bytes and computes the external SHA over those bytes. It has no D1 query, R2 signer, route or write. The branch also contains `snapshot/watermark-token.ts` and its 5 tests (`b9855f1` / `5161404`) plus `snapshot/payload-ref.ts` and 3 tests (`a90f847` / `b832ad0`), which create/verify an HMAC watermark token and generate/validate random 128-bit `pr1_` references. Neither helper is wired to Worker secrets, D1 writes or API routes. Cloudflare run [49252369527](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49252369527) passed **18/18 files, 158/158 tests**, including the shared exact-byte golden manifest and resolver suite plus typecheck, local migration and snapshot lock/nonce tests. The adapter does not resolve the missing D1 fields; it deliberately fails closed until an approved registry extension supplies them. `M3_SNAPSHOT_REGISTRY_V3_EXTENSION_PROPOSAL.md` sketches generation uniqueness/immutability, random `payload_ref`, HMAC watermark token and exact wire-hash separation. It is documentation only and is not in the migration chain.

The wire parser `snapshot/wire-manifest.ts` now enforces the exact same `pr1_` + 22 URL-safe base64 characters rule, not just a generic opaque string; its fixtures and invalid-version tests are synchronized. Windows `SnapshotManifest.Parse` now enforces the same regex and its .NET harness passes 132/132. Cloudflare run [49250768247](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49250768247) passes **18/18 files, 157/157 tests**.

The branch also includes `snapshot/resolver.ts` and `tests/snapshot-resolver.test.ts` (14 tests). This pure resolver service candidate validates authenticated context, minimum client version, READY state, complete parent manifest, global `payload_ref` uniqueness, shard integrity metadata, exact HTTPS hostname allow-list, bounded signed-URL TTL and signer-required headers. It rejects bearer/cookie/hop-by-hop/prototype/CRLF/duplicate headers and never returns a private `object_key`. The mock signer and registry rows are synthetic. The candidate is documented at `M3_CUSTOMER_SNAPSHOT_RESOLVER_CANDIDATE.md`; no query adapter, signing secret, route registration or D1/R2 request was added. Worker `src/index.ts` still returns fail-closed for customer catalogue paths.

## Cross-language schema-v3 golden manifest

The same compact UTF-8 manifest fixture is committed in Backend `contracts/snapshot_wire_v3_golden.json`, Cloudflare `tests/fixtures/snapshot_wire_v3_golden.json`, and Windows `Fixtures/snapshot_wire_v3_golden.json`. It is 505 bytes, has no BOM, uses the fixed schema-v3 root/shard property order, one `zip-deflate` shard, an opaque `w1_` watermark and a strict `pr1_` payload reference. The watermark must match `^w1_[A-Za-z0-9_-]{43}# M3 Integration Alignment

**Coordinator status:** The three M3 workstreams have delivered prototype/candidate artifacts on their existing branches. The cross-workstream API/DTO is **NOT FROZEN**, release qualification is **NOT APPROVED**, and no runtime/production integration is authorized by this document.

Last reviewed: 2026-12-14 (UTC).

## Current remote baselines

| Workstream | Branch / verified refs | Latest verified CI result |
|---|---|---|
| Cloudflare | `agent/m3-cloudflare-d1-workers-r2`; code/test tip `ac7759c90db97d0c2d3b09a3ead2577c8d96fb53` | Run [`49284087907`](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49284087907) SUCCESS: 18/18 Vitest files, **160/160 tests**, TypeScript typecheck, local Miniflare migrations and snapshot write-barrier/nonce conformance. Includes strict `pr1_` and `w1_` token formats, registry→wire adapter, HMAC/payload-ref helpers, resolver security suite and shared v3 golden vector. Customer routes remain fail-closed. |
| Backend | `agent/m3-license-server-telegram-sync`; test/CI tip `0d91bb449cb55bf128c5d82835c208cca7a58d71` | Run [`49283963981`](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49283963981) SUCCESS: **96 passed, 71 subtests passed** on CPython 3.13.18 / Unicode 15.1.0. Includes read-only historical-key audit, IA-09 projection/C8, builder `pr1_` validation, strict `w1_` watermark validation, deterministic rebuild and shared v3 golden-byte/hash/order tests. |
| Windows | `agent/m3-windows-catalog-client`; test tip `4a0da3adda39037f31e77f50b6914a8969f86183` | Run [`49284027678`](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/actions/runs/49284027678) SUCCESS: .NET Framework 4.8 x64 **135/135 PASS, 0 FAIL, 0 SKIP**. Enforces strict `pr1_` payload-ref and `w1_` HMAC watermark formats, with unsupported-version/length negative tests. |

No branch was merged to `main`.

## Evidence and verification status

| Workstream | Verified / reported evidence | Current qualification |
|---|---|---|
| Cloudflare | GitHub Actions run [49284087907](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49284087907) SUCCESS on code/test HEAD `ac7759c`: **18/18 Vitest files, 160/160 tests**. Adds adapter/parser checks requiring exactly `w1_` + 43 URL-safe base64 characters; all strict `pr1_` parser, 9 adapter, 5 HMAC, 3 payload-ref, 14 resolver, golden-vector, TypeScript and local D1 fence/nonce tests pass. | Resolver remains a pure service with mock signer, not a Worker route. D1 still lacks generation/payload_ref; HMAC secret is not configured and refs are not persisted. No remote D1/R2 or deployment. |
| Backend | GitHub Actions run [49283963981](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49283963981) SUCCESS on test HEAD `0d91bb4`: **96 passed, 71 subtests passed**. Includes strict `w1_` watermark validation (version + 43-character HMAC body), random `pr1_` generation/validation, deterministic rebuild, read-only historical-key audit, IA-09 projection/C8 and shared golden-vector checks. | Builder remains local-copy/read-only and synthetic-test only; no historical M1 database audited and no real snapshot produced. |
| Windows | GitHub Actions run [49284027678](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/actions/runs/49284027678) SUCCESS on test HEAD `4a0da3a`: .NET Framework 4.8 x64 **TOTAL=135 PASS=135 FAIL=0 SKIP=0**. Parser now rejects unsupported `w1_` watermark versions/lengths in addition to strict `pr1_` references; shared golden manifest and previous HTTP mock E2E/security tests remain green. | Standalone library + loopback mocks only; no main Tool runtime wiring, EPLAN 2022.0.3 integration, MSI, real Worker/License Server or production E2E. |

## IA-01..IA-08 — Backend protocol correction

The Backend protocol remains **DRAFT**. The coordinator's documentation-only correction `a3e52ce` reconciles the earlier normative text with the agent's IA summary:

| ID | Current documented rule | Remaining qualification |
|---|---|---|
| IA-01 License Key refresh | Explicit License Key re-entry is default; OS-vault persistence requires an owner decision. No silent persistence. | OWNER DECISION: whether to approve optional OS-vault persistence. |
| IA-02 Revocation / outage | Activation, reserve, commit and release always call License Server. Read-only catalogue may locally validate an unexpired token (maximum 1 hour). Downloads fail closed on License Server outage; offline grace defaults to zero. | Worker is not deployed; cross-system revocation and outage tests remain mock-only. Offline grace is OWNER DECISION. |
| IA-03 Quota | `3 / 86400` is explicitly illustrative only. | Quota tiers/window remain OWNER DECISIONS. |
| IA-04 Device ID | Device identity and rebind/lost-device behavior are OWNER DECISIONS. | No device-rebind policy may be enabled without owner approval. |
| IA-05 Reservation | Terminal COMMITTED / RELEASED / EXPIRED; stale rows expire before replay; committing EXPIRED returns internal 409 `RESERVATION_EXPIRED`, RELEASED returns 409 `RESERVATION_NOT_ACTIVE`; public gateway translates only expiry to 410. URL may renew under same reservation only while RESERVED and TTL is shorter than remaining reservation lifetime. | Gateway translation/route is unimplemented. Windows uses `url_expires_at` as the explicit URL-expiry signal and never refreshes on generic 403/404/410; public route still awaits cross-workstream approval. |
| IA-06 Event identity | `ev2_` uses canonical UTF-8 JSON, ASCII object keys, JS-safe integers and a length-prefixed tuple; shared `catalog_event_v2` vector is byte-identical in Backend/Cloudflare (blob SHA `1c49a73fcaa8046ce686459224e4412f1c13acc5`) and verified by both languages. | Backend suite CI PASS includes Python vector test; Cloudflare CI PASS includes TS vector test. Worker event-ingestion endpoint remains unimplemented/disabled. |
| IA-07 Cache fill | Agent receives opaque `job_handle` + scoped one-object `upload_authorization`; no raw R2 `object_key` or bucket credentials. | Actual Worker authorization endpoint/headers/expiry remain proposed, no live R2 operation. |
| IA-08 Snapshot barrier | On `503 SNAPSHOT_BUILD_IN_PROGRESS`, outbox remains PENDING, checkpoint unchanged, Retry-After honored, same event IDs and exact payload bytes replayed; lost fence aborts and no READY. | HTTP/Worker/builder end-to-end remains unrun; prototype/mock evidence only. |

The Backend protocol no longer contains the obsolete local-token/server-call open question, the old `ev_<hash>` identity example, the raw cache-job `object_key`/URL claim DTO, or the literal quota sample. The current Backend event prototype also enforces a JSON-object shape, ASCII object keys and JavaScript safe-integer bounds to keep Python event identity reproducible by a JavaScript Worker; the Worker endpoint and matching conformance tests remain pending. The Backend and Worker require canonical ASCII decimal HMAC timestamps (`0` or 1–12 digits without leading zero), with correctly signed negative tests for `01800000000`; Worker CI run `49137286854` is SUCCESS. The shared synthetic `catalog_event_v2` vector remains byte-identical across Backend and Cloudflare (blob SHA `1c49a73fcaa8046ce686459224e4412f1c13acc5`); Cloudflare CI verifies it and Backend CI verifies it (run `49192080916`). Backend's refreshed no-deploy suite reports 65 passed + 54 subtests. Passing tests do not constitute AGENT-02 protocol acceptance or owner decisions.

## Snapshot wire-manifest candidate — Cloudflare

**Status: CANDIDATE / NOT FROZEN.** Files:
- `cloudflare/edz-edge-worker/src/snapshot/wire-manifest.ts`
- `cloudflare/edz-edge-worker/tests/snapshot-wire-manifest.test.ts`
- `docs/proposals/d1-r2-v0.3/M3_SNAPSHOT_WIRE_CONTRACT_CANDIDATE.md`

Candidate properties:
- Fixed ordered top-level and shard properties; compact UTF-8 JSON, no BOM/whitespace/trailing content.
- No embedded manifest self-hash; trusted expected SHA-256 is supplied out-of-band and checked on exact received bytes before parsing.
- Duplicate keys (including escaped-equivalent names), unknown/missing fields, wrong types, non-integer numbers, bad timestamps and invalid UTF-8 rejected.
- Schema version 3 only; JSON nesting max 32.
- Provisional ceilings: manifest 2 MiB, 2,048 shard descriptors. These are defensive implementation limits, not approved capacity commitments.
- ZIP archive / Deflate method 8; single `shard-NNNNN.sqlite` entry. Wire codec literal candidate: `zip-deflate`. Zstd remains disabled.
- `payload_ref` is an opaque API reference, not a URL, R2 key or numeric-only sequence.
- The candidate remains parallel to the old registry manifest. No Worker route, registry wiring or catalogue SQL integration is made.

A direct schema audit also confirms that the current D1 migration does **not** define a `catalog_records` table; it defines the operational catalogue model (`catalog_artifacts`, publications, versions, evidence, metadata and related tables). Therefore the Windows customer-shard DDL is a separate projection contract, not an exportable table already present in M1/D1. A deterministic projection query/materializer, stable `record_id` mapping, shard partitioning and export endpoint are still required before IA-09 can be implemented. No `catalog_records` table or export path was added.

CI evidence for the source/test follow-up is recorded above. CI does **not** validate remote D1/R2 or deploy the Worker.

## Windows IA-09..IA-11 candidate and parser correction

Windows contract source: `docs/research/M3_WINDOWS_INTEGRATION_CONTRACT.md`.

Windows proposal:
- Customer shard contains only the `catalog_records` projection, not operational M1 tables.
- `record_id` is the only unique record key; SHA remains non-unique.
- Six B-tree indexes and FTS5 unicode61/trigram; local search order `(part_key_norm, record_id)`; shard membership must be disjoint by record_id ranges.
- Manifest exact bytes/property order match the candidate above; no embedded self-hash.
- ZIP archive has exactly one `shard-NNNNN.sqlite` entry, Deflate method 8.
- Download URL stays memory-only; opaque IDs persist; HTTPS/host allow-list/redirect restrictions and size/SHA verification before atomic rename.

Coordinator parser correction was applied on the existing Windows branch:
- `5db77fd`: strict `SnapshotManifest.Parse(bytes, trustedSha256)` implementation and initial parser corpus.
- `4fda4e1`: fixes the property-order mutation regression input.
- `367319c`: updates Windows contract note.
- `d961e58`: bind ZIP entry name to manifest shard number and enforce TypeScript-compatible safe-integer ceilings.
- `a369eef`: enforce opaque payload references in the Windows parser and fixtures.
- `141386a`: finish fixture-key migration and update documentation.
- `50babbc`: align wire edge cases with Cloudflare: only `zip-deflate` is accepted by the strict manifest parser, empty shard lists are rejected, and cumulative row/byte totals must remain within the JavaScript safe-integer ceiling. S-18 now tests the raw-deflate utility directly (not as an accepted wire codec); parser tests expanded to 24.
- `f811925`: reject legacy raw `deflate` in the strict wire parser and test it explicitly.
- `4653ff1`: fix the S-18 test to use a local SQLite command instead of a missing test helper; no runtime changes.

Current parser candidate:
- Verifies trusted SHA-256 over exact received bytes **before** strict UTF-8 decode/parse; rejects BOM.
- Rejects duplicate keys (including Unicode-escaped equivalents), unknown/missing fields, wrong types, decimal/exponent numeric forms, non-canonical property order/whitespace, malformed timestamps, trailing JSON and nesting >32.
- Accepts schema version 3 only; provisional limits 2 MiB / 2,048 descriptors; numeric fields and aggregate totals stay within JavaScript safe-integer range (`9007199254740991`). It rejects empty shard lists and numeric-only `payload_ref` values.
- Requires contiguous shard numbering, matching total rows/bytes within the JavaScript safe-integer ceiling, lower-case SHA, opaque non-numeric `payload_ref`, a non-empty shard list and wire codec `zip-deflate`. Raw deflate is only a direct internal helper test, not a wire codec.
- Before extracting ZIP, checks exactly one entry, Deflate method 8, and exact member name `shard-{number:D5}.sqlite`.

**Test status:** the net48 x64 harness defines 25 strict parser cases (S-P01..S-P25) plus S-20 for ZIP-member binding, D-01..D-22 for download/API-client behavior, and filename-key/provider checks including P-29/P-30 for supplementary-plane prefix boundaries. GitHub Actions run [49192333568](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/actions/runs/49192333568) completed SUCCESS on source/test HEAD `892d039`: **125/125 PASS**, including API envelope parsing and the Unicode filename-key consistency checks. This remains standalone harness evidence; it does not include EPLAN 2022.0.3.

## IA-10 filename identity — shared Unicode 15.1 implementation candidate

**Status: IMPLEMENTED IN ISOLATED LIBRARIES / CI-VERIFIED / NOT FROZEN.**

The three workstreams now contain an identical shared JSON contract:
- Backend + Cloudflare: `contracts/filename_key_v1_unicode_15_1.json`
- Windows: `src/Oumijia.CatalogClient/filename_key_v1_unicode_15_1.json`
- Exact blob SHA in all three repositories: `89c491b3d3bf3e84d50ae691fd5d16381d1007d2` (12,588 bytes).
- Lowercase mapping table SHA-256: `6b5d676001ecf42bc03fb53af7335fe29c076be2bdee6b000f646f2efdf12d6e`.
- Unicode database: CPython 3.13.18 / Unicode 15.1.0; 21 shared golden vectors (including supplementary-plane Deseret case mapping).

Candidate algorithm:
1. Extract basename after the last `/` or `\\`, independent of host OS.
2. Normalize to NFC.
3. Apply the frozen per-scalar lowercase offset map. Only one-scalar lowercase mappings are used; if lowercase expands to multiple scalars (for example U+0130), preserve the original scalar. Mapping is context-free (`ΟΣ` → `οσ`, not contextual final sigma).
4. Do not trim, casefold, strip diacritics or apply compatibility normalization.
5. Wire value = `@edz-file:` + mapped basename. Prefixless index candidate = mapped basename without the sentinel.
6. Store and query the application-computed prefixless value with SQLite/D1 BINARY semantics. SQL `lower()` is not part of the algorithm.

**Additional normalization-runtime qualification (newly identified):** the lowercase table is version-pinned, but NFC is performed by each language runtime. Backend now checks `unicodedata.unidata_version == "15.1.0"` at module import and fails closed with `UNSUPPORTED_FILENAME_KEY_NORMALIZATION_VERSION` otherwise (commit `b83bf4d`, test commit `ac3594c`, run [`49208542096`](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49208542096), 85 passed + 65 subtests). Cloudflare currently calls JavaScript `String.normalize("NFC")`; Windows calls .NET `string.Normalize(FormC)`. Neither implementation declares or checks a Unicode normalization-data version. The 21 shared vectors verify those cases only; they do not establish full Unicode 15.1 NFC table equivalence across runtimes. IA-10 therefore retains an explicit normalization-runtime compatibility gate: either define a frozen, cross-runtime NFC implementation or document/approve a supported-runtime compatibility policy with additional conformance evidence. Do not treat the lowercase-table checksum as proof that NFC is version-pinned.

Code/test status:
- Backend: `edzbot/filename_key_v1.py` and `tests/test_filename_key_v1.py`; CI [`49192080916`](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49192080916) passed 65 tests + 54 subtests. An exhaustive table-reconstruction test on CPython 3.13.18 / UCD 15.1.0 proves the entire frozen one-scalar offset map matches exactly.
- Cloudflare: `filename-key-v1.ts` and Vitest vector/API-prefix tests; API normalization now uses the pinned table; run [`49192220389`](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49192220389) passed **125/125** with migration copy, typecheck and local Miniflare snapshot/nonce checks.
- Windows: `FilenameIdentity` loads and checksum-verifies the shared contract resource; `SqliteCatalogProvider.UpsertRecord` rejects a supplied key that does not match the filename; `SearchPrefixV1` + scalar-aware `PrefixSuccessor` fixes supplementary-plane prefix bounds. Run [`49192333568`](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/actions/runs/49192333568) passed **125/125** on net48 x64.

The migration comment now says app-computed Unicode 15.1 + BINARY; no SQL lowercase is used. The helper is not yet connected to a public customer route or production Tool runtime. Backend, Cloudflare and Windows must still explicitly ACCEPT the Unicode version, single-scalar expansion rule, whitespace behavior and prefixless-storage / sentinel-wire mapping. No data rewrite, new index or migration is authorized. Historical compatibility with stored M1 keys is also unproven: the gate requires recomputing all keys from authoritative filenames and byte-comparing; any mismatches require a separately approved versioned reindex/backfill proposal. No silent rewrite is allowed.

The Backend branch also contains `edzbot/filename_key_audit.py` and a read-only CLI (`python -m edzbot.filename_key_audit --database <local-copy.sqlite>`), documented at `M3_FILENAME_KEY_HISTORICAL_AUDIT.md`. It opens a local SQLite file with URI `mode=ro`, applies `PRAGMA query_only`, scans every `catalog_artifacts` key in BINARY ID order, classifies common historical forms and emits a deterministic digest/bounded mismatch sample. Its tests prove no write and fail-closed exits. CI #49195127277 includes these tests; **no historical or production database has been scanned yet**. Any mismatches still require a separately approved reindex plan.

## IA-09 customer projection — reference-tested candidate, not integrated

The current D1 M1 migration does not create a `catalog_records` table. The Windows shard table is a customer projection of the operational M1 model. The detailed candidate is mirrored in Backend + Cloudflare at `docs/proposals/d1-r2-v0.3/M3_CUSTOMER_CATALOG_PROJECTION_CANDIDATE.md`.

The Backend branch now contains the pure-local reference materializer `edzbot/catalog_projection.py`, its 11 synthetic tests in `tests/test_catalog_projection.py`, and `M3_IA09_PROJECTION_REFERENCE.md` (also mirrored as a document to Cloudflare). Run [49195266892](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49195266892) on current branch HEAD passed these tests as part of **84 passed + 65 subtests**. The reference helper is not connected to any database or route.

The Backend branch contains `edzbot/catalog_snapshot_builder.py`, `tests/test_catalog_snapshot_builder.py` and `M3_LOCAL_SNAPSHOT_BUILDER.md`. It reads only a local M1 SQLite copy read-only, runs the historical-key audit first and requires MATCH, expands PRIMARY/RELATED rows and emits schema-v3 Windows SQLite shards inside one-entry ZIP-Deflate archives plus a manifest/digest report. Builder `payload_ref` now matches Cloudflare's strict `pr1_` + 128-bit base64url format: normal builds generate unique random refs; the Python API accepts an explicit list for deterministic builds, with count/format/uniqueness validation. Run [49216384782](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49216384782) passed **93 tests + 68 subtests**. Tests prove read-only source preservation, RELATED quarantine, shard SHA/size, rejection of bad historical keys/duplicate identities/invalid refs, random ref generation and byte-identical manifest/ZIP rebuild with fixed refs. No real M1 copy has been supplied, no historical DB has been audited and no real customer snapshot has been produced. This is not a D1 exporter, Worker endpoint or publication pipeline.

Windows now has `src/Oumijia.CatalogClient/HttpSnapshotTransport.cs`, `ITrustedSnapshotTransport` and `SnapshotBootstrapper.ApplyLatest(...)`. The draft transport contract is documented in the Windows repository at `docs/research/M3_HTTP_SNAPSHOT_TRANSPORT_CANDIDATE.md`. The Windows doc tip is `bb45bfbb` and records the bearer-isolation, required-header and no-redirect checks. It proposes authenticated API-envelope endpoints: `GET /api/v1/catalog/snapshot/latest` returns base64 exact manifest bytes plus a trusted SHA-256; `GET /api/v1/catalog/snapshot/shards/{payload_ref}` returns a short-lived object URL and matching SHA/size; the binary object GET is streamed only after expiry and host-allow-list checks. Windows run [49212129924](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/actions/runs/49212129924) passed **130/130**, including authenticated HTTP snapshot/search → mock License Key activation → verified EDZ and negative digest/session/host tests. Backend API DTO §8 has a revised candidate at commit `3ff2f46`; it is not yet accepted by all workstreams. Cloudflare route code remains deliberately disabled and does not implement this candidate.

Windows now also has `src/Oumijia.CatalogClient/HttpSnapshotTransport.cs`, `ITrustedSnapshotTransport` and `SnapshotBootstrapper.ApplyLatest(...)`. The draft transport contract is documented in the Windows repo at `docs/research/M3_HTTP_SNAPSHOT_TRANSPORT_CANDIDATE.md`. It proposes authenticated API-envelope endpoints: `GET /api/v1/catalog/snapshot/latest` returns base64 exact manifest bytes plus trusted SHA-256; `GET /api/v1/catalog/snapshot/shards/{payload_ref}` returns a short-lived object URL and matching SHA/size; the binary object GET is streamed only after expiry and host-allow-list checks. Windows run [49212129924](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/actions/runs/49212129924) passed **130/130**, including authenticated HTTP snapshot/search → mock License Key activation → verified EDZ and negative digest/session/host tests. This is transport code/test only: Cloudflare has not implemented these routes, and Backend API DTO §8 currently describes a different manifest response and shard lookup shape. Backend/Cloudflare must resolve that DTO discrepancy before any customer route is implemented.

Important verified design corrections:
- `v_catalog_searchable` emits PRIMARY relations only. The exporter must first reduce it to distinct artifact/publication/version anchors, then join `artifact_product_links` to expand PRIMARY and RELATED links.
- `v_catalog_downloadable` is also derived from the PRIMARY-only searchable view. RELATED download capability must therefore be derived by `version_id` existence, not `version_id + product_id`; a quarantined RELATED row remains hidden and `download_capable=0`.
- C8 availability is mapped using the blob state plus only boolean source-recovery / queued-refill facts; no Telegram source reference, R2 object key, lease ID or job ID enters customer rows.
- Proposed identity remains `record_id = version_id + ':' + product_id`; duplicate IDs, multiple PRIMARY links, quarantined PRIMARY links and duplicate version IDs fail closed.
- The reference partitioner uses caller-supplied row cap, BINARY/UTF-8 record-id sort and contiguous non-overlapping ranges. The cap is a test input, not a production capacity limit.
- The proposal keeps the snapshot fence at watermark W and immutable staged projection requirements.

**Still not executable or accepted:** final SQL/materializer against D1, metadata/EAN fallback order, version-level validation/build fields, search-normalized part/manufacturer/description algorithms, `updated_at` source set, byte/shard capacity, export auth/page DTO, opaque `payload_ref` resolution and workstream acceptance remain open. No `catalog_records` table, export route, migration, remote D1 operation or customer enablement was added.

## IA-11 remaining download / snapshot transport decisions

Still not agreed across workstreams:
- Exact download URL representation (`SigV4` URL versus opaque Worker-resolved reference) and host allow-list.
- Exact URL representation (`SigV4` URL versus opaque Worker-resolved reference), allowed host set, optional required headers and exact redirect policy remain pending. The explicit URL-expiry signal is `url_expires_at`; Windows uses it to GET the same `download_id` only while the reservation is live and never infers URL expiry from generic HTTP status.
- Windows client conforms to the Backend §6 candidate and versioned envelope: POST `/api/v1/downloads` with `Idempotency-Key`; GET `/api/v1/downloads/{download_id}` for same-download renewal; parse the endpoint DTO only from envelope `data`; separate reservation `expires_at` and URL `url_expires_at`; `202 RESERVED` with no URL is not downloadable; only `DOWNLOADING` reaches R2; public 410 `RESERVATION_EXPIRED` is terminal; generic R2 403/404/410 never trigger blind renewal. Net48 x64 run `49192333568` passed 125/125 including D-22 and P-29/P-30. Cloudflare explicitly tests activation POST and download POST remain 405, GET download remains 404 until cross-workstream approval and Worker implementation.
- Authenticated transport binding of the out-of-band manifest SHA.
- Snapshot export auth, bounded page DTO, opaque watermark and `payload_ref` resolution endpoint.
- Exact Worker-scoped one-object cache-fill upload authorization DTO.

## IA-11 snapshot registry ↔ wire-manifest reconciliation — new blocker

A direct comparison of `migrations/d1/0001_catalog_m1.sql`, `snapshot/registry.ts`, `snapshot/manifest.ts`, `snapshot/wire-manifest.ts` and the Windows transport exposed a separate registry mapping gap. The detailed candidate is in `M3_SNAPSHOT_REGISTRY_WIRE_RECONCILIATION.md` (Cloudflare branch).

- `catalog_snapshots` has no `generation` field; v3 wire manifest requires a positive generation. It must not be hardcoded to `1` for successive READY snapshots.
- `catalog_snapshot_shards` has only internal `object_key`, `shard_number`, SHA/size/row_count. It has no opaque `payload_ref`; do not expose `object_key`.
- `data_watermark_seq` is an internal D1 integer; the public wire manifest requires an opaque token. Never serialize the raw sequence.
- Existing internal `manifest_sha256` is produced by `createSnapshotManifest()` over the internal canonical draft object. The Windows wire digest is calculated over exact serialized schema-v3 wire bytes. These are different hashes and must not be conflated.
- Internal compression allows `zstd | zip | none`; first-integration wire parser accepts only `zip-deflate`. The mapping must reject unsupported formats.
- `contract_version` can be a frozen constant only after approval; `generated_at_utc` needs exact canonical UTC-second conversion rules.

The follow-up migration proposal `M3_SNAPSHOT_REGISTRY_V3_EXTENSION_PROPOSAL.md` describes nullable `generation` / `payload_ref` extension fields and fail-closed READY gates, HMAC watermark construction and immutable opaque resolver IDs. It is explicitly proposal-only; old rows remain NULL and unservable until a new approved v3 snapshot is built. No schema change is implemented.

Recommended design is recorded but not implemented: persist a monotonic generation and an opaque unique payload_ref under a separately approved migration; derive an authenticated opaque watermark token without exposing `data_watermark_seq`; serialize the canonical wire manifest and compute its external SHA over exact bytes. Resolver must authenticate session/client version, require a READY snapshot, bind the payload_ref to that exact snapshot/shard and issue only a short-lived object URL. No D1 migration, route, remote R2 or deployment was performed. This is now a hard prerequisite for implementing the customer snapshot route.

The Cloudflare branch contains the pure `snapshot/registry-wire-adapter.ts` mapping candidate and `tests/snapshot-registry-wire-adapter.test.ts` (9 tests; adapter `5a6a3bd`, strict `pr1_` validation `97246d0`, tests `8bb7af9` / `a503b3d`). It maps a normalized READY registry projection to the exact schema-v3 wire object, accepts only ZIP→`zip-deflate`, requires generation and an opaque watermark/payload_ref, ignores the internal manifest checksum, serializes canonical bytes and computes the external SHA over those bytes. It has no D1 query, R2 signer, route or write. The branch also contains `snapshot/watermark-token.ts` and its 5 tests (`b9855f1` / `5161404`) plus `snapshot/payload-ref.ts` and 3 tests (`a90f847` / `b832ad0`), which create/verify an HMAC watermark token and generate/validate random 128-bit `pr1_` references. Neither helper is wired to Worker secrets, D1 writes or API routes. Cloudflare run [49252369527](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49252369527) passed **18/18 files, 158/158 tests**, including the shared exact-byte golden manifest and resolver suite plus typecheck, local migration and snapshot lock/nonce tests. The adapter does not resolve the missing D1 fields; it deliberately fails closed until an approved registry extension supplies them. `M3_SNAPSHOT_REGISTRY_V3_EXTENSION_PROPOSAL.md` sketches generation uniqueness/immutability, random `payload_ref`, HMAC watermark token and exact wire-hash separation. It is documentation only and is not in the migration chain.

The wire parser `snapshot/wire-manifest.ts` now enforces the exact same `pr1_` + 22 URL-safe base64 characters rule, not just a generic opaque string; its fixtures and invalid-version tests are synchronized. Windows `SnapshotManifest.Parse` now enforces the same regex and its .NET harness passes 132/132. Cloudflare run [49250768247](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49250768247) passes **18/18 files, 157/157 tests**.

The branch also includes `snapshot/resolver.ts` and `tests/snapshot-resolver.test.ts` (14 tests). This pure resolver service candidate validates authenticated context, minimum client version, READY state, complete parent manifest, global `payload_ref` uniqueness, shard integrity metadata, exact HTTPS hostname allow-list, bounded signed-URL TTL and signer-required headers. It rejects bearer/cookie/hop-by-hop/prototype/CRLF/duplicate headers and never returns a private `object_key`. The mock signer and registry rows are synthetic. The candidate is documented at `M3_CUSTOMER_SNAPSHOT_RESOLVER_CANDIDATE.md`; no query adapter, signing secret, route registration or D1/R2 request was added. Worker `src/index.ts` still returns fail-closed for customer catalogue paths.

## Cross-language schema-v3 golden manifest

The same compact UTF-8 manifest fixture is committed in Backend `contracts/snapshot_wire_v3_golden.json`, Cloudflare `tests/fixtures/snapshot_wire_v3_golden.json`, and Windows `Fixtures/snapshot_wire_v3_golden.json`.  (HMAC-SHA-256 digest body encoded as base64url); the payload reference must match `^pr1_[A-Za-z0-9_-]{22}# M3 Integration Alignment

**Coordinator status:** The three M3 workstreams have delivered prototype/candidate artifacts on their existing branches. The cross-workstream API/DTO is **NOT FROZEN**, release qualification is **NOT APPROVED**, and no runtime/production integration is authorized by this document.

Last reviewed: 2026-12-14 (UTC).

## Current remote baselines

| Workstream | Branch / verified refs | Latest verified CI result |
|---|---|---|
| Cloudflare | `agent/m3-cloudflare-d1-workers-r2`; code/test tip `ac7759c90db97d0c2d3b09a3ead2577c8d96fb53` | Run [`49284087907`](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49284087907) SUCCESS: 18/18 Vitest files, **160/160 tests**, TypeScript typecheck, local Miniflare migrations and snapshot write-barrier/nonce conformance. Includes strict `pr1_` and `w1_` token formats, registry→wire adapter, HMAC/payload-ref helpers, resolver security suite and shared v3 golden vector. Customer routes remain fail-closed. |
| Backend | `agent/m3-license-server-telegram-sync`; test/CI tip `0d91bb449cb55bf128c5d82835c208cca7a58d71` | Run [`49283963981`](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49283963981) SUCCESS: **96 passed, 71 subtests passed** on CPython 3.13.18 / Unicode 15.1.0. Includes read-only historical-key audit, IA-09 projection/C8, builder `pr1_` validation, strict `w1_` watermark validation, deterministic rebuild and shared v3 golden-byte/hash/order tests. |
| Windows | `agent/m3-windows-catalog-client`; test tip `4a0da3adda39037f31e77f50b6914a8969f86183` | Run [`49284027678`](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/actions/runs/49284027678) SUCCESS: .NET Framework 4.8 x64 **135/135 PASS, 0 FAIL, 0 SKIP**. Enforces strict `pr1_` payload-ref and `w1_` HMAC watermark formats, with unsupported-version/length negative tests. |

No branch was merged to `main`.

## Evidence and verification status

| Workstream | Verified / reported evidence | Current qualification |
|---|---|---|
| Cloudflare | GitHub Actions run [49284087907](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49284087907) SUCCESS on code/test HEAD `ac7759c`: **18/18 Vitest files, 160/160 tests**. Adds adapter/parser checks requiring exactly `w1_` + 43 URL-safe base64 characters; all strict `pr1_` parser, 9 adapter, 5 HMAC, 3 payload-ref, 14 resolver, golden-vector, TypeScript and local D1 fence/nonce tests pass. | Resolver remains a pure service with mock signer, not a Worker route. D1 still lacks generation/payload_ref; HMAC secret is not configured and refs are not persisted. No remote D1/R2 or deployment. |
| Backend | GitHub Actions run [49283963981](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49283963981) SUCCESS on test HEAD `0d91bb4`: **96 passed, 71 subtests passed**. Includes strict `w1_` watermark validation (version + 43-character HMAC body), random `pr1_` generation/validation, deterministic rebuild, read-only historical-key audit, IA-09 projection/C8 and shared golden-vector checks. | Builder remains local-copy/read-only and synthetic-test only; no historical M1 database audited and no real snapshot produced. |
| Windows | GitHub Actions run [49284027678](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/actions/runs/49284027678) SUCCESS on test HEAD `4a0da3a`: .NET Framework 4.8 x64 **TOTAL=135 PASS=135 FAIL=0 SKIP=0**. Parser now rejects unsupported `w1_` watermark versions/lengths in addition to strict `pr1_` references; shared golden manifest and previous HTTP mock E2E/security tests remain green. | Standalone library + loopback mocks only; no main Tool runtime wiring, EPLAN 2022.0.3 integration, MSI, real Worker/License Server or production E2E. |

## IA-01..IA-08 — Backend protocol correction

The Backend protocol remains **DRAFT**. The coordinator's documentation-only correction `a3e52ce` reconciles the earlier normative text with the agent's IA summary:

| ID | Current documented rule | Remaining qualification |
|---|---|---|
| IA-01 License Key refresh | Explicit License Key re-entry is default; OS-vault persistence requires an owner decision. No silent persistence. | OWNER DECISION: whether to approve optional OS-vault persistence. |
| IA-02 Revocation / outage | Activation, reserve, commit and release always call License Server. Read-only catalogue may locally validate an unexpired token (maximum 1 hour). Downloads fail closed on License Server outage; offline grace defaults to zero. | Worker is not deployed; cross-system revocation and outage tests remain mock-only. Offline grace is OWNER DECISION. |
| IA-03 Quota | `3 / 86400` is explicitly illustrative only. | Quota tiers/window remain OWNER DECISIONS. |
| IA-04 Device ID | Device identity and rebind/lost-device behavior are OWNER DECISIONS. | No device-rebind policy may be enabled without owner approval. |
| IA-05 Reservation | Terminal COMMITTED / RELEASED / EXPIRED; stale rows expire before replay; committing EXPIRED returns internal 409 `RESERVATION_EXPIRED`, RELEASED returns 409 `RESERVATION_NOT_ACTIVE`; public gateway translates only expiry to 410. URL may renew under same reservation only while RESERVED and TTL is shorter than remaining reservation lifetime. | Gateway translation/route is unimplemented. Windows uses `url_expires_at` as the explicit URL-expiry signal and never refreshes on generic 403/404/410; public route still awaits cross-workstream approval. |
| IA-06 Event identity | `ev2_` uses canonical UTF-8 JSON, ASCII object keys, JS-safe integers and a length-prefixed tuple; shared `catalog_event_v2` vector is byte-identical in Backend/Cloudflare (blob SHA `1c49a73fcaa8046ce686459224e4412f1c13acc5`) and verified by both languages. | Backend suite CI PASS includes Python vector test; Cloudflare CI PASS includes TS vector test. Worker event-ingestion endpoint remains unimplemented/disabled. |
| IA-07 Cache fill | Agent receives opaque `job_handle` + scoped one-object `upload_authorization`; no raw R2 `object_key` or bucket credentials. | Actual Worker authorization endpoint/headers/expiry remain proposed, no live R2 operation. |
| IA-08 Snapshot barrier | On `503 SNAPSHOT_BUILD_IN_PROGRESS`, outbox remains PENDING, checkpoint unchanged, Retry-After honored, same event IDs and exact payload bytes replayed; lost fence aborts and no READY. | HTTP/Worker/builder end-to-end remains unrun; prototype/mock evidence only. |

The Backend protocol no longer contains the obsolete local-token/server-call open question, the old `ev_<hash>` identity example, the raw cache-job `object_key`/URL claim DTO, or the literal quota sample. The current Backend event prototype also enforces a JSON-object shape, ASCII object keys and JavaScript safe-integer bounds to keep Python event identity reproducible by a JavaScript Worker; the Worker endpoint and matching conformance tests remain pending. The Backend and Worker require canonical ASCII decimal HMAC timestamps (`0` or 1–12 digits without leading zero), with correctly signed negative tests for `01800000000`; Worker CI run `49137286854` is SUCCESS. The shared synthetic `catalog_event_v2` vector remains byte-identical across Backend and Cloudflare (blob SHA `1c49a73fcaa8046ce686459224e4412f1c13acc5`); Cloudflare CI verifies it and Backend CI verifies it (run `49192080916`). Backend's refreshed no-deploy suite reports 65 passed + 54 subtests. Passing tests do not constitute AGENT-02 protocol acceptance or owner decisions.

## Snapshot wire-manifest candidate — Cloudflare

**Status: CANDIDATE / NOT FROZEN.** Files:
- `cloudflare/edz-edge-worker/src/snapshot/wire-manifest.ts`
- `cloudflare/edz-edge-worker/tests/snapshot-wire-manifest.test.ts`
- `docs/proposals/d1-r2-v0.3/M3_SNAPSHOT_WIRE_CONTRACT_CANDIDATE.md`

Candidate properties:
- Fixed ordered top-level and shard properties; compact UTF-8 JSON, no BOM/whitespace/trailing content.
- No embedded manifest self-hash; trusted expected SHA-256 is supplied out-of-band and checked on exact received bytes before parsing.
- Duplicate keys (including escaped-equivalent names), unknown/missing fields, wrong types, non-integer numbers, bad timestamps and invalid UTF-8 rejected.
- Schema version 3 only; JSON nesting max 32.
- Provisional ceilings: manifest 2 MiB, 2,048 shard descriptors. These are defensive implementation limits, not approved capacity commitments.
- ZIP archive / Deflate method 8; single `shard-NNNNN.sqlite` entry. Wire codec literal candidate: `zip-deflate`. Zstd remains disabled.
- `payload_ref` is an opaque API reference, not a URL, R2 key or numeric-only sequence.
- The candidate remains parallel to the old registry manifest. No Worker route, registry wiring or catalogue SQL integration is made.

A direct schema audit also confirms that the current D1 migration does **not** define a `catalog_records` table; it defines the operational catalogue model (`catalog_artifacts`, publications, versions, evidence, metadata and related tables). Therefore the Windows customer-shard DDL is a separate projection contract, not an exportable table already present in M1/D1. A deterministic projection query/materializer, stable `record_id` mapping, shard partitioning and export endpoint are still required before IA-09 can be implemented. No `catalog_records` table or export path was added.

CI evidence for the source/test follow-up is recorded above. CI does **not** validate remote D1/R2 or deploy the Worker.

## Windows IA-09..IA-11 candidate and parser correction

Windows contract source: `docs/research/M3_WINDOWS_INTEGRATION_CONTRACT.md`.

Windows proposal:
- Customer shard contains only the `catalog_records` projection, not operational M1 tables.
- `record_id` is the only unique record key; SHA remains non-unique.
- Six B-tree indexes and FTS5 unicode61/trigram; local search order `(part_key_norm, record_id)`; shard membership must be disjoint by record_id ranges.
- Manifest exact bytes/property order match the candidate above; no embedded self-hash.
- ZIP archive has exactly one `shard-NNNNN.sqlite` entry, Deflate method 8.
- Download URL stays memory-only; opaque IDs persist; HTTPS/host allow-list/redirect restrictions and size/SHA verification before atomic rename.

Coordinator parser correction was applied on the existing Windows branch:
- `5db77fd`: strict `SnapshotManifest.Parse(bytes, trustedSha256)` implementation and initial parser corpus.
- `4fda4e1`: fixes the property-order mutation regression input.
- `367319c`: updates Windows contract note.
- `d961e58`: bind ZIP entry name to manifest shard number and enforce TypeScript-compatible safe-integer ceilings.
- `a369eef`: enforce opaque payload references in the Windows parser and fixtures.
- `141386a`: finish fixture-key migration and update documentation.
- `50babbc`: align wire edge cases with Cloudflare: only `zip-deflate` is accepted by the strict manifest parser, empty shard lists are rejected, and cumulative row/byte totals must remain within the JavaScript safe-integer ceiling. S-18 now tests the raw-deflate utility directly (not as an accepted wire codec); parser tests expanded to 24.
- `f811925`: reject legacy raw `deflate` in the strict wire parser and test it explicitly.
- `4653ff1`: fix the S-18 test to use a local SQLite command instead of a missing test helper; no runtime changes.

Current parser candidate:
- Verifies trusted SHA-256 over exact received bytes **before** strict UTF-8 decode/parse; rejects BOM.
- Rejects duplicate keys (including Unicode-escaped equivalents), unknown/missing fields, wrong types, decimal/exponent numeric forms, non-canonical property order/whitespace, malformed timestamps, trailing JSON and nesting >32.
- Accepts schema version 3 only; provisional limits 2 MiB / 2,048 descriptors; numeric fields and aggregate totals stay within JavaScript safe-integer range (`9007199254740991`). It rejects empty shard lists and numeric-only `payload_ref` values.
- Requires contiguous shard numbering, matching total rows/bytes within the JavaScript safe-integer ceiling, lower-case SHA, opaque non-numeric `payload_ref`, a non-empty shard list and wire codec `zip-deflate`. Raw deflate is only a direct internal helper test, not a wire codec.
- Before extracting ZIP, checks exactly one entry, Deflate method 8, and exact member name `shard-{number:D5}.sqlite`.

**Test status:** the net48 x64 harness defines 25 strict parser cases (S-P01..S-P25) plus S-20 for ZIP-member binding, D-01..D-22 for download/API-client behavior, and filename-key/provider checks including P-29/P-30 for supplementary-plane prefix boundaries. GitHub Actions run [49192333568](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/actions/runs/49192333568) completed SUCCESS on source/test HEAD `892d039`: **125/125 PASS**, including API envelope parsing and the Unicode filename-key consistency checks. This remains standalone harness evidence; it does not include EPLAN 2022.0.3.

## IA-10 filename identity — shared Unicode 15.1 implementation candidate

**Status: IMPLEMENTED IN ISOLATED LIBRARIES / CI-VERIFIED / NOT FROZEN.**

The three workstreams now contain an identical shared JSON contract:
- Backend + Cloudflare: `contracts/filename_key_v1_unicode_15_1.json`
- Windows: `src/Oumijia.CatalogClient/filename_key_v1_unicode_15_1.json`
- Exact blob SHA in all three repositories: `89c491b3d3bf3e84d50ae691fd5d16381d1007d2` (12,588 bytes).
- Lowercase mapping table SHA-256: `6b5d676001ecf42bc03fb53af7335fe29c076be2bdee6b000f646f2efdf12d6e`.
- Unicode database: CPython 3.13.18 / Unicode 15.1.0; 21 shared golden vectors (including supplementary-plane Deseret case mapping).

Candidate algorithm:
1. Extract basename after the last `/` or `\\`, independent of host OS.
2. Normalize to NFC.
3. Apply the frozen per-scalar lowercase offset map. Only one-scalar lowercase mappings are used; if lowercase expands to multiple scalars (for example U+0130), preserve the original scalar. Mapping is context-free (`ΟΣ` → `οσ`, not contextual final sigma).
4. Do not trim, casefold, strip diacritics or apply compatibility normalization.
5. Wire value = `@edz-file:` + mapped basename. Prefixless index candidate = mapped basename without the sentinel.
6. Store and query the application-computed prefixless value with SQLite/D1 BINARY semantics. SQL `lower()` is not part of the algorithm.

**Additional normalization-runtime qualification (newly identified):** the lowercase table is version-pinned, but NFC is performed by each language runtime. Backend now checks `unicodedata.unidata_version == "15.1.0"` at module import and fails closed with `UNSUPPORTED_FILENAME_KEY_NORMALIZATION_VERSION` otherwise (commit `b83bf4d`, test commit `ac3594c`, run [`49208542096`](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49208542096), 85 passed + 65 subtests). Cloudflare currently calls JavaScript `String.normalize("NFC")`; Windows calls .NET `string.Normalize(FormC)`. Neither implementation declares or checks a Unicode normalization-data version. The 21 shared vectors verify those cases only; they do not establish full Unicode 15.1 NFC table equivalence across runtimes. IA-10 therefore retains an explicit normalization-runtime compatibility gate: either define a frozen, cross-runtime NFC implementation or document/approve a supported-runtime compatibility policy with additional conformance evidence. Do not treat the lowercase-table checksum as proof that NFC is version-pinned.

Code/test status:
- Backend: `edzbot/filename_key_v1.py` and `tests/test_filename_key_v1.py`; CI [`49192080916`](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49192080916) passed 65 tests + 54 subtests. An exhaustive table-reconstruction test on CPython 3.13.18 / UCD 15.1.0 proves the entire frozen one-scalar offset map matches exactly.
- Cloudflare: `filename-key-v1.ts` and Vitest vector/API-prefix tests; API normalization now uses the pinned table; run [`49192220389`](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49192220389) passed **125/125** with migration copy, typecheck and local Miniflare snapshot/nonce checks.
- Windows: `FilenameIdentity` loads and checksum-verifies the shared contract resource; `SqliteCatalogProvider.UpsertRecord` rejects a supplied key that does not match the filename; `SearchPrefixV1` + scalar-aware `PrefixSuccessor` fixes supplementary-plane prefix bounds. Run [`49192333568`](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/actions/runs/49192333568) passed **125/125** on net48 x64.

The migration comment now says app-computed Unicode 15.1 + BINARY; no SQL lowercase is used. The helper is not yet connected to a public customer route or production Tool runtime. Backend, Cloudflare and Windows must still explicitly ACCEPT the Unicode version, single-scalar expansion rule, whitespace behavior and prefixless-storage / sentinel-wire mapping. No data rewrite, new index or migration is authorized. Historical compatibility with stored M1 keys is also unproven: the gate requires recomputing all keys from authoritative filenames and byte-comparing; any mismatches require a separately approved versioned reindex/backfill proposal. No silent rewrite is allowed.

The Backend branch also contains `edzbot/filename_key_audit.py` and a read-only CLI (`python -m edzbot.filename_key_audit --database <local-copy.sqlite>`), documented at `M3_FILENAME_KEY_HISTORICAL_AUDIT.md`. It opens a local SQLite file with URI `mode=ro`, applies `PRAGMA query_only`, scans every `catalog_artifacts` key in BINARY ID order, classifies common historical forms and emits a deterministic digest/bounded mismatch sample. Its tests prove no write and fail-closed exits. CI #49195127277 includes these tests; **no historical or production database has been scanned yet**. Any mismatches still require a separately approved reindex plan.

## IA-09 customer projection — reference-tested candidate, not integrated

The current D1 M1 migration does not create a `catalog_records` table. The Windows shard table is a customer projection of the operational M1 model. The detailed candidate is mirrored in Backend + Cloudflare at `docs/proposals/d1-r2-v0.3/M3_CUSTOMER_CATALOG_PROJECTION_CANDIDATE.md`.

The Backend branch now contains the pure-local reference materializer `edzbot/catalog_projection.py`, its 11 synthetic tests in `tests/test_catalog_projection.py`, and `M3_IA09_PROJECTION_REFERENCE.md` (also mirrored as a document to Cloudflare). Run [49195266892](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49195266892) on current branch HEAD passed these tests as part of **84 passed + 65 subtests**. The reference helper is not connected to any database or route.

The Backend branch contains `edzbot/catalog_snapshot_builder.py`, `tests/test_catalog_snapshot_builder.py` and `M3_LOCAL_SNAPSHOT_BUILDER.md`. It reads only a local M1 SQLite copy read-only, runs the historical-key audit first and requires MATCH, expands PRIMARY/RELATED rows and emits schema-v3 Windows SQLite shards inside one-entry ZIP-Deflate archives plus a manifest/digest report. Builder `payload_ref` now matches Cloudflare's strict `pr1_` + 128-bit base64url format: normal builds generate unique random refs; the Python API accepts an explicit list for deterministic builds, with count/format/uniqueness validation. Run [49216384782](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49216384782) passed **93 tests + 68 subtests**. Tests prove read-only source preservation, RELATED quarantine, shard SHA/size, rejection of bad historical keys/duplicate identities/invalid refs, random ref generation and byte-identical manifest/ZIP rebuild with fixed refs. No real M1 copy has been supplied, no historical DB has been audited and no real customer snapshot has been produced. This is not a D1 exporter, Worker endpoint or publication pipeline.

Windows now has `src/Oumijia.CatalogClient/HttpSnapshotTransport.cs`, `ITrustedSnapshotTransport` and `SnapshotBootstrapper.ApplyLatest(...)`. The draft transport contract is documented in the Windows repository at `docs/research/M3_HTTP_SNAPSHOT_TRANSPORT_CANDIDATE.md`. The Windows doc tip is `bb45bfbb` and records the bearer-isolation, required-header and no-redirect checks. It proposes authenticated API-envelope endpoints: `GET /api/v1/catalog/snapshot/latest` returns base64 exact manifest bytes plus a trusted SHA-256; `GET /api/v1/catalog/snapshot/shards/{payload_ref}` returns a short-lived object URL and matching SHA/size; the binary object GET is streamed only after expiry and host-allow-list checks. Windows run [49212129924](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/actions/runs/49212129924) passed **130/130**, including authenticated HTTP snapshot/search → mock License Key activation → verified EDZ and negative digest/session/host tests. Backend API DTO §8 has a revised candidate at commit `3ff2f46`; it is not yet accepted by all workstreams. Cloudflare route code remains deliberately disabled and does not implement this candidate.

Windows now also has `src/Oumijia.CatalogClient/HttpSnapshotTransport.cs`, `ITrustedSnapshotTransport` and `SnapshotBootstrapper.ApplyLatest(...)`. The draft transport contract is documented in the Windows repo at `docs/research/M3_HTTP_SNAPSHOT_TRANSPORT_CANDIDATE.md`. It proposes authenticated API-envelope endpoints: `GET /api/v1/catalog/snapshot/latest` returns base64 exact manifest bytes plus trusted SHA-256; `GET /api/v1/catalog/snapshot/shards/{payload_ref}` returns a short-lived object URL and matching SHA/size; the binary object GET is streamed only after expiry and host-allow-list checks. Windows run [49212129924](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/actions/runs/49212129924) passed **130/130**, including authenticated HTTP snapshot/search → mock License Key activation → verified EDZ and negative digest/session/host tests. This is transport code/test only: Cloudflare has not implemented these routes, and Backend API DTO §8 currently describes a different manifest response and shard lookup shape. Backend/Cloudflare must resolve that DTO discrepancy before any customer route is implemented.

Important verified design corrections:
- `v_catalog_searchable` emits PRIMARY relations only. The exporter must first reduce it to distinct artifact/publication/version anchors, then join `artifact_product_links` to expand PRIMARY and RELATED links.
- `v_catalog_downloadable` is also derived from the PRIMARY-only searchable view. RELATED download capability must therefore be derived by `version_id` existence, not `version_id + product_id`; a quarantined RELATED row remains hidden and `download_capable=0`.
- C8 availability is mapped using the blob state plus only boolean source-recovery / queued-refill facts; no Telegram source reference, R2 object key, lease ID or job ID enters customer rows.
- Proposed identity remains `record_id = version_id + ':' + product_id`; duplicate IDs, multiple PRIMARY links, quarantined PRIMARY links and duplicate version IDs fail closed.
- The reference partitioner uses caller-supplied row cap, BINARY/UTF-8 record-id sort and contiguous non-overlapping ranges. The cap is a test input, not a production capacity limit.
- The proposal keeps the snapshot fence at watermark W and immutable staged projection requirements.

**Still not executable or accepted:** final SQL/materializer against D1, metadata/EAN fallback order, version-level validation/build fields, search-normalized part/manufacturer/description algorithms, `updated_at` source set, byte/shard capacity, export auth/page DTO, opaque `payload_ref` resolution and workstream acceptance remain open. No `catalog_records` table, export route, migration, remote D1 operation or customer enablement was added.

## IA-11 remaining download / snapshot transport decisions

Still not agreed across workstreams:
- Exact download URL representation (`SigV4` URL versus opaque Worker-resolved reference) and host allow-list.
- Exact URL representation (`SigV4` URL versus opaque Worker-resolved reference), allowed host set, optional required headers and exact redirect policy remain pending. The explicit URL-expiry signal is `url_expires_at`; Windows uses it to GET the same `download_id` only while the reservation is live and never infers URL expiry from generic HTTP status.
- Windows client conforms to the Backend §6 candidate and versioned envelope: POST `/api/v1/downloads` with `Idempotency-Key`; GET `/api/v1/downloads/{download_id}` for same-download renewal; parse the endpoint DTO only from envelope `data`; separate reservation `expires_at` and URL `url_expires_at`; `202 RESERVED` with no URL is not downloadable; only `DOWNLOADING` reaches R2; public 410 `RESERVATION_EXPIRED` is terminal; generic R2 403/404/410 never trigger blind renewal. Net48 x64 run `49192333568` passed 125/125 including D-22 and P-29/P-30. Cloudflare explicitly tests activation POST and download POST remain 405, GET download remains 404 until cross-workstream approval and Worker implementation.
- Authenticated transport binding of the out-of-band manifest SHA.
- Snapshot export auth, bounded page DTO, opaque watermark and `payload_ref` resolution endpoint.
- Exact Worker-scoped one-object cache-fill upload authorization DTO.

## IA-11 snapshot registry ↔ wire-manifest reconciliation — new blocker

A direct comparison of `migrations/d1/0001_catalog_m1.sql`, `snapshot/registry.ts`, `snapshot/manifest.ts`, `snapshot/wire-manifest.ts` and the Windows transport exposed a separate registry mapping gap. The detailed candidate is in `M3_SNAPSHOT_REGISTRY_WIRE_RECONCILIATION.md` (Cloudflare branch).

- `catalog_snapshots` has no `generation` field; v3 wire manifest requires a positive generation. It must not be hardcoded to `1` for successive READY snapshots.
- `catalog_snapshot_shards` has only internal `object_key`, `shard_number`, SHA/size/row_count. It has no opaque `payload_ref`; do not expose `object_key`.
- `data_watermark_seq` is an internal D1 integer; the public wire manifest requires an opaque token. Never serialize the raw sequence.
- Existing internal `manifest_sha256` is produced by `createSnapshotManifest()` over the internal canonical draft object. The Windows wire digest is calculated over exact serialized schema-v3 wire bytes. These are different hashes and must not be conflated.
- Internal compression allows `zstd | zip | none`; first-integration wire parser accepts only `zip-deflate`. The mapping must reject unsupported formats.
- `contract_version` can be a frozen constant only after approval; `generated_at_utc` needs exact canonical UTC-second conversion rules.

The follow-up migration proposal `M3_SNAPSHOT_REGISTRY_V3_EXTENSION_PROPOSAL.md` describes nullable `generation` / `payload_ref` extension fields and fail-closed READY gates, HMAC watermark construction and immutable opaque resolver IDs. It is explicitly proposal-only; old rows remain NULL and unservable until a new approved v3 snapshot is built. No schema change is implemented.

Recommended design is recorded but not implemented: persist a monotonic generation and an opaque unique payload_ref under a separately approved migration; derive an authenticated opaque watermark token without exposing `data_watermark_seq`; serialize the canonical wire manifest and compute its external SHA over exact bytes. Resolver must authenticate session/client version, require a READY snapshot, bind the payload_ref to that exact snapshot/shard and issue only a short-lived object URL. No D1 migration, route, remote R2 or deployment was performed. This is now a hard prerequisite for implementing the customer snapshot route.

The Cloudflare branch contains the pure `snapshot/registry-wire-adapter.ts` mapping candidate and `tests/snapshot-registry-wire-adapter.test.ts` (9 tests; adapter `5a6a3bd`, strict `pr1_` validation `97246d0`, tests `8bb7af9` / `a503b3d`). It maps a normalized READY registry projection to the exact schema-v3 wire object, accepts only ZIP→`zip-deflate`, requires generation and an opaque watermark/payload_ref, ignores the internal manifest checksum, serializes canonical bytes and computes the external SHA over those bytes. It has no D1 query, R2 signer, route or write. The branch also contains `snapshot/watermark-token.ts` and its 5 tests (`b9855f1` / `5161404`) plus `snapshot/payload-ref.ts` and 3 tests (`a90f847` / `b832ad0`), which create/verify an HMAC watermark token and generate/validate random 128-bit `pr1_` references. Neither helper is wired to Worker secrets, D1 writes or API routes. Cloudflare run [49252369527](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49252369527) passed **18/18 files, 158/158 tests**, including the shared exact-byte golden manifest and resolver suite plus typecheck, local migration and snapshot lock/nonce tests. The adapter does not resolve the missing D1 fields; it deliberately fails closed until an approved registry extension supplies them. `M3_SNAPSHOT_REGISTRY_V3_EXTENSION_PROPOSAL.md` sketches generation uniqueness/immutability, random `payload_ref`, HMAC watermark token and exact wire-hash separation. It is documentation only and is not in the migration chain.

The wire parser `snapshot/wire-manifest.ts` now enforces the exact same `pr1_` + 22 URL-safe base64 characters rule, not just a generic opaque string; its fixtures and invalid-version tests are synchronized. Windows `SnapshotManifest.Parse` now enforces the same regex and its .NET harness passes 132/132. Cloudflare run [49250768247](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49250768247) passes **18/18 files, 157/157 tests**.

The branch also includes `snapshot/resolver.ts` and `tests/snapshot-resolver.test.ts` (14 tests). This pure resolver service candidate validates authenticated context, minimum client version, READY state, complete parent manifest, global `payload_ref` uniqueness, shard integrity metadata, exact HTTPS hostname allow-list, bounded signed-URL TTL and signer-required headers. It rejects bearer/cookie/hop-by-hop/prototype/CRLF/duplicate headers and never returns a private `object_key`. The mock signer and registry rows are synthetic. The candidate is documented at `M3_CUSTOMER_SNAPSHOT_RESOLVER_CANDIDATE.md`; no query adapter, signing secret, route registration or D1/R2 request was added. Worker `src/index.ts` still returns fail-closed for customer catalogue paths.

## Cross-language schema-v3 golden manifest

The same compact UTF-8 manifest fixture is committed in Backend `contracts/snapshot_wire_v3_golden.json`, Cloudflare `tests/fixtures/snapshot_wire_v3_golden.json`, and Windows `Fixtures/snapshot_wire_v3_golden.json`.  (128 random bits encoded as base64url). External SHA-256: `95534e6dd7636f01c2c3774498083693d7a6b73c116e75c048b05daf8ef49ada`. Backend run [49252308623](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49252308623), Cloudflare run [49252369527](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49252369527), and Windows run [49252593989](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/actions/runs/49252593989) all PASS against this fixture. It is conformance test data, not a published customer snapshot.

## Cross-language opaque watermark contract

All producer/consumer boundaries now require exactly `w1_` + 43 URL-safe base64 characters, representing a versioned HMAC-SHA-256 token. The Cloudflare helper `snapshot/watermark-token.ts` generates/verifies this token with domain separation against `(snapshot_id, data_watermark_seq)`; Backend local builder accepts only this shape and requires the caller to supply the token; Cloudflare registry adapter and wire parser and Windows `SnapshotManifest.Parse` all reject wrong version/length and raw numeric sequence values. The test fixture uses a shape-valid fixed token only; it is **not** an authenticated watermark for a real snapshot. The HMAC secret is still unconfigured and the helper is not wired to production D1/Worker routes.

## IA-12 — Client version

The supported-client policy remains DRAFT/default-deny with an empty active list. Tool 0.7.3 is a product version, not an assigned catalog client version. The current Tool is not yet a supported catalogue client.

## Cross-workstream acceptance gate

Before DTO freeze or runtime integration:
- Backend reviews and signs off the corrected protocol document and shared vector semantics.
- Backend + Cloudflare + Windows agree on `filename_key_v1` wire/storage mapping without M1 rewrite.
- All parties confirm schema v3, exact canonical manifest bytes, external hash binding, ZIP-Deflate, ZIP entry naming and provisional capacity limits.
- Windows standalone net48 x64 harness is CI-verified at **135/135** on `4a0da3a`, including strict `pr1_` payload_ref and `w1_` watermark version/length validation, shared golden manifest, authenticated HTTP snapshot, storage bearer isolation, required headers, redirect blocking, search, mock License Key activation and verified EDZ download. This does not replace actual Tool runtime wiring, EPLAN 2022.0.3, add-in unload/reload, MSI upgrade/rollback or production-service qualification.
- Backend/Worker/Windows agree the IA-11 download and cache-fill DTOs, URL TTL/headers/host strategy and reservation coupling.
- Backend/Cloudflare/Windows explicitly ACCEPT / CHANGE REQUIRED the revised Backend API DTO §8 / Windows HTTP snapshot transport candidate: exact manifest bytes + trusted SHA, opaque `pr1_` payload_ref, short-lived URL resolution, API envelope and client-version header. The candidate is implemented only in isolated libraries/services and remains unapproved.

- Snapshot barrier/outbox and builder fence behavior pass cross-system mock integration.
- Add-in unload/reload, MSI upgrade/rollback and actual EPLAN catalogue E2E remain NOT RUN and must be qualified before any Tool runtime/installer release.

## Owner decisions still required

- Optional OS-vault License Key persistence (default transient re-entry).
- Quota tiers and rolling window.
- Device ID semantics / rebind / lost-device policy.
- Offline grace beyond zero.
- Minimum supported catalog client version and activation of any supported-client entry.

## Safety boundary

Coordinator edits and evidence are limited to GitHub branches/docs/tests and local/mock CI. No paid Cloudflare resources, billing changes, remote D1/R2 operations, Worker deployments, route/domain/secret changes, Telegram live access, production License Server, real License Keys, Tool runtime/installer modifications, releases or main merges have been performed or authorized.


## IA-10 original SQLite/D1 finding — confirmed; candidate mitigation implemented

The direct SQLite test remains evidence that its built-in `lower()` does not lowercase arbitrary Unicode without ICU. The migration has been corrected to describe application-computed Unicode 15.1 keys and BINARY SQL comparison. The shared contract and implementation/test status are recorded in the IA-10 section above.

**Remaining blocker is acceptance, not absence of a candidate:** obtain explicit Backend, Cloudflare and Windows confirmation of Unicode 15.1, no-trim semantics, per-scalar single-scalar lowercase behavior, and the wire/storage sentinel mapping. The latest Cloudflare suite is 125/125 PASS, Windows is 125/125 PASS and Backend is 65 passed + 54 subtests; exhaustive full-codepoint reconstruction matches the contract. This does not authorize a historical key rewrite, schema/index migration or production route activation.
