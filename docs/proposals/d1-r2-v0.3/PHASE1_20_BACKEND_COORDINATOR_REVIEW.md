# PHASE 1.20 — Backend Coordinator Review

## Verdict: ACCEPTED FOR RESEARCH SCOPE — findings are consistent with the inspected backend artifacts; D-20 policy is recommended but not yet authorized for implementation

- Agent branch: `agent/phase1-20-client-version-policy`
- Agent commit: `c3fa7e7ccf1257d13bc7306187ea9e63484507da`
- Exact base: `9bbb94342f5e9475ae4cfa558652c10a435c549b` (Phase 1.19)
- GitHub compare: 1 commit ahead / 0 behind; exactly 1 added file.
- Agent reports remote HEAD verification via `git ls-remote`; coordinator verified commit ancestry and the one-file diff through GitHub.
- Scope is research only. No SQL, DTO, tests, runtime or Windows client files changed.

## 1. Findings independently checked

Coordinator fetched and inspected the research report plus the relevant SQL, DTO, design and test-helper passages at the Agent commit.

### Confirmed

1. **SQL validates syntax, not numeric compatibility.** Both `catalog_snapshots.minimum_client_version` and `catalog_delta_batches.minimum_client_version` use a TEXT CHECK that enforces digits/dots and four components, but does not enforce canonical no-leading-zero components or a numeric upper bound.

2. **Retirement checks use string equality.** The snapshot replacement trigger compares `n.minimum_client_version = NEW.minimum_client_version`; delta retirement compares `n.minimum_client_version = b.minimum_client_version`. These checks do not implement the design's stated numeric compatibility intent.

3. **The Python helper is test-only and not a strict production parser.** `version_tuple()` splits four components and converts with `int()`; it demonstrates numeric ordering but does not enforce canonical spelling or a component bound.

4. **Lexical ordering is unsafe.** The existing numeric test example correctly demonstrates that string order can disagree with numeric tuple order.

5. **Artifact descriptions diverge.** The API DTO/design state that versions are compared numerically, while the SQL retirement predicates use equality. The SQL's `trg_snapshot_immutable_after_ready` also compares the stored field during immutability enforcement, but that is an immutable-field guard, not a compatibility comparison.

### Scope limitation

The report searched the backend repository and separately inspected production v2 runtime source rc27, where no client-version implementation was found. It explicitly did not inspect `wuwenhou/Tool-Oumijia-EPLAN`. Therefore, the finding is confirmed for the inspected backend/runtime scope; it does **not** establish whether the Windows Tool has or lacks its own version parser. AGENT-01 / the Windows repository remains a required cross-platform verification source before implementation.

## 2. Coordinator recommendations for D-20-1 through D-20-7

These are recommended owner decisions for approval. They do not change the existing contract, SQL or runtime behavior.

