# M3 Integration Alignment

**Coordinator status:** The three M3 workstreams have delivered prototype/candidate artifacts on their existing branches. The cross-workstream API/DTO is **NOT FROZEN**, release qualification is **NOT APPROVED**, and no runtime/production integration is authorized by this document.

Last reviewed: 2026-12-14 (UTC).

## Current remote baselines

| Workstream | Branch HEAD | Latest coordinator/agent change |
|---|---|---|
| Cloudflare | `agent/m3-cloudflare-d1-workers-r2` @ `9061d6323a5e89881aeda1b44083ee1c92704bc5` (source/test HEAD); docs tip `14ccbf594fe600c5f018520e803ac75ffbe0898d` | Run `49184862620` SUCCESS: 14/14 Vitest files, 117/117 tests; response-envelope assertions and explicit fail-closed activation/download routes. |
| Backend | `agent/m3-license-server-telegram-sync` @ `905a156112c2daa7c82bc173da140641f3d99a8b` (DTO documentation tip; code/test through `8c1750e`, CI workflow `098c944`) | Run `49142247328` SUCCESS: 60 tests + 31 subtests; DTO now explicitly requires the versioned envelope and defines `/api/v1/session/activate`. Protocol sign-off remains pending. |
| Windows | `agent/m3-windows-catalog-client` @ `cbfba2b3a3e740fccf110c1d9ad432cfffbfa5b6` (docs tip; functional code/test `5619696`) | Run `49184205072` SUCCESS: .NET Framework 4.8 x64 **112/112** including strict API-envelope parsing; EPLAN 2022.0.3 probe remains NOT RUN. |

No branch was merged to `main`.

## Evidence and verification status

| Workstream | Verified / reported evidence | Current qualification |
|---|---|---|
| Cloudflare | GitHub Actions run [49184862620](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49184862620) completed SUCCESS on `9061d63`: **14/14 Vitest files, 117/117 tests**, TypeScript typecheck, migration-copy check, local Miniflare migrations, snapshot write-barrier and nonce conformance all PASS. `worker.test.ts` verifies standard success/error envelopes, `POST /api/v1/session/activate` 405, `POST /api/v1/downloads` 405 and `GET /api/v1/downloads/{id}` 404. | Local CI/emulator only; no remote D1/R2 or Worker deployment. Customer routes remain deliberately disabled. |
| Backend | GitHub Actions run [49142247328](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49142247328) SUCCESS on checkout `098c944` (code/test through `8c1750e`): **60 passed, 31 subtests passed in 4.04s** across License Server, Sync Agent, shared vectors and signed HTTP integration. | Standard `ubuntu-latest` public-repo CI. No deploy. Passing tests do not constitute AGENT-02 protocol acceptance or owner decisions. |
| Windows | GitHub Actions run [49184205072](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/actions/runs/49184205072) completed SUCCESS on code/test HEAD `5619696`: .NET Framework 4.8 x64 harness **TOTAL=112 PASS=112 FAIL=0 SKIP=0**. D-22 verifies mandatory API-envelope parsing and rejects a legacy root-level success body. Earlier run [49146250038](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/actions/runs/49146250038) was 111/111 before envelope conformance was added. | Standard Windows runner, not EPLAN. New EPLAN 2022.0.3 probe, add-in unload/reload, MSI upgrade/rollback and catalogue E2E remain NOT RUN. |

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

The Backend protocol no longer contains the obsolete local-token/server-call open question, the old `ev_<hash>` identity example, the raw cache-job `object_key`/URL claim DTO, or the literal quota sample. The current Backend event prototype also enforces a JSON-object shape, ASCII object keys and JavaScript safe-integer bounds to keep Python event identity reproducible by a JavaScript Worker; the Worker endpoint and matching conformance tests remain pending. The Backend and Worker require canonical ASCII decimal HMAC timestamps (`0` or 1–12 digits without leading zero), with correctly signed negative tests for `01800000000`; Worker CI run `49137286854` is SUCCESS. The shared synthetic `catalog_event_v2` vector is byte-identical across Backend and Cloudflare (blob SHA `1c49a73fcaa8046ce686459224e4412f1c13acc5`); Cloudflare CI verifies it (run `49140075684`) and Backend CI verifies it (run `49142247328`). Backend's no-deploy suite reports 60 passed + 31 subtests. Passing tests do not constitute AGENT-02 protocol acceptance or owner decisions.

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

