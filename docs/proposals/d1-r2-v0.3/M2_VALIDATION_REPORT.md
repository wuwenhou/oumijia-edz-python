# M2 — Validation Report (D1 conformance + 3M catalogue foundation)

- **Agent:** AGENT-02 (Backend)
- **Repository:** `wuwenhou/oumijia-edz-python`
- **Branch:** `agent/m2-d1-3m-foundation-validation`
- **Base:** `beaf8946041aaa2406d5e52f5651cc25c660148c` (accepted M1 final)
- **Milestone:** M2 (single consolidated milestone)

## 1. Summary

| Work package | Status |
|---|---|
| A1 D1 compatibility matrix | DELIVERED (`M2_D1_COMPATIBILITY_MATRIX.md`) |
| A2 Versioned D1 migrations | DELIVERED (`migrations/d1/0001_catalog_m1.sql`, `0002_benchmark_fts5.sql`); migration validates on SQLite (30 tables, 15 views, 44 triggers, 77 indexes) |
| A3 Local D1/Workers emulator tests | NOT RUN (no `wrangler`; no Cloudflare account) |
| A4 Cloudflare plan/quota check | BLOCKED (no Cloudflare credentials in this environment) |
| A5 Disposable remote D1 `oumijia-edz-m2-validation-20261212` | BLOCKED (not created) |
| A6 Remote D1 conformance (R1–R8, FTS5) | BLOCKED / NOT RUN |
| A7 Worker deployment | NOT DONE (not authorized) |
| B1 Generator + checkpoint | DELIVERED and exercised at full 3M scale |
| B2 Local full 3M benchmark | COMPLETED (SQLite prototype; see §4-6) |
| B3 Remote 3M load | NOT PROVEN (no D1 access; 6.56 GiB exceeds the free-plan storage allowance) |
| B4 Query benchmark set | COMPLETED locally |
| B5 Index strategy comparison | COMPLETED locally (§6) |

## 2. Evidence boundary

| Evidence class | Meaning |
|---|---|
| SQLite prototype | Measured locally with the Python `sqlite3` module inside the EDZ image container |
| Local D1 emulator | NOT RUN in this environment |
| Cloudflare D1 (remote) | BLOCKED: no credentials, no account access; nothing was created |

No SQLite result is labelled as a D1 PASS.

## 3. M1 R1–R8 mapping to D1 evidence

| Case | M1 meaning | SQLite evidence | D1 evidence |
|---|---|---|---|
| R1 | integer component semantics | PASS (T43) | NOT RUN |
| R2 | delta retirement coverage | PASS (T48) | NOT RUN |
| R3 | DRAFT matrix fails closed | PASS (MatrixTests) | NOT RUN (matrix is not stored in D1) |
| R4 | immutable cohort/snapshot rules | PASS (T35, T47) | NOT RUN |
| R5 | oversized component parser | PASS (FixtureTests) | NOT RUN (Python-only) |
| R7 | delta schema cohort FK | PASS (T48) | NOT RUN |
| R8 | numeric cohort range trigger | PASS (T47) | NOT RUN |
| FTS5 | availability + representative queries | PASS locally (FTS5 present, benchmarked) | NOT RUN |

## 4. Local 3M benchmark

Profile `tools/catalog_benchmark/profile_m2.json` (seed 20261212). Full profile loaded, no down-scaling.

| Metric | Value |
|---|---|
| Rows loaded | manufacturers 2,000; products 2,500,000; catalog_artifacts 3,000,000; catalog_publications 3,000,000; blob_objects 3,000,000; artifact_versions 3,000,000; artifact_product_links 4,500,000; catalog_fts 3,000,000 |
| Database file | **7,041,478,656 bytes (6.56 GiB)**; page_size 4096; page_count 1,719,111; freelist 130 pages; WAL 0 after checkpoint |
| Load + FTS build wall time | **2,591.3 s (~43.2 min)** with batch 50,000, WAL, `synchronous=OFF` for the bulk load (durability relaxed only during the synthetic load; documented) |
| Peak RAM | NOT MEASURED for the detached load run (no sampler attached); the load container had no memory limit |
| CPU | NOT MEASURED separately (wall time only); the benchmark container was bounded to the host's 4 vCPU |
| Disk before/after | 29 GiB free before; 22 GiB free after (DB plus temporary WAL) |

