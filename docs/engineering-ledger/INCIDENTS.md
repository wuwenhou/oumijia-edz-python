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

_This register began on 2026-12-16. The initial statement that no incidents had been registered is superseded by the append-only incident records below._


### INC-20261216-01 — Snapshot route privacy assertion rejected a valid signed URL path

- Detected at (UTC): 2026-12-16 10:27:59
- Reporter / agent: AGENT-03
- Severity: SEV-4
- Environment: CI (local-only Worker candidate)
- Repository / branch / failing SHA: `wuwenhou/oumijia-edz-python` / `agent/m3-worker-snapshot-v3-bootstrap` / `e771239f437657af9ea952d1ce87e72f094fe0c0`
- Last-known-good SHA: `9f175b3ac217c492c9748d36bd4663119c24f` (pre-snapshot-v3 Worker baseline; snapshot-v3 candidate had not yet achieved a green run)
- CI / deployment / runbook reference: [Actions 49775036961 — FAILURE](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49775036961)
- Expected behavior: the response must not expose a private R2 object key as a separate public DTO field, and must not leak the session token.
- Actual symptom: the first local snapshot-route assertion rejected the canonical object path even when it appeared only inside the time-limited signed R2 URL. This was stricter than the actual security boundary; the signed URL necessarily contains the object path.
- Impact (customer/data/security): CI candidate check failed; local-only test issue. No production resource, customer, data or secret impact.
- Containment: no deployment or route activation. The assertion was corrected to allow the canonical path only inside the signed URL while continuing to reject a separate `object_key` DTO field and session-token leakage.
- Root cause (confirmed or still under investigation): confirmed over-broad test assertion, not a Worker runtime defect.
- Recovery action / corrective commit: [`5e795cf6b42541e8a6d416ba095cf515501c24a0`](https://github.com/wuwenhou/oumijia-edz-python/commit/5e795cf6b42541e8a6d416ba095cf515501c24a0) — `test(snapshot): assert private object key only inside signed URL`.
- Verification: later exact-head snapshot-v3 CI [49775542132 — SUCCESS](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49775542132), HEAD `940e44e428eefe681f4f3868d36bd4663119c24f`, 30 test files / 246 tests passed / 1 opt-in real-R2 test skipped.
- Remaining risk: real non-production R2 PUT/GET/Range/SHA/cleanup remains unverified; the opt-in R2 test is still skipped.
- Related Issue / PR: [Issue #10](https://github.com/wuwenhou/oumijia-edz-python/issues/10) · [PR #12](https://github.com/wuwenhou/oumijia-edz-python/pull/12)

### INC-20261216-02 — Existing Offline Lease local E2E exceeded the CI test timeout

- Detected at (UTC): 2026-12-16 10:30:13
- Reporter / agent: AGENT-03
- Severity: SEV-4
- Environment: CI (local Miniflare D1/R2 test harness)
- Repository / branch / failing SHA: `wuwenhou/oumijia-edz-python` / `agent/m3-worker-snapshot-v3-bootstrap` / `d899c69227b073ad6ea2ff4fd2ba2cc2aacd7d93`
- Last-known-good SHA: `9f175b3ac217c492c9748d36bd4663119c24f` (pre-snapshot-v3 Worker baseline; snapshot-v3 candidate had not yet achieved a green run)
- CI / deployment / runbook reference: [Actions 49775410401 — FAILURE](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49775410401)
- Expected behavior: all local Worker tests, including the existing Offline Lease E2E, complete inside the configured test timeout.
- Actual symptom: 245 tests passed, 1 failed and 1 opt-in real-R2 test was skipped; the failing Offline Lease local D1/R2 E2E exceeded its 5-second timeout.
- Impact (customer/data/security): local CI validation was blocked on this run only. No production resource, customer traffic, data or secret impact.
- Containment: no deployment or route activation. The candidate was not promoted; exact-head validation was repeated.
- Root cause (confirmed or still under investigation): a test-duration/CI scheduling timeout was observed. The available evidence does not establish a deterministic code defect or a permanent fix, so this is recorded as a timeout/flaky-run observation rather than claiming a specific root cause.
- Recovery action / corrective commit: no timeout-specific code fix is claimed. The exact-head run was repeated after subsequent candidate commits and completed successfully.
- Verification: [Actions 49775542132 — SUCCESS](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49775542132), HEAD `940e44e428eefe681f4f3868d36bd4663119c24f`, 30 test files / 246 tests passed / 1 opt-in real-R2 test skipped.
- Remaining risk: intermittent CI timeout may recur; monitor runtime and test stability. Real non-production R2 E2E remains unverified.
- Related Issue / PR: [Issue #10](https://github.com/wuwenhou/oumijia-edz-python/issues/10) · [PR #12](https://github.com/wuwenhou/oumijia-edz-python/pull/12)


### 2026-12-16 — Append-only correction to incident baseline SHA references

The two incident entries above used a mistyped last-known-good baseline SHA. This correction supersedes those references:

- Incorrect SHA: `9f175b3ac217c492c9748d36bd4663119c24f`
- Correct verified Worker baseline: `9f175b3ac217c492c9748d3118feedf8309fe427` — branch `agent/m3-cloudflare-d1-workers-r2`, the parent/base used for the snapshot-v3 candidate.
- Applies to: `INC-20261216-01` and `INC-20261216-02`.
- The incident descriptions, failing commit SHAs, recovery evidence and severity remain unchanged.
