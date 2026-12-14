# M3 Integration Alignment

**Coordinator status:** The three M3 workstreams have delivered prototype/candidate artifacts on their existing branches. The cross-workstream API/DTO is **NOT FROZEN**, release qualification is **NOT APPROVED**, and no runtime/production integration is authorized by this document.

Last reviewed: 2026-12-14 (UTC).

## Current remote baselines

| Workstream | Branch HEAD | Latest coordinator/agent change |
|---|---|---|
| Cloudflare | `agent/m3-cloudflare-d1-workers-r2` branch HEAD `eba26c76c578035486d4ddb181731b12df2f7c00` (matrix/docs tip); source/test HEAD `6b6b6a868f271c22c287f1886900ff3fa9574467`; projection doc `da0e37bc` | Run [`49191292889`](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49191292889) SUCCESS: 14/14 Vitest files, **123/123 tests**, TypeScript typecheck, migration-copy verification, local Miniflare migrations and snapshot-barrier/nonce conformance. Customer routes remain disabled. |
| Backend | `agent/m3-license-server-telegram-sync` branch HEAD `f9c49b6f981dd5ab5655f6c7bac5b3c38266c2dc` (projection/docs tip; source/test HEAD `f7c7a46f7f15feed3a096789c62a88f91cc12c7a`) | Run [`49191599651`](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49191599651) SUCCESS: **65 passed, 52 subtests passed** on CPython 3.13.18 / Unicode 15.1.0; exhaustive reconstruction of the complete single-scalar lowercase table matches the frozen contract exactly. |
| Windows | `agent/m3-windows-catalog-client` branch HEAD `94a033be2a373a9b533361ba965760b9b83f1a88` (docs tip; source/test HEAD `1daf648ccbf85dac99b8dea47d471673cd5fd4a6`) | Run [`49191089321`](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/actions/runs/49191089321) SUCCESS: .NET Framework 4.8 x64 **121/121 PASS, 0 FAIL, 0 SKIP** including pinned Unicode mapping, prefixless-key conformance and rejection of mismatched filename keys. EPLAN 2022.0.3 probe remains NOT RUN. |

No branch was merged to `main`.

## Evidence and verification status

| Workstream | Verified / reported evidence | Current qualification |
|---|---|---|
| Cloudflare | GitHub Actions run [49191292889](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49191292889) completed SUCCESS on source/test HEAD `6b6b6a8`: **14/14 Vitest files, 123/123 tests**, TypeScript typecheck, migration-copy check, local Miniflare migrations and snapshot write-barrier/nonce conformance all PASS. It includes the shared Unicode 15.1 map and API filename-prefix normalization. `worker.test.ts` continues to require activation POST 405, download POST 405 and download GET 404. | Local CI/emulator only; no remote D1/R2 or Worker deployment. Customer routes remain deliberately disabled. |
| Backend | GitHub Actions run [49191599651](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49191599651) SUCCESS on branch HEAD `f7c7a46`: **65 passed, 52 subtests passed** on CPython 3.13.18 / Unicode 15.1.0. The exhaustive test regenerates the single-scalar lowercase offset ranges over the full Unicode code-point space and matches the frozen contract and SHA-256 exactly. | Public-repo no-deploy CI. Passing tests do not constitute AGENT-02 protocol acceptance or owner decisions. |
| Windows | GitHub Actions run [49191089321](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/actions/runs/49191089321) completed SUCCESS on code/test HEAD `1daf648`: .NET Framework 4.8 x64 harness **TOTAL=121 PASS=121 FAIL=0 SKIP=0**. D-22 verifies mandatory API-envelope parsing; Unicode vectors, prefixless key parity and provider mismatch rejection are also covered. | Standard Windows runner, not EPLAN. New EPLAN 2022.0.3 probe, add-in unload/reload, MSI upgrade/rollback and catalogue E2E remain NOT RUN. |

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

The Backend protocol no longer contains the obsolete local-token/server-call open question, the old `ev_<hash>` identity example, the raw cache-job `object_key`/URL claim DTO, or the literal quota sample. The current Backend event prototype also enforces a JSON-object shape, ASCII object keys and JavaScript safe-integer bounds to keep Python event identity reproducible by a JavaScript Worker; the Worker endpoint and matching conformance tests remain pending. The Backend and Worker require canonical ASCII decimal HMAC timestamps (`0` or 1–12 digits without leading zero), with correctly signed negative tests for `01800000000`; Worker CI run `49137286854` is SUCCESS. The shared synthetic `catalog_event_v2` vector remains byte-identical across Backend and Cloudflare (blob SHA `1c49a73fcaa8046ce686459224e4412f1c13acc5`); Cloudflare CI verifies it and Backend CI verifies it (run `49191599651`). Backend's refreshed no-deploy suite reports 65 passed + 52 subtests. Passing tests do not constitute AGENT-02 protocol acceptance or owner decisions.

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

