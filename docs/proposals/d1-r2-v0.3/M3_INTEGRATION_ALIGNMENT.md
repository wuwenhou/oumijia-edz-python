# M3 Integration Alignment

**Coordinator status:** M3 workstream implementations and the Backend IA-01..IA-08 corrective package are delivered on their existing branches. Cross-workstream API/DTO freeze and release qualification are **NOT APPROVED**. This matrix is the current review record, not a production contract.

Last reviewed: 2026-12-13 (UTC).

## Current remote baselines

- Cloudflare: `agent/m3-cloudflare-d1-workers-r2`; latest code/test HEAD validated by CI `e15f9a19ae929c5fb0fbf3c75b52b3c97a9a2dd3` (alignment docs are updated on the same branch).
- Backend: `agent/m3-license-server-telegram-sync` @ `6e331d9954a1e91f8fb82899f2d46392645d0275`.
- Windows: `agent/m3-windows-catalog-client` @ `7876be8e4ab0d59c1e823cf842e69ef5fab5d000`.

## Evidence received

| Workstream | Evidence | Review status |
|---|---|---|
| Cloudflare | Shared session/HMAC vector consumer; strict Windows-proposed snapshot manifest candidate; filename-key compatibility mapping candidate. Latest code CI [49130853094](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49130853094) completed SUCCESS on `e15f9a1`: typecheck + 14 Vitest files PASS, local Miniflare migrations and snapshot write-barrier/nonce conformance PASS. | Accepted as local candidate evidence only; no remote D1/R2 evidence and no registry/runtime wiring. |
| Backend | Corrective commit `6e331d9`; protocol IA-01..IA-08; shared vector; 50/50 Agent-reported SQLite/mock tests (7 vectors + 18 Sync + 20 License + 5 integration). | Accepted as prototype evidence, subject to protocol-document consistency review below. No backend Actions run was present when checked. |
| Windows | Consolidated commit `7876be8`; contract note; 77/77 Agent-reported tests. EPLAN 2022.0.3 x64 probe twice: native resolution/FTS5, x86 DLL rejection, swap locking and restart repeatability. | Accepted as Windows prototype evidence. Add-in unload/reload, MSI upgrade/rollback and EPLAN catalog E2E remain NOT RUN. |

The shared JSON vector in the Backend and Cloudflare branches is byte-identical: both GitHub contents endpoints return blob SHA `d8625d87dc8b60f12d5377d70df196e75e36b4f7`. Backend reports file SHA-256 `89bb9b1d5b5861e988a8a3d4cf6dbbeaa5ee2d39513c54b9c589954496ac7ae7`. Windows treats the session token as opaque; a copy of this Python/TypeScript vector was not found in the Windows branch and is not required for its token handling tests.

## IA-01..IA-08 — Backend correction review

| ID | Result | Remaining qualification |
|---|---|---|
| IA-01 Key refresh | OWNER DECISION recorded; no silent License Key persistence. | Decide explicit re-entry vs owner-approved OS-vault storage before UX/API freeze. |
| IA-02 Revocation | Prototype distinguishes server-authoritative activation/reservation/commit/release from local read-only token validation; download fails closed on License Server outage. | Offline grace remains OWNER DECISION (default 0); Worker routes are not deployed. |
| IA-03 Quota | `3 / 86400` is illustrative only. | Quota tier/window remain OWNER DECISIONS. |
| IA-04 Device ID | Installation/hardware/rebind semantics marked OWNER DECISION. | No rebind behavior may be enabled without owner policy. |
| IA-05 Reservation | Terminal replay, idempotent identical commit, ambiguous retry and URL TTL < remaining reservation lifetime are documented. | Protocol must clarify that an EXPIRED terminal reservation cannot be revived using the same idempotency key; a new authorization must be explicit. |
| IA-06 Event identity | v2 canonical UTF-8 JSON, integer-only values, operation included, length-prefixed identity tuple, tuple conflict rejection; 64 KiB / 500 batch limits. | Python implementation/tests are local prototype. Worker ingestion DTO/limits must be checked against the same rules before routes open. |
| IA-07 Cache fill | Agent abstraction uses opaque handle + scoped authorization; raw R2 object key is not exposed by the adapter. | Actual Worker-scoped upload authorization is not live; endpoint DTO remains proposed. |
| IA-08 Snapshot barrier | Outbox keeps PENDING, leaves contiguous checkpoint unchanged, honors Retry-After and reuses event identity/payload; lost fence aborts. | Cross-system HTTP/Worker/builder E2E remains unrun; external snapshot builder is a protocol design, not a production service. |

