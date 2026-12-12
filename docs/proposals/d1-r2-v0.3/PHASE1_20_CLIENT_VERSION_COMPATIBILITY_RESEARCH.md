# PHASE 1.20 — Client Version Compatibility Research

- **Agent:** AGENT-02 (Backend)
- **Issue:** #3
- **Branch:** `agent/phase1-20-client-version-policy`
- **Base:** `9bbb94342f5e9475ae4cfa558652c10a435c549b` (Phase 1.19)
- **Type:** research and design only. No SQL, DTO, test or client behavior was changed in this phase.
- **Status of the GAP:** still OPEN. This document analyzes it and recommends a policy; it does not decide it.

---

## 1. Current implementation inventory

Search scope: the full repository tree at the branch above (`git grep`-style content search, excluding `.git`), plus the production v2 runtime source (rc27 `1b15b11`) reviewed separately. The Windows Tool repository (`wuwenhou/Tool-Oumijia-EPLAN`) is a separate repository and was not inspected in this phase.

Matches for `minimum_client_version|client_version|CLIENT_VERSION|version_tuple|semver|parse_version`:

| File | Call site | Current behavior |
|---|---|---|
| `docs/proposals/d1-r2-v0.3/d1/0002_catalog_schema_v0.3.sql:428-430` | `catalog_snapshots.minimum_client_version` | `TEXT NOT NULL` with a syntactic CHECK: digits and dots only, digit at both ends, no `..`, exactly three dots |
| `docs/proposals/d1-r2-v0.3/d1/0002_catalog_schema_v0.3.sql:450-452` | `catalog_delta_batches.minimum_client_version` | same CHECK |
| `.../0002_catalog_schema_v0.3.sql:643` | `v_delta_batch_serving` | selects the value; no comparison |
| `.../0002_catalog_schema_v0.3.sql:798` | `trg_delta_retirement_eligible` | requires the covering snapshot's version to be **equal** to the batch version |
| `.../0002_catalog_schema_v0.3.sql:816` | `trg_snapshot_immutable_after_ready` | version is immutable after READY (equality test) |
| `.../0002_catalog_schema_v0.3.sql:857` | `trg_snapshot_retire_requires_replacement` | covering snapshot must have an **equal** version |
| `docs/proposals/d1-r2-v0.3/API_DTO_CONTRACT_v0.3.md:155` | snapshot manifest example | `"minimum_client_version": "0.8.0.8"` |
| `.../API_DTO_CONTRACT_v0.3.md:158` | manifest note | "canonical 4-part string `MAJOR.MINOR.PATCH.BUILD`, compared numerically part by part" |
| `.../API_DTO_CONTRACT_v0.3.md:167` | delta manifest example | same string |
| `docs/proposals/d1-r2-v0.3/D1_TECHNICAL_DESIGN_v0.3.1.md:232-233` | manifest field list | canonical 4-part string, "compared numerically part by part after zero-padding" |
| `.../D1_TECHNICAL_DESIGN_v0.3.1.md:374` | §17.5 retirement rule | equality of minimum client version |
| `tests/test_catalog_contract_v03.py:23` | `version_tuple()` helper | Python-only: splits on `.`, requires 4 parts, converts to int |
| `tests/test_catalog_contract_v03.py:312-319` | T11 | asserts Python ordering `0.10.0.0 > 0.8.0.8` and that the SQL CHECK accepts/rejects values |
| `tests/test_catalog_contract_v03.py:568` | T38 | version immutable after READY |
| `tests/test_catalog_contract_v03.py:772` | T10 | asserts the DTO text contains the example string |

### 1.1 Differences between artifacts

| Artifact | What it does |
|---|---|
| Technical design | Claims numeric part-by-part comparison (and "zero-padding") |
| SQL prototype | Only validates **syntax**; all compatibility checks use **string equality** |
| API proposal | Documents the string and the comparison intent; no executable rule |
| Runtime (rc27) | **No client-version code at all** (`edzbot/` has zero matches) |
| Windows client | Out of this repository; AGENT-01 reported strings such as `0.8.0.8`. Not verified here |

No production code parses or compares client versions. The only executable comparison is the Python test helper.

