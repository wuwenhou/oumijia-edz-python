"""Runtime admission SQL for volume-group reservation (Phase 2).

`GROUP_RESERVED_SQL` is the exact predicate the runtime admission must use in
`DownloadManager.claim()` instead of reserving the full declared size of every
queued/held member. It follows docs/operations/DISK_ADMISSION_INVARIANTS.md:

    reserve(G) = SUM over runnable members of max(0, size_bytes - durable_bytes)

- `held` members reserve nothing more (their partial bytes are already used);
- `active` members are covered by download_state.reserved_bytes;
- `queued` members reserve only their remaining bytes.
"""
from __future__ import annotations

GROUP_RESERVED_SQL = """SELECT COALESCE(SUM(MAX(0, f.size_bytes - COALESCE(ds.durable_bytes,0))),0)
    FROM volume_plan_members m JOIN volume_plan v USING(chat_id,group_name)
    JOIN jobs j ON j.id=m.job_id JOIN source_files f ON f.chat_id=j.chat_id AND f.message_id=j.message_id
    LEFT JOIN download_state ds ON ds.job_id=j.id
    WHERE v.admitted=1 AND j.state='queued'"""


def group_reserved(db) -> int:
    """`db` is a StateV2-like object exposing ``conn``."""
    return db.conn.execute(GROUP_RESERVED_SQL).fetchone()[0]
