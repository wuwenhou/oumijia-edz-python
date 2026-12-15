# OUMIJIA EDZ M3 — Agent Handoff Report

**Report date:** 2026-12-14 (UTC). **Coordinator status:** candidate implementation and synthetic CI evidence exist across all three workstreams. The cross-workstream DTO is NOT FROZEN and release qualification is NOT APPROVED.

## 1. Current verified workstream status

| Workstream | Repository / branch | Latest verified status | Qualification |
|---|---|---|---|
| AGENT-02 Backend | wuwenhou/oumijia-edz-python / agent/m3-license-server-telegram-sync | HEAD 917d978b9b03d2b86ece045c9f9cb26635b4763e. Actions [49292641179](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49292641179): **98 passed + 71 subtests**, CPython 3.13.18 / Unicode 15.1.0. | Local Python/SQLite/mock only. Builder supports read-only local M1 projection, pr1_ references, w1_ watermark shape, deterministic manifest/ZIP output and shared golden vectors. No actual M1 file was supplied or audited; no customer snapshot generated. |
| AGENT-03 Cloudflare | wuwenhou/oumijia-edz-python / agent/m3-cloudflare-d1-workers-r2 | Current branch HEAD 10865eaef6b796f32a75007513eccab9a5337291 (handoff documentation commit); verified code/test tip 3967a70c8d736ffa25e0ace3c2af1185f0f3d04c. Actions [49313769425](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49313769425): **23/23 files, 196/196 tests**, TypeScript, local Miniflare migrations and snapshot write-barrier/nonce all PASS. | Injectable HTTP handler now compiles and passes tests. Auth/route/repository components remain candidates using fake D1, test keys and mock signer. Production Worker src/index.ts remains fail-closed (503 SESSION_AUTH_NOT_CONFIGURED). |
| AGENT-01 Windows | wuwenhou/Tool-Oumijia-EPLAN / agent/m3-windows-catalog-client | HEAD e53573ecd345e57471146dd1c5dce30f8957236c. Actions [49285417971](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/actions/runs/49285417971): **136/136 PASS**, .NET Framework 4.8 x64. | Isolated CatalogClient + loopback HTTP mocks. Strict manifest parser, pr1_ / w1_ validation, shared manifest SHA and HMAC vector, HTTP snapshot/search/mock activation/download chain and storage security tests pass. Main Tool runtime is not wired; EPLAN 2022.0.3 lifecycle/MSI/production E2E not run. |

No branch was merged to main.

## 2. Shared contract and golden vectors

All three repositories carry the same compact schema-v3 manifest fixture: 505 UTF-8 bytes, no BOM, fixed property order, ZIP-Deflate shard. SHA-256: **55b9c827a824c01a0fbeb4c3014def2447ce8d3ef1c8acf599c213509f2e6ce7**.

Contract candidates:
- payload_ref: exactly pr1_ + 22 base64url characters (128 random bits).
- data_watermark: exactly w1_ + 43 base64url characters (HMAC-SHA-256 without padding).
- Shared HMAC vector: snapshot_golden_01 + sequence 123 → w1_iR2wGBGtOo3s6hbtSKsbT4V1I_MyHbVQZUxTFrGssc4.
- HTTP latest route: GET /api/v1/catalog/snapshot/latest → manifest_bytes_base64 + manifest_sha256.
- HTTP shard route: GET /api/v1/catalog/snapshot/shards/{payload_ref} → url, url_expires_at, sha256, size_bytes, required_headers.
- API headers: Authorization: Bearer <oumj1 session> and X-OUMIJIA-Catalog-Client-Version.

The HMAC test key is public conformance data only. Never configure it in a production Worker or License Server. The DTO is a candidate, not an approved/frozen contract.

## 3. Cloudflare candidate chain

Cloudflare now has local candidates for:
1. oumj1 read-only session verification with injected kid resolver, aud=edz-catalog and max 1-hour TTL.
2. Snapshot manifest/shard HTTP handler and v1 API envelope.
3. Bounded D1 repository design: global payload_ref lookup LIMIT 2; fetch one parent snapshot; fetch only that parent's shards ORDER BY shard_number LIMIT 2049.
4. HMAC w1_ watermark derivation, strict pr1_ validation and HTTPS signer checks.
5. Composed synthetic E2E: signed test session → HTTP manifest → fake-D1 repository → HMAC watermark/exact SHA → shard resolver → mock signer → Windows-compatible envelope.

The local schema probe confirms current M1 D1 lacks generation and payload_ref. The fake-D1 candidate cannot run against the existing M1 schema. No migration has been applied.

