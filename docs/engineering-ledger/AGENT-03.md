# AGENT-03 — Cloudflare Worker / D1 / R2 Change Ledger

**Workstream:** `oumijia-edz-python` / Cloudflare Worker, D1 migrations, R2 snapshots and customer API  
**Agent:** AGENT-03 (ChatGPT)  
**Current known branch:** `agent/m3-cloudflare-d1-workers-r2`  
**Current known HEAD at ledger creation:** `9f175b3ac217c492c9748d3118feedf8309fe427`  
**Last verified CI:** [49575861365 SUCCESS](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49575861365) — 242 PASS / 1 SKIP

## Current position

Worker activation and download lifecycle candidates pass local HTTP integration against the Python SQLite LicenseService. Request-body limits and D1 migrations 0001–0006 are tested locally.

Snapshot v3 is not yet reachable through the Worker entrypoint. The D1 resolver expects `catalog_snapshots.generation` and `catalog_snapshot_shards.payload_ref`; accepted migration 0001 does not contain them. The snapshot handler, D1 resolver and signer are currently candidate components, not production routes. Real non-production R2 PUT/GET/Range/SHA/cleanup verification remains unrun.

## AGENT-03 next implementation

1. Add an additive D1 migration; never rewrite accepted migrations 0001–0006.
2. Allocate positive monotonic snapshot generations transactionally and opaque unique `pr1_` payload references using cryptographically secure random values. Never derive public references from private R2 object keys.
3. Make pre-v3 READY rows ineligible for customer serving; build a fresh v3 snapshot rather than fabricating or backfilling unverifiable generation/payload references.
4. Extend READY immutability, snapshot build lock, insert/update/delete and validation guards to cover the new fields.
5. Integrate the existing v3 HTTP snapshot route candidate with local session-token verification, D1 resolver and a fail-closed R2 signer. Route enablement must require explicit local-only flags and must remain disabled in production.
6. Add Miniflare/D1 and Worker entrypoint integration tests for manifest bytes/digest, payload_ref resolution, URL host allow-list, expiry, unauthorized access, missing fields, stale legacy rows and production fail-closed behavior.
7. Keep all Cloudflare resources, secrets, production D1/R2 and deploy paths untouched. The real R2 non-production test stays opt-in until Owner provisions a dedicated non-production bucket/credentials.
8. Append a dated entry after each implementation/verification milestone and post the same record to the shared coordination Issue.

## Change entries

### 2026-12-16 — Baseline imported

- Status: `CI_PASS` for isolated Worker tests; snapshot customer route `BLOCKED`.
- Branch/HEAD: `agent/m3-cloudflare-d1-workers-r2` @ `9f175b3ac217c492c9748d3118feedf8309fe427`
- CI: [49575861365 SUCCESS](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49575861365)
- Evidence: 242 passed, 1 skipped; local Miniflare D1 0001–0006, activation/download HTTP integration and Offline Lease E2E pass.
- Limitation: no real R2 test, no customer route registration, no production deploy.


### 2026-12-16 — Snapshot v3 bootstrap implementation started

