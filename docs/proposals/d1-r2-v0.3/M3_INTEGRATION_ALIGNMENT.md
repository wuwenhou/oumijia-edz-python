# M3 Integration Alignment

**Coordinator status:** The three M3 workstreams have delivered prototype/candidate artifacts on their existing branches. The cross-workstream API/DTO is **NOT FROZEN**, release qualification is **NOT APPROVED**, and no runtime/production integration is authorized by this document.

Last reviewed: 2026-12-14 (UTC).

## Current remote baselines

| Workstream | Branch HEAD | Latest coordinator/agent change |
|---|---|---|
| Cloudflare | `agent/m3-cloudflare-d1-workers-r2` @ `a4ec4fd7f83db76c3ca60c9ee49a84b0c2a92347` (code/test HEAD) | Added fail-closed catalogue `size_bytes` safe-integer validation; Actions run `49141117220` SUCCESS (116/116 tests). |
| Backend | `agent/m3-license-server-telegram-sync` @ `8c1750e970991a978d9b68e6b7cf7832ee0978a6` | Strict event JSON/shared ev2 vector, reservation expiry/size handling, exact internal 409 error mapping and HTTP integration regression; tests still await Agent execution. |
| Windows | `agent/m3-windows-catalog-client` @ `4653ff1da27e827b89728d7997f3cd889c37b075` | Strict parser candidate aligned with `zip-deflate`, non-empty snapshots and safe aggregate totals; 25 parser cases / S-20 ZIP-member test; net48 build/harness still NOT RUN. |

No branch was merged to `main`.

## Evidence and verification status

| Workstream | Verified / reported evidence | Current qualification |
|---|---|---|
| Cloudflare | GitHub Actions run [49141117220](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49141117220) completed SUCCESS on `a4ec4fd`: **14/14 Vitest files, 116/116 tests**, TypeScript typecheck, migration-copy check, local Miniflare migrations and snapshot write-barrier/nonce conformance all PASS. `catalog.test.ts` includes invalid-size and max-safe-integer boundary cases. | CI/local emulator only; no remote D1/R2, route or deployment evidence. |
| Backend | Agent-reported 50/50 SQLite/mock tests at baseline `6e331d9` (7 shared-vector + 18 Sync + 20 License + 5 integration; historical baseline only). Shared vector blob SHA is identical on Backend and Cloudflare: `1c49a73fcaa8046ce686459224e4412f1c13acc5`. | `a3e52ce` corrected protocol/DTO; `124426f` adds canonical HMAC timestamp validation/test; `ed072b2` adds strict Sync event JSON/safe-integer validation and 3 test methods; `7b24865` restricts canonical object keys to ASCII; `5634f5b` fixes stale reservation replay/release expiry transitions and adds 2 tests; `3ef2000` updates protocol §4.1/§4.3; `ec3dd3a` bounds reservation sizes to JavaScript safe integers; `13ad442` adds Python verification of the shared `ev2_` golden vector; `6cc3656` aligns expired commit replay with `RESERVATION_EXPIRED`; `e8052c4` clarifies internal 409 versus public 410 mapping/URL renewal; `8c1750e` adds HTTP regression distinguishing expired from released reservations. Backend execution of coordinator changes remains unverified. The shared vector file is byte-identical on Backend and Cloudflare, but Backend execution of the new tests is not yet verified. No execution of these coordinator changes is claimed; AGENT-02 has been asked to run the suite and review event, reservation expiry/size, and internal/public HTTP error mapping. |
| Windows | Agent-reported 77/77 tests and EPLAN 2022.0.3 x64 probe at alignment baseline `7876be8`: native x64 resolution/FTS5, x86 DLL rejection, swap-lock behavior and repeatability. | New strict parser candidate is now committed through `4653ff1`, but its net48 build/harness has **NOT RUN / NOT VERIFIED**. It adds 25 parser cases (S-P01..S-P25) and S-20 ZIP-entry binding; request AGENT-01 to execute and report results. No Tool runtime/MSI integration. |

## IA-01..IA-08 — Backend protocol correction

The Backend protocol remains **DRAFT**. The coordinator's documentation-only correction `a3e52ce` reconciles the earlier normative text with the agent's IA summary:

