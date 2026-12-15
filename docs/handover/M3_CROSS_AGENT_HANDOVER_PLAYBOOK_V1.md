# OUMIJIA M3 — Cross-Agent Handover & Troubleshooting Playbook

> **Purpose:** one reusable source of truth for handing this project to another Agent or a fresh ChatGPT conversation. Use this file when a build, test, API contract, Worker route, device-key sync, download, or Tool integration fails. It records what is known, how to diagnose it, what must not be changed, and the exact handoff prompt.
>
> **Snapshot verified:** 2026-12-15 (Asia/Bangkok).  
> **Status warning:** commit hashes and CI results below are a dated snapshot. Always re-check remote branch HEADs and exact-head Actions before claiming anything is current or green.

---

## 1. Start here — 60-second handover

This is the OUMIJIA M3 licensing/catalog/download integration across three workstreams:

| Agent | Responsibility | Repository | Branch |
|---|---|---|---|
| AGENT-01 | Windows CatalogClient / Offline Lease client | [Tool-Oumijia-EPLAN](https://github.com/wuwenhou/Tool-Oumijia-EPLAN) | `agent/m3-windows-catalog-client` |
| AGENT-02 | Backend License Server / device-key outbox | [oumijia-edz-python](https://github.com/wuwenhou/oumijia-edz-python) | `agent/m3-license-server-telegram-sync` |
| AGENT-03 | Cloudflare Worker / D1 / private R2 integration | [oumijia-edz-python](https://github.com/wuwenhou/oumijia-edz-python) | `agent/m3-cloudflare-d1-workers-r2` |

**Important ownership rule:** AGENT-03 is the ChatGPT coordinator in the previous workstream, not a fourth external Agent. A new conversation must continue AGENT-03's Worker work directly unless the owner explicitly changes assignments.

### Exact branch snapshot (last verified)

| Workstream | Remote HEAD | Exact-head CI | Meaning |
|---|---|---|---|
| AGENT-01 | [`030ebd9b2a0d38b6bca8297ddb84c754e2ced651`](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/commit/030ebd9b2a0d38b6bca8297ddb84c754e2ced651) | [49548626417 — SUCCESS](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/actions/runs/49548626417) | Standalone .NET Framework 4.8 x64 harness; CatalogClient work is not yet connected to Tool runtime. |
| AGENT-02 | [`7876ebe46192ad51ac9d5a4faf903aa6339da535`](https://github.com/wuwenhou/oumijia-edz-python/commit/7876ebe46192ad51ac9d5a4faf903aa6339da535) | [49556145144 — SUCCESS](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49556145144) | 149 tests passed, 90 subtests passed. Mock Worker only; no live Worker round-trip. |
| AGENT-03 | [`52bd7fd03f20104c2286732a09497d4b512a3245`](https://github.com/wuwenhou/oumijia-edz-python/commit/52bd7fd03f20104c2286732a09497d4b512a3245) | [49556154978 — FAILURE](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49556154978) | 226 passed / 4 failed; 27 of 28 test files passed. Failure is in download lifecycle candidate tests, not device-key E2E. |

**Do not describe M3 as usable or end-to-end complete** based on these tests. There is no verified live Backend → Worker HTTP round-trip, no real Cloudflare/R2 download, no Windows Tool runtime integration and no new MSI.

---

## 2. Architecture and intended customer flow

### Normal online download (target architecture)

1. Windows Tool authenticates/activates through the CatalogClient and obtains a session token.
2. Windows sends a create-download request with a stable idempotency key and canonical client-version header.
3. Worker authenticates the session, resolves version metadata and expected SHA-256/size from trusted D1 catalog data.
4. Worker calls the License Server to reserve quota. License Server is authoritative for license validity, device binding, quota and reservation state.
5. Worker returns a short-lived signed URL for the **private R2 object**. Windows downloads directly from R2 to a `.part` file.
6. Windows verifies exact byte size and SHA-256 before atomically renaming/accepting the file.
7. Windows calls commit. Cancellation/failure calls release. License Server remains authoritative for quota state.

**Large EDZ bytes must not be proxied through the Worker or Ubuntu.** The approved design is Windows → private R2 using a short-lived signed URL. Worker handles control-plane operations and URL issuance.

### Device-key sync (separate internal flow)

1. Backend creates durable device-key events from authenticated session/device binding.
2. Backend signs the exact raw batch body using internal HMAC and sends it to `POST /internal/v1/device-keys/events`.
3. Worker verifies KID-selected HMAC, timestamp and nonce, validates deterministic event identity, then stores the event/device-key state in D1.
4. Worker responds with the standard API envelope: `response.data.acks`.
5. Backend advances checkpoint only for valid `APPLIED` or `DUPLICATE` acknowledgements. `CONFLICT`, missing/unknown/malformed ACKs must not advance the checkpoint.

Device-key sync is internal-only; it is not a customer download route.

---

## 3. Current known implementation state

### AGENT-01 — Windows

- Branch: `agent/m3-windows-catalog-client`.
- Latest verified commit in this snapshot: `030ebd9b2a0d38b6bca8297ddb84c754e2ced651`.
- Implements `WorkerClientOptions.CatalogClientVersion`.
- Validates canonical M1 client version `MAJOR.MINOR.PATCH.BUILD` before sending requests.
- Sends `X-OUMIJIA-Catalog-Client-Version` on activation/create/get.
- Previous test report: CatalogClient 145/145 and Offline Lease 70/70; the exact-head CI run above is the authoritative CI evidence.
- Remains a standalone client/test harness. It is **not** connected into production Tool runtime, EPLAN runtime, installer or MSI.
- Agent01's API matrix ACKs routes/direct R2/header/normal License Server authority. Download item 4 (quota error mapping and reservation commit/release idempotency/races) remains CHANGE REQUIRED.

### AGENT-02 — Backend

- Branch: `agent/m3-license-server-telegram-sync`.
- Latest verified commit in this snapshot: `7876ebe46192ad51ac9d5a4faf903aa6339da535`.
- Device-key event carries trusted `license_id`, from authenticated session binding; never trust a customer-supplied license ID.
- Uses `POST /internal/v1/device-keys/events`, raw-body HMAC and `X-OUMIJIA-Kid`.
- Parses ACKs from `response.data.acks`.
- REVOKE event must use `public_key_hex: null`.
- Backend test suite passed at exact HEAD, but uses a mock Worker. This is **not** a proof of HTTP compatibility with a deployed Worker.
- Separate signed revocation-event v2 is intentionally not dispatched pending owner + AGENT-01 + AGENT-03 ACK of exact versioned golden bytes.

### AGENT-03 — Cloudflare Worker (ChatGPT workstream)

- Branch: `agent/m3-cloudflare-d1-workers-r2`.
- Latest verified commit in this snapshot: `52bd7fd03f20104c2286732a09497d4b512a3245`.
- Device-key event route is registered at `POST /internal/v1/device-keys/events`.
- Worker verifies deterministic event ID including `license_id`.
- HMAC fixture is synchronized with the Backend fixture.
- Direct-R2 download lifecycle implementation exists in `src/downloads/lifecycle.ts`, but it is still a candidate handler and is **not registered in `src/index.ts`**.
- Existing Offline Lease stream-proxy route `/api/v1/offline/download` is local-only behind both `APP_ENV=local` and `OFFLINE_LEASE_LOCAL_ENABLED=true`; do not enable this for production.

---

## 4. Shared device-key wire contract — do not drift

### Request

- Method/path: `POST /internal/v1/device-keys/events`
- Headers include:
  - `X-OUMIJIA-Kid` — selects a key from Worker `INTERNAL_HMAC_KEYS_JSON`; **KID is not included in the canonical HMAC bytes**.
  - `X-OUMIJIA-Timestamp`
  - `X-OUMIJIA-Nonce`
  - `X-OUMIJIA-Signature`
  - `Content-Type: application/json`
- Request body schema: `{ "schema_version": 1, "events": [...] }`
- Event exact fields: `event_id`, `license_id`, `device_hash`, `action`, `public_key_hex`, `revision`.
- Maximum batch in Worker: 50 events; request body limit and timestamp/nonce checks are enforced by the Worker handler.

### Deterministic event ID

Worker verifies the identity object containing these fields:

```json
{
  "license_id": "trusted-license-binding",
  "device_hash": "device-binding",
  "action": "ENROLL",
  "public_key_hex": "64-lowercase-hex-characters-or-null-for-revoke",
  "revision": 1
}
```

The identity is serialized through the shared canonical JSON routine; the event ID is:

```text
dk_ + first 32 lowercase hexadecimal characters of SHA-256(UTF-8(canonical JSON identity))
```

Do not use placeholder values such as `dk_golden_0001`. Do not omit `license_id`. Do not calculate over arbitrary request JSON ordering.

### HMAC canonical bytes

```text
UPPERCASE_METHOD + LF
raw path and query + LF
decimal timestamp + LF
nonce + LF
lowercase SHA-256 hex of exact raw request-body bytes
```

UTF-8, no trailing LF. HMAC-SHA256. KID chooses the secret only; it is not a canonical field. Timestamp acceptance is ±300 seconds; nonce replay protection is persisted in D1.

### Shared golden vector (public TEST ONLY)

Canonical file paths:
- Backend: `contracts/m3/device_key_outbox_hmac_v1.json`
- Worker: `cloudflare/edz-edge-worker/tests/fixtures/device_key_outbox_hmac_v1.json`

Both files were verified to have the same Git blob SHA at this snapshot:

```text
9589b3256fca05b38e76ea84a66814ad3d08769a
```

Current known-answer values:

| Field | Value |
|---|---|
| Event ID | `dk_10b0b90b8c734f9a8ef3d512a386c93c` |
| Body SHA-256 | `f66df86ce4bd5db64845c24fca3cb71c07a381cfd9ae2fb860509d2e527ec593` |
| HMAC signature | `3fc5e5812614eecf34e913627be912b35c6d3941376091111769708932ec4fbb` |

The vector key is a public test key. **Never configure it in production.** If either fixture changes, update both branches, compare the file bytes/blob SHA and rerun both exact-head workflows.

### ACK and checkpoint rules

- Accept the standard envelope and read `data.acks`.
- `APPLIED` and `DUPLICATE`: may advance the corresponding durable outbox checkpoint, after matching ACK event IDs.
- `CONFLICT`: fail/reconcile; do not advance checkpoint.
- Missing ACK, unknown status, wrong ACK ID, malformed envelope, invalid JSON, HTTP error or invalid signature: do not advance checkpoint; bounded retry/backoff or quarantine according to Backend policy.
- Never treat an HTTP 200 alone as proof that every event was applied.

---

## 5. Current Worker CI failure — first task on resumption

Exact run: [49556154978](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49556154978)

The run log showed:

- `tests/device-key-events-e2e.test.ts`: 8/8 passed.
- Cross-language HMAC tests passed.
- Whole Worker suite: 226 passed / 4 failed, 27/28 files passed.
- All four failures are in `tests/download-lifecycle-candidate.test.ts`.

### Failure A — TTL expectation (expected 89, received 90)

Relevant code:
- `cloudflare/edz-edge-worker/src/downloads/lifecycle.ts` — `issueUrl()`.
- `cloudflare/edz-edge-worker/tests/download-lifecycle-candidate.test.ts` — `FakeLicenseServer.reserve()`, frozen `now` and `shortens URL TTL` test.

The test fake creates expiry using real `Date.now()`, while dependencies use `nowSeconds/nowIso` captured earlier. The two clocks are not aligned, so the effective remaining lifetime drifts by a second (or more if the captured clock is older). Do not weaken the production expiry guard just to satisfy the test.

**Correct repair:** give FakeLicenseServer an injected clock and create `expires_at` from the same instant used by `deps.nowSeconds()/nowIso()`. Then assert the intended invariant: signed URL expiry is strictly earlier than reservation expiry, and the requested TTL is within the supported 30–300 second range and reservation remaining lifetime. Keep deterministic clock tests.

### Failures B/C/D — errors escape the handler

Relevant code:
- `cloudflare/edz-edge-worker/src/downloads/lifecycle.ts`
- `handleDownloadLifecycleCandidate()` calls `issueUrl()` from create and GET paths.

In the current snapshot those branches use a promise return without awaiting it inside the surrounding `try/catch`. A rejected promise is not handled by that local catch, so typed failures such as `R2_URL_POLICY` and `R2_SIGNING_UNAVAILABLE` escape instead of becoming the documented JSON response envelope.

**Likely minimal repair:** change the relevant branches to `return await issueUrl(...)` so the surrounding catch maps `LicenseServerError` using `mapLicenseError()`. Apply this to both create and GET/refresh paths. Do not catch-and-convert signer failures into HTTP 202: only an explicit `signUrl() === null` means URL issuance is deliberately deferred.

The wrong-host case must return 502 `R2_URL_POLICY`; signer/configuration failure must return retryable 503 `R2_SIGNING_UNAVAILABLE`; a deliberate deferral may return 202 `RESERVED` with `url: null`, then GET on the same `download_id` can retry signing.

### Re-run requirements

After changes:
1. Run Worker typecheck and full Vitest suite.
2. Ensure the four named tests pass, not merely the device-key test.
3. Apply migrations 0001–0006 to local Miniflare D1 and run snapshot write-barrier test.
4. Push a normal fast-forward commit to `agent/m3-cloudflare-d1-workers-r2`.
5. Verify the branch remote HEAD and fetch Actions for that exact commit SHA; record the run URL and job conclusion.
6. Update this playbook's status in a follow-up commit only when necessary; otherwise append the new result to Issue #7.

Do not claim the Worker is green until exact-head CI succeeds.

---

## 6. Download lifecycle — intended routes and open decisions

### Candidate routes (not yet registered)

| Method | Route | Intended purpose |
|---|---|---|
| POST | `/api/v1/downloads` | Create/replay quota reservation and return signed URL or explicit deferred 202 |
| GET | `/api/v1/downloads/{download_id}` | Refresh/reconcile the same reservation and URL |
| POST | `/api/v1/downloads/{download_id}/commit` | Commit after Windows verifies exact SHA-256 and byte size |
| DELETE | `/api/v1/downloads/{download_id}` | Release/cancel an active reservation |

Candidate code is in `cloudflare/edz-edge-worker/src/downloads/lifecycle.ts`. It is deliberately **not imported or registered in `src/index.ts`** at this snapshot. Customer catalog routes remain fail-closed. Do not tell users these endpoints are live.

### Required security/consistency properties

- License Server is the authority for license state, device binding, quota and reservations.
- Stable idempotency key must resolve to the same reservation/download ID on replay.
- Worker resolves SHA-256, size, filename and object identity from trusted catalog/D1 records; never trust client-supplied digest or object key as authority.
- Signed URL must be HTTPS, GET-only, exact expected R2 account host, exact expected bucket/object path, credential-free URL and expiry strictly before reservation expiry.
- URL signing/configuration failures must not be represented as deferral.
- Client downloads direct to `.part`, verifies full SHA-256 and exact byte size, then commits.
- Mismatched hash/size must never commit quota.
- GET refresh must reuse the same reservation/idempotency key; no second quota consumption.
- D1 state is a local mirror; License Server remains authoritative. Reconcile terminal states (COMMITTED/RELEASED/EXPIRED) from License Server.
- Reservation commit/release races must have exactly one terminal winner. Enforce this atomically at the License Server/database layer, not only in Worker in-memory logic.

### Open API contract decisions — do not guess

AGENT-01's item 4 remained CHANGE REQUIRED in the last matrix:

1. **Quota error mapping:** Worker currently maps `QUOTA_EXHAUSTED` to HTTP 429 `LIMIT_REACHED`. Windows proposed separating it from `LICENSE_REQUIRED`; exact status/code must be frozen across Windows, Worker and Backend before API freeze.
2. **Commit idempotency:** Windows proposal is key `(download_id, sha256, size)`; duplicate matching commit returns the same committed state.
3. **Commit after release/expiry:** return `RESERVATION_EXPIRED` (or the final frozen terminal code); must not consume quota.
4. **Release after commit:** no-op and return committed state.
5. **Commit/release race:** exactly one terminal state wins, atomically.
6. **202 deferred URL:** Windows ACKs the behavior: no R2 download before URL exists; poll GET using the same `download_id`.

Do not silently change HTTP status codes or error names to make one Agent's tests pass. Record a contract decision and update the shared matrix first.

### Other known download candidate concerns

Before route registration, review and test:
- D1 mirror updates when GET discovers a terminal reservation state from License Server.
- D1 update failure after remote commit/release and how retry reconciles safely.
- `PENDING_CACHE` vs genuinely unavailable catalog version: do not collapse both into `NOT_DOWNLOADABLE` if catalog contract distinguishes a retryable cache-pending state.
- Ensure actual R2 presigned URL TTL is 30–300 seconds and less than remaining reservation lifetime.
- Exact R2 hostname must be bound to configured account, not a loose suffix.
- Test real HTTP Range/resume behavior against R2 in a controlled non-production environment before claiming resume support.

---

## 7. Common error lookup

| Symptom | First place to inspect | Likely cause / action |
|---|---|---|
| HMAC signature mismatch | Both golden-vector files; Backend signer; Worker `internal-hmac.ts` | Raw body bytes differ, JSON serialization/order differs, wrong timestamp/nonce/path, wrong KID-selected secret, or trailing LF. Compare exact raw body SHA and canonical bytes. |
| Worker returns `CONFLICT` for a valid-looking event | Backend `device_key_outbox.py`; Worker `device-keys/http.ts` | Deterministic event ID doesn't include the same identity fields, especially trusted `license_id`; verify canonical JSON and revision. |
| Backend checkpoint moves despite no ACK | Backend outbox sender | Must only checkpoint matching `APPLIED`/`DUPLICATE`; fail closed for missing/unknown/malformed ACK and CONFLICT. |
| REVOKE rejected | Backend event constructor and Worker parser | REVOKE must have `public_key_hex: null`, not empty string or old key. |
| Worker says client version invalid/missing | Windows CatalogClient options and request headers | Send canonical four-part `MAJOR.MINOR.PATCH.BUILD` in `X-OUMIJIA-Catalog-Client-Version`; a three-part version is invalid in M1. |
| Wrong host / signer errors appear as uncaught exception | `issueUrl()` call sites and `try/catch` in lifecycle handler | Await the promise in try/catch (`return await`); map typed error to standard JSON envelope. |
| Short-lived signed URL exceeds reservation expiry | URL signer and deterministic test clock | Use a single injected clock; signed URL expiry must be strictly earlier than reservation expiry. |
| GET refresh consumes quota again | Worker GET + License Server reserve idempotency | Same reservation ID, same idempotency key; confirm License Server idempotency and D1 mapping. |
| Duplicate commit causes quota double decrement | License Server reservation transaction | Enforce atomic idempotency on reservation ID + exact digest/size; replay returns stored committed result. |
| Offline route works locally but not remotely | `src/index.ts` feature gate / APP_ENV | Expected: legacy offline stream proxy requires both local-only flags. It is not the approved production download path. |
| Candidate download URL always 404 | `src/index.ts` | Candidate handler has not been routed; routes are intentionally absent until contract/guard review. |
| CI passed on previous commit but current branch fails | GitHub branch ref + Actions commit SHA | Fetch current branch HEAD first; only exact-head Actions counts. Never carry forward old green status. |
| A change appears on a branch but another Agent cannot see it | GitHub branch and commit ancestry | Workstreams use separate branches. Link exact branch/commit; do not assume shared changes are present until cherry-picked/merged or independently applied. |

---

## 8. CI and GitHub verification procedure

Before diagnosing code, confirm the actual remote state. Do not trust a screenshot, pasted report, or remembered SHA by itself.

For every workstream:
1. Fetch the branch ref from GitHub and record its current commit SHA.
2. Fetch GitHub Actions runs for that exact commit SHA and correct event (normally `push`).
3. If a run failed, fetch its jobs and logs; identify the first failing test/step and the failure summary.
4. Fetch the source/test file at the branch ref before proposing a patch.
5. Make the smallest fix on that Agent's branch; never push to another workstream's branch.
6. Verify remote HEAD after push, then fetch Actions for the new exact SHA.
7. In the handoff report include branch, full SHA, run URL, test totals, remaining blockers and what was not tested.

Useful URLs:
- Backend branch: https://github.com/wuwenhou/oumijia-edz-python/tree/agent/m3-license-server-telegram-sync
- Worker branch: https://github.com/wuwenhou/oumijia-edz-python/tree/agent/m3-cloudflare-d1-workers-r2
- Windows branch: https://github.com/wuwenhou/Tool-Oumijia-EPLAN/tree/agent/m3-windows-catalog-client
- Coordination Issue #5: https://github.com/wuwenhou/oumijia-edz-python/issues/5
- Coordination Issue #7: https://github.com/wuwenhou/oumijia-edz-python/issues/7
- Windows API matrix Issue #9: https://github.com/wuwenhou/Tool-Oumijia-EPLAN/issues/9

### Handoff report template

Use this format for every new delivery:

```markdown
## [AGENT-0X][WORKSTREAM] Result

- Branch:
- Previous HEAD:
- New HEAD:
- Remote HEAD verified:
- CI run URL (exact new HEAD):
- Tests: PASS / FAIL totals
- Files changed:
- API/contract impact:
- Security/data impact:
- Production impact: NONE (unless owner-approved and explicitly documented)
- Not tested:
- Remaining blockers:
- Next owner/action:
```

---

## 9. Safety and change-control rules

These rules are mandatory unless the project owner explicitly changes them:

- No merge to `main` without owner approval.
- No Cloudflare deployment, D1 production migration, R2 production change, DNS/route activation or customer traffic.
- No production secrets, real License Keys, customer credentials or real license data in tests, issues, commits or this playbook.
- Use fake credentials and local Miniflare/SQLite fixtures for tests.
- Do not enable the local Offline Lease stream-proxy flag in production.
- Do not proxy large EDZ bytes through Worker/Ubuntu; direct private R2 is the intended design.
- Do not modify Tool production runtime, production csproj, MSI/installer, EPLAN settings or release channel without explicit owner approval.
- Back up files/configuration before any local machine/server change; do not overwrite existing providers, models, configs or credentials.
- Never claim a feature is usable because a standalone unit test passed. Require an end-to-end test at the integration boundary and a controlled acceptance test.

### Offline Lease policy conflict

There is an unresolved policy question between the older License Server wording (“fail closed”, Offline grace default zero) and Offline Lease §14.4 (valid unexpired lease may continue through Ubuntu outage). Do not decide this in code. Owner must reconcile the normative text and approve the exact behavior. Normal online downloads still require License Server reserve/commit/release.

---

## 10. Copy-paste prompt for a new ChatGPT conversation or another Agent

Paste this prompt together with the GitHub playbook link:

```text
You are continuing the OUMIJIA M3 project. First read the full handover playbook:
https://github.com/wuwenhou/oumijia-edz-python/blob/docs/m3-cross-agent-handover/docs/handover/M3_CROSS_AGENT_HANDOVER_PLAYBOOK_V1.md

Do not ask me to repeat project context. Treat the playbook as a dated snapshot, not proof of current state.
1. Re-fetch all three remote branch HEADs and exact-head GitHub Actions runs.
2. Read the latest comments in Backend Issues #5 and #7 and Windows Issue #9.
3. Continue the correct workstream. AGENT-03 is ChatGPT's Worker responsibility unless I explicitly reassign it.
4. Start with the four failing Worker download-lifecycle tests recorded in section 5. Fetch current source and logs first; do not blindly apply a remembered patch.
5. Fix on the existing Worker branch using a fast-forward commit. Do not force-push.
6. Run the full Worker suite, TypeScript check, migration-copy verification, local Miniflare migrations and snapshot write-barrier test.
7. Verify remote HEAD and exact-head Actions. Update Issue #7 with full SHA, run URL, test totals and remaining blockers.
8. Then coordinate the real Backend↔Worker HTTP integration test, freeze the quota/commit/release contract, and only afterward prepare customer route registration and Windows Tool runtime integration.

Strict boundaries: no main merge, no production deploy, no production secret/license/customer data, no production D1/R2 changes, no Tool runtime/MSI/EPLAN/release changes without my explicit approval. Never claim live integration or usability from mock/local tests. Keep GitHub as the handover/system-of-record channel and report exact links.
```

---

## 11. Definition of “ready to use”

Do not call M3 ready for real use until all relevant gates are evidenced:

- [ ] Exact-head CI green for all three branches.
- [ ] Backend and Worker device-key HMAC/event-ID contract passes cross-language golden tests.
- [ ] Real HTTP integration test connects Backend sender to Worker endpoint in a controlled non-production environment.
- [ ] Customer download routes are registered only after API/error/transaction contract is frozen.
- [ ] License Server reservation lifecycle is atomic and idempotent for reserve, commit, release, expiry and races.
- [ ] Private R2 signed URL tested in a controlled environment; Windows downloads to `.part`, verifies exact size + SHA-256 and resumes only where supported.
- [ ] Worker D1 mirror and License Server authority reconcile terminal states correctly.
- [ ] Windows CatalogClient is integrated into Tool runtime with approved client version and compatibility matrix.
- [ ] Offline Lease outage policy is approved and documented.
- [ ] End-to-end acceptance test covers activation → catalog → reserve → direct R2 download → hash verification → commit/quota update → cancellation/release.
- [ ] Installer/MSI tested on a clean supported Windows + EPLAN environment, with rollback and upgrade path.
- [ ] Owner explicitly approves any release/deployment/production action.

**Until these gates are complete, label the project “development / integration candidate”, not “production-ready”.**


---

## 12. Progress update — 2026-12-15 (after original snapshot)

This section supersedes the earlier branch-status table where it conflicts. Treat these values as a later verified snapshot; always re-check current refs and exact-head Actions before resuming.

### Exact remote HEAD / CI

| Agent | Branch HEAD | Exact-head CI | Result |
|---|---|---|---|
| AGENT-01 Windows | \`030ebd9b2a0d38b6bca8297ddb84c754e2ced651\` | [49548626417](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/actions/runs/49548626417) | PASS |
| AGENT-02 Backend | \`e40f80dbac484553abf7dc6265176df1c50998b2\` | [49560305846](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49560305846) | 150 tests + 90 subtests PASS |
| AGENT-03 Worker | \`128fa05c89f48c61d07f00b6171aeba980480963\` | [49564958594](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49564958594) | 29/29 test files, 238/238 tests PASS |

### Worker changes now verified locally

- Backend/Worker deterministic event ID and HMAC golden vector are byte-aligned; \`license_id\` is part of the trusted event identity.
- Version availability is checked before quota reservation: \`NOT_FOUND\`, \`NOT_DOWNLOADABLE\`, and retryable \`CACHE_PENDING\` are distinct.
- URL issuance errors are awaited and mapped to API envelopes; test signer and Worker share one deterministic clock.
- D1 mirrors License Server terminal states \`COMMITTED\`, \`RELEASED\`, and \`EXPIRED\`.
- Customer download candidate is dispatched through \`worker.fetch\`, but **local-only**: requires both \`APP_ENV=local\` and \`CUSTOMER_DOWNLOADS_LOCAL_ENABLED=true\`. Production or the feature flag alone still returns 503 \`CANDIDATE_ROUTE_DISABLED\`.
- Client compatibility is now truly default-deny. \`SUPPORTED_CATALOG_CLIENT_VERSIONS_JSON\` must contain exact canonical \`MAJOR.MINOR.PATCH.BUILD\` versions; missing policy returns 503 \`CLIENT_VERSION_POLICY_NOT_CONFIGURED\`.
- CORS preflight includes DELETE for release.

### Real local HTTP integration (not a deployed service)

Worker CI checks out pinned Backend commit \`e40f80dbac484553abf7dc6265176df1c50998b2\`, starts the actual Python SQLite LicenseService + stdlib HTTP server on localhost, then calls it through the actual Worker HTTP gateway with HMAC/session verification and Miniflare D1.

Verified sequence:
1. Reserve and stable server-issued download ID.
2. Idempotent replay with the same key, no second reservation.
3. GET refresh under the same ID.
4. Commit exact SHA-256/size; duplicate matching commit.
5. Release and release replay; commit after RELEASED.
6. Commit-vs-release race through the Worker HTTP gateway; exactly one terminal state wins.
7. Quota limit and \`LIMIT_REACHED\`.
8. Actual Worker router local-only route gate and production fail-closed behavior.
9. Missing client-version allow-list is fail-closed.

The signed URL is generated and URL policy is checked using synthetic R2 credentials. This is **not** an actual R2 object transfer, Cloudflare deployment, production D1/R2 or customer traffic. No Range/resume against a real bucket is verified.

### Remaining owner and integration blockers

- Proposed public API freeze is on [Backend Issue #5 comment 7738412280](https://github.com/wuwenhou/oumijia-edz-python/issues/5#issuecomment-7738412280). It recommends 429 \`LIMIT_REACHED\`, idempotent matching commit, 409 \`RESERVATION_NOT_ACTIVE\` for RELEASED, 410 \`RESERVATION_EXPIRED\` for EXPIRED, and 200 COMMITTED no-op for release-after-commit. This is **not frozen** until Owner/AGENT-01/02 explicitly ACK.
- Backend currently returns 409 \`CANNOT_RELEASE_COMMITTED\`; Windows proposed a 200 COMMITTED no-op. Owner decision required.
- AGENT-01 bounded \`202 RESERVED\` poller task is on [Windows Issue #9 comment 7738525334](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/issues/9#issuecomment-7738525334). No new Agent01 poller commit was verified at this snapshot.
- A non-production R2 bucket/credentials are not available in this workstream; actual object download and Range/resume have not been tested.
- No Tool runtime integration, new MSI, EPLAN acceptance test or release exists for M3.

### Next execution order

1. Obtain Owner + AGENT-01/02 ACK on API item 4.
2. Complete the Windows bounded 202 poller.
3. Run a controlled real R2 object download + integrity + Range/resume test in non-production.
4. Only after contract freeze and approvals, consider customer-route activation and Tool runtime wiring.
5. Build and test the new MSI/installer on clean supported Windows/EPLAN systems.

Do not bypass change control or label the product production-ready until every required gate is evidenced.


---

## 13. Real R2 object E2E — manual non-production workflow prepared, not yet run

A separate manual workflow is now available:

[.github/workflows/m3-r2-nonprod-e2e.yml](https://github.com/wuwenhou/oumijia-edz-python/blob/agent/m3-cloudflare-d1-workers-r2/.github/workflows/m3-r2-nonprod-e2e.yml)

- Trigger: GitHub Actions workflow_dispatch only.
- The operator must explicitly set confirm_nonproduction_bucket=true.
- Bucket name must start with oumijia-m3-nonprod-.
- Test creates one synthetic content-addressed object, presigns PUT, uploads, presigns GET, verifies full bytes and SHA-256, exercises HTTP Range partial/resume, then signs DELETE and removes the object in a finally block.
- It does not deploy the Worker or modify D1.

Owner must configure these GitHub Actions secrets (never paste values in chat or commit them):

| Secret | Purpose |
|---|---|
| OUMIJIA_M3_R2_NONPROD_ACCOUNT_ID | Cloudflare R2 account ID |
| OUMIJIA_M3_R2_NONPROD_BUCKET_NAME | Dedicated bucket with the oumijia-m3-nonprod- prefix |
| OUMIJIA_M3_R2_NONPROD_ACCESS_KEY_ID | S3 key with access only to the non-production test bucket |
| OUMIJIA_M3_R2_NONPROD_SECRET_ACCESS_KEY | Matching S3 secret |

**No R2 secret/bucket was configured and the manual workflow has not been run.** Normal CI skips this one test when credentials are absent.

### Latest Worker snapshot after adding the R2 smoke test

- Worker HEAD: d891b6c9c99e4cb3d15569f4315ed30ad3a59098.
- Exact-head Actions: [49566357147 SUCCESS](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49566357147).
- 29/30 test files PASS; 238/239 tests PASS; 1 non-production R2 test skipped.
- TypeScript, migration-copy, Miniflare migrations 0001–0006, M1 schema gate and snapshot write-barrier PASS.
- Local Worker↔Backend real HTTP integration still passes.

Next R2 gate: Owner creates the dedicated non-production bucket and adds the four Actions secrets, then manually dispatches the workflow with explicit confirmation. Never run it against a production bucket.


---

## 14. Latest verified update — Windows 202 poller PASS; Worker streamed-body guard PASS; snapshot v3 blocked

**Verification date:** 2026-12-15. This section supersedes older snapshot status where it differs.

### Exact branch HEAD and CI

| Workstream | Branch HEAD | Exact-head Actions | Result |
|---|---|---|---|
| AGENT-01 Windows | `d3875efc60a3c944f071a4b396721225d34e3565` | [49575962127 SUCCESS](https://github.com/wuwenhou/Tool-Oumijia-EPLAN/actions/runs/49575962127) | 155/155 net48 x64 tests |
| AGENT-02 Backend | `e40f80dbac484553abf7dc6265176df1c50998b2` | [49560305846 SUCCESS](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49560305846) | 150 tests + 90 subtests |
| AGENT-03 Worker | `9f175b3ac217c492c9748d3118feedf8309fe427` | [49575861365 SUCCESS](https://github.com/wuwenhou/oumijia-edz-python/actions/runs/49575861365) | 29/30 files; 242 passed, 1 skipped |

### Windows D-34–D-43 poller coverage

- D-34 repeated GET after 202 RESERVED, same download_id/idempotency key/SHA/size; exactly one create POST.
- D-35 timeout; D-36 cancellation; D-37 reservation expiry.
- D-38 COMMITTED; D-39 RELEASED terminal.
- D-40 missing URL; D-41 missing URL expiry.
- D-42 maximum GET attempt bound.
- D-43 Worker HTTP 410 RESERVATION_EXPIRED.
- D-32 verifies activation carries `X-OUMIJIA-Catalog-Client-Version` when configured.
- Total net48 harness: 155 PASS / 0 FAIL / 0 SKIP.

### Worker latest hardening

- Create body >2 KiB and commit body >1 KiB are rejected based on actual streamed bytes even if Content-Length is absent; reserve/commit are not invoked.
- Exact-head CI: 242 passed, 1 skipped (the manual non-production R2 object/Range test; no dedicated credentials/bucket configured).
- Real local HTTP activation + reservation flow still passes against the pinned Python SQLite License Server.

### Confirmed initial catalogue bootstrap blocker — v3 fields are absent from accepted M1 schema

Windows `HttpSnapshotTransport` expects:
- `GET /api/v1/catalog/snapshot/latest`: exact schema-v3 manifest bytes (base64) and out-of-band SHA-256.
- `GET /api/v1/catalog/snapshot/shards/{payload_ref}`: short-lived signed storage URL, expiry, digest/size and required headers.

Worker has candidate snapshot HTTP handlers and a D1 resolver, but `src/index.ts` still returns 503 `SESSION_AUTH_NOT_CONFIGURED` for all `/api/v1/catalog/*` routes. These candidates remain unregistered.

Accepted M1 migration `0001_catalog_m1.sql` does not define:
- `catalog_snapshots.generation`, a positive monotonic snapshot generation.
- `catalog_snapshot_shards.payload_ref`, the opaque `pr1_` customer-facing shard reference.

The candidate D1 resolver explicitly queries these fields. Do not register it against M1, synthesize generation, or derive payload_ref from a private R2 object key. A proper additive migration must extend existing snapshot immutability/build-lock/state-machine guards and define treatment of any legacy READY rows.

Owner decision requested at [Issue #5 comment 7740304487](https://github.com/wuwenhou/oumijia-edz-python/issues/5#issuecomment-7740304487):
- APPROVE V3 ADDITIVE MIGRATION (local tests only; no deploy).
- CHANGE REQUIRED with explicit backfill/retirement/identity policy.
- KEEP SNAPSHOT ROUTES DISABLED and choose another approved initial-catalogue design.

### Remaining gates

1. Owner freezes public reservation item-4 matrix: [Issue #5 proposal 7738412280](https://github.com/wuwenhou/oumijia-edz-python/issues/5#issuecomment-7738412280).
2. Owner decides additive snapshot v3 migration (generation + payload_ref): [Issue #5 comment 7740304487](https://github.com/wuwenhou/oumijia-edz-python/issues/5#issuecomment-7740304487).
3. Owner provisions a dedicated `oumijia-m3-nonprod-` R2 bucket and four Actions secrets, then manually dispatches the real R2 PUT/GET/Range/SHA/cleanup test. No credentials are currently configured.
4. After schema/API decisions, register snapshot routes local-only and test Windows HttpSnapshotTransport against Worker HTTP and non-production R2.
5. Only after those gates and separate Owner approval, integrate CatalogClient into Tool runtime, build MSI and run clean Windows/EPLAN acceptance.

Until then, M3 remains an integration candidate, not a usable installed Tool service.