**Test status:** the net48 x64 harness defines 25 strict parser cases (S-P01..S-P25) plus S-20 for ZIP-member binding and D-01..D-22 for download/API-client behavior. GitHub Actions run [49184205072](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/actions/runs/49184205072) completed SUCCESS on source/test HEAD `5619696`: **112/112 PASS**, including API envelope parsing. This remains standalone harness evidence; it does not include EPLAN 2022.0.3.

## IA-10 filename-key source-of-truth discrepancy

The source audit found a concrete inconsistency:
1. `migrations/d1/0001_catalog_m1.sql` documents the physical `filename_key_v1` column as `NFC + lower()`, with no sentinel.
2. Backend API DTO field table described `NFC + lower`, but its sample catalogue response emitted `@edz-file:`.
3. Windows contract declares `@edz-file:` as the cross-system canonical prefix.

Proposed no-rewrite compatibility mapping:
- Physical M1/D1 index stays prefixless: `NFC(basename).lower()`.
- Customer wire/API projection adds `@edz-file:`.
- Incoming wire prefix search strips only the sentinel before using the historical D1 index.
- No M1 data rewrite or index migration.

Backend DTO description has been updated by coordinator commit `a3e52ce` to describe the prefixed wire value while retaining the prefixless internal storage proposal. Backend and Windows explicit approval remains pending. Cloudflare helper remains **NOT WIRED** into `CatalogRepository` SQL until that approval is received.

## IA-11 remaining download / snapshot transport decisions

Still not agreed across workstreams:
- Exact download URL representation (`SigV4` URL versus opaque Worker-resolved reference) and host allow-list.
- Exact URL representation (`SigV4` URL versus opaque Worker-resolved reference), allowed host set, optional required headers and exact redirect policy remain pending. The explicit URL-expiry signal is `url_expires_at`; Windows uses it to GET the same `download_id` only while the reservation is live and never infers URL expiry from generic HTTP status.
- Windows client conforms to the Backend §6 candidate and versioned envelope: POST `/api/v1/downloads` with `Idempotency-Key`; GET `/api/v1/downloads/{download_id}` for same-download renewal; parse the endpoint DTO only from envelope `data`; separate reservation `expires_at` and URL `url_expires_at`; `202 RESERVED` with no URL is not downloadable; only `DOWNLOADING` reaches R2; public 410 `RESERVATION_EXPIRED` is terminal; generic R2 403/404/410 never trigger blind renewal. Net48 x64 run `49184205072` passed 112/112 including D-22. Cloudflare explicitly tests activation POST and download POST remain 405, GET download remains 404 until cross-workstream approval and Worker implementation.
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
- Windows standalone net48 x64 parser/bootstrap/download harness is now CI-verified at 112/112 on source/test `5619696`; this does not replace EPLAN 2022.0.3, add-in unload/reload, MSI upgrade/rollback or product catalogue E2E qualification.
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


## IA-10 corrective finding — SQLite/D1 `lower()` is not Unicode normalization

**Status: BLOCKER / NOT FROZEN (2026-12-14).**

A direct runtime check against the standard SQLite library used by the local environment returned:

| Input | SQLite `lower(input)` |
|---|---|
| `ÄBC` | `Äbc` |
| `İstanbul` | `İstanbul` |
| `ẞtraße` | `ẞtraße` |
| `ÉPLAN` | `Éplan` |

Only ASCII letters were lowercased. The D1-safe migration defines `filename_key_v1` as `NFC + lower()` but does not register or require the SQLite ICU extension. Therefore that phrase is not a portable definition of Unicode lowercase: Python's Unicode `str.lower()` and SQLite/D1 built-in `lower()` can produce different keys for non-ASCII filenames. A prefixless physical index plus a prefixed wire projection does not resolve this normalization mismatch.

**Required before IA-10 acceptance:**
1. Define one language/runtime-independent normalization algorithm, including Unicode data/version and behavior for at least Vietnamese diacritics, Turkish dotted/dotless I, German sharp S, and composed/decomposed forms.
2. Produce shared golden vectors and verify identical output in Backend Python, Windows/.NET, and Cloudflare/Worker TypeScript.
3. Treat the normalized key as an application-computed value stored and queried with SQLite/D1 binary semantics; do not rely on built-in SQL `lower()` for Unicode. Any alternative requiring ICU must first prove that the target D1 runtime provides the same extension and behavior.
4. Keep the proposed `@edz-file:` wire sentinel separate from the physical key only after the normalization algorithm is agreed. No M1 data rewrite or index migration is authorized by this finding.

**No implementation or data migration was made.** Existing CI results do not cover this cross-runtime Unicode normalization issue. IA-10 remains open pending a shared algorithm, golden vectors, and explicit Backend/Windows/Cloudflare acceptance.
