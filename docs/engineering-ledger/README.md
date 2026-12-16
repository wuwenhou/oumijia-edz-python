# OUMIJIA Engineering Change Ledger

**Status:** Proposed shared operating record, created 2026-12-16  
**System of record:** GitHub Issues + append-only agent ledgers in this directory  
**Scope:** AGENT-01 (Windows Tool), AGENT-02 (Backend License Server), AGENT-03 (Cloudflare Worker/D1/R2)

## Purpose

This ledger is the shared, auditable change journal for all three agents. It is intended to make every implementation, test, migration, failure, recovery and handoff traceable and recoverable.

It supplements Git history; it does not replace source control, CI artifacts, database backups or production backup procedures.

## Required workflow for every agent

1. **Before work:** create or update the relevant GitHub Issue with task ID, owner/agent, repository, branch, base SHA, current HEAD, scope, exclusions and risk.
2. **Before editing:** confirm the branch is not shared with another agent, record the baseline SHA, and preserve any uncommitted/user changes. Never work directly on `main`.
3. **During work:** make small, purpose-specific commits. Do not rewrite published history or force-push. Keep secrets, license keys, customer data and private object locators out of commits, issue comments and logs.
4. **After each milestone:** record commit SHA, changed paths, reason, migration/config impact, tests and exact CI run URL/status. Add a comment to the coordination Issue and append a dated entry to the agent's ledger.
5. **On failure:** stop the affected operation, preserve logs/artifacts, open an incident entry, record the last-known-good SHA and exact failing SHA, classify severity and state whether data or customer traffic was affected.
6. **On recovery:** use a new corrective/revert commit (not history rewriting); record the recovery commit, verification and any remaining risk.
7. **Before handoff:** include current branch/HEAD, base, PR/Issue links, test results, known gaps, rollback target and explicit NOT DONE items.

## Required status vocabulary

- `PLANNED`: not started.
- `IN_PROGRESS`: actively changing files.
- `BLOCKED`: external decision, dependency or permission required.
- `IMPLEMENTED_UNVERIFIED`: code exists; required verification not complete.
- `CI_PASS`: exact HEAD passed its required automated checks.
- `ACCEPTED_ISOLATED`: reviewed and accepted as an isolated candidate; not production-integrated.
- `STAGING_VERIFIED`: full staging flow passed with real non-production services/data.
- `PRODUCTION_APPROVED`: explicit Owner approval recorded.
- `DEPLOYED`: deployment verified with deployment reference and smoke-test evidence.
- `ROLLED_BACK`: rollback commit/action verified.

Do not use "done" or "deployed" when the evidence only supports `CI_PASS` or `ACCEPTED_ISOLATED`.

## Repository layout

- [AGENT-01.md](./AGENT-01.md) — Windows CatalogClient, Tool runtime, MSI and EPLAN.
- [AGENT-02.md](./AGENT-02.md) — Backend License Server and device/license lifecycle.
- [AGENT-03.md](./AGENT-03.md) — Cloudflare Worker, D1 and R2.
- [INCIDENTS.md](./INCIDENTS.md) — cross-agent incident register.
- [BACKUP-ROLLBACK.md](./BACKUP-ROLLBACK.md) — Git backup and rollback procedure.
- [TEMPLATE.md](./TEMPLATE.md) — required change/incident record template.

## Append-only rule

Do not silently rewrite old records. Add a dated correction/superseding entry that links to the earlier entry. If a record contains an error, state what was wrong, the corrected value, who corrected it and when.

## Deployment safety

No production deployment, production D1/R2 mutation, production secret change, customer activation, main merge, public release or MSI rollout is authorized merely by a green CI. Record explicit Owner approval and the exact approved scope before such actions.