## Snapshot parser hardening follow-up

After the previously validated code/test baseline `e15f9a1`, the Cloudflare candidate received the following updates on the existing branch:
- `a3f60e0`: bound duplicate-key scanner recursion to a maximum JSON nesting depth of 32.
- `c314472`: add regression tests for escaped-equivalent duplicate property names, excessive nesting and invalid UTF-8.
- `627ff16`: accept schema version 3 only and enforce candidate resource ceilings.
- `80c35f2`: add tests for unsupported schema version, over-size manifest and excessive shard count.

The manifest test file now contains **24 cases** (18 original + 3 parser-hardening + 3 schema/resource-boundary cases).

**CI verified:** all four relevant push workflow runs completed SUCCESS:
- `49132368749` — source nesting-depth bound.
- `49132373658` — escaped duplicate / nesting / invalid UTF-8 tests.
- `49133006656` — schema/resource validator bounds.
- `49133011145` — resource-boundary regression tests; latest suite result **14 test files / 108 tests PASS**, TypeScript typecheck PASS, migration-copy verification PASS, local Miniflare migration PASS and local snapshot write-barrier/internal nonce conformance PASS.

These runs only exercised GitHub Actions local checks and local Miniflare. They do not prove remote D1/R2 behavior or Worker deployment.

The validator accepts schema version 3 only and currently caps the manifest at 2 MiB / 2,048 shard descriptors. These are provisional defensive implementation ceilings and remain subject to Backend/Windows capacity review; they are not frozen contract values. The candidate remains separate from `manifest.ts` / registry and has no route or repository SQL wiring.

## Filename-key source-of-truth discrepancy (source audit)

A source-level review confirms that the prefix question is a real document/schema inconsistency, not just a difference in implementation terminology:

1. `migrations/d1/0001_catalog_m1.sql` defines `catalog_artifacts.filename_key_v1 TEXT NOT NULL` with the comment `NFC + lower(), frozen`; it does not include the `@edz-file:` sentinel in that storage description.
2. `docs/proposals/d1-r2-v0.3/API_DTO_CONTRACT_v0.3.md` describes the field table as `NFC + lower, informational`, while its sample catalogue response emits `@edz-file:example.edz`.
3. Windows' `docs/research/M3_WINDOWS_INTEGRATION_CONTRACT.md` says `@edz-file:` is the cross-system canonical prefix and describes it as frozen M1.

The Cloudflare candidate deliberately preserves the M1 prefixless D1 index and applies the sentinel only at the public wire boundary. This matches the physical column description while preserving the Windows/API sample wire value, and avoids rewriting old M1 rows. It remains a compatibility proposal: Backend must approve the storage/wire distinction and Windows must confirm its parser/provider expects the prefixed DTO. Do not connect the helper to `CatalogRepository` SQL before that explicit agreement.

## Protocol-document consistency findings

The Backend protocol is still labelled DRAFT, correctly. However, several earlier normative examples/sections remain inconsistent with its new IA alignment section and must be reconciled before anyone treats the document as a single source of truth:

1. §2.1 activation response still shows `quota_limit: 3` and `quota_window_seconds: 86400` as concrete values. Mark the entire response as illustrative or remove these fields until an owner-approved plan exists.
2. §2.2 still describes refresh using a stored License Key. Replace this with the explicit OWNER DECISION (re-entry or owner-approved vault persistence; no silent storage).
3. §2.2 token signing text still uses an ambiguous `"oumj1."+payload`. State exact ASCII bytes: `oumj1.` + the Base64URL-encoded payload segment without padding.
4. §3 still describes `METHOD + path` without the finalized canonical byte definition. State uppercase method, raw path plus raw query exactly as received, decimal timestamp, nonce, lowercase SHA-256 of exact body bytes, LF separators, UTF-8, no trailing LF.
5. §6.1 still contains the legacy `ev_<hash>` event example and older event derivation. Align it with v2 (`ev2_<64hex>`, operation included, length-prefixed identity tuple and canonical payload bytes).
6. §6.2 still shows `object_key` and `upload_url` in the Sync Agent claim response. Replace with opaque `job_handle` and scoped `upload_authorization`; keep R2 key and signed URL control behind the Worker boundary.
7. §9 repeats the old open question about local token verification vs server call. Reconcile it with IA-02 and preserve offline grace as an owner decision.
8. The sentence in §4.1 “same key ... returns the stored reservation (any state)” plus IA-05 “if reservation expires, re-reserve” needs one unambiguous rule: terminal EXPIRED/RELEASED stays terminal; a new authorization uses a new idempotency key. Do not silently issue a new reservation under the old terminal identity.

