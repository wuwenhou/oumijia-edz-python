# M2 — Validation Report (D1 conformance + 3M catalogue foundation)

- **Agent:** AGENT-02 (Backend)
- **Repository:** `wuwenhou/oumijia-edz-python`
- **Branch:** `agent/m2-d1-3m-foundation-validation`
- **Base:** `beaf8946041aaa2406d5e52f5651cc25c660148c` (accepted M1 final)
- **Correction run:** final consolidated M2 correction commit (same branch, no new phase).
- **Milestone:** M2 (single consolidated milestone)

## 1. Environment

| Item | Value |
|---|---|
| Host | Ubuntu 24.04.5, kernel 6.8.0-151-generic, 4 vCPU, 7.7 GiB RAM, 231 GiB ext4 (LVM) |
| Runtime container | `oumijia/edz-production-v2:rc27-fixes-20261210`, Python 3.12, SQLite 3.40.1 |
| D1 local emulator | Wrangler 4.173.1 / Miniflare on Windows (node v22.23.5), **local only** |
| Remote D1 | BLOCKED: no Cloudflare credentials or account access in this environment |

## 2. Evidence boundary and layer verdicts

| Layer | Verdict |
|---|---|
| SQLite prototype (3M benchmark, schema, triggers, tests) | PASS with documented limits |
| Wrangler/Miniflare **local D1 emulator** | PASS for the checked statements (not remote D1) |
| Cloudflare D1 (remote) | BLOCKED / NOT PROVEN: no credentials; disposable database not created |
| 3M load on remote D1 | NOT PROVEN (also 6.56 GiB exceeds free-plan storage; needs owner quota approval) |

No SQLite or emulator result is labelled as a remote D1 PASS.

## 3. M1 R1–R8 mapping

| Case | Meaning | SQLite prototype | Local D1 emulator | Remote D1 |
|---|---|---|---|---|
| R1 | integer component semantics | PASS (T43) | PASS: fractional rejected by CHECK; max boundary accepted | NOT RUN |
| R2 | delta retirement coverage | PASS (T48) | NOT RUN (needs full fixture chain) | NOT RUN |
| R3 | DRAFT matrix fails closed | PASS (MatrixTests) | NOT RUN (matrix is not stored in D1) | NOT RUN |
| R4 | immutable cohort/snapshot rules | PASS (T35, T47) | NOT RUN | NOT RUN |
| R5 | oversized component parser | PASS (FixtureTests) | NOT RUN (Python-only) | NOT RUN |
| R7 | delta schema cohort FK | PASS (T48) | PASS: FK list contains `catalog_schema_cohorts` | NOT RUN |
| R8 | numeric cohort range trigger | PASS (T47) | PASS: reversed range rejected, valid range accepted | NOT RUN |
| FTS5 | availability + representative query | PASS locally | PASS: FTS5 create + MATCH on local D1 emulator | NOT RUN |

## 4. Local 3M benchmark (SQLite prototype)

Profile `tools/catalog_benchmark/profile_m2.json`, seed 20261212, full profile loaded.

| Metric | Value |
|---|---|
| Row counts | manufacturers 2,000; products 2,500,000; artifacts 3,000,000; publications 3,000,000; blobs 3,000,000; versions 3,000,000; links 4,500,000; FTS 3,000,000 |
| DB file | 7,041,478,656 B (6.56 GiB) at first benchmark; 7,292,731,392 B after the trigram FTS index (benchmark-only); page_size 4096 |
| WAL | 0 bytes after checkpoint |
| Load + FTS wall time | 2,591.3 s (~43.2 min), batch 50,000, WAL, `synchronous=OFF` for bulk load only |
| Peak RAM / CPU | **NOT MEASURED** for the detached load (no sampler attached); wall time only |
| Durability of the bulk load | Synthetic rebuildable-data mode; **not** a production durability proof |

## 5. Query latency (SQLite prototype)

Corrected run (`m2_sqlite_result_correction.json`). **The Phase-1.9 Q2b numbers are invalidated** (the upper bound was not the prefix successor). 15 samples each.

| Query | p50 ms | p95 ms | p99 ms | Plan |
|---|---:|---:|---:|---|
| Q1 exact part key | 0.062 | 1.335 | 1.335 | SEARCH products by unique part-key index |
| Q2a prefix `LIKE 'x%'` | 0.113 | 0.224 | 0.224 | SCAN (case-insensitive LIKE cannot use the index) |
| **Q2b prefix range (corrected)** | **0.235** | **1.456** | **1.456** | SEARCH `idx_artifacts_filename_key`; assertions: prefix `mit.cp`, exclusive upper `mit.cq`, non-empty, every key starts with the prefix |
| Q3 FTS5 token | 0.222 | 0.312 | 0.312 | FTS5 MATCH |
| Q4 `LIKE '%x%'` full scan | 559.991 | 760.388 | 760.388 | SCAN catalog_artifacts — **not** FTS substring search |
| Q4b trigram FTS >= 3 chars | 0.065 | 0.125 | 0.125 | FTS5 trigram MATCH |
| Q4c trigram 1–2 chars | 0.017 | 0.026 | 0.026 | trigram cannot match < 3 chars (documented) |
| Q5 FTS5 no-diacritic alias | 0.126 | 0.138 | 0.138 | FTS5 MATCH |
| Q6 product → part → artifact | 0.734 | 1.652 | 1.652 | 3 indexed joins |
| Q7 manufacturer filter | 0.406 | 0.930 | 0.930 | SEARCH `idx_products_manufacturer_mpn` |
| Q8 pagination (deep OFFSET) | 56.820 | 110.343 | 110.343 | covering-index SCAN |
| Q9 combined | 104.257 | 427.681 | 427.681 | 4 indexed joins |
| **Concurrency (corrected)** | 786.344 | 940.078 | 974.270 | attempted 40 / completed 40 / failed 0, worker_errors [], 7.918 s, 5.1 qps |

