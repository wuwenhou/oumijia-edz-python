# OUMIJIA EDZ Library v2 — D1/R2 Design v0.3

**Status:** design proposal for technical review. Owner decisions D-01 through D-10 are approved; the physical D1 schema, API, storage resources and deployment are not yet approved.

## Authoritative inputs

- [Owner-approved decision register](OWNER_DECISIONS_APPROVED.md)
- [Phase 1.6 reconciliation](PHASE1_6_RECONCILIATION.md)
- [D1 technical design v0.3](D1_TECHNICAL_DESIGN_v0.3.md)
- [R2 object contract v0.3](r2/R2_OBJECT_CONTRACT_v0.3.md)

## Baselines deliberately preserved

- Data Contract v1 and v1.1 are unchanged.
- D1/R2 v0.2 remains unchanged on its original branch.
- Phase 1.5 Agent review reports remain unchanged.
- No physical D1 v0.3 SQL migration has been declared final.
- No Workers code, Windows source/installer, Telegram runtime, Ubuntu service, Cloudflare resource or production data has been changed.

## Decisions now frozen by owner approval

D-01 through D-10 are recorded as APPROVED in OWNER_DECISIONS_APPROVED.md. Engineering must implement the decisions and report gaps; it must not silently weaken them to match legacy runtime limitations.

## Current v0.3 design direction

- D1 is the relational catalog and sync control plane.
- R2 is a private, on-demand binary cache plus immutable snapshot/delta storage.
- Telegram remains the EDZ source of truth.
- Workers authorizes and signs; Windows downloads directly from R2.
- Ubuntu OUMIJIA License Server remains the server-to-server license/device/quota authority.
- Exact EPLAN part_key, publication identity, filename key and SHA-256 remain separate identity dimensions.
- Publication evidence and validation evidence remain separate.
- Searchability does not require R2 availability; download-capability does.
- Full snapshot is the first-release bootstrap; deltas remain gated by consistency/recovery/performance tests.
- Three-million-row D1 size/index/throughput assumptions remain unproven until a disposable D1 benchmark is separately authorized and completed.

## Required next review

1. AGENT-02 reviews D1 identity, evidence, eligibility views, snapshot journal, quota ownership boundary, D1-specific SQL assumptions and the unresolved v0.2 audit gaps.
2. AGENT-01 reviews the Windows DTO/local schema impact, current-selection model, relations, snapshot/delta cursor semantics, atomic local swap and direct-R2 download behavior.
3. Coordinator reconciles feedback into a new physical D1 SQL candidate and a test plan.
4. Only after design review should disposable D1/R2 testing be considered. Resource creation, paid usage and production deployment require separate owner approval.
