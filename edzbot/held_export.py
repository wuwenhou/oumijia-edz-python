"""Export diagnostic copies of held cases into one SFTP-readable directory.

Never move, delete or modify a pipeline file. Call from an exclusive runtime
maintenance boundary after stopping admission and draining active workers.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import time
import uuid
from pathlib import Path

from .download_manager import GIB, _fsync_dir
from .state_v2 import StateError, StateV2


class ExportDeferred(StateError):
    pass


def _digest(path):
    h=hashlib.sha256()
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as f:
        st=os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1:
            raise ExportDeferred("Unsafe file type")
        for chunk in iter(lambda:f.read(1024*1024),b""):
            h.update(chunk)
        end=os.fstat(f.fileno())
        if _identity(st)!=_identity(end):
            raise ExportDeferred("File changed")
    return h.hexdigest(),st


def _identity(st):
    return (st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns)


def _mkdir(path,root):
    if not path.is_relative_to(root):
        raise ExportDeferred("Outside held root")
    for item in [*reversed(path.parents),path]:
        if item==root or item.is_relative_to(root):
            item.mkdir(mode=0o750,exist_ok=True)
            if item.is_symlink() or not item.is_dir() or item.resolve()!=item:
                raise ExportDeferred("Unsafe export directory")


class HeldExporter:
    def __init__(self,db:StateV2,incoming,work,held,*,reserve_bytes=20*GIB,
                 free_bytes=None,clock=time.time,quota_bytes=None):
        self.db=db
        roots=[]
        for raw in (incoming,work,held):
            raw=Path(raw)
            if raw.is_symlink() or not raw.is_dir():
                raise ValueError("Unsafe storage root")
            roots.append(raw.resolve(strict=True))
        if any(a.is_relative_to(b) for i,a in enumerate(roots) for j,b in enumerate(roots) if i!=j):
            raise ValueError("Storage roots must be separate")
        if reserve_bytes<0:
            raise ValueError("Invalid reserve")
        self.incoming,self.work,self.held=roots
        self.reserve=reserve_bytes
        self.free_bytes=free_bytes or (lambda:shutil.disk_usage(self.held).free)
        self.clock=clock
        self.quota=quota_bytes
        if self.quota is not None and self.quota<0:
            raise ValueError("Invalid Held quota")
        self.allocated=None

    def _quiescent(self):
        if not self.db.conn.execute("SELECT paused FROM runtime_control WHERE id=1").fetchone()[0]:
            raise ExportDeferred("Pause admission first")
        for query in ("SELECT 1 FROM jobs WHERE state='active'",
                      "SELECT 1 FROM publish_attempts WHERE stage IN ('preparing','sending')",
                      "SELECT 1 FROM update_requests WHERE state IN ('preparing','sending')"):
            if self.db.conn.execute(query).fetchone():
                raise ExportDeferred("Wait for active worker to finish")

    def _cases(self):
        return self.db.conn.execute("""SELECT chat_id,message_id FROM jobs WHERE state='held'
            UNION SELECT j.chat_id,j.message_id FROM process_members m JOIN jobs j ON j.id=m.job_id WHERE m.state='held'
            UNION SELECT o.chat_id,o.message_id FROM publish p JOIN outputs o ON o.id=p.output_id WHERE p.state='ambiguous'
            UNION SELECT chat_id,message_id FROM update_requests WHERE state IN ('held','ambiguous')
            ORDER BY chat_id,message_id""").fetchall()

    def _group_reserve(self):
        return self.db.conn.execute("""SELECT COALESCE(SUM(f.size_bytes),0)
            FROM volume_plan_members m JOIN volume_plan v USING(chat_id,group_name)
            JOIN jobs j ON j.id=m.job_id JOIN source_files f ON f.chat_id=j.chat_id AND f.message_id=j.message_id
            WHERE v.admitted=1 AND j.state IN ('queued','held')""").fetchone()[0]

    def _files(self,base):
        if not base.exists():
            return
        if base.is_symlink() or base.resolve()!=base or not base.is_dir():
            raise ExportDeferred("Unsafe job folder")
        def error(exc):
            raise exc
        for current,dirs,names in os.walk(base,followlinks=False,onerror=error):
            p=Path(current)
            dirs[:]=[d for d in dirs if not (p/d).is_symlink() and not (p/d).is_mount()]
            for name in sorted(names):
                path=p/name
                st=path.lstat()
                if stat.S_ISREG(st.st_mode) and st.st_nlink==1:
                    yield path

    def _copy(self,source,case,bucket,job_id,base):
        sha,st=_digest(source)
        relative=source.relative_to(base)
        dest=case/bucket/str(job_id)/relative.parent/sha/relative.name
        _mkdir(dest.parent,self.held)
        if dest.exists() or dest.is_symlink():
            existing,_=_digest(dest)
            if existing!=sha:
                raise ExportDeferred("Existing diagnostic copy mismatch")
            return str(dest.relative_to(case)),sha,st.st_size
        if self.quota is not None:
            # Conservative reservation, including filesystem rounding and metadata.
            from .held_policy_v20 import allocated_bytes
            if self.allocated is None:
                self.allocated=allocated_bytes(self.held)
            charge=((st.st_size+4095)//4096)*4096+65536
            if self.allocated+charge>self.quota:
                raise ExportDeferred("Held quota: copy deferred")
        group_reserved=self._group_reserve()
        if self.free_bytes()-self.reserve-group_reserved<st.st_size:
            raise ExportDeferred("Disk reserve: copy deferred")
        temp=dest.parent/(".copy-"+uuid.uuid4().hex)
        h=hashlib.sha256()
        try:
            fd=os.open(source,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
            with os.fdopen(fd,"rb") as src,temp.open("xb") as out:
                if _identity(os.fstat(src.fileno()))!=_identity(st):
                    raise ExportDeferred("Source changed before copy")
                for chunk in iter(lambda:src.read(1024*1024),b""):
                    if self.free_bytes()-self.reserve-group_reserved<len(chunk):
                        raise ExportDeferred("Disk reserve reached")
                    out.write(chunk)
                    h.update(chunk)
                out.flush()
                os.fsync(out.fileno())
                if _identity(os.fstat(src.fileno()))!=_identity(st) or h.hexdigest()!=sha:
                    raise ExportDeferred("Source changed during copy")
            if dest.exists() or dest.is_symlink():
                raise ExportDeferred("Export path conflict")
            os.replace(temp,dest)
            _fsync_dir(dest.parent)
            if self.quota is not None:
                self.allocated+=charge
        finally:
            if temp.exists():
                temp.unlink()
        return str(dest.relative_to(case)),sha,st.st_size

    def _case(self,chat,mid):
        case=self.held/f"source_{abs(chat)}_msg_{mid}"
        _mkdir(case,self.held)
        f=self.db.conn.execute("SELECT name,kind,size_bytes FROM source_files WHERE chat_id=? AND message_id=?",(chat,mid)).fetchone()
        jobs=self.db.conn.execute("""SELECT j.id,j.stage,j.state,d.reason FROM jobs j
            LEFT JOIN download_state d ON d.job_id=j.id WHERE j.chat_id=? AND j.message_id=?""",(chat,mid)).fetchall()
        result={"chat_id":chat,"message_id":mid,"source":dict(f) if f else None,
                "jobs":[dict(j) for j in jobs],"exported_at":self.clock(),"files":[],"deferred":[]}
        result["processing_errors"]=[dict(r) for r in self.db.conn.execute("""SELECT m.ordinal,m.name,m.reason
            FROM process_members m JOIN jobs j ON j.id=m.job_id WHERE j.chat_id=? AND j.message_id=? AND m.state='held'""",(chat,mid))]
        result["publication_errors"]=[dict(r) for r in self.db.conn.execute("""SELECT p.part_key,a.stage,a.reason
            FROM publish p JOIN outputs o ON o.id=p.output_id LEFT JOIN publish_attempts a ON a.token=p.token
            WHERE o.chat_id=? AND o.message_id=? AND p.state='ambiguous'""",(chat,mid))]
        result["update_errors"]=[dict(r) for r in self.db.conn.execute("""SELECT part_key,state,reason FROM update_requests
            WHERE chat_id=? AND message_id=? AND state IN ('held','ambiguous')""",(chat,mid))]
        # Include all locally known volumes belonging to the affected group.
        related=self.db.conn.execute("""SELECT DISTINCT j.id,j.stage,j.state,d.reason
            FROM jobs original JOIN volume_plan_members first ON first.job_id=original.id
            JOIN volume_plan_members m ON m.chat_id=first.chat_id AND m.group_name=first.group_name
            JOIN jobs j ON j.id=m.job_id LEFT JOIN download_state d ON d.job_id=j.id
            WHERE original.chat_id=? AND original.message_id=? AND original.stage='download'""",(chat,mid)).fetchall()
        export_jobs={j["id"]:j for j in [*jobs,*related]}
        result["related_volume_jobs"]=[dict(j) for j in related]
        for job in export_jobs.values():
            root=self.incoming if job["stage"]=="download" else self.work
            base=root/str(job["id"])
            bucket="downloads" if job["stage"]=="download" else "work"
            try:
                for source in self._files(base):
                    try:
                        name,sha,size=self._copy(source,case,bucket,job["id"],base)
                        result["files"].append({"path":name,"sha256":sha,"bytes":size})
                    except (OSError,ExportDeferred) as exc:
                        result["deferred"].append({"path":str(source.relative_to(base)),"reason":str(exc) if isinstance(exc,ExportDeferred) else type(exc).__name__})
            except (OSError,ExportDeferred) as exc:
                result["deferred"].append({"job":job["id"],"reason":type(exc).__name__})
        temp=case/(".manifest-"+uuid.uuid4().hex)
        try:
            with temp.open("x",encoding="utf-8") as out:
                json.dump(result,out,ensure_ascii=False,indent=2)
                out.flush()
                os.fsync(out.fileno())
            os.replace(temp,case/"manifest.json")
            _fsync_dir(case)
        finally:
            if temp.exists():
                temp.unlink()
        return result

    def run_once(self):
        """Exclusive maintenance; no active workers or concurrent cleanup."""
        # The runtime pauses admission and holds its local maintenance lock.
        # Never hold a SQLite write transaction while hashing/copying large files.
        self._quiescent()
        if self.quota is not None:
            from .held_policy_v20 import allocated_bytes
            self.allocated=allocated_bytes(self.held)
            if self.allocated>=self.quota:
                raise ExportDeferred("Held quota already reached; no export")
        rows=self._cases()
        result=[]
        for r in rows:
            self._quiescent()
            result.append(self._case(r[0],r[1]))
        return result
