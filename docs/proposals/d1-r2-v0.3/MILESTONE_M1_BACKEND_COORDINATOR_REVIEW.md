# MILESTONE M1 — Cross-Repository Coordinator Review (Final Reconciliation)

## Verdict: ACCEPTED — Combined M1 complete at design/prototype level; production enablement is NOT authorized

Both Agent workstreams are delivered on their expected branches, use the same byte-identical fixture, and implement the approved version grammar. Backend corrections M1-R1..R8 are present in the final branch head. Coordinator static review confirms the final R7 delta-cohort FK and R8 numeric range constraint. Windows was already accepted in the prior cross-repository review; the combined M1 is now accepted and is not waiting for another Windows delivery.

## 1. Final refs and scope

### Backend — AGENT-02

- Repository: `wuwenhou/oumijia-edz-python`
- Branch: `agent/m1-cross-platform-version-compatibility`
- Base: `c3fa7e7ccf1257d13bc7306187ea9e63484507da`
- Initial M1 commit: `d749757b4ad014dea52f45f7e26fa29967761639`
- Consolidated correction commit: `f5cdad20c17c81652fd4407ad6538cf389517dc5`
- Final cohort-registry correction / final HEAD: `beaf8946041aaa2406d5e52f5651cc25c660148c`
- GitHub compare from base: 3 commits ahead / 0 behind; 10 distinct files changed. The final correction is one commit ahead of `f5cdad2` and changes 5 files.
- Agent reports `git ls-remote` returned `beaf894`. Coordinator verified the GitHub commit and branch compare but did not independently run `git ls-remote`.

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

## 4. Backend corrections M1-R1..R8 — ACCEPTED AT SQLITE PROTOTYPE LEVEL

The final Backend branch head `beaf8946041aaa2406d5e52f5651cc25c660148c` includes:

1. **R1 integer semantics:** all four `client_versions` components use `typeof(component)='integer'`, bounds and canonical text; fractional-value and boundary tests added.
2. **R2 delta-retirement bypass:** a RETIRED base no longer authorizes retirement by itself; a different READY snapshot must cover the delta's schema, numeric minimum and watermark. T48 exercises the schema-4 delta/schema-3 base sequence and its valid/invalid cover cases.
3. **R3 DRAFT matrix fail-closed:** authorization requires top-level `APPROVED` and an `ACTIVE` entry; DRAFT+ACTIVE is denied. The repository manifest remains DRAFT, default DENY and empty.
4. **R4 cohort immutability:** `catalog_schema_cohorts` defines one immutable cohort per schema, snapshots reference that registry, and UPDATE/DELETE are blocked. T47 covers immutability.
5. **R5 oversized parser input:** component length/lexical bounds are checked before `int()`; multi-thousand-digit components return `COMPONENT_OVERFLOW`.
6. **R6 SQL comments:** snapshot/delta retirement comments now describe numeric lower-or-equal coverage and schema-cohort rules.

Agent-reported tests after corrections: catalog **48/48 PASS** and version policy **14/14 PASS**. Coordinator inspected the changed parser, SQL, tests and reports statically; did not independently rerun the suite.

## 5. Final Backend correction M1-R7/R8 — ACCEPTED

Coordinator inspected the final commit diff, SQL DDL, test setup and regression cases:

- **R7 — Delta schema cohort FK:** `catalog_delta_batches.schema_version` now references `catalog_schema_cohorts(catalog_schema_version)`. The test harness explicitly enables `PRAGMA foreign_keys=ON`; T48 proves an unregistered schema-5 delta is rejected with `sqlite3.IntegrityError`.
- **R8 — Numeric cohort range:** `trg_schema_cohort_range` accepts only a pair present in `v_client_version_order`, which is built from numeric component comparisons. T47 tests increasing, equal and reversed endpoints.
- **T48 compatibility regression preserved:** a registered schema-4 delta on a schema-3 READY base remains valid; a schema-3 replacement does not cover it, while a schema-4 READY replacement with adequate minimum/watermark does.
- Backend commit `beaf8946041aaa2406d5e52f5651cc25c660148c` changes 5 files, is one commit after `f5cdad2`, and the branch compare from the M1 base is 3 ahead / 0 behind with 10 total changed files.
- Agent-reported suite remains catalog **48/48 PASS** and version policy **14/14 PASS**. Coordinator reviewed the schema/test code statically; did not independently rerun the suite.

## 6. Combined M1 disposition

**M1 is ACCEPTED / COMPLETE at design and prototype level.** The Windows half was already accepted in the previous cross-repository review and remains accepted; it is not a pending delivery. The Windows branch compare remains 2 ahead / 0 behind with 14 changed files. Agent-reported evidence remains 124/124 tests PASS, net48 EdzReader/UI/AddIn builds PASS, net481 EdzReader PASS, and net481 UI/AddIn SKIP because the EPLAN 2026 API is absent from the VM.

The phrase in the latest AGENT-02 DONE comment saying that combined M1 is still OPEN until Windows is delivered is stale. Windows had already been delivered and accepted before the Backend R7/R8 correction. The only actual blocker after the prior review was Backend R7/R8, now resolved.

## 6. Evidence boundary and restrictions

- Backend results (48/48 + 14/14) are SQLite/Python prototype results only, not Cloudflare D1 evidence.
- Windows results (124/124 and build/package checks) are Agent-reported; Coordinator did not execute the Windows VM builds/tests.
- Worker HTTP validation remains a proposal; no Worker or API runtime exists.
- The supported-client matrix remains DRAFT, default DENY and empty. No actual Tool release is supported.
- D1 semantics/disposable D1, F1 source DB verifier, 3M benchmark, snapshot concurrency, R2 lifecycle/signed URL, Windows Zstandard/.NET SQLite provider integration, License Server and image provenance remain BLOCKED.
- No Cloudflare resources/deployment, production migration/runtime, Telegram/session/secrets/Ubuntu change, API/SQL freeze or main merge was performed.
