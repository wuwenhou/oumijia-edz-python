# MILESTONE M1 — Cross-Repository Coordinator Review (Final Reconciliation)

## Verdict: PARTIALLY ACCEPTED — Windows accepted; Backend needs one final P2 schema-cohort constraint

The two Agent workstreams now exist on their expected branches, use the same fixture, and implement the approved version grammar. All six previously reported Backend corrections M1-R1..R6 are present in the corrective commit. Static review identified one remaining P2 issue in how delta batches reference the immutable schema-cohort registry.

## 1. Final refs and scope

### Backend — AGENT-02

- Repository: `wuwenhou/oumijia-edz-python`
- Branch: `agent/m1-cross-platform-version-compatibility`
- Base: `c3fa7e7ccf1257d13bc7306187ea9e63484507da`
- Initial M1 commit: `d749757b4ad014dea52f45f7e26fa29967761639`
- Consolidated correction commit / final HEAD: `f5cdad20c17c81652fd4407ad6538cf389517dc5`
- GitHub compare from base: 2 commits ahead / 0 behind; 10 distinct files changed.
- Agent reports `git ls-remote` returned the final SHA. Coordinator verified ancestry and diffs on GitHub but did not independently run `git ls-remote`.

### Windows — AGENT-01

- Repository: `wuwenhou/Tool-Oumijia-EPLAN`
- Branch: `agent/m1-cross-platform-version-compatibility`
- Base: `8d4ea6f94a884295e70794984f883ae080f1d914`
- Implementation commit: `6618a2f4da4897b03de35e11f55c19599c3a36a5`
- Documentation finalization commit / final HEAD: `d41233c04754c8a3d3952988f317a59bc435f7e9`
- GitHub compare from base: 2 commits ahead / 0 behind; 14 distinct files changed across implementation and finalization.
- Agent reports `git ls-remote` returned the final SHA. Coordinator verified commit refs, ancestry and file diff on GitHub but did not independently run `git ls-remote`.

No branch was merged to `main`.

## 2. Cross-platform fixture — VERIFIED IDENTICAL

Path in both repositories:

`tests/fixtures/catalog_client_version_fixtures.v1.json`

- Both Agent reports identify SHA-256:
  `0b92bf64bba69e6c00c1e4600010981c4d4410fe9cb9dbc86cc044e8848be9da`
- Both report 2,842 bytes, UTF-8 without BOM, LF line endings and one trailing newline.
- Coordinator fetched both files from their respective final commits and compared the full returned content: **identical**.
- GitHub returned the same Git blob object SHA for both files: `fa67b14b786de188b32e330c4347895d4fa3bc1c`.
- Windows `.gitattributes` pins `tests/fixtures/*.json` to LF.

The fixture comparison is therefore accepted. The SHA-256 value is the Agent-reported manifest checksum; the Coordinator's independent comparison used exact file content and matching Git blob identity.

## 3. Windows implementation — ACCEPTED

Static inspection of the final report and implementation confirms:
- Reusable `CatalogClientVersion` parser with exactly four ASCII components, Int32 bounds, no leading zeros, numeric tuple comparison and fail-closed parsing.
- Fixture-driven Windows tests; Agent reports **124/124 PASS**.
- Separate `CatalogClientVersion.props` and AssemblyMetadata mechanism, independent of Tool product/DLL version.
- Tool product version remains `0.7.3`; catalog client version remains `UNASSIGNED` / `NOT_ENABLED`; no fake `0.0.0.0`; Tool 0.7.3 is not a supported catalog client.
- Build evidence reported: net48 EdzReader/UI/AddIn PASS; net481 EdzReader PASS; net481 UI/AddIn SKIP because EPLAN 2026 API was unavailable on the VM.
- Packaging checks: 12 PowerShell scripts parsed and EplanTargets fixture PASS; no release artifact was published.

No Windows HTTP/backend integration was added. This is consistent with the milestone boundary.