| ID | Current documented rule | Remaining qualification |
|---|---|---|
| IA-01 License Key refresh | Explicit License Key re-entry is default; OS-vault persistence requires an owner decision. No silent persistence. | OWNER DECISION: whether to approve optional OS-vault persistence. |
| IA-02 Revocation / outage | Activation, reserve, commit and release always call License Server. Read-only catalogue may locally validate an unexpired token (maximum 1 hour). Downloads fail closed on License Server outage; offline grace defaults to zero. | Worker is not deployed; cross-system revocation and outage tests remain mock-only. Offline grace is OWNER DECISION. |
| IA-03 Quota | `3 / 86400` is explicitly illustrative only. | Quota tiers/window remain OWNER DECISIONS. |
| IA-04 Device ID | Device identity and rebind/lost-device behavior are OWNER DECISIONS. | No device-rebind policy may be enabled without owner approval. |
| IA-05 Reservation | COMMITTED / RELEASED / EXPIRED are terminal. Stale RESERVED rows are expired before replay; late release remains EXPIRED; committing EXPIRED yields internal 409 `RESERVATION_EXPIRED`, while RELEASED yields 409 `RESERVATION_NOT_ACTIVE`. The customer API maps only expiry to 410. Reserve/commit sizes are positive JS-safe integers. | Worker must not issue URLs for EXPIRED; only renew URL for a still-RESERVED row with TTL shorter than remaining reservation lifetime. New authorization after expiry needs new Idempotency-Key. Public gateway translation remains unimplemented. |
| IA-06 Event identity | Versioned `ev2_` ID, canonical UTF-8 JSON, ASCII object keys, JS-safe integers and a length-prefixed tuple; payload is a JSON object. Shared synthetic `catalog_event_v2` vector SHA is identical in Backend/Cloudflare and tested in both languages. | Cloudflare test CI PASS; Backend vector test execution pending. Worker event-ingestion endpoint is not implemented and must remain disabled pending cross-language endpoint/tuple-conflict tests. |
| IA-07 Cache fill | Agent receives opaque `job_handle` + scoped one-object `upload_authorization`; no raw R2 `object_key` or bucket credentials. | Actual Worker authorization endpoint/headers/expiry remain proposed, no live R2 operation. |
| IA-08 Snapshot barrier | On `503 SNAPSHOT_BUILD_IN_PROGRESS`, outbox remains PENDING, checkpoint unchanged, Retry-After honored, same event IDs and exact payload bytes replayed; lost fence aborts and no READY. | HTTP/Worker/builder end-to-end remains unrun; prototype/mock evidence only. |

The Backend protocol no longer contains the obsolete local-token/server-call open question, the old `ev_<hash>` identity example, the raw cache-job `object_key`/URL claim DTO, or the literal quota sample. The current Backend event prototype also enforces a JSON-object shape, ASCII object keys and JavaScript safe-integer bounds to keep Python event identity reproducible by a JavaScript Worker; the Worker endpoint and matching conformance tests remain pending. The latest Backend and Worker implementations also require the internal HMAC timestamp to be canonical ASCII decimal Unix seconds: `0` or 1–12 digits with no leading zero. Both branches contain a negative test that signs the invalid `01800000000` form correctly and expects an authentication rejection; Worker CI run `49137286854` is SUCCESS. The shared vector remains unchanged. Coordinator changes are **not** an AGENT-02 approval; Issue #6 requests an explicit review.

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

**Test status:** the harness now defines 25 parser cases (S-P01..S-P25) plus S-20 for mismatched ZIP member name.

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

Backend DTO description has been updated by coordinator commit `a3e52ce` to describe the prefixed wire value while retaining the prefixless internal storage proposal. Backend and Windows explicit review is still pending. Cloudflare helper remains **NOT WIRED** into `CatalogRepository` SQL until that review is received.

## IA-11 remaining download / snapshot transport decisions

Still not agreed across workstreams:
- Exact download URL representation (SigV4 URL vs opaque Worker-resolved reference).
- Allowed host set, required headers, TTL and redirect rules.
- Binding of signed URL lifetime to remaining reservation time and refresh behavior.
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
- Windows runs the updated net48 parser/bootstrap test harness and records actual PASS/FAIL/SKIP; historic baseline results must not be used as evidence for new code.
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
