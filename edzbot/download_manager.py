"""Bounded, resumable download manager. No upload, deletion or Telegram login.

Adapter contract:
  inspect(chat_id, message_id) -> RemoteDocument
  chunks(chat_id, message_id, document_id, offset) -> async iterator of bytes
The adapter MUST validate the document identity when opening a stream and honor
the exact offset. Only one supervisor may own this storage root.
"""
from __future__ import annotations

import asyncio
import hashlib
import os
import re
import shutil
import stat
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from .state_v2 import StateError, StateV2

from .limits_v2 import GIB, MAX_GROUP, RESERVE, PROCESS_HEADROOM
from .disk_admission_v18 import note_blocked
MAX_CHUNK = 4*1024**2
VOLUME = re.compile(r"(.+\.7z)\.(\d{3,})$",re.I)
BRANDS = (
    ("SIEMENS","SIE"),
    ("RITTAL","RIT"),
    ("FESTO","FES"),
    ("MITSUBISHI","MIT"),
    ("CHINT","CHT"),
)


class DownloadHeld(StateError):
    pass


@dataclass(frozen=True)
class RemoteDocument:
    document_id: int
    name: str
    size_bytes: int


def priority(name):
    tokens=re.split(r"[^A-Z0-9]+",name.upper())
    return next((i for i, names in enumerate(BRANDS) if any(n in tokens for n in names)),len(BRANDS))


def _fsync_dir(path):
    fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


