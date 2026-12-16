# AGENT-02 — Backend License Server Change Ledger

**Workstream:** `oumijia-edz-python` / Python License Server, activation, quotas and device synchronization  
**Agent:** AGENT-02  
**Current known branch:** `agent/m3-license-server-telegram-sync`  
**Current known HEAD at ledger creation:** `e40f80dbac484553abf7dc6265176df1c50998b2`  
**Last verified CI:** [49560305846 SUCCESS](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49560305846) — 150 tests + 90 subtests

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
