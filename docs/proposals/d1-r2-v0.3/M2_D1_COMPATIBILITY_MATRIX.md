# M2 — D1 SQL Compatibility Matrix

- **Agent:** AGENT-02
- **Branch:** `agent/m2-d1-3m-foundation-validation`
- **Base:** `beaf8946041aaa2406d5e52f5651cc25c660148c`
- **Scope:** audit of the accepted M1 SQL (`docs/proposals/d1-r2-v0.3/d1/0002_catalog_schema_v0.3.sql`) against Cloudflare D1 SQL behavior.
- **Evidence boundary:** this matrix is a static audit plus SQLite prototype evidence. Remote D1 execution is **BLOCKED** in this environment (no Cloudflare credentials, no `wrangler`). Nothing here is a D1 PASS.

## 1. D1 characteristics that change the M1 SQL

| # | Characteristic | Effect on M1 SQL | Action in the D1 migration |
|---|---|---|---|
| 1 | D1 always enforces foreign keys | `PRAGMA foreign_keys = ON` is unnecessary/unsupported in a migration | removed from `migrations/d1/0001_catalog_m1.sql` |
| 2 | One statement per D1 API call; `wrangler d1 migrations apply` splits statements | The M1 file is one large script | kept as one versioned migration file; applied by wrangler, not by a single API call |
| 3 | No interactive transactions (D1 uses implicit transactions / `batch()`) | The M1 trigger-based invariants do not rely on app transactions | documented; batch semantics still to verify |
| 4 | No user-defined functions | M1 SQL uses only built-ins (`typeof`, `GLOB`, `replace`, `length`, `substr`, `instr`, `rtrim`, `MAX`) | none needed |
| 5 | No `ATTACH` / `load_extension` | not used | none |
| 6 | `dbstat` is a local SQLite extension | Used only by the local benchmark script | local-only metric, never claimed for D1 |

## 2. Object-by-object matrix

Legend: **DOC** = documented/standard SQLite behavior D1 inherits; **VERIFY** = must be executed on D1 before claiming support; **BLOCKED** = cannot be tested in this environment.

| Object / feature | Count in M1 SQL | D1 status | Verification |
|---|---:|---|---|
| `CREATE TABLE` with `CHECK`, `UNIQUE`, `REFERENCES` | 23 tables | DOC (SQLite core) | VERIFY on D1 |
| Composite foreign keys (`(blob_id, sha256, size_bytes)`, `(version_id, sha256)`, EPLAN tuple) | 5 | DOC | VERIFY enforcement + NULL semantics |
| `typeof(x)='integer'` CHECKs | 4 | DOC (built-in function) | VERIFY |
| String CHECKs using `GLOB`, `replace`, `length`, `substr`, `instr`, `rtrim`, `||` | many | DOC | VERIFY |
| `INTEGER PRIMARY KEY` rowid alias (`event_seq`) | 1 | DOC | VERIFY trigger interaction |
| `INSERT OR IGNORE` seed (`catalog_sync_state`) | 1 | DOC | VERIFY |
| Partial unique indexes (`WHERE ...`) | 4 | DOC (SQLite supports) | VERIFY on D1 |
| Ordinary indexes | 63 | DOC | VERIFY creation time |
| Views referencing other views (`v_catalog_searchable` → `v_publication_proof_status`, `v_validation_visible`) | 9 views | DOC | VERIFY query plans |
| `BEFORE`/`AFTER` triggers with `RAISE(ABORT)` | ~25 | DOC (SQLite triggers) | VERIFY trigger support and error propagation |
| `BEFORE UPDATE OF <column>` triggers | several | DOC | VERIFY |
| FTS5 virtual table (benchmark only, migration 0003) | 1 | Documented D1 FTS5 support | VERIFY tokenizer + query |
| Multi-statement migration | 1 file | Supported by `wrangler d1 migrations` | VERIFY apply |

## 3. D1 conformance test plan (to run when authorized)

1. Create the single disposable database `oumijia-edz-m2-validation-20261212` **only** within current plan/quota.
2. `wrangler d1 migrations apply` from `migrations/d1/`.
3. Low-volume checks mapped to the M1 regression cases:
   - R1: fractional `client_versions` component rejected; boundaries accepted.
   - R2: delta retirement requires independent cohort coverage.
   - R3: DRAFT matrix never authorizes (fixtures are Python-side; D1 stores no matrix).
   - R4: cohort/snapshot immutability triggers.
   - R5: oversized component parser (Python-side).
   - R7: delta schema cohort FK.
   - R8: numeric cohort range trigger.
4. FTS5 availability and a representative MATCH query.
5. `EXPLAIN QUERY PLAN` for the main catalog views.
6. `batch()` rollback behavior.
7. Record redacted logs and delete only that exact database afterwards.

## 4. Local results in this environment

- Local SQLite prototype suite: see the M2 validation report.
- Local D1/Workers emulator: **NOT RUN** (`wrangler` not installed; installing it is a local dev-tool step that was not part of the authorized scope and no Cloudflare account is available).
- Remote D1: **BLOCKED** (no Cloudflare credentials or account access in this environment).