| Decision | Coordinator recommendation | Rationale / constraint |
|---|---|---|
| **D-20-1 Major-version policy** | Use an explicit supported-client compatibility matrix as the major/schema compatibility gate. Deny a major/schema combination unless it is explicitly active. | Numeric ordering alone must not imply that a newer major understands every older catalog or delta format. |
| **D-20-2 Leading zeros** | Reject non-canonical components. Permit `0`; otherwise a component must not begin with `0`. Do not silently normalize. | One version must have one representation across Windows, Worker, Python and SQLite. |
| **D-20-3 Component bound** | Exactly four ASCII decimal components, each in `0..2147483647`; reject overflow, signs, spaces, empty components and malformed input. Compare parsed integer tuples, never strings. | The signed 32-bit bound is portable across SQLite INTEGER, .NET Int32 and JavaScript safe integers. Keep the bound identical in every implementation. |
| **D-20-4 Retirement comparison** | Replace equality with a coverage relation only after the policy is approved and implemented: a replacement snapshot covers an old snapshot/batch only if `replacement_minimum <= retired_minimum` numerically **and** its schema/major compatibility policy covers every supported client line of the retired artifact. | A lower or equal minimum admits at least the same threshold cohort; a higher minimum can strand older supported clients. A numeric comparison alone is insufficient across incompatible major/schema lines. Keep current SQL equality until a separately authorized implementation phase. |
| **D-20-5 Old-client error** | Use a documented API 4xx response with stable machine-readable codes: `CLIENT_VERSION_TOO_OLD`, `CLIENT_VERSION_UNSUPPORTED`, and `INVALID_CLIENT_VERSION`. Recommended initial HTTP status: 400 for these version-validation/compatibility failures. | Do **not** use HTTP 426 merely to mean “application is out of date”: RFC 9110 defines 426 for upgrading the communication protocol and requires an `Upgrade` response header. See RFC 9110 §§7.8 and 15.5.22: https://www.rfc-editor.org/rfc/rfc9110.html |
| **D-20-6 Supported-client list ownership** | Keep a version-controlled policy manifest in the backend repository as the initial source of truth. Changes require a reviewed PR and explicit product/release-owner approval; runtime configuration must be generated from that reviewed artifact, not edited ad hoc. | Auditable history and one controlled update path. If an administrative UI or D1-managed policy is later required, treat it as a separate architecture decision. |
| **D-20-7 Minimum scope** | Keep `minimum_client_version` per snapshot and per delta batch, with the global supported-client matrix as an additional gate. Require a delta's effective requirement not to be broader than its base snapshot; recommended invariant: `delta_minimum >= base_snapshot_minimum` numerically. | A delta can require a newer client due to its event encoding, while the base snapshot has its own requirement. The client must satisfy both. |

### Required precision for D-20-4

For a retired snapshot with minimum `V_old`, replacement snapshot minimum `V_new` is threshold-covering only when `V_new <= V_old`. For a retired delta batch, the covering READY snapshot must similarly have a minimum no greater than the batch minimum and a watermark at least `to_seq`. In both cases, matrix/schema compatibility must also cover the same supported client cohort. Do not change the current equality triggers until these predicates have D1-specific tests and contract approval.

## 3. Required follow-up before implementation

- Inspect the Windows Tool repository and establish its actual product/client version source, parsing rules, and request header/DTO behavior. The backend research explicitly did not inspect it.
- Define shared cross-platform fixtures (valid canonical, leading zero, malformed, lower/equal/higher tuple, major mismatch, bound and overflow) for Python, Worker and Windows/.NET.
- Clarify schema compatibility separately from product version ordering. A numerically newer client is not automatically compatible with every catalog schema.
- Only after those checks and explicit owner approval should a subsequent phase update the DTO, SQL constraints/retirement predicates and executable client/API logic together.

## 4. GAP / BLOCKED retained

- Minimum-client-version policy remains OPEN pending owner approval.
- F1 private source DB verifier; Cloudflare D1 semantics/disposable D1; 3M benchmark; snapshot concurrency; R2 lifecycle/signed URL; Windows Zstandard/.NET provider; License Server; image-to-source provenance remain BLOCKED.
- No Cloudflare resource/deployment, production migration, Telegram/session/secrets/Ubuntu changes, API/SQL freeze or main merge were performed.

## 5. Files reviewed

1. `docs/proposals/d1-r2-v0.3/PHASE1_20_CLIENT_VERSION_COMPATIBILITY_RESEARCH.md`
2. `docs/proposals/d1-r2-v0.3/d1/0002_catalog_schema_v0.3.sql`
3. `docs/proposals/d1-r2-v0.3/API_DTO_CONTRACT_v0.3.md`
4. `docs/proposals/d1-r2-v0.3/D1_TECHNICAL_DESIGN_v0.3.1.md`
5. `tests/test_catalog_contract_v03.py`
6. Production v2 runtime source at rc27 `1b15b116f604977885cbec968de84f1f20be7899` (read-only, as reported by Agent).

The coordinator review is a static source/document review. It is not implementation approval, D1 validation, Windows cross-platform validation or a production deployment authorization.