---

## 2. Existing behavior and identified GAPs

- **GAP-1 (no runtime implementation):** numeric comparison exists only in documentation and a test helper.
- **GAP-2 (equality-only policy):** snapshot retirement and delta retirement require an *equal* version. This is fail-closed but cannot express "the replacement snapshot supports at least the same clients"; it can block retention even when that is provably safe.
- **GAP-3 (non-canonical values accepted):** the SQL CHECK accepts leading zeros (`01.2.3.4`), `1.02.0.0`, and unbounded component sizes. Two textually different strings can denote the same numeric version.
- **GAP-4 (major-version policy undefined):** nothing states whether a `2.x` client may consume a catalog whose minimum is `1.x`.
- **GAP-5 (cross-platform equivalence unproven):** Windows and backend implementations are not tested against each other.
- **GAP-6 (no client-facing error contract):** the DTO has no explicit "client too old" response.

---

## 3. Comparison of compatibility strategies

### Strategy 1 — Exact equality

- Behavior: a client is accepted only if its version equals the minimum exactly.
- Pros: trivial, no ordering bugs, maximally fail-closed.
- Cons: every client release would be rejected until the manifest is regenerated; can never express "newer is fine"; operationally unsustainable for a growing fleet.
- Security: strongest rejection, but encourages operators to lower the minimum to make clients work, which is worse.

### Strategy 2 — Numeric four-component tuple comparison

- Behavior: parse `MAJOR.MINOR.PATCH.BUILD` as four integers; accept when `client >= minimum` (and apply a major rule).
- Pros: expresses older/equal/newer; deterministic; works for any future client without manifest changes.
- Cons: needs strict parsing; SQL has no built-in split-to-tuple; integer overflow bounds; major compatibility still a policy.
- Key hazards:
  - **Lexical comparison is invalid:** `"0.10.0.0" < "0.8.0.8"` lexically, but `10 > 8` numerically. The existing test T11 already demonstrates this.
  - **Leading zeros:** numerically `1.02.0.0 == 1.2.0.0`, but the strings differ. Silent normalization can hide a broken client build; rejecting is safer unless the producer canonicalizes.
  - **Overflow:** SQLite integers are 64-bit; components must be bounded by CHECK, and Python/JS/.NET must agree on the bound.
  - **Malformed input:** must never be treated as "newest"; fail closed.

### Strategy 3 — Explicit supported-version compatibility matrix

- Behavior: a table of supported client ranges/lines; a client is accepted only if it matches an active entry.
- Pros: most precise; expresses major-version breaks, beta lines and forced upgrades; auditable.
- Cons: operational burden, can strand clients if the matrix is stale; still needs a comparison primitive to define ranges.
- Security: can be as strict as needed; the risk is a human error in the matrix rather than a parser bug.

### Recommendation (for owner decision, not approved)

Use **Strategy 2 as the primitive** (strict canonical parse + integer tuple ordering) and **Strategy 3 as the policy layer** for major-version gating. Equality remains only as a conservative fallback in the retirement triggers until the policy is approved and implemented. Do not rely on lexical comparison anywhere.

---

## 4. Decision matrix

Assume the rule "accept if `client >= minimum` AND major policy satisfied" and a proposed canonicality rule (no leading zeros, each component 0..2^31-1).

| Required minimum | Client version | Numeric relation | Expected behavior (recommended) | Compatibility / security note |
|---|---|---|---|---|
| 1.2.0.0 | 1.2.0.0 | equal | ACCEPT | exact minimum |
| 1.2.0.0 | 1.2.0.1 | newer build | ACCEPT | patch-level build, backward compatible |
| 1.2.0.0 | 1.2.1.0 | newer patch | ACCEPT | compatible unless patch breaks DTO (should not) |
| 1.2.0.0 | 1.3.0.0 | newer minor | ACCEPT | additive changes expected |
| 1.2.0.0 | 2.0.0.0 | newer major | **DEPENDS on policy** | numeric says newer; but major may change the catalog schema. Recommended: require an active matrix entry; default REJECT until tested |
| 1.2.0.0 | 1.1.9.9 | older | REJECT | client cannot understand the catalog; must upgrade |
| 1.2.0.0 | 1.02.0.0 | numerically equal, non-canonical | REJECT as malformed (or normalize only if the producer guarantees canonicalization) | ambiguity risk: `1.02` vs `1.2` |
| 1.2.0.0 | malformed (`1.2.0`, `1.x.0.0`, `1..2.0`, empty) | undefined | REJECT (fail closed) with an explicit error | never treat as newest |

