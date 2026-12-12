# MILESTONE M1 — Backend Coordinator Review

## Verdict: PARTIALLY ACCEPTED — CHANGES REQUIRED BEFORE M1 CAN BE CLOSED

Agent-02 delivered the planned Backend design/prototype set and the reported SQLite tests pass. Static review found three correctness/policy gaps that must be fixed before the Backend part is accepted as complete. The Windows half of the cross-platform milestone is also still outstanding.

## 1. Commit and scope verification

- Repository: `wuwenhou/oumijia-edz-python`
- Agent branch: `agent/m1-cross-platform-version-compatibility`
- Agent commit: `d749757b4ad014dea52f45f7e26fa29967761639`
- Exact base: `c3fa7e7ccf1257d13bc7306187ea9e63484507da`
- GitHub compare: 1 commit ahead / 0 behind.
- Exactly 10 changed files, matching the handoff.
- Agent reports remote HEAD from `git ls-remote` equals the commit SHA. Coordinator independently verified the GitHub compare and commit, but did not run `git ls-remote`.
- Agent reports 46/46 catalog tests and 12/12 version-policy tests passing. Coordinator reviewed source, SQL, fixtures and tests statically; did not independently run the suite.

## 2. Accepted deliverables

The following are accepted as delivered within Backend prototype scope:

1. Shared fixture exists at `tests/fixtures/catalog_client_version_fixtures.v1.json`; its content matches the owner-specified JSON, including valid/invalid/comparison cases. Agent-reported SHA-256:
   `0b92bf64bba69e6c00c1e4600010981c4d4410fe9cb9dbc86cc044e8848be9da`.
2. `edzbot/version_policy.py` implements strict four-part ASCII parsing, leading-zero rejection, Int32 bounds, tuple comparison and a default-deny matrix helper. It is not wired into the Telegram runtime.
3. The policy manifest is DRAFT, default DENY, with an empty active list.
4. API DTO changes remain proposals only. The proposed header and four HTTP 400 error codes are documented; no Worker or HTTP runtime was created.
5. The SQL and Python tests cover canonical examples, numeric order, delta minimum ordering and common retirement coverage cases.
6. No production runtime, Cloudflare resource, migration or main branch was changed.

## 3. Findings requiring correction

### M1-R1 — P1: SQL registry accepts non-integer numeric components

File: `docs/proposals/d1-r2-v0.3/d1/0002_catalog_schema_v0.3.sql`
Object: `client_versions`

The component columns have INTEGER affinity and range CHECKs, but SQLite INTEGER affinity does not itself prohibit storing a REAL value. The current checks also compare the text version to a concatenation of those component values. Consequently a row equivalent to:

```sql
INSERT INTO client_versions(version, major, minor, patch, build)
VALUES ('1.5.0.0', 1.5, 0, 0, 0);
```

can satisfy the current range and string-rendering checks, even though component `1.5` is not an integer grammar component. A snapshot/delta can then reference that non-canonical registry value because the column CHECK permits digits and dots.

Required:
- Enforce that each component has integer storage/value semantics, for example explicit `typeof(component) = 'integer'` checks (or an equivalent proven SQLite-compatible constraint), in addition to bounds and canonical rendering.
- Add negative tests for REAL/fractional values for each component, and positive boundary tests for 0 and 2147483647.
- Keep D1 compatibility explicitly unverified; SQLite typeof/affinity behavior is not D1 validation evidence.

### M1-R2 — P1: Delta retirement can bypass the delta schema-cohort check after its base snapshot is retired

File: `docs/proposals/d1-r2-v0.3/d1/0002_catalog_schema_v0.3.sql`
Trigger: `trg_delta_retirement_eligible`

The predicate currently accepts retirement when the base snapshot is already RETIRED:

`s.snapshot_state='RETIRED' OR EXISTS(covering READY snapshot matching b.schema_version ...)`

However, the schema does not enforce that a delta batch's `schema_version` equals its base snapshot's schema version. T46 itself demonstrates that a schema-4 delta may be inserted against a schema-3 base snapshot.

Therefore a sequence can occur:
1. create a schema-4 delta based on a schema-3 snapshot;
2. create a schema-3 replacement snapshot that covers and allows retirement of the base snapshot;
3. retire the base snapshot;
4. retire the schema-4 delta through the `s.snapshot_state='RETIRED'` shortcut, despite no schema-4 covering snapshot.

