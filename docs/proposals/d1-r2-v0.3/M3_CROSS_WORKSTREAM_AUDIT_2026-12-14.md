# M3 Cross-Workstream Audit — 2026-12-14

**Status:** READ-ONLY AUDIT / COORDINATION RECORD. This is not an API sign-off, production authorization, migration approval, or release approval.

**Scope:** the three M3 branches and their latest handoff evidence on 2026-12-14. Repository state was checked directly on GitHub: branch commits, comparisons to the stated M2 bases, Actions run metadata/jobs, issue comments, source files, tests, and the M3 handoff documents.

## 1. Verified branch and CI baseline

| Workstream | Repository / branch | Current branch tip | Verified CI | What that CI actually proves |
|---|---|---|---|---|
| AGENT-01 Windows | `wuwenhou/Tool-Oumijia-EPLAN` / `agent/m3-windows-catalog-client` | `e53573ecd345e57471146dd1c5dce30f8957236c` | [49285417971](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/actions/runs/49285417971) — SUCCESS, 136/136 | Builds and executes the standalone .NET Framework 4.8 x64 CatalogClient harness. It does not build/package the full Tool or run the integrated add-in lifecycle. |
| AGENT-02 Backend | `wuwenhou/oumijia-edz-python` / `agent/m3-license-server-telegram-sync` | `917d978b9b03d2b86ece045c9f9cb26635b4763e` | [49292641179](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49292641179) — SUCCESS, 98 passed + 71 subtests | Runs the selected Python tests for the SQLite License Server prototype, mock Sync Agent/outbox, snapshot builder, projection, filename audit/vectors and contract tests. It is not a deployed service or live Telegram/Worker/R2 integration. |
| AGENT-03 / Cloudflare | `wuwenhou/oumijia-edz-python` / `agent/m3-cloudflare-d1-workers-r2` | `10865eaef6b796f32a75007513eccab9a5337291` (documentation-only handoff commit) | [49313769425](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49313769425) — SUCCESS, 23/23 files and 196/196 tests on code tip `3967a70c8d736ffa25e0ace3c2af1185f0f3d04c` | Typecheck, Vitest, local migration-copy checks, local Miniflare migration, and local snapshot-lock/write-barrier tests. The green CI is on the code parent; the later branch-tip commit only adds the handoff report. |

All three work branches are ahead of their stated M2 bases and have no PR for these M3 branches at the time checked. No M3 branch is merged into `main`. The green CI results must not be described as production acceptance.

## 2. What is genuinely implemented

### AGENT-01 — Windows

The branch adds a standalone `Oumijia.CatalogClient` project with SQLite/FTS5 search, bounded/keyset queries, FTS escaping, strict schema-v3 manifest parsing, snapshot bootstrap and atomic swap, opaque cursor/delta guards, authenticated HTTP snapshot transport, one-License-Key mock activation/download client, URL allow-listing, redirect blocking, `.part` verification and SHA/size checks.

The EPLAN integration gate contains real in-process probe evidence for EPLAN Electric P8 2022.0.3 x64: Microsoft.Data.Sqlite 8.0.11 / SQLite 3.41.2, FTS5, unicode61 and trigram, provider initialization/native DLL resolution, rejection of an x86 DLL (error 193), file replacement blocked while a connection is open and successful after pool clearing, and repeatable probe runs. These are probe-level results, not a complete add-in lifecycle test.

**Not integrated:** the report explicitly says no production Tool project references `Oumijia.CatalogClient`. Add-in unload/reload, integrated catalog/download inside EPLAN, MSI upgrade/rollback and the full product UX remain unqualified.

### AGENT-02 — Backend

The branch contains a real local prototype:
- `edzbot/license/service.py`: activation, one-device binding, signed session creation/revocation, reservation, commit/release/expiry, quota accounting and SQLite transaction handling.
- `edzbot/license/http_api.py`: local HTTP endpoints for activate/reserve/commit/release, HMAC request signing, timestamp window, nonce replay protection and redacted logging.
- `edzbot/sync_agent/outbox.py`: durable event outbox, deterministic event identity, idempotent retry, bounded backoff and contiguous SENT checkpoint.
- `edzbot/sync_agent/transfer.py`: transfer interface plus a mock adapter.
- The tests exercise expiry/idempotency/concurrency/hash mismatch, signed local HTTP calls, outbox restart/retry/barrier behavior and mock transfer rules.