**Test status:** the net48 x64 harness defines 25 strict parser cases (S-P01..S-P25) plus S-20 for ZIP-member binding and D-01..D-22 for download/API-client behavior. GitHub Actions run [49191089321](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/actions/runs/49191089321) completed SUCCESS on source/test HEAD `1daf648`: **121/121 PASS**, including API envelope parsing and the Unicode filename-key consistency checks. This remains standalone harness evidence; it does not include EPLAN 2022.0.3.

## IA-10 filename identity — shared Unicode 15.1 implementation candidate

**Status: IMPLEMENTED IN ISOLATED LIBRARIES / CI-VERIFIED / NOT FROZEN.**

The three workstreams now contain an identical shared JSON contract:
- Backend + Cloudflare: `contracts/filename_key_v1_unicode_15_1.json`
- Windows: `src/Oumijia.CatalogClient/filename_key_v1_unicode_15_1.json`
- Exact blob SHA in all three repositories: `fb392b1e9d6d808c73102bf23fb2b1489d3c0b77` (12,378 bytes).
- Lowercase mapping table SHA-256: `6b5d676001ecf42bc03fb53af7335fe29c076be2bdee6b000f646f2efdf12d6e`.
- Unicode database: CPython 3.13.5 / Unicode 15.1.0; 19 shared golden vectors.

Candidate algorithm:
1. Extract basename after the last `/` or `\\`, independent of host OS.
2. Normalize to NFC.
3. Apply the frozen per-scalar lowercase offset map. Only one-scalar lowercase mappings are used; if lowercase expands to multiple scalars (for example U+0130), preserve the original scalar. Mapping is context-free (`ΟΣ` → `οσ`, not contextual final sigma).
4. Do not trim, casefold, strip diacritics or apply compatibility normalization.
5. Wire value = `@edz-file:` + mapped basename. Prefixless index candidate = mapped basename without the sentinel.
6. Store and query the application-computed prefixless value with SQLite/D1 BINARY semantics. SQL `lower()` is not part of the algorithm.

Code/test status:
- Backend: `edzbot/filename_key_v1.py` and `tests/test_filename_key_v1.py`; CI [`49191137876`](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49191137876) passed 64 tests + 52 subtests. An exhaustive table-reconstruction check against CPython 3.13.5 has now been added and needs its refreshed CI run.
- Cloudflare: `filename-key-v1.ts` and Vitest vector/API-prefix tests; API normalization now uses the pinned table; run [`49191292889`](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49191292889) passed **123/123** with migration copy, typecheck and local Miniflare snapshot/nonce checks.
- Windows: `FilenameIdentity` loads and checksum-verifies the shared contract resource; `SqliteCatalogProvider.UpsertRecord` rejects a supplied key that does not match the filename; run [`49191089321`](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/actions/runs/49191089321) passed **121/121** on net48 x64.

The migration comment now says app-computed Unicode 15.1 + BINARY; no SQL lowercase is used. The helper is not yet connected to a public customer route or production Tool runtime. Backend, Cloudflare and Windows must still explicitly ACCEPT the Unicode version, single-scalar expansion rule, whitespace behavior and prefixless-storage / sentinel-wire mapping. No data rewrite, new index or migration is authorized. Historical compatibility with stored M1 keys is also unproven: the gate requires recomputing all keys from authoritative filenames and byte-comparing; any mismatches require a separately approved versioned reindex/backfill proposal. No silent rewrite is allowed.

## IA-09 customer projection — design candidate, not implementation

The current D1 M1 migration does not create a `catalog_records` table. The Windows shard table is a customer projection of the operational M1 model. A detailed candidate is mirrored into both Backend and Cloudflare branches at:
`docs/proposals/d1-r2-v0.3/M3_CUSTOMER_CATALOG_PROJECTION_CANDIDATE.md`.