Substring acceleration verdict: **NOT IMPLEMENTED / NOT PROVEN** on the Backend. The measured `LIKE '%x%'` full scan is reported as such; the local trigram FTS result (>= 3 chars) is prototype evidence only, and 1–2 character queries are not supported by trigram.

## 6. Storage and index observations

- Largest objects (first benchmark): `blob_objects` 1.03 GB, `products` 569 MB, `artifact_versions` 425 MB, `catalog_publications` 411 MB, FTS content 409 MB + FTS data 300 MB, `catalog_artifacts` 321 MB.
- Trigram FTS added ~251 MB for 3M filenames.
- Several secondary/auto indexes are 70–315 MB each.
- **Forecast:** 6.56 GiB for the 3M baseline (SQLite). It exceeds the free D1 storage allowance; a 10 GB paid database would leave ~3.4 GiB headroom. This is a forecast, not a D1 measurement. D1 may store pages differently.

## 7. Integrity

After the benchmark closed:

```
PRAGMA integrity_check  -> ok      (1 row, 0 violations)
PRAGMA foreign_key_check -> 0 rows (0 violations)
```

Saved as `tools/catalog_benchmark/results/m2_sqlite_integrity.json`.

## 8. Durability (short, bounded)

| Mode | Rows written | Rows after reopen | Uncommitted rows after reopen | Watermark | Verdict |
|---|---:|---:|---:|---:|---|
| WAL NORMAL | 2,000 | 2,000 | 0 | 2,000 | PASS |
| WAL FULL | 2,000 | 2,000 | 0 | 2,000 | PASS |

Scope: clean close/reopen only. **Not** a power-loss or process-kill recovery test. `synchronous=OFF` remains the synthetic bulk-load mode only. Saved as `m2_sqlite_durability.json`.

## 9. Checkpoint / crash-window test

Simulated the exact window "DB batch committed, JSON checkpoint not yet updated" by rolling the FTS checkpoint back one batch and resuming:

| Attempt | Expected FTS rows | Actual | Missing | Duplicate |
|---|---:|---:|---:|---:|
| First (window was **not** idempotent) | 3,000,000 | 3,050,000 | 0 | **50,000** |
| After fix (explicit FTS rowid + `REPLACE`) | 3,000,000 | 3,000,000 | 0 | 0 |

The checkpoint converges to `fts=3000000` on resume. The generator now uses `INSERT OR IGNORE` for rowid tables and `INSERT OR REPLACE` with explicit rowid for the FTS index.

## 10. Local D1 emulator (Wrangler/Miniflare, LOCAL ONLY)

Migrations applied from `migrations/d1/`: `0001_catalog_m1.sql` (122 commands) and `0002_benchmark_fts5.sql` (2 commands). Evidence `tools/catalog_benchmark/d1_local/d1_local_checks_final.json`.

| Check | Result |
|---|---|
| R7 `foreign_key_list(catalog_delta_batches)` | PASS: contains `catalog_schema_cohorts` |
| R1 fractional component | PASS (rejected): `CHECK constraint failed: typeof(major)='integer' AND major BETWEEN 0 AND 2147483647` |
| R1 boundary 2147483647 | PASS (accepted) |
| R8 reversed cohort range | PASS (rejected): `cohort range must be numerically increasing [min,max)` |
| R8 valid cohort range | PASS (accepted) |
| FTS5 create + MATCH | PASS |
| Multi-statement batch atomicity | PASS: second statement failed (UNIQUE); first statement was rolled back (row count 0) |
| R7 FK enforcement (delta schema cohort) | PASS (rejected): after valid fixtures, `catalog_delta_batches.schema_version=9` (no cohort) failed with `FOREIGN KEY constraint failed: SQLITE_CONSTRAINT (extended: SQLITE_CONSTRAINT_FOREIGNKEY)`; the same insert with `schema_version=3` succeeded |

This is local emulator evidence only. No login, no `--remote`, no Cloudflare resource was used.

## 11. Cross-workstream

AGENT-01 Windows M2 report: https://github.com/wuwenhou/Tool-Oumijia-EPLAN/blob/agent/m2-windows-3m-catalog-validation/docs/research/M2-3M-BENCHMARK-REPORT.md

Only the shared workload seed (20261212) and record counts in `profile_m2.json` are comparable between the two workstreams. Windows FTS, provider or D1 results are not transferred to Backend (and vice versa). Backend's normalized schema (publications/blobs/versions/provenance) is not storage-model-identical to a denormalized Windows `catalog_search` table, so DB sizes and load times are not direct efficiency comparisons.

## 12. Findings and recommendations

1. Indexed exact lookups and FTS token searches are viable at 3M rows.
2. Prefix search must use a range predicate with the correct exclusive successor; `LIKE 'x%'` silently scans.
3. Substring search is a full scan; trigram FTS covers only >= 3 characters. Backend substring acceleration remains NOT PROVEN.
4. Deep OFFSET pagination should become keyset pagination.
5. Full 3M on remote D1 is a quota/cost decision for the owner (6.56 GiB forecast).
6. Local D1 emulator confirms FK/CHECK/trigger/FTS5/batch basics; real D1 semantics remain BLOCKED.

## 13. Reproducibility

Scripts and commands: `tools/catalog_benchmark/README.md`. Raw evidence: `tools/catalog_benchmark/results/*.json` and `d1_local/d1_local_checks_final.json`. The 7.3 GB benchmark database stays on the host at `/home/oumijia/m2/data/catalog.db` (not committed). SHA-256 manifest of changed files is posted in Issue #4.