Test matrix (proposed): each row above, plus:
- leading-zero canonicalization round-trip;
- maximum component `2147483647` accepted and `2147483648` rejected by bound;
- `0.0.0.0` minimum;
- older major client (`0.9.0.0` vs minimum `1.0.0.0`) rejected;
- SQL vs Python vs Windows parse agreement on the same fixtures.

---

## 5. Policy interaction

| Area | Interaction | Ambiguity |
|---|---|---|
| Full catalog snapshots | Each snapshot carries a minimum version; a client must check it before bootstrap | Which snapshot is "latest compatible" for a given client, and whether the API returns a list |
| Delta batches | Each batch carries its own minimum; a client may be compatible with a delta but not its base snapshot | Should the delta minimum be <= the snapshot minimum or independent? |
| Expired delta cursors | `410 SNAPSHOT_REQUIRED` should point to a snapshot the client can actually use | No field states the client's version; the client must filter |
| Snapshot replacement | Retirement requires an equal version today; with numeric policy, "covering" could mean `new_min <= old_min` | Needs explicit rule and tests |
| Supported-client list | Not defined anywhere in the repository | Source of truth, owner and update process unknown |
| Client upgrades / backward compatibility | No rule for major/minor breaks | Owner decision required |

---

## 6. Risks and migration implications

- Switching the retirement/covering rule from equality to numeric ordering could retire a snapshot while an older client still needs it. It must be gated by the supported-client list and tested before change.
- Canonicalization could reject already-stored values with leading zeros. A scan/migration of existing `minimum_client_version` values is required first; none are known to exist in production because the catalog is not deployed.
- Integer bounds must be identical in SQLite, Python, the Worker and the Windows client; otherwise one platform accepts a value another rejects.
- The Windows implementation must be tested against backend fixtures; Python-only tests are not a release gate (already a known BLOCKED item).
- No migration is performed in this phase.

---

## 7. Questions requiring owner decisions

- **D-20-1:** Major-version policy: same-major only, `>=` with compatibility, or explicit matrix?
- **D-20-2:** Leading zeros: reject as malformed or normalize to canonical form?
- **D-20-3:** Component bound (e.g. 0..2^31-1) and overflow behavior?
- **D-20-4:** Should snapshot/delta retirement use numeric `<=` instead of equality once the policy exists?
- **D-20-5:** Client-facing response for an outdated client (e.g. `426 Upgrade Required` or an existing error code)?
- **D-20-6:** Where is the supported-client list maintained, and who updates it?
- **D-20-7:** Is the minimum version per snapshot/delta or global? (Currently both rows carry a copy.)

---

## 8. Files and code paths inspected

Repository tree at `agent/phase1-20-client-version-policy` (base `9bbb943`), searched with a recursive content grep excluding `.git`:
- `docs/proposals/d1-r2-v0.3/d1/0002_catalog_schema_v0.3.sql`
- `docs/proposals/d1-r2-v0.3/API_DTO_CONTRACT_v0.3.md`
- `docs/proposals/d1-r2-v0.3/D1_TECHNICAL_DESIGN_v0.3.md`
- `docs/proposals/d1-r2-v0.3/D1_TECHNICAL_DESIGN_v0.3.1.md`
- `tests/test_catalog_contract_v03.py`
- whole repository tree for the match count (only the files above matched)

Separately inspected (read-only): production v2 runtime source at rc27 `1b15b116f604977885cbec968de84f1f20be7899` (`edzbot/`, zero matches).

Not inspected: `wuwenhou/Tool-Oumijia-EPLAN` (separate repository; Windows client version handling is AGENT-01's scope).

No file was modified in this phase except the creation of this document.