The new http-handler.ts was added as an injectable handler candidate. The first compile issue (TS2459) came from importing SnapshotRegistryReadRow and SnapshotShardReadRow from resolver.ts; commit 441142e corrected the imports to registry-wire-adapter.ts. The first handler test run then identified two test/validation issues. Commit f6bb3c7 validates canonical client version before calling verifySession; commit 3967a70 separates malformed/path-traversal refs (no repository lookup) from well-formed but unknown refs (bounded LIMIT 2 lookup, then 404). Final CI [49313769425](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49313769425) passed **23/23 files, 196/196 tests**, typecheck, local Miniflare migrations and snapshot write-barrier/nonce. The handler is now verified as an isolated candidate, not a production route.

## 4. Open blockers — do not bypass

1. Cross-agent API/DTO sign-off: schema-v3 manifest, external digest, paths/envelope/headers, pr1_, w1_, client-version rule and shard URL semantics.
2. Registry schema: current M1 has no generation or payload_ref. The nullable-column/index/READY-gate migration sketch is proposal-only.
3. Production HMAC/session keys: only public test vectors and injected mock keys are used. No production key/secret is configured.
4. License policy: oumj1 is DRAFT. Read-only catalogue may locally verify an unexpired token (maximum 1 hour); revocation is authoritative at the next server-authoritative operation. Activation/reserve/commit/release must call License Server. Quota/tier rules remain owner decisions.
5. Historical compatibility: no actual historical M1 database has been audited; no historical-key MATCH result or customer snapshot is available.
6. Windows product integration: standalone library tests do not prove the main Tool uses it. EPLAN 2022.0.3 lifecycle, add-in unload/reload, MSI upgrade/rollback and production E2E remain unqualified.

## 5. Agent work assignment

### AGENT-02 — Backend / Issue #6
1. Review Cloudflare oumj1 verification against M3_LICENSE_SERVER_PROTOCOL.md §2.2: exact signed payload bytes, kid rotation, audience, iat/exp, maximum TTL and read-only revocation semantics. Reply ACCEPT or CHANGE REQUIRED with precise rules.
2. Review and explicitly accept/reject schema-v3 manifest, w1_ and pr1_ formats, exact-byte external SHA and HTTP DTO §8. Keep the protocol DRAFT until cross-agent decisions are complete.
3. Review bounded resolver reads (global payload_ref LIMIT 2; parent shards LIMIT 2049) and ensure raw D1 sequence, object_key, Telegram/source references and signed URLs never enter customer manifest or durable customer data.
4. Keep the snapshot builder read-only. Do not claim historical M1 compatibility until an actual local DB copy is supplied and the read-only audit returns MATCH.

### AGENT-03 — Cloudflare / Issue #5
1. Latest handler fix is verified by CI [49313769425](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49313769425) on HEAD 3967a70: **23/23 files, 196/196 tests**. Preserve this green state; investigate any subsequent CI regression.
2. Retain a production-entrypoint test proving both snapshot paths return 503 SESSION_AUTH_NOT_CONFIGURED. Do not import/register the candidate handler in src/index.ts.
3. Keep D1 source bounded and fake-D1 tested. Add no migration until owner and Backend approve generation/payload_ref semantics.
4. Prepare a concrete migration diff proposal and local Miniflare old-schema/new-schema tests for review; do not apply remote D1/R2, create secrets, enable routes or deploy.

### AGENT-01 — Windows / Issue #9
1. Explicitly accept/reject HTTP paths, envelope fields, headers, pr1_ / w1_ formats, manifest SHA binding and URL/required-header semantics.
2. Keep the client isolated until Cloudflare handler CI passes and DTO is frozen. Do not wire it into main Tool runtime/MSI/EPLAN registration yet.
3. Prepare a separate integration checklist for main Tool UI/runtime, EPLAN 2022.0.3 lifecycle, MSI upgrade/rollback and failure UX, but do not modify product runtime without separate approval.
4. Preserve fail-closed parser behavior for invalid manifest, token, URL, digest, size or client version.

## 6. Owner / execution boundary

Until explicit approval: no merge to main; no production Worker route registration/deployment; no remote D1/R2, migration, bucket/object operation, secrets, domains/routes, billing or paid resources; no real License Key/customer session/production License Server/Telegram source operation; no main Tool runtime/MSI/EPLAN registration change.

Each agent must report in its existing Issue with ACCEPT / CHANGE REQUIRED, exact branch + commit, CI run URL, changed files, residual limitations and explicit confirmation that no prohibited production operation was performed.

This handoff is a coordination/status document. It does not constitute approval to ship or deploy.