# AGENT-02 — Backend License Server Change Ledger

**Workstream:** `oumijia-edz-python` / Python License Server, activation, quotas and device synchronization  
**Agent:** AGENT-02  
**Current known branch:** `agent/m3-backend-reservation-contract`  
**Current known HEAD:** `08002f01cfdfb793df394dfc8f1dccfeecdf2692`  
**Last verified CI:** [49825916366 SUCCESS](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49825916366) on `08002f0`

## Current position

Backend local SQLite LicenseService and reservation state-machine tests are green. The public cross-agent reservation HTTP contract still needs an explicit row-by-row ACK/CHANGE REQUIRED response and corresponding implementation alignment.

## Next assigned work

1. Review the proposed public reservation lifecycle matrix in [Issue #5 comment 7738412280](https://github.com/wuwenhou/oumijia-edz-python/issues/5#issuecomment-7738412280) and reply row-by-row to [coordinator request 7738839215](https://github.com/wuwenhou/oumijia-edz-python/issues/5#issuecomment-7738839215).
2. Confirm the selected contract: quota exhaustion is distinct from invalid license; commit replay is idempotent; changed SHA/size conflicts; RELEASED and EXPIRED are distinct terminal states; release-after-COMMITTED semantics are consistent across all clients; race behavior is atomic; 202 URL deferral is polled on the same download_id.
3. Implement only the Backend changes required by the agreed contract on the Backend branch. Add service-level and local HTTP adapter tests; do not change production service configuration or deploy.
4. Audit the Backend API contract needed by Worker snapshot/session verification and provide exact request/response/error examples without exposing signing material.
5. For every change, append a dated entry below and post the same record to the shared coordination Issue.

## Change entries

### 2026-12-16 — Baseline imported

- Status: `BLOCKED` for public API freeze; `CI_PASS` for current isolated test baseline.
- Branch/HEAD: `agent/m3-license-server-telegram-sync` @ `e40f80dbac484553abf7dc6265176df1c50998b2`
- CI: [49560305846 SUCCESS](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49560305846)
- Evidence: 150 tests + 90 subtests; independent SQLite connection commit-vs-release race coverage.
- Open point: explicit public contract ACK/CHANGE REQUIRED has not yet been recorded.

### 2026-12-16 15:00 UTC — [M3-RESERVATION-CONTRACT] Owner-approved reservation lifecycle implemented

- Agent: AGENT-02 (Backend)
- Status: `IMPLEMENTED` / `CI_PASS`; contract `CANDIDATE / NOT FROZEN` (AGENT-01/03 consumption pending)
- Repository: `wuwenhou/oumijia-edz-python`
- Branch: `agent/m3-backend-reservation-contract`
- Base SHA: `e40f80dbac484553abf7dc6265176df1c50998b2`
- Previous HEAD: `e40f80dbac484553abf7dc6265176df1c50998b2`
- New commit SHA: `08002f01cfdfb793df394dfc8f1dccfeecdf2692`
- PR: none (branch pushed for review; shared ledger PR #11 updated)
- Related Issue: #6 (task comment 7771689827), #5 (owner decision 7770508507), #7, #10
- Files changed (10): `edzbot/license/service.py`, `edzbot/license/http_api.py`, `tests/test_license_server.py`, `tests/test_m3_integration.py`, `tests/test_reservation_http_contract.py` (new), `contracts/m3/reservation_lifecycle_v1.json` (new), `contracts/m3/activation_session_v1.json` (new), `docs/proposals/d1-r2-v0.3/M3_LICENSE_SERVER_PROTOCOL.md`, `docs/proposals/d1-r2-v0.3/API_DTO_CONTRACT_v0.3.md`, `.github/workflows/m3-backend-tests.yml`
- Reason / behavior changed: implement the Owner-approved eight-row reservation contract: 429 LIMIT_REACHED with retry_after to entitlement-period end; exact commit replay 200 COMMITTED with exactly-once charge; 409 COMMIT_CONFLICT; 409 RESERVATION_NOT_ACTIVE after RELEASED; 410 RESERVATION_EXPIRED after EXPIRED; release-after-COMMITTED 200 no-op without refund; repeated release 200 terminal DTO; commit/release race single terminal winner; deferred URL stays RESERVED with url=null and is polled by GET on the same download_id. Activation DTO no longer exposes internal quota fields.
- API/schema/config compatibility: additive to the internal prototype API; no SQLite schema change (UNIQUE quota_events already present). No plan/quota/tier/price/entitlement change.
- Migration/backfill/rollback impact: none (no schema migration). Rollback = redeploy previous image/commit e40f80d; fixture files are additive.
- Tests: `tests.test_reservation_http_contract` 12/12 OK; `tests.test_license_server` 28/28 OK; `tests.test_m3_integration` 7/7 OK. Full local suite in runtime image: 321 run, 38 skipped, only the pre-existing docs failure (test_T10, also fails at base e40f80d) plus 4 environment-only import errors (Unicode DB version on Python 3.12).
- Exact CI URL and result: https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49825916366 SUCCESS on `08002f01cfdfb793df394dfc8f1dccfeecdf2692`
- Manual/non-production verification: real signed HTTP requests against ThreadingHTTPServer + temporary SQLite; concurrent commit/release over HTTP and over two independent SQLite connections.
- Known limitations / NOT DONE: Worker/D1/R2 consumption and AGENT-01/AGENT-03 fixture consumption not done (MOCK ONLY); offline grace still an Owner decision (Issue #7); Lease v2 remains CANDIDATE.
- Last-known-good SHA: `e40f80dbac484553abf7dc6265176df1c50998b2`
- Rollback procedure: check out `e40f80dbac484553abf7dc6265176df1c50998b2`; no data migration to undo.
- Owner approval reference: Issue #5 comment 7770508507 (contract decision only; no merge/deploy approval).