The candidate:
- Uses `v_catalog_searchable` as the eligible artifact/version anchor, then expands PRIMARY and RELATED product relations.
- Proposes stable `record_id = version_id + ':' + product_id`; duplicates fail snapshot build rather than silently merge.
- Maps only customer-safe identifiers/metadata, verified SHA/size, validation, availability, selection and relation state. Telegram IDs, source references, evidence IDs, blob IDs, R2 keys, tokens and operator notes are excluded.
- Uses the D1 C8 availability mapping; `DOWNLOAD_CAPABLE` requires `v_catalog_downloadable` and exact verified SHA/size.
- Marks RELATED product quarantine as `is_conflict_hidden`; the primary eligibility anchor still blocks a quarantined PRIMARY relation.
- Sorts the customer projection by BINARY `record_id` and partitions deterministic, contiguous, non-overlapping record-id ranges. Local query order `(part_key_norm, record_id)` is not the shard partition order.
- Requires a snapshot fence at watermark W, consistent/staged projection reads, aggregate validation and BUILDING → READY publication only while the fence holds.

**Not yet executable or accepted:** exact projection joins/fallbacks for description/EAN, search-normalized part/manufacturer/description fields, `updated_at` source set, EPLAN build rendering, related-quarantine display rules, shard thresholds, export auth/page DTO, and opaque `payload_ref` resolution need cross-workstream decisions and mock tests. The candidate query is illustrative only; no `catalog_records` table, export route, migration or D1 operation was added.

## IA-11 remaining download / snapshot transport decisions

Still not agreed across workstreams:
- Exact download URL representation (`SigV4` URL versus opaque Worker-resolved reference) and host allow-list.
- Exact URL representation (`SigV4` URL versus opaque Worker-resolved reference), allowed host set, optional required headers and exact redirect policy remain pending. The explicit URL-expiry signal is `url_expires_at`; Windows uses it to GET the same `download_id` only while the reservation is live and never infers URL expiry from generic HTTP status.
- Windows client conforms to the Backend §6 candidate and versioned envelope: POST `/api/v1/downloads` with `Idempotency-Key`; GET `/api/v1/downloads/{download_id}` for same-download renewal; parse the endpoint DTO only from envelope `data`; separate reservation `expires_at` and URL `url_expires_at`; `202 RESERVED` with no URL is not downloadable; only `DOWNLOADING` reaches R2; public 410 `RESERVATION_EXPIRED` is terminal; generic R2 403/404/410 never trigger blind renewal. Net48 x64 run `49191089321` passed 121/121 including D-22 and IA-10 identity checks. Cloudflare explicitly tests activation POST and download POST remain 405, GET download remains 404 until cross-workstream approval and Worker implementation.
- Authenticated transport binding of the out-of-band manifest SHA.
- Snapshot export auth, bounded page DTO, opaque watermark and `payload_ref` resolution endpoint.
- Exact Worker-scoped one-object cache-fill upload authorization DTO.

## IA-12 — Client version

The supported-client policy remains DRAFT/default-deny with an empty active list. Tool 0.7.3 is a product version, not an assigned catalog client version. The current Tool is not yet a supported catalogue client.

## Cross-workstream acceptance gate

Before DTO freeze or runtime integration:
- Backend reviews and signs off the corrected protocol document and shared vector semantics.
- Backend + Cloudflare + Windows agree on `filename_key_v1` wire/storage mapping without M1 rewrite.
- All parties confirm schema v3, exact canonical manifest bytes, external hash binding, ZIP-Deflate, ZIP entry naming and provisional capacity limits.
- Windows standalone net48 x64 parser/bootstrap/download harness is CI-verified at 121/121 on source/test `1daf648`; this does not replace EPLAN 2022.0.3, add-in unload/reload, MSI upgrade/rollback or product catalogue E2E qualification.
- Backend/Worker/Windows agree the IA-11 download and cache-fill DTOs, URL TTL/headers/host strategy and reservation coupling.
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

**Remaining blocker is acceptance, not absence of a candidate:** obtain explicit Backend, Cloudflare and Windows confirmation of Unicode 15.1, no-trim semantics, per-scalar single-scalar lowercase behavior, and the wire/storage sentinel mapping. The latest Cloudflare suite is 123/123 PASS and Windows is 121/121 PASS. Backend's exhaustive full-codepoint reconstruction assertion is in the latest branch and awaits refreshed CI. This does not authorize a historical key rewrite, schema/index migration or production route activation.