class DownloadManager:
    def __init__(self, db: StateV2, adapter, root: Path, *, free_bytes=None,
                 reserve_bytes=RESERVE, clock=time.time):
        self.db,self.adapter,self.root=db,adapter,Path(root)
        self.root.mkdir(parents=True,exist_ok=True,mode=0o700)
        if self.root.is_symlink() or not self.root.is_dir():
            raise ValueError("Unsafe download root")
        self.root=self.root.resolve()
        if reserve_bytes<0:
            raise ValueError("Invalid reserve")
        self.reserve=reserve_bytes
        self.free_bytes=free_bytes or (lambda:shutil.disk_usage(self.root).free)
        self.clock=clock

    def plan_volumes(self, chat_id, group_name, member_count):
        """Authorize staging an observed contiguous group, not extraction.
        Caller must supply trusted membership evidence; Phase 5 checks archive
        integrity and actual final volume. Never infer completeness from max index.
        """
        if not isinstance(member_count,int) or member_count<1:
            raise ValueError("Invalid volume count")
        with self.db.tx():
            scan=self.db.conn.execute("SELECT initial_complete FROM source_scan_status WHERE chat_id=?",(chat_id,)).fetchone()
            if scan is None or not scan[0]:
                raise DownloadHeld("Source initial inventory incomplete")
            rows=[]
            for row in self.db.conn.execute("""SELECT j.id,j.state,f.name,f.size_bytes
                FROM source_files f JOIN jobs j USING(chat_id,message_id)
                WHERE f.chat_id=? AND f.kind='volume' AND j.stage='download'""",(chat_id,)):
                m=VOLUME.fullmatch(row["name"])
                if m and m.group(1).casefold()==group_name.casefold():
                    rows.append((int(m.group(2)),row))
            total=sum(r["size_bytes"] for _,r in rows)
            if sorted(i for i,_ in rows)!=list(range(1,member_count+1)) or total>MAX_GROUP:
                raise DownloadHeld("Missing, duplicate or oversized volume group")
            key=group_name.casefold()
            existing=self.db.conn.execute("SELECT member_count,total_bytes FROM volume_plan WHERE chat_id=? AND group_name=?",(chat_id,key)).fetchone()
            if existing:
                if tuple(existing)!=(member_count,total):
                    raise DownloadHeld("Volume plan changed")
                return
            self.db.conn.execute("INSERT INTO volume_plan(chat_id,group_name,member_count,total_bytes) VALUES(?,?,?,?)",(chat_id,key,member_count,total))
            for idx,row in rows:
                self.db.conn.execute("INSERT INTO volume_plan_members VALUES(?,?,?,?)",(row["id"],chat_id,key,idx))

    def _valid_volume_plan(self, row):
        plan=self.db.conn.execute("""SELECT v.group_name,v.member_count,v.total_bytes
            FROM volume_plan_members m JOIN volume_plan v USING(chat_id,group_name)
            WHERE m.job_id=?""",(row["id"],)).fetchone()
        if plan is None:
            return False
        observed=[]
        for f in self.db.conn.execute("SELECT name,size_bytes FROM source_files WHERE chat_id=? AND kind='volume'",(row["chat_id"],)):
            m=VOLUME.fullmatch(f["name"])
            if m and m.group(1).casefold()==plan["group_name"]:
                observed.append((int(m.group(2)),f["size_bytes"]))
        return (sorted(i for i,_ in observed)==list(range(1,plan["member_count"]+1))
                and sum(s for _,s in observed)==plan["total_bytes"]<=MAX_GROUP)

    def claim(self):
        with self.db.tx():
            if self.db.conn.execute("SELECT paused FROM runtime_control WHERE id=1").fetchone()[0]:
                return None
            now=self.clock()
            cooldown=self.db.conn.execute("SELECT value FROM scanner_control WHERE key='flood_until'").fetchone()
            if cooldown and cooldown[0]>now:
                return None
            if self.db.conn.execute("SELECT count(*) FROM jobs WHERE stage='download' AND state='active'").fetchone()[0]>=3:
                return None
            reserved=self.db.conn.execute("""SELECT COALESCE(SUM(d.reserved_bytes),0) FROM download_state d
                JOIN jobs j ON j.id=d.job_id WHERE j.state='active'""").fetchone()[0]
            # v22: an admitted volume group is paced ONE MEMBER AT A TIME. The
            # active member's `reserved_bytes` already equals
            # max(0, size - durable) and SHRINKS as bytes are written (see
            # _checkpoint), so it is the group's live reservation. Reserving the
            # full remaining bytes of EVERY queued member up front double-counts
            # the same space and overcommits capacity (a 35 GiB group with 33.5
            # GiB free could not start any member). Admission still checks the
            # whole group once; afterwards only the claimed member is reserved.
            group_reserved=0
            process_reserved=self.db.conn.execute("SELECT COALESCE(SUM(p.bytes),0) FROM process_reservation p JOIN jobs j ON j.id=p.job_id WHERE j.state='active'").fetchone()[0]
            available=self.free_bytes()-self.reserve-reserved-group_reserved-max(PROCESS_HEADROOM,process_reserved)
            rows=self.db.conn.execute("""SELECT j.*,f.name,f.kind,f.size_bytes
                FROM jobs j JOIN source_files f USING(chat_id,message_id) JOIN sources s USING(chat_id)
                LEFT JOIN download_state d ON d.job_id=j.id
                WHERE j.stage='download' AND j.state='queued' AND s.enabled=1
                AND COALESCE(d.retry_at,0)<=?""",(now,)).fetchall()
            disk_required=None
            for row in sorted(rows,key=lambda r:(priority(r["name"]),r["size_bytes"],r["id"])):
                if row["size_bytes"]>MAX_GROUP:
                    self.db.conn.execute("UPDATE jobs SET state='held' WHERE id=?",(row["id"],))
                    continue
                if row["kind"]=="volume":
                    if not self._valid_volume_plan(row):
                        continue
                    group=self.db.conn.execute("""SELECT v.* FROM volume_plan_members m
                        JOIN volume_plan v USING(chat_id,group_name) WHERE m.job_id=?""",(row["id"],)).fetchone()
                    if not group["admitted"]:
                        if group["total_bytes"]>available:
                            disk_required=group["total_bytes"] if disk_required is None else min(disk_required,group["total_bytes"])
                            continue
                        self.db.conn.execute("UPDATE volume_plan SET admitted=1 WHERE chat_id=? AND group_name=?",(group["chat_id"],group["group_name"]))
                # For an admitted group the member's own reserved_bytes is the
                # reservation; only require that this single member fits.
                if row["size_bytes"]>available:
                    disk_required=row["size_bytes"] if disk_required is None else min(disk_required,row["size_bytes"])
                    continue
                # Reserve full file size conservatively even if a partial exists.
                token=uuid.uuid4().hex
                self.db.conn.execute("UPDATE jobs SET state='active',token=? WHERE id=?",(token,row["id"]))
                self.db.conn.execute("""INSERT INTO download_state(job_id,reserved_bytes) VALUES(?,?)
                    ON CONFLICT(job_id) DO UPDATE SET reserved_bytes=excluded.reserved_bytes""",(row["id"],row["size_bytes"]))
                return dict(row,token=token,state="active")
            if disk_required is not None:
                note_blocked("download",available,disk_required)
            return None

    def _assert_claim(self, job):
        row=self.db.conn.execute("SELECT 1 FROM jobs WHERE id=? AND token=? AND state='active' AND stage='download'",(job["id"],job["token"])).fetchone()
        if row is None:
            raise StateError("Stale download claim")

    def _checkpoint(self, job, document_id, size, digest, final=False):
        with self.db.tx():
            self._assert_claim(job)
            self.db.conn.execute("""UPDATE download_state SET document_id=?,durable_bytes=?,prefix_sha=?,final_sha=?,reserved_bytes=?
                WHERE job_id=?""",(document_id,size,digest,digest if final else None,max(0,job["size_bytes"]-size),job["id"]))

    def _finish(self,job,path):
        with self.db.tx():
            self._assert_claim(job)
            row=self.db.conn.execute("SELECT final_sha,durable_bytes FROM download_state WHERE job_id=?",(job["id"],)).fetchone()
            if not row["final_sha"] or row["durable_bytes"]!=job["size_bytes"]:
                raise DownloadHeld("No durable verification")
            self.db.conn.execute("UPDATE jobs SET state='done',token=NULL,path=? WHERE id=?",(str(path),job["id"]))
            self.db.conn.execute("UPDATE download_state SET reserved_bytes=0,retry_at=0,reason=NULL WHERE job_id=?",(job["id"],))
            if job["kind"]!="volume":
                self.db.conn.execute("INSERT OR IGNORE INTO jobs(chat_id,message_id,stage) VALUES(?,?,'process')",(job["chat_id"],job["message_id"]))

    def _fail(self, job, exc):
        with self.db.tx():
            self._assert_claim(job)
            previous=self.db.conn.execute("SELECT attempts FROM download_state WHERE job_id=?",(job["id"],)).fetchone()[0]
            seconds=getattr(exc,"seconds",None)
            flood=type(exc).__name__ in ("FloodWaitError","FloodWait","FloodPremiumWaitError") and isinstance(seconds,(int,float))
            count=previous if flood else previous+1
            delay=max(1,seconds) if flood else min(3600,30*2**min(count,7))
            held=isinstance(exc,DownloadHeld) or (not flood and count>=5)
            self.db.conn.execute("UPDATE jobs SET state=?,token=NULL WHERE id=?",("held" if held else "queued",job["id"]))
            reason=type(exc).__name__
            self.db.conn.execute("UPDATE download_state SET attempts=?,retry_at=?,reason=?,reserved_bytes=0 WHERE job_id=?",(count,self.clock()+delay,reason,job["id"]))
            if reason=='FileReferenceExpiredError':
                # Telegram file references expire. A fresh inspect() of the
                # source message yields a new document_id for the SAME bytes.
                # Clear only the stale handle so the retry re-resolves it;
                # durable_bytes/prefix_sha (partial data) are untouched.
                self.db.conn.execute("UPDATE download_state SET document_id=NULL WHERE job_id=?",(job["id"],))
            if flood:
                from .rate_v4 import record_read_flood
                record_read_flood(self.db,self.clock()+delay)

    @staticmethod
    def _open(path, flags):
        fd=os.open(path,flags|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
        if not stat.S_ISREG(os.fstat(fd).st_mode) or os.fstat(fd).st_nlink!=1:
            os.close(fd)
            raise DownloadHeld("Unsafe file type or link")
        return os.fdopen(fd,"r+b")

    async def execute(self, job):
        """Execute one claimed download, never trust uncheckpointed bytes."""
        self._assert_claim(job)
        try:
            remote=await self.adapter.inspect(job["chat_id"],job["message_id"])
            if (remote is None or remote.name!=job["name"] or remote.size_bytes!=job["size_bytes"]
                or not isinstance(remote.document_id,int) or not -(2**63)<=remote.document_id<2**63 or remote.document_id==0):
                raise DownloadHeld("Remote document missing or changed")
            state=self.db.conn.execute("SELECT * FROM download_state WHERE job_id=?",(job["id"],)).fetchone()
            if state["document_id"] is not None and state["document_id"]!=remote.document_id:
                raise DownloadHeld("Remote document identity changed")
            folder=self.root/str(job["id"])
            folder.mkdir(mode=0o700,exist_ok=True)
            if folder.is_symlink() or not folder.is_dir():
                raise DownloadHeld("Unsafe job directory")
            partial=folder/"download.partial"
            final=folder/job["name"]
            if (not job["name"] or job["name"] in (".","..","download.partial")
                or "/" in job["name"] or "\\" in job["name"]):
                raise DownloadHeld("Unsafe filename")
            size=state["durable_bytes"]
            digest=hashlib.sha256()
            if final.exists() or final.is_symlink():
                if not state["final_sha"] or size!=job["size_bytes"] or partial.exists():
                    raise DownloadHeld("Unexpected completed file")
                with self._open(final,os.O_RDWR) as f:
                    for chunk in iter(lambda:f.read(MAX_CHUNK),b""):
                        digest.update(chunk)
                    if f.tell()!=size or digest.hexdigest()!=state["final_sha"]:
                        raise DownloadHeld("Completed file changed")
                self._finish(job,final)
                return True
            with self._open(partial,os.O_RDWR|os.O_CREAT) as f:
                if os.fstat(f.fileno()).st_size<size:
                    raise DownloadHeld("Durable partial bytes missing")
                remaining=size
                while remaining:
                    chunk=f.read(min(MAX_CHUNK,remaining))
                    if not chunk:
                        raise DownloadHeld("Partial truncated")
                    digest.update(chunk)
                    remaining-=len(chunk)
                if size and digest.hexdigest()!=state["prefix_sha"]:
                    raise DownloadHeld("Partial checksum mismatch")
                f.truncate(size)
                f.seek(size)
                f.flush()
                os.fsync(f.fileno())
                _fsync_dir(folder)
                _fsync_dir(self.root)
                self._checkpoint(job,remote.document_id,size,digest.hexdigest())
                if size<job["size_bytes"]:
                    async for chunk in self.adapter.chunks(job["chat_id"],job["message_id"],remote.document_id,size):
                        if not isinstance(chunk,bytes) or not chunk or len(chunk)>MAX_CHUNK or size+len(chunk)>job["size_bytes"]:
                            raise DownloadHeld("Invalid or oversized remote stream")
                        if self.free_bytes()-len(chunk)<self.reserve:
                            raise OSError("Disk reserve reached")
                        f.write(chunk)
                        f.flush()
                        os.fsync(f.fileno())
                        digest.update(chunk)
                        size+=len(chunk)
                        self._checkpoint(job,remote.document_id,size,digest.hexdigest())
                if size!=job["size_bytes"]:
                    raise OSError("Incomplete remote stream")
                self._checkpoint(job,remote.document_id,size,digest.hexdigest(),final=True)
            if final.exists() or final.is_symlink():
                raise DownloadHeld("Unexpected final path")
            os.replace(partial,final)
            _fsync_dir(folder)
            self._finish(job,final)
            return True
        except asyncio.CancelledError:
            # Leave active claim intact until exclusive startup recovery.
            raise
        except Exception as exc:
            self._fail(job,exc)
            return False

    async def run_once(self):
        job=self.claim()
        return None if job is None else await self.execute(job)
