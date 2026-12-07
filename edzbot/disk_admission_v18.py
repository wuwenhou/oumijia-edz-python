"""Read-only disk reservation telemetry for the V2 runtime."""
import logging
import threading
import time

from .limits_v2 import RESERVE, PROCESS_HEADROOM


def snapshot(db, free_bytes, *, reserve=RESERVE, headroom=PROCESS_HEADROOM):
    def scalar(sql):
        return db.conn.execute(sql).fetchone()[0]
    active=scalar("""SELECT COALESCE(SUM(d.reserved_bytes),0)
        FROM download_state d JOIN jobs j ON j.id=d.job_id WHERE j.state='active'""")
    groups=scalar("""SELECT COALESCE(SUM(f.size_bytes),0)
        FROM volume_plan_members m JOIN volume_plan v USING(chat_id,group_name)
        JOIN jobs j ON j.id=m.job_id JOIN source_files f ON f.chat_id=j.chat_id AND f.message_id=j.message_id
        WHERE v.admitted=1 AND j.state IN ('queued','held')""")
    process=scalar("""SELECT COALESCE(SUM(p.bytes),0)
        FROM process_reservation p JOIN jobs j ON j.id=p.job_id WHERE j.state='active'""")
    download=free_bytes-reserve-active-groups-max(headroom,process)
    processing=free_bytes-reserve-active-groups
    return dict(free_bytes=free_bytes,reserve_bytes=reserve,headroom_bytes=headroom,
                active_download_bytes=active,group_reserved_bytes=groups,
                active_process_bytes=process,download_available_bytes=download,
                processor_available_bytes=processing,
                download_budget_exhausted=download<=0,
                processor_budget_exhausted=processing<headroom)

_LOG=logging.getLogger(__name__)
_LOCK=threading.Lock()
_LAST={}


def note_blocked(stage, available, required):
    """Bound log frequency across short-lived Processor instances."""
    now=time.monotonic()
    with _LOCK:
        if now-_LAST.get(stage,float("-inf"))<60:
            return
        _LAST[stage]=now
    _LOG.warning("DISK_ADMISSION_V18_BLOCKED stage=%s available_bytes=%d required_bytes=%d",
                 stage,available,required)
