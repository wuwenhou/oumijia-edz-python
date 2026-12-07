"""Synthetic 52,248-candidate cleanup benchmark. No production data or Telegram."""
import argparse
import json
import sqlite3
import time
from contextlib import contextmanager
from types import SimpleNamespace

from .cleanup_indexes_v19 import install
from .cleanup_v2 import CleanupCursor


class Fixture:
    def __init__(self,count):
        self.conn=sqlite3.connect(":memory:",isolation_level=None)
        self.conn.row_factory=sqlite3.Row
        self.conn.executescript("""
            CREATE TABLE outputs(id INTEGER PRIMARY KEY,path TEXT NOT NULL,part_key TEXT);
            CREATE TABLE jobs(id INTEGER PRIMARY KEY,stage TEXT,state TEXT,path TEXT);
            CREATE INDEX jobs_queue ON jobs(stage,state,id);
            CREATE TABLE publish(part_key TEXT PRIMARY KEY,destination_id INTEGER,output_id INTEGER,state TEXT);
            CREATE TABLE cleanup_journal(path TEXT PRIMARY KEY,state TEXT);
        """)
        self.conn.executemany("INSERT INTO outputs VALUES(?,?,?)",
            ((i,f"/fixture/work/{i:07d}.edz",str(i)) for i in range(1,count+1)))
        self.conn.executemany("INSERT INTO jobs VALUES(?,'download','done',?)",
            ((i,f"/fixture/incoming/{i:07d}.7z") for i in range(1,275)))
        self.conn.executemany("INSERT INTO publish VALUES(?,1,?,?)",
            ((str(i),i,"ambiguous" if i%1000==0 else "posted") for i in range(1,count+1)))

    @contextmanager
    def tx(self):
        self.conn.execute("BEGIN IMMEDIATE")
        try:
            yield
            self.conn.execute("COMMIT")
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise


QUERIES=(
    ("output_path","SELECT * FROM outputs WHERE path=?"),
    ("download_path","SELECT * FROM jobs WHERE stage='download' AND path=?"),
    ("pending_publish","SELECT output_id FROM publish WHERE destination_id=? AND state<>'posted' ORDER BY output_id"),
)


def measure(db,count,repeats=200):
    params={
        "output_path":[(f"/fixture/work/{(i*7919)%count+1:07d}.edz",) for i in range(repeats)],
        "download_path":[(f"/fixture/incoming/{i%274+1:07d}.7z",) for i in range(repeats)],
        "pending_publish":[(1,)]*repeats,
    }
    results={}
    for name,sql in QUERIES:
        plan=[r[3] for r in db.conn.execute("EXPLAIN QUERY PLAN "+sql,params[name][0])]
        start=time.perf_counter()
        rows=[tuple(tuple(row) for row in db.conn.execute(sql,args)) for args in params[name]]
        elapsed=time.perf_counter()-start
        results[name]=(rows,{"seconds":round(elapsed,6),"plan":plan})
    return results


def run(count):
    db=Fixture(count)
    try:
        before=measure(db,count)
        version=db.conn.execute("PRAGMA user_version").fetchone()[0]
        result=install(db,".",reserve_bytes=0,free_bytes=1024**3)
        assert result=={"state":"ready","created":3}
        assert db.conn.execute("PRAGMA user_version").fetchone()[0]==version
        after=measure(db,count)
        for name,_ in QUERIES:
            assert before[name][0]==after[name][0],name
        assert "cleanup_v19_outputs_path" in " ".join(after["output_path"][1]["plan"])
        assert "cleanup_v19_jobs_stage_path" in " ".join(after["download_path"][1]["plan"])
        assert "cleanup_v19_pending_publish" in " ".join(after["pending_publish"][1]["plan"])
        old=db.conn.execute("""SELECT candidate.path FROM (
            SELECT path FROM outputs UNION SELECT path FROM jobs WHERE stage='download' AND state='done'
            ) AS candidate WHERE candidate.path IS NOT NULL AND NOT EXISTS(
            SELECT 1 FROM cleanup_journal c WHERE c.path=candidate.path AND c.state IN ('cleaned','held')
            ) ORDER BY candidate.path""").fetchall()
        cursor=CleanupCursor()
        source,batch=cursor.batch(db,64)
        assert source=="outputs" and len(batch)==64
        for row in batch:
            cursor.advance(source,row["id"])
        source,downloads=cursor.batch(db,64)
        assert source=="downloads" and len(downloads)==64
        source,next_batch=cursor.batch(db,64)
        assert source=="outputs" and next_batch[0]["id"]==65
        print(json.dumps({"mode":"synthetic_in_memory_sqlite_no_file_deletion",
            "outputs":count,"legacy_candidates_materialized":len(old),
            "bounded_rows_per_batch":64,"results_equivalent":True,
            "queries":{name:{"before":before[name][1],"after":after[name][1]} for name,_ in QUERIES}},indent=2))
    finally:
        db.conn.close()


if __name__=="__main__":
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--outputs",type=int,default=52248)
    args=p.parse_args()
    if not 1000<=args.outputs<=200000:
        p.error("outputs must be between 1000 and 200000")
    run(args.outputs)