These are documentation consistency corrections, not a request to change the already passing local prototype behavior without tests.

## IA-09..IA-11 — Windows proposal and cross-agent review

Windows supplies a detailed **PROPOSED** snapshot/download contract in `docs/research/M3_WINDOWS_INTEGRATION_CONTRACT.md`:

- Customer projection: one `catalog_records` table; `record_id` sole unique key; SHA non-unique; six B-tree indexes plus unicode61/trigram FTS5.
- Stable local order `(part_key_norm, record_id)`; disjoint shard membership validated using record_id ranges.
- Manifest: UTF-8 no BOM, fixed property template, no embedded self-hash, out-of-band hash over exact bytes, RFC3339 UTC timestamps and integer numbers.
- Container: ZIP, one `shard-NNNNN.sqlite` entry, Deflate method 8; Zstd disabled.
- Download URL held in memory; opaque IDs persisted; HTTPS/host allow-list/redirect blocking; verify .part size/SHA before atomic rename.

These decisions have **not yet been jointly approved by Backend and Cloudflare**. Required closure:

| ID | Open point | Required action |
|---|---|---|
| IA-09 | Customer SQLite projection, sort/shard, manifest canonical bytes and ZIP semantics. | Backend and Cloudflare explicitly mark each field/layout/rule AGREED or CHANGE REQUIRED. Windows parser still has a GAP: duplicate and unknown manifest properties are not rejected. |
| IA-10 | Windows proposes `@edz-file:` as cross-system canonical `filename_key_v1`; existing Backend/D1 representation was previously observed without this prefix. | Backend + Cloudflare must decide canonical representation and a backward-compatible read/write migration. No silent M1 key rewrite. |
| IA-11 | `payload_ref`, snapshot auth/paging/watermark, download URL type (SigV4 vs opaque), exact allowed hosts, required headers and TTL remain open. | Cloudflare must specify transport-facing DTO values; Backend must review reservation coupling; Windows must validate allow-list behavior from mock fixtures. |

## Cloudflare candidate conformance work (not frozen)\n\n- Snapshot wire manifest candidate: `docs/proposals/d1-r2-v0.3/M3_SNAPSHOT_WIRE_CONTRACT_CANDIDATE.md`; strict validator + malformed-input corpus (18 tests) are separate from the old registry manifest and do not replace it.\n- Filename key compatibility candidate: `src/catalog/filename-key-v1.ts` proves a wire `@edz-file:` representation can map to the historical prefixless D1 index without rewriting M1 rows. It is not wired into `CatalogRepository` until Backend explicitly approves.\n- Candidate CI status must be read from the latest workflow run for the branch; never infer success from an earlier commit.\n\n## IA-12 — Client version

The catalog-client-version policy remains DRAFT/default-deny with an empty active supported-client list. Tool 0.7.3 remains a product version, not an assigned catalog client version. No real Tool release is supported until its client integration is qualified and an owner-reviewed mapping is supplied.

## Cross-workstream acceptance gate

Before DTO freeze or runtime integration, all items below must pass:

- The Backend protocol's normative sections and its IA summary express identical rules (see consistency findings above).
- Backend and Cloudflare continue consuming the same byte-identical session/HMAC vectors; negative tests cover query mutation and percent-encoding.
- Backend event-v2 identity, tuple-conflict and batch/payload limits are reflected in the Worker ingestion contract and tests.
- Snapshot 503/outbox tests prove pending/checkpoint/retry semantics; a stale fence cannot publish READY.
- Backend + Cloudflare approve the Windows SQLite projection, manifest canonicalization, ZIP member naming, `filename_key_v1` normalization and download DTO.
- Windows rejects duplicate/unknown manifest properties and passes malformed-manifest, interrupted-stage and old-catalog-preservation tests.
- Add-in lifecycle, MSI upgrade/rollback and actual EPLAN catalog E2E must be qualified before Tool runtime/installer integration is released.

## Owner decisions still required

- License Key refresh UX: explicit re-entry or approve OS-vault persistence.
- Quota tiers and rolling window.
- Device ID semantics and device re-binding/lost-device policy.
- Offline grace (default 0).
- Minimum catalog client version and activation of any supported-client matrix entry. Keep the matrix default-deny until approved.

## Safety boundary

Local SQLite, synthetic vectors, mock Worker and GitHub documentation/tests only. No paid Cloudflare resource creation, billing mutation, remote D1/R2 operation, Worker deployment, route/domain/secret mutation, Telegram live access, production License Server, real License Key, Tool runtime/installer modification, release or main merge is authorized or performed.
