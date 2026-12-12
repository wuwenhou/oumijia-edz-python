#!/usr/bin/env python3
"""Short bounded durability check for WAL synchronous=NORMAL and FULL.

This is a clean close/reopen check, NOT a power-loss or process-kill recovery
test. The synchronous=OFF setting used for the 3M bulk load is synthetic
rebuildable-data mode, not production durability proof.

Usage:
  python durability_check.py --schema /src/docs/proposals/d1-r2-v0.3/d1/0002_catalog_schema_v0.3.sql \
      --out /work/data/durability_result.json [--rows 2000]
"""
import argparse
import json
import pathlib
import sqlite3
import tempfile
import time


def run(schema_text, mode, rows):
    with tempfile.TemporaryDirectory() as tmp:
        db_path = pathlib.Path(tmp) / f"dur-{mode}.db"
        db = sqlite3.connect(db_path)
        db.execute("PRAGMA journal_mode=WAL")
        db.execute(f"PRAGMA synchronous={mode}")
        db.executescript(schema_text.replace("PRAGMA foreign_keys = ON;", ""))
        started = time.time()
        for i in range(rows):
            db.execute("""INSERT INTO catalog_sync_events(event_id,entity_type,entity_id,entity_revision,operation,payload_json,schema_version,created_at)
                VALUES(?, 'catalog_artifact', ?, 1, 'UPSERT', '{}', 3, 't')""", (f"ev{i}", f"a{i}"))
        db.commit()
        committed = db.execute("SELECT count(*) FROM catalog_sync_events").fetchone()[0]
        db.execute("""INSERT INTO catalog_sync_events(event_id,entity_type,entity_id,entity_revision,operation,payload_json,schema_version,created_at)
            VALUES('ev-uncommitted','catalog_artifact','aX',1,'UPSERT','{}',3,'t')""")
        db.close()  # implicit rollback of the uncommitted row
        elapsed = time.time() - started
        again = sqlite3.connect(db_path)
        after = again.execute("SELECT count(*) FROM catalog_sync_events").fetchone()[0]
        uncommitted = again.execute("SELECT count(*) FROM catalog_sync_events WHERE event_id='ev-uncommitted'").fetchone()[0]
        watermark = again.execute("SELECT high_watermark_seq FROM catalog_sync_state").fetchone()[0]
        again.close()
        wal = pathlib.Path(str(db_path) + "-wal")
        return {"mode": mode, "rows_written": rows, "committed_before_close": committed,
                "rows_after_reopen": after, "uncommitted_rows_after_reopen": uncommitted,
                "watermark_after_reopen": watermark,
                "wal_bytes_after_reopen": wal.stat().st_size if wal.exists() else 0,
                "seconds": round(elapsed, 3),
                "verdict": "PASS" if after == rows and uncommitted == 0 else "FAIL"}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--schema", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--rows", type=int, default=2000)
    args = ap.parse_args()
    schema_text = pathlib.Path(args.schema).read_text(encoding="utf-8")
    result = {mode: run(schema_text, mode, args.rows) for mode in ("NORMAL", "FULL")}
    result["scope"] = ("Clean close/reopen in WAL mode. NOT a power-loss or process-kill recovery test. "
                       "synchronous=OFF bulk load is synthetic rebuildable-data mode, not production durability proof.")
    pathlib.Path(args.out).write_text(json.dumps(result, indent=1), encoding="utf-8")
    print(json.dumps(result, indent=1))


if __name__ == "__main__":
    main()