**Not integrated:** the HTTP server defaults to loopback `127.0.0.1` and is a standard-library HTTP server, not a production TLS listener. The Sync Agent currently uses `MockIngestionClient`; the transfer implementation is `MockTransferAdapter`; source reconciliation takes an injected reader. No concrete Telethon source reader, real Worker HTTP ingestion client, real scoped R2 transfer, systemd deployment or live Telegram operation is proven by this branch.

### AGENT-03 — Cloudflare

The branch contains candidate session authentication, snapshot manifest/wire serializers, watermark and payload-ref helpers, bounded D1 resolver code, an injectable HTTP handler, and composed fake-D1/signer E2E tests. The bounded resolver is materially better than loading all shard references: exact global `payload_ref LIMIT 2`, one parent lookup, then only that parent's shard set with `LIMIT 2049`.

**Not integrated:** `src/index.ts` deliberately returns `503 SESSION_AUTH_NOT_CONFIGURED` for customer catalogue paths and does not import/register the candidate route. Production session/HMAC keys are not configured. The resolver tests use fake D1; the signer is mocked; no real R2 bucket/signing/read-back is exercised.

## 3. Concrete contract mismatches to resolve before integration

1. **Reserve request body differs.** `M3_EDGE_INTEGRATION_CONTRACT_DRAFT.md` describes Worker → License Server reserve using `license_ref` and `device_id`. `M3_LICENSE_SERVER_PROTOCOL.md` and the current Python HTTP implementation instead send `session_token`, from which the service derives license/device claims. Choose one canonical internal DTO and update all documents, code and tests to it.

2. **Reservation and download states are mixed.** `API_DTO_CONTRACT_v0.3.md` §6/§7 describes customer download states including `DOWNLOADING` and `VERIFIED`, and its §7 reservation state list includes `FAILED`. The actual License Server reservation table/service uses `RESERVED`, `COMMITTED`, `RELEASED`, `EXPIRED`. Define whether the customer download lifecycle is a separate Worker-owned state machine mapped onto the License Server reservation state machine; do not merge the two implicitly.

3. **HASH_MISMATCH outcome differs.** API DTO §6.3 shows a hash mismatch returning `RELEASED`. The current `LicenseService.commit()` records `HASH_MISMATCH` and leaves the live reservation in `RESERVED` (no quota charge); release/expiry is a separate transition. The customer Worker mapping and retry/release policy must be explicit and tested.

4. **Identifier mapping must be documented.** The License Server returns `reservation_id`; the customer API draft returns `download_id`. Windows consumes `download_id` in code, while the Windows report still has an older `authorization_id` label. The Worker mapping must be explicit and the report corrected.

5. **License Server network ingress is undefined.** The prototype listener is loopback HTTP. A Cloudflare Worker cannot call Ubuntu's `127.0.0.1`; the production design needs an explicitly approved private/HTTPS ingress path, TLS termination, allow-list/rate policy, secret provisioning/rotation and timeout/retry behavior. HMAC request signing provides authentication/integrity; it does not itself provide transport confidentiality.

6. **Snapshot registry schema is insufficient.** The accepted M1 schema has no `catalog_snapshots.generation` or `catalog_snapshot_shards.payload_ref`. The v3 resolver candidate expects both. `M3_SNAPSHOT_REGISTRY_V3_EXTENSION_PROPOSAL.md` is only a proposal; it is not an executable migration and no migration has been applied. Keep old rows fail-closed and test forward migration/rollback semantics locally before any approval request.

7. **Customer catalog is a projection, not a raw M1 table.** The operational M1 schema does not contain the Windows `catalog_records` table. The export/projection mapping from authoritative M1 artifact/publication/version/evidence rows into the customer shard must be reviewed and tested; never copy the operational schema as if it were already the customer schema.

8. **Historical filename-key compatibility is unproven.** The shared Unicode 15.1 `filename_key_v1` candidate and cross-language vectors are implemented, but no actual historical M1 database was supplied and audited. Do not enable customer search/export or rewrite stored keys until the read-only historical audit reports a full match or an owner-approved versioned reindex plan exists.