## 5. Query latency (SQLite prototype, 15 samples each)

| Query | p50 ms | p95 ms | p99 ms | Plan |
|---|---:|---:|---:|---|
| Q1 exact part key | 0.062 | 1.335 | 1.335 | SEARCH products by unique part key index |
| Q2a prefix `LIKE 'x%'` | 0.113 | 0.224 | 0.224 | **SCAN** catalog_artifacts (case-insensitive LIKE cannot use the index) |
| Q2b prefix range `>= ? AND < ?` | 0.557 | 1.522 | 1.522 | SEARCH idx_artifacts_filename_key |
| Q3 FTS5 token search | 0.103 | 5.601 | 5.601 | FTS5 MATCH |
| Q4 substring `LIKE '%x%'` | **552.464** | 728.531 | 728.531 | **SCAN** catalog_artifacts |
| Q5 FTS5 no-diacritic alias | 0.070 | 0.075 | 0.075 | FTS5 MATCH |
| Q6 product → part → artifact | 0.734 | 1.652 | 1.652 | 3 indexed SEARCH joins |
| Q7 manufacturer filter | 0.406 | 0.930 | 0.930 | SEARCH idx_products_manufacturer_mpn |
| Q8 pagination (deep OFFSET) | 56.820 | 110.343 | 110.343 | SCAN covering index |
| Q9 combined filter+join | 104.257 | 427.681 | 427.681 | 4 indexed joins |
| Concurrency (4 threads × 10 count-scan queries) | 929.245 | 1,149.557 | 1,236.022 | 40 queries, 9.4 s, **4.3 qps** |

## 6. Index/storage observations

- Largest objects: `blob_objects` 1.03 GB, `products` 569 MB, `artifact_versions` 425 MB, `catalog_publications` 411 MB, FTS content 409 MB + FTS data 300 MB, `catalog_artifacts` 321 MB.
- Index overhead is significant: several autoindexes and secondary indexes are each 70–315 MB (e.g. `idx_versions_sha` 251 MB, `idx_products_manufacturer_mpn` 103 MB, `idx_publications_published` 100 MB).
- Prefix search must use a **range predicate**; the `LIKE 'x%'` form silently full-scans.
- Substring search is a full scan (~0.55 s p50 at 3M rows) and will not scale on D1; FTS5 is the supported alternative (token and no-diacritic alias searches are sub-6 ms p95 locally).
- Deep OFFSET pagination costs 57–110 ms; keyset pagination on the opaque artifact id is preferable.
- Concurrent count-scans saturate at ~4.3 qps on this host/disk with 4 readers.
- **Storage forecast:** 6.56 GiB for the 3M baseline on SQLite. D1 free-plan storage is far smaller, so the full 3M profile does **not** fit the free allowance; a 10 GB paid D1 database would leave ~3.4 GiB headroom before index growth. Remote 3M is therefore **NOT PROVEN** and requires owner cost/quota approval. D1 may store pages differently, so this is a forecast, not a D1 measurement.

## 7. Findings and recommendations

1. Indexed exact lookups and token FTS searches are viable at 3M rows.
2. `LIKE` prefix queries must be rewritten as range queries; this is an API/SQL design requirement.
3. Substring search should be served by FTS5, not `LIKE '%x%'`.
4. Deep OFFSET pagination should be replaced by keyset pagination.
5. The 6.56 GiB baseline makes full-3M remote D1 a quota decision for the owner, not a technical default.
6. Concurrency on local SQLite is disk-bound; D1 throughput must be measured separately (BLOCKED).

## 8. Reproducibility

Commands and scripts are in `tools/catalog_benchmark/README.md`; the checkpoint file allows resuming. The raw result JSON is committed at `tools/catalog_benchmark/results/m2_sqlite_result.json`. The benchmark database remains on the host at `/home/oumijia/m2/data/catalog.db` (7.0 GB, not committed). SHA-256 manifest of changed files is posted in Issue #4.