- Status: `IN_PROGRESS`; exact-head CI is still being repaired/verified.
- Feature branch: `agent/m3-worker-snapshot-v3-bootstrap`
- Base SHA: `9f175b3ac217c492c9748d3118feedf8309fe427`
- Latest known feature HEAD at this ledger update: `940e44e428eefe681f4f3868d36bd4663119c24f`
- PR: [#12 — local-only snapshot wire v3 bootstrap](https://github.com/wuwenhou/oumijia-edz-python/pull/12), draft, targets the AGENT-03 baseline branch, not main.
- New additive migration: `0007_snapshot_wire_v3_identity.sql`; migrations 0001–0006 were not rewritten.
- Adds lease-guarded positive monotonic generation allocation, unique cryptographically random `pr1_` refs, one-time payload-ref assignment for resumed BUILDING shards, READY guards and write-once payload-ref triggers.
- Registers snapshot manifest/shard routes through the Worker entrypoint only when APP_ENV=local, explicit local feature flag and required local dependencies are present. Production stays disabled.
- Adds snapshot R2 URL signing guarded by a confirmed non-production bucket name, canonical ZIP key and 30–300 second TTL.
- New Worker entrypoint, R2 signer, registry, migration and local-route tests added. README and migration verification scripts updated.
- CI observations:
  - [49775036961](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49775036961) failed because the first new local-route test incorrectly asserted the object path would not appear inside the signed R2 URL. The test was corrected to require the canonical path inside the time-limited URL, forbid a separate `object_key` DTO field, and forbid session-token leakage.
  - [49775410401](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49775410401) reached all tests but one pre-existing Offline Lease D1/R2 E2E hit its 5-second test timeout; 245 passed, 1 failed, 1 skipped. This is an observed timeout, not proof of a code regression; awaiting exact-head rerun.
  - CI for the current exact HEAD is running; record its final outcome in a superseding entry/comment.
- No Cloudflare account resource, production D1/R2, secret, route, Worker deployment or customer activation changed.
- Last-known-good base: `9f175b3ac217c492c9748d3118feedf8309fe427`.
- Rollback: close/revert PR #12 on a new corrective commit; no deployed data plane was touched.


### 2026-12-16 — Snapshot v3 bootstrap exact-head CI verified

- Status: `CI_PASS` on exact feature HEAD.
- Feature branch: `agent/m3-worker-snapshot-v3-bootstrap`
- Exact HEAD: `940e44e428eefe681f4f3868d36bd4663119c24f`
- Draft PR: [#12](https://github.com/wuwenhou/oumijia-edz-python/pull/12), based on `agent/m3-cloudflare-d1-workers-r2` @ `9f175b3ac217c492c9748d3118feedf8309fe427`; not merged.
- Exact-head CI: [49775542132 SUCCESS](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49775542132).
- Test result: **30 test files passed, 246 tests passed, 1 opt-in real-R2 test skipped**.
- TypeScript typecheck passed; additive migration 0007 verification passed; local Miniflare D1 migrations passed; snapshot v3 schema gate passed; snapshot write-barrier and internal nonce conformance passed.
- The skipped real-R2 test still requires a dedicated non-production bucket/credentials. This CI does not prove real R2 PUT/GET/Range/SHA/cleanup.
- Routes remain local-only/default-deny; no Cloudflare resources, production D1/R2, secrets, production deployment or customer activation changed.
- Remaining gates: AGENT-02 public reservation contract ACK; real non-production R2 E2E; cross-agent staging integration; AGENT-01 Tool runtime/MSI/EPLAN work; Owner approval before any production action.


### 2026-12-16 — Snapshot v3 incident register correction and Worker lifecycle integration

- Agent: AGENT-03
- Status: `CI_PASS` for isolated Worker candidates; overall M3 product integration remains `BLOCKED`.
- Repository: `wuwenhou/oumijia-edz-python`
- Ledger branch: `ops/engineering-change-ledger`
- Snapshot branch / exact HEAD: `agent/m3-worker-snapshot-v3-bootstrap` @ `940e44e428eefe681f4f3868d36bd4663119c24f`
- Worker lifecycle branch / exact HEAD: `agent/m3-worker-snapshot-integration` @ `f079196fa88cbeb2e6f78f90bf62ca7a3aab6735`
- PRs: [#12 snapshot v3 bootstrap](https://github.com/wuwenhou/oumijia-edz-python/pull/12) and [#14 Worker reservation lifecycle alignment](https://github.com/wuwenhou/oumijia-edz-python/pull/14), both draft and unmerged.
- Owner decision: [Issue #5 comment 7770508507](https://github.com/wuwenhou/oumijia-edz-python/issues/5#issuecomment-7770508507) — release after COMMITTED returns the stored COMMITTED DTO as HTTP 200 idempotent no-op; no quota refund or state downgrade.
- Worker behavior: guarded D1 terminal reconciliation; preserves COMMITTED plus verified SHA/size; maps EXPIRED to public 410; rejects an incompatible legacy Backend response with 502 instead of fabricating COMMITTED.
- Snapshot behavior: additive migration 0007; monotonic generation and opaque write-once `pr1_` refs; snapshot manifest/shard routes remain local-only/default-deny and require explicit local dependencies plus confirmed non-production R2 signing configuration.
- Changed-path summaries: PR #12 changes Worker snapshot/D1/R2 candidate, migration, tests and README; PR #14 changes `cloudflare/edz-edge-worker/src/downloads/lifecycle.ts`, lifecycle and real-HTTP integration tests, plus the Worker contract draft.
- Tests / CI: snapshot exact-head [49775542132 SUCCESS](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49775542132), 30 test files / 246 passed / 1 opt-in real-R2 skipped. Worker lifecycle exact-head [49797860872 SUCCESS](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49797860872), including typecheck, Vitest, local Miniflare D1 migrations and snapshot write-barrier checks.
- Incident register: appended [INC-20261216-01](./INCIDENTS.md#inc-20261216-01) for the over-broad signed-URL privacy assertion and [INC-20261216-02](./INCIDENTS.md#inc-20261216-02) for the Offline Lease 5-second CI timeout. Both are SEV-4 CI-only incidents with no production/customer impact. Prior statement that no incidents were registered is superseded, not deleted.
- Known limitations / NOT DONE: no shared Backend-generated reservation fixtures yet; Worker HTTP integration still pins legacy Backend `e40f80dbac484553abf7dc6265176df1c50998b2` and therefore tests fail-closed compatibility, not the new 200 COMMITTED round trip against the final Backend implementation. AGENT-02 follow-on branch and AGENT-01 runtime-adapter harness branch were not present at latest check. Dedicated real non-production R2 credentials/bucket are not configured. No cross-agent staging E2E, production deploy, customer activation, main merge, MSI or EPLAN integration.
- Last-known-good SHA: snapshot baseline `9f175b3ac217c492c9748d36bd4663119c24f`; Worker lifecycle parent `940e44e428eefe681f4f3868d36bd4663119c24f`.
- Rollback: keep all candidate branches isolated; close/revert PR #14 to its parent candidate and PR #12 to the known Worker baseline using new corrective commits; never force-push. No production rollback is required because no deployment occurred.
- Owner approval: contract semantics only; no production route, merge or deployment approval.


### 2026-12-16 — Activation → snapshot → shard entrypoint integration test

- Agent: AGENT-03
- Status: `CI_PASS` for a local Worker-entrypoint activation-to-snapshot candidate test; product M3 remains `BLOCKED` on live Backend/R2/Windows integration.
- Repository: `wuwenhou/oumijia-edz-python`
- Branch: `agent/m3-worker-activation-snapshot-e2e`
- Base branch/SHA: `agent/m3-worker-snapshot-integration` @ `f079196fa88cbeb2e6f78f90bf62ca7a3aab6735`
- Previous branch HEAD: `4ebfd2e9c1ef56efca77a42fee0349a921232b86`
- New exact HEAD: `c483ff373246bf808c2fceb5681b193cf9894278`
- PR: [#15 — activation to catalogue snapshot flow](https://github.com/wuwenhou/oumijia-edz-python/pull/15), draft/open, unmerged.
- Changed path: `cloudflare/edz-edge-worker/tests/snapshot-worker-local-route.test.ts`.
- Test flow: invokes the actual Worker fetch router for activation; Worker signs an internal HMAC request to a synthetic local License Server response; validates returned signed `oumj1` token; reuses the returned token for the registered snapshot manifest route; verifies manifest SHA-256, positive generation and opaque shard ref; fetches the shard authorization route and validates expected SHA/size and signed URL TTL bounds.
- Privacy assertions: activation DTO does not echo backend quota/internal fields; session token is not leaked in manifest/shard response; private object key is not emitted as a separate DTO field.
- Exact-head CI: [49803462816 SUCCESS](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49803462816).
- Verification boundary: fake Backend HTTP response, synthetic session/key material, fake D1 rows and the local-only non-production R2 signing helper. This is not a live Python Backend HTTP integration, R2 object PUT/GET/Range/SHA/cleanup, deployed Worker, production route, real customer activation or Windows client acceptance.
- Routes remain `APP_ENV=local` plus explicit feature-flag/default-deny. No production resource, secret, customer route, main merge, deployment, MSI or EPLAN change.
- Last-known-good Worker integration baseline: `f079196fa88cbeb2e6f78f90bf62ca7a3aab6735`.
- Rollback: close PR #15 or revert its test commit with a new commit; no runtime or deployed resource changed.
- Next: consume AGENT-02's new shared reservation/activation fixtures; update Worker HTTP workflow to pin the exact Backend implementation SHA and run the Owner-approved COMMITTED release path; execute non-production real R2 E2E after Owner provisions the dedicated bucket/credentials; coordinate AGENT-01 runtime integration.


### 2026-12-17 — Backend reservation v1 consumed; Worker real-HTTP conformance and poll hardening

- Agent: AGENT-03
- Status: `CI_PASS` on the exact Worker HEAD; overall M3 product remains `BLOCKED` pending Windows fixture consumption and real non-production R2 / EPLAN acceptance.
- Repository: `wuwenhou/oumijia-edz-python`
- Worker branch: `agent/m3-worker-snapshot-integration`
- Worker branch base: `agent/m3-worker-snapshot-v3-bootstrap` @ `940e44e428eefe681f4f3868d36bd4663119c24f`
- Last-known-good Worker HEAD before this integration wave: `f079196fa88cbeb2e6f78f90bf62ca7a3aab6735`
- New exact branch HEAD: `44d1e414c8e3b70e5a3bb2cf55808eb506b2af49`
- Exact Backend dependency pinned in the Worker workflow: `agent/m3-backend-reservation-contract` @ `08002f01cfdfb793df394dfc8f1dccfeecdf2692`.
- PR: [#14 — Worker reservation lifecycle integration](https://github.com/wuwenhou/oumijia-edz-python/pull/14), draft/open/unmerged.
- Changed paths: `.github/workflows/m3-cloudflare-worker.yml`; `cloudflare/edz-edge-worker/src/downloads/lifecycle.ts`; `cloudflare/edz-edge-worker/tests/license-server-http-integration.test.ts`; `cloudflare/edz-edge-worker/tests/download-lifecycle-candidate.test.ts`; `docs/proposals/d1-r2-v0.3/M3_EDGE_INTEGRATION_CONTRACT_DRAFT.md`.
- Shared fixtures consumed from the exact Backend checkout: `contracts/m3/reservation_lifecycle_v1.json` (all 11 lifecycle vectors) and `contracts/m3/activation_session_v1.json` (required `oumj1` claims/audience/TTL/public activation DTO). Both remain explicitly CANDIDATE / NOT FROZEN.
- Real local HTTP integration now executes the Worker fetch route against the Python License Server built from Backend `08002f0`, including License-Key activation, reserve, GET poll, commit, release-after-COMMITTED no-op, quota exhaustion, and structured `LIMIT_REACHED` details.
- Corrective defects found and fixed:
  1. Worker had dropped Backend's top-level quota `details`; it now validates and forwards `retry_after`, `period_end`, `committed`, `live`, and `limit` as customer envelope `error.details`.
  2. Worker deferred polling previously replayed POST reserve; it now calls signed `GET /internal/v1/reservations/{download_id}` with an empty body and `X-OUMIJIA-Session-Token` header, never a URL token.
  3. Worker previously trusted the D1 expiry mirror before asking Backend; it now reconciles authoritative terminal state first, preventing a stale local expiry from masking a successful COMMITTED reservation.
- CI: [49941965610 SUCCESS](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49941965610) on exact HEAD `44d1e414c8e3b70e5a3bb2cf55808eb506b2af49`.
- Test result from exact CI log: **30 test files passed; 250 tests passed; 1 test skipped**. The one skipped test is the opt-in real non-production R2 object PUT/GET/Range/SHA/cleanup case.
- Also passed: Python Backend package checkout and shared-fixture path check; TypeScript typecheck + Vitest (including real Worker↔Python License Server HTTP integration); local Miniflare D1 migrations; snapshot v3 schema gate; snapshot write-barrier and internal nonce conformance.
- Intermediate CI incident: run [49941667100](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49941667100) failed typecheck because the Worker interface was changed to include `get()` before its fake test adapter was updated. The test adapter and assertions were corrected in `da5c8f8`; subsequent exact-head runs passed. No production impact.
- Cross-agent follow-up: AGENT-01 has been asked to consume the exact same Backend fixtures and carry the five quota details through `CatalogException` / UI. Tool Issue #9 comments [7790456527](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/issues/9#issuecomment-7790456527) and [7790553140](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/issues/9#issuecomment-7790553140) record the required change and current source evidence.
- Remaining / NOT DONE: Agent-01 shared fixture consumption + structured quota details; actual Windows Tool → Worker → real R2 end-to-end; dedicated non-production R2 bucket/credentials and real object transfer; real EPLAN GUI and MSI install/upgrade/rollback. Supported client version remains `UNASSIGNED` / default-deny. Offline grace remains disabled pending Owner decision.
- No production Cloudflare resource, D1/R2 mutation, secret, customer route, customer activation, live Telegram action, main merge or MSI release/install occurred.
- Last-known-good: Worker `f079196fa88cbeb2e6f78f90bf62ca7a3aab6735`; Backend `08002f0` is only a pinned test dependency, not deployed.
- Rollback: close PR #14 or revert this follow-on implementation by a new corrective commit to the pre-wave Worker candidate; never force-push. No production rollback is needed.
- Coordinator record: [Issue #10 comment 7790562711](https://github.com/wuwenhou/oumijia-edz-python/issues/10#issuecomment-7790562711).


### 2026-12-19 — Successor handover package published

- Agent: AGENT-03
- Handover document: [docs/handoffs/AGENT-03-HANDOVER-2026-12-19.md](../handoffs/AGENT-03-HANDOVER-2026-12-19.md)
- Exact handover snapshot commit: `30ca316ecb6befad2a5fa1ee69f7486fd6ee936c` on `ops/engineering-change-ledger`.
- Deliverables generated for the owner: DOCX + Markdown; the Markdown is the canonical GitHub handoff.
- Contents: current Worker/Backend/Windows branch and PR map; exact-head CI evidence (250 passed, 1 opt-in R2 test skipped); completed Worker fixes; Owner-approved lifecycle semantics; AGENT-01 follow-up requirements; real R2 and cross-agent E2E gates; exact validation commands; safe GitHub workflow; rollback points; copy/paste prompt for the next AGENT-03.
- Status at handoff: candidate-only, no production deployment authorized. PR #14, #12, #15, #10 and ledger PR #11 remain open/draft or unmerged as recorded in the handover; successors must refresh GitHub before acting.
