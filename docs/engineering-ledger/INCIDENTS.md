# Cross-Agent Incident Register

Use one entry per incident, regression, failed CI, data-integrity concern, deployment event or rollback.

No secrets, License Keys, customer identifiers, personal data, signed URLs or private R2 object keys may be written here.

## Severity

- **SEV-1:** production data loss/corruption, credential exposure, security breach, broad customer outage.
- **SEV-2:** production feature unavailable or integrity at risk for multiple customers.
- **SEV-3:** staging/build/release blocked, isolated customer-impacting defect, or failed rollback rehearsal.
- **SEV-4:** non-production test or documentation issue with no customer/data impact.

## Incident entry format

Use the template in [TEMPLATE.md](./TEMPLATE.md). Always record:
- incident ID, date/time UTC, reporting agent and severity;
- affected repo/branch/commit, exact CI/deployment reference;
- observed symptoms and expected behavior;
- impact statement (production/staging/local, customer/data effect);
- last-known-good commit and failing commit;
- containment and recovery commit/action;
- verification and remaining risks;
- links to relevant Issue/PR/log artifacts.

## Incident entries

_No incidents have been registered in this ledger yet. Do not interpret this as proof that no historical incidents occurred; this register starts on 2026-12-16._
