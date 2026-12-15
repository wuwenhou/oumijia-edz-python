# OUMIJIA EDZ Library v2 — Client Version Policy v1

- **Status:** DRAFT. Not approved. No real client is supported.
- **Scope:** catalog client version grammar, compatibility matrix, minimum-version semantics and retirement coverage.
- **Related:** `D1_TECHNICAL_DESIGN_v0.3.1.md` §17.11, `API_DTO_CONTRACT_v0.3.md` §1/§11, `d1/0002_catalog_schema_v0.3.sql`, `tests/fixtures/catalog_client_version_fixtures.v1.json`, `version_policy/SUPPORTED_CLIENT_MATRIX_v1.json`.

## 1. Canonical grammar

`MAJOR.MINOR.PATCH.BUILD`

- exactly four components;
- ASCII digits `0-9` only;
- each component `0..2147483647`;
- no leading zeros except the value `0`;
- reject signs, whitespace, empty components, non-ASCII digits, wrong component counts, malformed values and overflow;
- parse before comparing;
- compare the four integer components as a numeric tuple; never compare version strings;
- invalid input fails closed and is never treated as newest or compatible.

Reference implementation: `edzbot/version_policy.py` (pure; **not wired** into the Telegram runtime). The shared fixture `tests/fixtures/catalog_client_version_fixtures.v1.json` is the cross-platform source of truth and must be byte-identical in the Windows repository.

## 2. Compatibility matrix

File: `docs/proposals/d1-r2-v0.3/version_policy/SUPPORTED_CLIENT_MATRIX_v1.json`.

- Default action **DENY**.
- `active_supported_clients` starts **empty**: no real Tool release is supported.
- **Authorization requires the matrix top-level status to be `APPROVED`.** A DRAFT matrix never authorizes a client, even if it contains an ACTIVE entry.
- Each entry associates an explicit `[min_version, max_version)` range with a `catalog_schema_version` and a status; only `ACTIVE` entries inside an APPROVED matrix can authorize.
- The compatibility cohort for a catalog schema version is immutable (`catalog_schema_cohorts`): changing the supported-client range requires a new schema version.
- Cohort ranges use `[supported_client_min, supported_client_max)` with numeric ordering enforced at insert; equal or reversed endpoints are rejected.
- Delta batches carry a `schema_version` that must reference an existing cohort.
- Synthetic entries exist only inside tests, never in the active list.
- Changes require a reviewed GitHub change and explicit owner approval.
- Numeric ordering alone never authorizes cross-major or cross-schema compatibility.

## 3. Minimum-version semantics

- `minimum_client_version` stays on every snapshot and every delta batch.
- A client must satisfy the artifact's numeric minimum **and** be allowed by the matrix for that artifact's schema.
- A delta's minimum must be numerically greater than or equal to its base snapshot's minimum.
- A numerically newer major version is never automatically compatible.

## 4. Retirement and coverage

A replacement READY snapshot covers a retired snapshot only if:

1. its minimum version is numerically `<=` the retired snapshot's minimum;
2. its schema/matrix policy covers the same supported client cohort (prototype: equal `schema_version`);
3. existing snapshot/watermark requirements hold.

A covering snapshot for a retired delta batch must:

1. have a minimum version numerically `<=` the delta batch minimum;
2. have a data watermark `>=` the delta batch `to_seq`;
3. cover the same supported client/schema cohort.

Retirement is never based on numeric ordering alone.

## 5. Implementation status

| Layer | Status |
|---|---|
| Python reference parser/comparator | Implemented (`edzbot/version_policy.py`), not wired into the runtime |
| Shared fixture | Implemented, ready for AGENT-01 to mirror byte-for-byte |
| Compatibility manifest | DRAFT, empty active list |
| SQLite prototype (registry, FK, triggers) | Implemented in the SQL proposal |
| Worker/client HTTP integration | PROPOSED only; no Worker or HTTP integration exists |
| Cloudflare D1 semantics | BLOCKED |
| Windows client parser | Separate repository; AGENT-01 scope |

## 6. Owner decisions still required

- Activate any real supported-client range (requires owner approval).
- Confirm the schema/format identifiers used in the matrix.
- Confirm the client-facing error handling for unsupported versions.