Required:
- Decide and encode the intended relationship between a delta's schema and its base snapshot. If they must match, enforce that on delta insertion and document it in DTO/design; otherwise, the retirement rule must independently prove that a READY replacement covers the delta's schema cohort, minimum and watermark even when the base snapshot is RETIRED.
- Add a regression test that reproduces the sequence above and proves the schema-4 delta cannot be retired without a schema-4 covering snapshot.
- Preserve existing watermark and numeric minimum rules.

### M1-R3 — P1: DRAFT compatibility matrix can still authorize an ACTIVE entry

File: `edzbot/version_policy.py`
Functions: `load_support_matrix`, `client_support`
Tests: `tests/test_version_policy.py`

The repository manifest is currently DRAFT and empty, which is correct. But the helper validates that top-level status is either DRAFT or APPROVED without requiring APPROVED for authorization. `client_support()` ignores the top-level status. The positive synthetic matrix tests use status DRAFT with an ACTIVE entry and return `OK`.

This permits an ACTIVE row in an unapproved DRAFT policy to authorize a client if the manifest is accidentally populated.

Required:
- Authorization must fail closed unless the matrix's top-level status is APPROVED and the matching entry is ACTIVE.
- Change positive synthetic tests to use an APPROVED synthetic matrix.
- Add a test proving that a DRAFT matrix with an otherwise matching ACTIVE entry returns `CLIENT_VERSION_UNSUPPORTED`.
- Keep the repository's production manifest DRAFT with an empty active list.

### M1-R4 — P2: Cohort identity is represented only by schema number

The SQL retirement checks compare `schema_version`, while the policy is described as requiring the same supported-client cohort. The matrix itself has a policy version and may contain supported-client ranges. A schema number alone does not preserve which exact matrix/policy revision applied when an artifact was published if ranges can change later under the same schema.

Required:
- Either define and enforce that the supported-client cohort for a schema identifier is immutable for that schema's lifetime, or introduce an explicit compatibility cohort/policy revision pinned to snapshots and delta batches.
- Document the chosen invariant and add tests/traceability. Do not claim exact matrix-cohort coverage until this is represented or formally made immutable.

### M1-R5 — P2: Very large component parsing does not consistently return COMPONENT_OVERFLOW

File: `edzbot/version_policy.py`
Function: `parse_client_version`

The parser converts a component with `int(part)` before checking the Int32 maximum. In Python versions with the integer-string digit limit, an input component with thousands of digits can raise a raw `ValueError` before the parser emits `ClientVersionError(COMPONENT_OVERFLOW)`.

Required:
- Check component length/value against the ten-digit Int32 maximum before calling `int()`, or otherwise normalize the overflow exception to the stable `COMPONENT_OVERFLOW` code.
- Add an oversized-component regression test.

### M1-R6 — P2: SQL comments still describe pre-M1 equality/GAP behavior

The comments around `trg_snapshot_retire_requires_replacement` and `trg_delta_retirement_eligible` still say equality is required / lower version is an application-level GAP / same minimum version, while the actual predicates now use numeric lower-or-equal coverage.

Required:
- Update these comments and any remaining traceability text so they describe the implemented SQLite prototype accurately and continue to label D1 as unverified.

## 4. Windows half is not yet verified

The Tool repository branch `agent/m1-cross-platform-version-compatibility` could not be resolved by the GitHub compare endpoint at review time (404). No AGENT-01 M1 completion report or matching fixture hash was found in Backend Issue #3.

Therefore:
- AGENT-02 Backend prototype is delivered but requires the corrections above.
- AGENT-01 Windows parser, fixture mirror, unit tests and unassigned catalog-version build metadata have not yet been verified as delivered.
- The combined cross-platform M1 milestone remains OPEN until both repositories pass the same fixture set and Coordinator confirms byte-for-byte fixture identity.

## 5. Evidence boundary and preserved restrictions

The reported 46/46 + 12/12 results are SQLite/Python prototype evidence only. They do not prove Cloudflare D1 behavior. No independent test rerun was performed by Coordinator.

Unchanged BLOCKED items:
- F1 private source DB verifier;
- Cloudflare D1 semantics / disposable D1;
- 3M benchmark;
- snapshot concurrency;
- R2 lifecycle / signed URL;
- Windows Zstandard/.NET provider;
- License Server;
- image-to-source provenance.

No Worker or production runtime integration, Cloudflare resource creation/deployment, production migration, Telegram/session/secret/Ubuntu modification, API/SQL freeze or main merge was performed.