## 4. Backend corrections M1-R1..R6 — ACCEPTED AT SQLITE PROTOTYPE LEVEL

The consolidated correction commit `f5cdad20c17c81652fd4407ad6538cf389517dc5` includes:

1. **R1 integer semantics:** all four `client_versions` components use `typeof(component)='integer'`, bounds and canonical text; fractional-value and boundary tests added.
2. **R2 delta-retirement bypass:** a RETIRED base no longer authorizes retirement by itself; a different READY snapshot must cover the delta's schema, numeric minimum and watermark. T48 exercises the schema-4 delta/schema-3 base sequence and its valid/invalid cover cases.
3. **R3 DRAFT matrix fail-closed:** authorization requires top-level `APPROVED` and an `ACTIVE` entry; DRAFT+ACTIVE is denied. The repository manifest remains DRAFT, default DENY and empty.
4. **R4 cohort immutability (partial):** `catalog_schema_cohorts` defines one immutable cohort per schema, and snapshots reference that registry. T47 covers immutability.
5. **R5 oversized parser input:** component length/lexical bounds are checked before `int()`; multi-thousand-digit components return `COMPONENT_OVERFLOW`.
6. **R6 SQL comments:** snapshot/delta retirement comments now describe numeric lower-or-equal coverage and schema-cohort rules.

Agent-reported tests after corrections: catalog **48/48 PASS** and version policy **14/14 PASS**. Coordinator inspected the changed parser, SQL, tests and reports statically; did not independently rerun the suite.

## 5. Remaining Backend issue — M1-R7 (P2): delta schema is not pinned to cohort registry

File: `docs/proposals/d1-r2-v0.3/d1/0002_catalog_schema_v0.3.sql`

The new `catalog_schema_cohorts` registry is referenced by `catalog_snapshots.schema_version`, but `catalog_delta_batches.schema_version` remains a plain `INTEGER NOT NULL` with no FK to `catalog_schema_cohorts(catalog_schema_version)`.

Consequences:
- A delta can be inserted with a schema version for which no immutable cohort exists.
- `v_delta_batch_serving` classifies batches using base snapshot state and retirement rows; it does not join the cohort registry.
- Such a delta may therefore appear ACTIVE in the SQLite serving view even though its schema cohort is not registered. It cannot pass the later covering-snapshot retirement check, but the cohort identity is not enforced at delta creation/serving.

Required final correction:
1. Add a foreign key from `catalog_delta_batches.schema_version` to `catalog_schema_cohorts(catalog_schema_version)`.
2. Add a negative test proving a delta cannot be inserted with an unregistered schema version.
3. Preserve the T48 positive case where schema-4 delta uses a registered schema-4 cohort despite a schema-3 base snapshot, unless the owner separately changes that schema relationship.
4. The cohort table stores a `[supported_client_min, supported_client_max)` range but currently only checks that the endpoints differ. Add a numeric-order check (`min < max`) at cohort insertion, using the numeric ordering relation, and test inverted/equal ranges are rejected.
5. Update design/traceability/report.

This is a focused correction to the M1 cohort model, not a new milestone or a request to change API behavior.

## 6. Evidence boundary and restrictions

- Backend results (48/48 + 14/14) are SQLite/Python prototype results only, not Cloudflare D1 evidence.
- Windows results (124/124 and build/package checks) are Agent-reported; Coordinator did not execute the Windows VM builds/tests.
- Worker HTTP validation remains a proposal; no Worker or API runtime exists.
- The supported-client matrix remains DRAFT, default DENY and empty. No actual Tool release is supported.
- D1 semantics/disposable D1, F1 source DB verifier, 3M benchmark, snapshot concurrency, R2 lifecycle/signed URL, Windows Zstandard/.NET SQLite provider integration, License Server and image provenance remain BLOCKED.
- No Cloudflare resources/deployment, production migration/runtime, Telegram/session/secrets/Ubuntu change, API/SQL freeze or main merge was performed.
