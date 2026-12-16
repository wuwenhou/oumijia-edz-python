# AGENT-01 — Windows Tool Change Ledger

**Workstream:** `Tool-Oumijia-EPLAN` / Windows CatalogClient, Tool runtime, MSI and EPLAN  
**Agent:** AGENT-01  
**Current known branch:** `agent/m3-windows-catalog-client`  
**Current known HEAD at ledger creation:** `d3875efc60a3c944f071a4b396721225d34e3565`  
**Last verified CI:** [49575962127 SUCCESS](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/actions/runs/49575962127) — 155/155 net48 x64 tests

## Current position

The bounded HTTP 202 reservation poller D-34–D-43 is accepted as an **isolated CatalogClient candidate**. It is not yet wired into the production Tool runtime, production project file, MSI or EPLAN integration.

## Next assigned work

1. Audit and document the exact integration seams from the isolated CatalogClient into the Tool runtime: project references, composition root, activation flow, download orchestration, cancellation, logging and configuration.
2. Prepare an integration branch/PR and a non-production adapter/harness proving the runtime can call the CatalogClient without changing production MSI or EPLAN behavior.
3. Add tests for client-version header propagation, activation, snapshot fetch, reservation polling, integrity verification, cancellation and failure cleanup at the adapter boundary.
4. Keep production csproj/MSI/EPLAN settings/release untouched until AGENT-02/03 public contracts and snapshot routes are frozen and staging integration is proven.
5. For every change, append a dated entry below and post the same record to the shared coordination Issue.

## Change entries

### 2026-12-16 — Baseline imported

- Status: `ACCEPTED_ISOLATED`
- Branch/HEAD: `agent/m3-windows-catalog-client` @ `d3875efc60a3c944f071a4b396721225d34e3565`
- CI: [49575962127 SUCCESS](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/actions/runs/49575962127)
- Evidence: 155 PASS / 0 FAIL / 0 SKIP; D-34–D-43 bounded 202 poller coverage.
- Limitation: isolated CatalogClient only; no runtime, production csproj, MSI, EPLAN or release integration.
