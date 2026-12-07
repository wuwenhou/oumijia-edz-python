"""Optional additive SQLite indexes for cleanup; compatible with RC18 rollback.

Install once under the exclusive runtime owner before starting workers.
No table rewrite, receipt change, expression index or user_version change.
"""
import shutil
from pathlib import Path

INDEXES=(
    ("cleanup_v19_outputs_path","CREATE INDEX IF NOT EXISTS cleanup_v19_outputs_path ON outputs(path)"),
    ("cleanup_v19_jobs_stage_path","CREATE INDEX IF NOT EXISTS cleanup_v19_jobs_stage_path ON jobs(stage,path)"),
    ("cleanup_v19_pending_publish","CREATE INDEX IF NOT EXISTS cleanup_v19_pending_publish ON publish(destination_id,output_id) WHERE state<>'posted'"),
)


def install(db,data,*,reserve_bytes,free_bytes=None):
    existing={r[0] for r in db.conn.execute("SELECT name FROM sqlite_master WHERE type='index'")}
    missing=[(name,sql) for name,sql in INDEXES if name not in existing]
    if not missing:
        return {"state":"ready","created":0}
    free=shutil.disk_usage(Path(data)).free if free_bytes is None else free_bytes
    # Extra margin for temporary index creation and WAL growth; no reserve reduction.
    if free<reserve_bytes+512*1024**2:
        return {"state":"deferred_low_disk","created":0}
    with db.tx():
        for _,sql in missing:
            db.conn.execute(sql)
    return {"state":"ready","created":len(missing)}