9. **R2 cache-fill remains an interface.** The Sync Agent must receive only a scoped one-object upload authorization, but the current Agent implementation is a mock adapter and the Cloudflare signer is injected/mocked. Exact upload URL, headers, lease, object verification and retry/reconciliation DTOs remain unfrozen.

10. **Product download API remains a draft.** Windows uses candidate routes such as `/api/v1/session/activate` and `/api/v1/downloads`; Backend has internal `/internal/v1/licenses/activate` and reservation routes. Cloudflare has not implemented the customer activation/download/reserve/commit/release Worker flow. Public-to-internal mapping, response envelope, status mapping and error precedence must be agreed before Windows is connected.

## 4. Owner decisions still not supplied by code or CI

Do not infer commercial policy from test fixtures. Explicit owner decisions remain required for plan/tier definitions and exact rolling quota window, device ID semantics and re-binding/reinstall policy, License Key persistence in Windows OS vault versus transient re-entry, and any offline grace beyond zero. Production signing keys, secret rotation and R2/Cloudflare resource/cost authorization are separate gates.

## 5. Documentation accuracy issues

- Windows `artifacts/M3-DELIVERY.json` still identifies `a13a92f...` as implementation commit, while the current branch/CI head is `e53573e...`.
- Windows `M3-WINDOWS-CATALOG-CLIENT-REPORT.md` contains older statements that wrong-architecture rejection, swap and EPLAN restart were NOT RUN, while its updated §9 and `M3-INTEGRATION-GATE.md` §7 have subsequent probe evidence for those checks. The report summary also still quotes an earlier 59/59 result; the alignment follow-up records 77/77 and the latest Actions harness records 136/136. Clarify which artifact is the current canonical test log.
- Cloudflare `M3_CURRENT_SNAPSHOT_RUNTIME_READINESS.md` is behind the final handler run: it records the earlier 186/186 baseline, while the final handoff records 196/196 on 3967a70. The final handoff is the newer status source.

## 6. Required next responses and safe sequence

- **AGENT-01 / Issue #9:** reply `ACCEPT` or `CHANGE REQUIRED` for the exact schema-v3 manifest bytes/SHA, `w1_`, `pr1_`, snapshot HTTP paths/envelope/headers and resolver URL/required-header semantics. Correct the Windows status/evidence report and keep the client out of production Tool projects until the EPLAN lifecycle/MSI gates are separately approved and run.
- **AGENT-02 / Issue #6:** reconcile the reserve request body, reservation/customer-download state mapping and hash-mismatch behavior; review the session-token claims and Worker HMAC ingress contract; state exactly which License Server/Sync Agent parts are real adapters versus mocks. Keep the local prototype; do not connect live Telegram or deploy a service without approval.
- **AGENT-03 / Issue #5:** preserve the green handler candidate and production fail-closed tests; prepare executable local Miniflare migration tests from old M1 to nullable v3 extension, but do not add/apply a migration or enable routes yet. Specify the approved Worker → License Server network adapter only after its ingress design is agreed.
- **Coordinator:** consolidate the three explicit responses into one canonical DTO/contract revision, update stale evidence documents, then implement the local integration adapters and cross-workstream tests. Only after those pass should separate owner gates be considered for production resources or Tool runtime changes.

**Current release decision: NOT READY.** The correct next milestone is contract reconciliation plus local integration tests, not merge, deploy, MSI replacement, live Telegram, or customer traffic.

11. **Backend session verifier is less strict than Cloudflare's verifier.** Cloudflare `src/auth/session.ts` validates bounded strings/required claims, canonical Base64URL encoding, safe-integer `iat/exp`, future `iat` skew (300 s), and maximum token lifetime (3,600 s). Backend `edzbot/license/keys.py::verify_session_token()` currently validates token structure/signature, `kid`, audience and that `exp` is in the future, but does not enforce required `sub/dev/jti/plan` claims, `iat`, future skew or maximum `exp-iat` lifetime; it also does not enforce canonical Base64URL spellings. Backend issues one-hour tokens today, but its verifier and negative tests do not independently enforce the full shared protocol. Align both validators and add cross-runtime negative vectors before accepting the session contract.
