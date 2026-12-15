# M2 catalogue benchmark tools

Deterministic synthetic workload for the M2 validation milestone. Shared with the Windows side through `profile_m2.json`.

**Evidence boundary:** SQLite prototype only. It is not Cloudflare D1 evidence. Remote D1 execution is BLOCKED until credentials and an authorized disposable database exist.

## Files

| File | Purpose |
|---|---|
| `profile_m2.json` | deterministic workload profile (seed 20261212, exact row counts, distributions, assumptions) |
| `generate_catalog.py` | resumable generator/loader with JSON checkpoints |
| `benchmark_catalog.py` | storage metrics, query latency percentiles (p50/p95/p99), query plans, bounded concurrency |
| `d1_conformance.py` | conformance runner: SQLite now, D1 via wrangler when authorized |
| `../migrations/d1/0001_catalog_m1.sql` | D1-safe migration of the accepted M1 schema |
| `../migrations/d1/0002_benchmark_fts5.sql` | benchmark-only FTS5 objects (not part of the catalog contract) |

## Local run (inside the EDZ image container)

```bash
docker run --rm --user 1000:1000 -v /home/oumijia/m2:/work -v /home/oumijia/edz-contract-clone:/repo:ro -w /work \
  oumijia/edz-production-v2:rc27-fixes-20261210 \
  python tools/generate_catalog.py --db data/catalog.db --profile tools/profile_m2.json \
    --schema /repo/docs/proposals/d1-r2-v0.3/d1/0002_catalog_schema_v0.3.sql \
    --checkpoint data/catalog.checkpoint.json --batch-size 50000 \
    --fts --fts-migration tools/0003_benchmark_fts5.sql

docker run --rm --user 1000:1000 -v /home/oumijia/m2:/work -w /work \
  oumijia/edz-production-v2:rc27-fixes-20261210 \
  python tools/benchmark_catalog.py --db data/catalog.db --out data/result.json
```

Resume after interruption: rerun the same command; completed batches are skipped from the checkpoint.

## Remote D1 (BLOCKED here)

When authorized, use the single disposable database `oumijia-edz-m2-validation-20261212` with `wrangler d1 migrations apply` and `python d1_conformance.py --target d1-remote`. Never touch an existing database, never upgrade the plan, and delete only that exact temporary database afterwards.
