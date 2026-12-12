#!/usr/bin/env python3
"""M2 catalogue benchmark: storage metrics, query latency percentiles, concurrency.

Read-only on the database. SQLite prototype evidence only: it is not Cloudflare
D1 evidence. Rows read/written are only available from the D1 API metadata, so
this script reports query plans and measured latency instead.

Usage:
  python benchmark_catalog.py --db /tmp/m2/catalog.db --out /tmp/m2/result.json \
      --samples 30 --threads 4 --thread-queries 15
"""
import argparse
import json
import math
import os
import random
import sqlite3
import statistics
import threading
import time
from pathlib import Path


def percentile(values, p):
    values = sorted(values)
    if not values:
        return None
    index = max(0, min(len(values) - 1, math.ceil(p / 100 * len(values)) - 1))
    return values[index]


def timed(db, sql, args):
    start = time.perf_counter()
    db.execute(sql, args).fetchall()
    return (time.perf_counter() - start) * 1000.0


def plan(db, sql, args=()):
    return [row[3] for row in db.execute("EXPLAIN QUERY PLAN " + sql, args)]


def prefix_successor(prefix):
    """Exclusive upper bound: increment the last code point that can grow."""
    chars = list(prefix)
    for i in range(len(chars) - 1, -1, -1):
        cp = ord(chars[i])
        if cp < 0x10FFFF:
            chars[i] = chr(cp + 1)
            return "".join(chars[:i + 1])
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--samples", type=int, default=30)
    ap.add_argument("--threads", type=int, default=4)
    ap.add_argument("--thread-queries", type=int, default=15)
    ap.add_argument("--seed", type=int, default=20261212)
    ap.add_argument("--queries", default=None, help="comma-separated query names to run")
    args = ap.parse_args()

    db = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True, timeout=30)
    db.execute("PRAGMA query_only=ON")
    db.execute("PRAGMA busy_timeout=30000")
    rng = random.Random(args.seed)
    result = {"db": args.db, "evidence": "SQLite prototype only (NOT Cloudflare D1)"}

    stat = Path(args.db).stat()
    page_size = db.execute("PRAGMA page_size").fetchone()[0]
    page_count = db.execute("PRAGMA page_count").fetchone()[0]
    freelist = db.execute("PRAGMA freelist_count").fetchone()[0]
    result["storage"] = {
        "file_bytes": stat.st_size,
        "page_size": page_size,
        "page_count": page_count,
        "logical_bytes": page_size * page_count,
        "freelist_pages": freelist,
        "wal_bytes": Path(args.db + "-wal").stat().st_size if Path(args.db + "-wal").exists() else 0,
    }
    result["tables"] = {t: db.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
                       for t in ("manufacturers", "products", "catalog_artifacts", "catalog_publications",
                                 "blob_objects", "artifact_versions", "artifact_product_links")}
    try:
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='catalog_fts'").fetchone():
            result["tables"]["catalog_fts"] = db.execute("SELECT count(*) FROM catalog_fts").fetchone()[0]
    except sqlite3.Error:
        pass
    try:
        result["index_and_table_bytes"] = [
            {"name": r[0], "bytes": r[1]} for r in
            db.execute("SELECT name, sum(pgsize) FROM dbstat GROUP BY name ORDER BY 2 DESC LIMIT 25")]
    except sqlite3.OperationalError:
        result["index_and_table_bytes"] = "dbstat virtual table not available in this SQLite build"

    def any_product():
        return db.execute("SELECT eplan_part_key FROM products ORDER BY rowid LIMIT 1 OFFSET ?",
                          (rng.randrange(2_500_000),)).fetchone()[0]

    def any_artifact():
        return db.execute("SELECT filename_key_v1 FROM catalog_artifacts ORDER BY rowid LIMIT 1 OFFSET ?",
                          (rng.randrange(3_000_000),)).fetchone()[0]

    def any_manufacturer():
        return db.execute("SELECT manufacturer_id FROM manufacturers ORDER BY rowid LIMIT 1 OFFSET ?",
                          (rng.randrange(2000),)).fetchone()[0]

    fts_available = db.execute("SELECT 1 FROM sqlite_master WHERE name='catalog_fts'").fetchone() is not None
    words = ["motor", "sensor", "may", "van", "drive", "cable", "module", "bien"]
    queries = {
        "Q1_exact_part_key": ("SELECT product_id, canonical_name FROM products WHERE eplan_part_key=?",
                              lambda: (any_product(),)),
        "Q2a_prefix_like": ("SELECT catalog_artifact_id FROM catalog_artifacts WHERE filename_key_v1 LIKE ? || '%' LIMIT 30",
                            lambda: (any_artifact()[:3],)),
        "Q2b_prefix_range": ("SELECT catalog_artifact_id, filename_key_v1 FROM catalog_artifacts WHERE filename_key_v1>=? AND filename_key_v1<? LIMIT 30",
                             lambda: (lambda p: (p, prefix_successor(p)))(any_artifact()[:6])),
        "Q4_substring_like_full_scan": ("SELECT catalog_artifact_id FROM catalog_artifacts WHERE filename_key_v1 LIKE '%' || ? || '%' LIMIT 30",
                              lambda: (rng.choice(words),)),
        "Q6_product_part_lookup": ("""SELECT a.catalog_artifact_id FROM products p
            JOIN artifact_product_links l ON l.product_id=p.product_id AND l.relation_type='PRIMARY'
            JOIN catalog_artifacts a ON a.catalog_artifact_id=l.catalog_artifact_id
            WHERE p.eplan_part_key=? LIMIT 30""", lambda: (any_product(),)),
        "Q7_manufacturer_filter": ("SELECT product_id FROM products WHERE manufacturer_id=? LIMIT 30",
                                   lambda: (any_manufacturer(),)),
        "Q8_pagination": ("SELECT catalog_artifact_id FROM catalog_artifacts ORDER BY catalog_artifact_id LIMIT 30 OFFSET ?",
                          lambda: (rng.randrange(0, 2_900_000),)),
        "Q9_combined": ("""SELECT a.catalog_artifact_id, v.version_id FROM products p
            JOIN artifact_product_links l ON l.product_id=p.product_id AND l.relation_type='PRIMARY'
            JOIN catalog_artifacts a ON a.catalog_artifact_id=l.catalog_artifact_id
            JOIN artifact_versions v ON v.catalog_artifact_id=a.catalog_artifact_id
            WHERE p.manufacturer_id=? AND a.filename_key_v1 LIKE ? || '%' LIMIT 30""",
                          lambda: (any_manufacturer(), any_artifact()[:2])),
    }
    if fts_available:
        queries["Q3_fts_token"] = ("SELECT rowid FROM catalog_fts WHERE catalog_fts MATCH ? LIMIT 30",
                                   lambda: (rng.choice(words),))
        queries["Q5_fts_ascii_alias"] = ("SELECT rowid FROM catalog_fts WHERE catalog_fts MATCH ? LIMIT 30",
                                        lambda: ("may",))
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='fts_tri'").fetchone():
        queries["Q4b_trigram_ge3"] = ("SELECT rowid FROM fts_tri WHERE fts_tri MATCH ? LIMIT 30",
                                      lambda: (rng.choice(["motor", "khởi", "động", "cảm"]),))
        queries["Q4c_trigram_short_1_2_chars"] = ("SELECT rowid FROM fts_tri WHERE fts_tri MATCH ? LIMIT 30",
                                                  lambda: (rng.choice(["k", "kh"]),))

    results = {}
    selected = set(args.queries.split(",")) if args.queries else None
    for name, (sql, params) in queries.items():
        if selected is not None and name not in selected:
            continue
        for _ in range(3):
            timed(db, sql, params())
        samples = [timed(db, sql, params()) for _ in range(args.samples)]
        entry = {
            "p50_ms": round(percentile(samples, 50), 3),
            "p95_ms": round(percentile(samples, 95), 3),
            "p99_ms": round(percentile(samples, 99), 3),
            "min_ms": round(min(samples), 3),
            "max_ms": round(max(samples), 3),
            "query_plan": plan(db, sql, params())[:6],
        }
        if name == "Q2b_prefix_range":
            test_args = params()
            prefix = test_args[0]
            rows = db.execute(sql, test_args).fetchall()
            self_ok = bool(rows) and all(row[1].startswith(prefix) for row in rows)
            if not self_ok:
                raise AssertionError(f"prefix query failed for {prefix!r}: rows={len(rows)}")
            entry["assertions"] = {"prefix": prefix, "upper_exclusive": test_args[1],
                                   "non_empty": True, "all_keys_start_with_prefix": True}
        if name == "Q4_substring_like_full_scan":
            entry["note"] = ("Leading-wildcard LIKE full scan. This is NOT FTS substring search; "
                             "Backend substring acceleration is NOT IMPLEMENTED / NOT PROVEN."
                             if "Q4b_trigram" not in queries else "Full-scan baseline for comparison.")
        results[name] = entry
    result["queries"] = results

    # Bounded concurrent readers on separate connections. Parameters are
    # precomputed on the main connection (sqlite3 connections are not
    # shareable across threads).
    prefixes = [any_artifact()[:2] for _ in range(args.threads * args.thread_queries)]
    index = {"next": 0}
    counter = {"done": 0, "latencies": []}
    lock = threading.Lock()

    def worker():
        conn = None
        local = []
        try:
            conn = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True, timeout=30)
            conn.execute("PRAGMA query_only=ON")
            conn.execute("PRAGMA busy_timeout=30000")
            for _ in range(args.thread_queries):
                with lock:
                    prefix = prefixes[index["next"]]
                    index["next"] += 1
                local.append(timed(conn, "SELECT count(*) FROM catalog_artifacts WHERE filename_key_v1 LIKE ? || '%'",
                                   (prefix,)))
        except Exception as exc:  # collected, never hidden
            with lock:
                errors.append(f"{type(exc).__name__}: {exc}")
        finally:
            if conn is not None:
                conn.close()
            with lock:
                counter["done"] += len(local)
                counter["latencies"].extend(local)

    errors = []
    started = time.perf_counter()
    threads = [threading.Thread(target=worker) for _ in range(args.threads)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    elapsed = time.perf_counter() - started
    attempted = args.threads * args.thread_queries
    completed = counter["done"]
    result["concurrency"] = {
        "threads": args.threads,
        "queries_per_thread": args.thread_queries,
        "attempted": attempted,
        "completed": completed,
        "failed": attempted - completed,
        "worker_errors": errors[:10],
        "wall_seconds": round(elapsed, 3),
        "qps": round(completed / elapsed, 1) if elapsed else None,
        "p50_ms": round(percentile(counter["latencies"], 50), 3) if counter["latencies"] else None,
        "p95_ms": round(percentile(counter["latencies"], 95), 3) if counter["latencies"] else None,
        "p99_ms": round(percentile(counter["latencies"], 99), 3) if counter["latencies"] else None,
    }
    assert completed + result["concurrency"]["failed"] == attempted
    db.close()
    Path(args.out).write_text(json.dumps(result, indent=1, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(result, indent=1, ensure_ascii=False))


if __name__ == "__main__":
    main()
