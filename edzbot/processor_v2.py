"""Phase 5: bounded batches and durable per-member/Part processing.

Only the future exclusive supervisor may invoke this module. Source files
and committed EDZ outputs are never deleted here. Paths are private to EDZ.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import sqlite3
import subprocess
import time
import uuid
from pathlib import Path

from .archive import Member, list_members, extract_member, test_archive, sha256_file, safe_member
from .destination_inventory import verified_manifest_keys, validate_keys
from .download_manager import GIB, MAX_GROUP, RESERVE, VOLUME, _fsync_dir
from .state_v2 import StateV2, StateError
from .limits_v2 import PROCESS_HEADROOM
from .disk_admission_v18 import note_blocked
from .filename_inventory_v2 import file_key, has_name


LOG=logging.getLogger(__name__)


class ProcessingHeld(StateError):
    pass


class ProcessingDeferred(ProcessingHeld):
    """Temporary disk admission failure, never a data corruption hold."""


SPACE_REASONS=("ProcessingHeld: Insufficient processing headroom",
               "ProcessingDeferred: Insufficient processing headroom")


DIRECT_BATCH_PARTS=20
DIRECT_BATCH_BYTES=256*1024**2
DIRECT_BATCH_SECONDS=30.0


class ArchiveBackend:
    def __init__(self, sevenzip="7z", splitter="edzsplit"):
        self.sevenzip, self.splitter = sevenzip, splitter

    def members(self, path):
        result=list_members(path,self.sevenzip,max_files=100000,max_bytes=150*GIB)
        return [(m.path,m.size) for m in result.nested_edz]

    def integrity(self,path):
        if not test_archive(path,self.sevenzip):
            raise ProcessingHeld("Archive integrity check failed")

    def extract(self,path,name,size,target):
        extract_member(path,self.sevenzip,Member(name,size),target,max_bytes=size)

    def keys(self,path):
        # Input manifests may have repeated Part packages. Output checks below
        # still require exactly one package, not just one distinct key.
        return verified_manifest_keys(path,self.sevenzip,allow_duplicate_packages=True)

    @staticmethod
    def _checked(command,timeout):
        result=subprocess.run(command,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,timeout=timeout,check=False)
        if result.returncode:
            detail=result.stdout.decode("utf-8",errors="replace")
            # Keep the diagnostic bounded; credentials are never passed to this tool.
            raise ProcessingHeld(f"edzsplit {command[1]} exit={result.returncode}: "+detail[-1000:].strip())
        return result

    def verify(self,path):
        # Match the legacy structural verifier: warnings are not fatal.
        # A nonzero exit (actual archive/manifest error) is still held.
        self._checked([self.splitter,"verify",str(path)],1800)

    def split_one(self,path,key,target):
        target.mkdir(mode=0o700)
        request=target/"part.txt"
        request.write_text(key+"\n",encoding="utf-8")
        out=target/"out"
        self._checked([self.splitter,"split",str(path),"--out",str(out),
                        "--from-file",str(request),"--strict-part","--verify-structural",
                        "--fix-refs","never","--jobs","1"],7200)
        files=list(out.glob("*.edz"))
        if len(files)!=1:
            raise ProcessingHeld("Expected exactly one split output")
        return files[0]


class Processor:
    def __init__(self, db: StateV2, incoming: Path, work: Path, *, backend=None,
                 free_bytes=None, reserve_bytes=RESERVE, budget_bytes=PROCESS_HEADROOM, preserve_archive=False, destination_id=None,
                 direct_drain=False):
        self.db=db
        self.incoming=Path(incoming).resolve(strict=True)
        work=Path(work)
        work.mkdir(parents=True,exist_ok=True,mode=0o700)
        if work.is_symlink() or not work.is_dir():
            raise ValueError("Unsafe work root")
        self.work=work.resolve()
        if budget_bytes<=0 or reserve_bytes<0:
            raise ValueError("Invalid processing budget")
        self.backend=backend or ArchiveBackend()
        self.free_bytes=free_bytes or (lambda:shutil.disk_usage(self.work).free)
        self.reserve,self.budget=reserve_bytes,budget_bytes
        self.preserve_archive,self.destination_id=preserve_archive,destination_id
        self.direct_drain=direct_drain

    def _download_reserved(self):
        # v22: admitted volume groups are paced one member at a time. The active
        # members' reserved_bytes already equal max(0, size-durable) and shrink
        # as bytes are written, so they are the live reservation. Adding the full
        # declared size of every queued/held member double-counts the same space
        # and produces a false "Insufficient processing headroom" that stalls
        # the processor while the disk is actually healthy.
        return self.db.conn.execute("""SELECT COALESCE(SUM(d.reserved_bytes),0)
            FROM download_state d JOIN jobs j ON j.id=d.job_id WHERE j.state='active'""").fetchone()[0]

    def enqueue_groups(self):
        """Only admitted, fully downloaded and unchanged planned groups."""
        with self.db.tx():
            for group in self.db.conn.execute("SELECT * FROM volume_plan WHERE admitted=1").fetchall():
                rows=self._group_rows(group["chat_id"],group["group_name"])
                if not self._group_ok(group,rows):
                    continue
                self.db.conn.execute("INSERT OR IGNORE INTO jobs(chat_id,message_id,stage) VALUES(?,?,'process')",
                                     (group["chat_id"],rows[0]["message_id"]))

    def _group_rows(self,chat,key):
        return self.db.conn.execute("""SELECT m.volume_index,j.id,j.message_id,j.state,j.path,
            f.name,f.size_bytes,d.final_sha FROM volume_plan_members m JOIN jobs j ON j.id=m.job_id
            JOIN source_files f ON f.chat_id=j.chat_id AND f.message_id=j.message_id
            LEFT JOIN download_state d ON d.job_id=j.id
            WHERE m.chat_id=? AND m.group_name=? ORDER BY m.volume_index""",(chat,key)).fetchall()

    def _group_ok(self,group,rows):
        observed=[]
        for f in self.db.conn.execute("SELECT name,size_bytes FROM source_files WHERE chat_id=? AND kind='volume'",(group["chat_id"],)):
            m=VOLUME.fullmatch(f["name"])
            if m and m.group(1).casefold()==group["group_name"]:
                observed.append((int(m.group(2)),f["size_bytes"]))
        return (len(rows)==group["member_count"] and
                sorted(observed)==[(r["volume_index"],r["size_bytes"]) for r in rows] and
                [r["volume_index"] for r in rows]==list(range(1,group["member_count"]+1)) and
                sum(r["size_bytes"] for r in rows)==group["total_bytes"]<=MAX_GROUP and
                all(r["state"]=="done" and r["final_sha"] and r["path"] for r in rows))

    def claim(self):
        self.enqueue_groups()
        with self.db.tx():
            if self.db.conn.execute("SELECT paused FROM runtime_control WHERE id=1").fetchone()[0]:
                return None
            if self.db.conn.execute("SELECT 1 FROM jobs WHERE stage='process' AND state='active'").fetchone():
                return None
            available=self.free_bytes()-self.reserve-self._download_reserved()
            if available<self.budget:
                note_blocked("process",available,self.budget)
                return None
            # Recover only known disk-space holds after the normal admission
            # gate opens. No generic held-job retry, no output/receipt changes.
            self.db.conn.execute("""UPDATE jobs SET state='queued'
                WHERE stage='process' AND state='held'
                AND EXISTS(SELECT 1 FROM sources s WHERE s.chat_id=jobs.chat_id AND s.enabled=1)
                AND EXISTS(SELECT 1 FROM process_members m WHERE m.job_id=jobs.id
                    AND m.state='held' AND m.reason IN (?,?))
                AND NOT EXISTS(SELECT 1 FROM process_members m WHERE m.job_id=jobs.id
                    AND m.state='held' AND (m.reason IS NULL OR m.reason NOT IN (?,?)))
                AND EXISTS(SELECT 1 FROM jobs d JOIN download_state ds ON ds.job_id=d.id
                    JOIN source_files f USING(chat_id,message_id)
                    WHERE d.chat_id=jobs.chat_id AND d.message_id=jobs.message_id
                    AND d.stage='download' AND d.state='done' AND ds.final_sha IS NOT NULL
                    AND ds.durable_bytes=f.size_bytes)
                """,(*SPACE_REASONS,*SPACE_REASONS))
            self.db.conn.execute("""UPDATE process_members SET state='queued'
                WHERE state='held' AND reason IN (?,?)
                AND job_id IN (SELECT id FROM jobs WHERE stage='process' AND state='queued')
                AND NOT EXISTS(SELECT 1 FROM process_members other
                    WHERE other.job_id=process_members.job_id AND other.state='held'
                    AND (other.reason IS NULL OR other.reason NOT IN (?,?)))""",
                (*SPACE_REASONS,*SPACE_REASONS))
            row=self.db.conn.execute("""SELECT j.*,f.kind,f.name FROM jobs j
                JOIN source_files f USING(chat_id,message_id) JOIN sources s USING(chat_id)
                WHERE j.stage='process' AND j.state='queued' AND s.enabled=1
                AND (?=0 OR f.kind='edz' OR NOT EXISTS(
                    SELECT 1 FROM member_parts mp
                    WHERE mp.job_id=j.id AND mp.part_key LIKE '@edz-file:%'
                    AND NOT EXISTS(SELECT 1 FROM receipts r WHERE r.destination_id=? AND r.part_key=mp.part_key)
                ))
                AND (?=0 OR f.kind<>'edz' OR NOT EXISTS(
                    SELECT 1 FROM member_parts mp JOIN outputs o ON o.id=mp.output_id
                    WHERE mp.job_id=j.id
                    AND NOT EXISTS(SELECT 1 FROM jobs d WHERE d.stage='download'
                        AND d.chat_id=j.chat_id AND d.message_id=j.message_id AND d.path=o.path)
                    AND NOT EXISTS(SELECT 1 FROM cleanup_journal c
                        WHERE c.path=o.path AND c.sha256=o.sha256 AND c.state='cleaned')
                ))
                ORDER BY j.id LIMIT 1""",(int(self.preserve_archive),self.destination_id,
                                          int(self.direct_drain))).fetchone()
            if row is None:
                return None
            token=uuid.uuid4().hex
            self.db.conn.execute("UPDATE jobs SET state='active',token=? WHERE id=?",(token,row["id"]))
            self.db.conn.execute("INSERT OR REPLACE INTO process_reservation VALUES(?,?)",(row["id"],self.budget))
            return dict(row,token=token)

    def _assert_claim(self,job):
        if not self.db.conn.execute("SELECT 1 FROM jobs WHERE id=? AND token=? AND stage='process' AND state='active'",(job["id"],job["token"])).fetchone():
            raise StateError("Stale processing claim")

    @staticmethod
    def _regular(path,root):
        p=Path(path)
        if p.is_symlink() or not p.is_file() or not p.resolve().is_relative_to(root):
            raise ProcessingHeld("Unsafe file path")
        return p.resolve()

    def _verified_input(self,row):
        if not row["path"] or not row["final_sha"]:
            raise ProcessingHeld("Download has no durable verification")
        p=self._regular(row["path"],self.incoming)
        if p.stat().st_size!=row["size_bytes"] or sha256_file(p)!=row["final_sha"]:
            raise ProcessingHeld("Downloaded file changed")
        return p

    def _input(self,job,folder):
        row=self.db.conn.execute("""SELECT j.id,j.path,j.state,f.size_bytes,d.final_sha
            FROM jobs j JOIN source_files f USING(chat_id,message_id)
            LEFT JOIN download_state d ON d.job_id=j.id
            WHERE j.chat_id=? AND j.message_id=? AND j.stage='download'""",(job["chat_id"],job["message_id"])).fetchone()
        if row is None or row["state"]!="done":
            raise ProcessingHeld("Input not downloaded")
        if job["kind"]!="volume":
            p=self._verified_input(row)
            return p,row["final_sha"]
        group=self.db.conn.execute("""SELECT v.* FROM volume_plan_members m
            JOIN volume_plan v USING(chat_id,group_name) WHERE m.job_id=?""",(row["id"],)).fetchone()
        if group is None or not group["admitted"]:
            raise ProcessingHeld("Unplanned multipart")
        rows=self._group_rows(group["chat_id"],group["group_name"])
        if not self._group_ok(group,rows) or rows[0]["id"]!=row["id"]:
            raise ProcessingHeld("Incomplete or changed multipart")
        stage=folder/"volumes"
        stage.mkdir(exist_ok=True,mode=0o700)
        if stage.is_symlink():
            raise ProcessingHeld("Unsafe multipart directory")
        first=None
        fingerprints=[]
        for r in rows:
            source=self._verified_input(r)
            # Canonical names ensure 7z sees one consistent, ordered set.
            name="archive.7z."+str(r["volume_index"]).zfill(3)
            target=stage/name
            # incoming and work are distinct bind mounts; hardlinks can fail
            # with EXDEV. Only our private, verified read-only volume aliases
            # are symlinks; archive member links remain forbidden.
            if target.exists() or target.is_symlink():
                if not target.is_symlink() or target.resolve(strict=True)!=source:
                    raise ProcessingHeld("Unexpected staged volume")
            else:
                target.symlink_to(source)
            fingerprints.append((r["volume_index"],r["final_sha"]))
            first=first or target
        _fsync_dir(stage)
        self.backend.integrity(first)
        return first,hashlib.sha256(json.dumps(fingerprints).encode()).hexdigest()

    def _plan(self,job,source,identity):
        existing=self.db.conn.execute("SELECT * FROM process_plan WHERE job_id=?",(job["id"],)).fetchone()
        if existing is not None:
            if existing["input_sha"]!=identity:
                raise ProcessingHeld("Input changed after planning")
            return
        members=[("@direct",source.stat().st_size)] if job["kind"]=="edz" else self.backend.members(source)
        if not members or len(members)>100000:
            raise ProcessingHeld("No EDZ members or member limit exceeded")
        if len({name.casefold() for name,_ in members})!=len(members):
            raise ProcessingHeld("Ambiguous member paths")
        if any(size<=0 or (name!="@direct" and (not safe_member(name) or not name.lower().endswith(".edz"))) for name,size in members):
            raise ProcessingHeld("Invalid member list")
        with self.db.tx():
            self._assert_claim(job)
            self.db.conn.execute("INSERT INTO process_plan VALUES(?,?,?)",(job["id"],identity,len(members)))
            self.db.conn.executemany("INSERT INTO process_members(job_id,ordinal,name,size_bytes) VALUES(?,?,?,?)",
                                     [(job["id"],i,name,size) for i,(name,size) in enumerate(members)])

    def _space(self,needed=0):
        if self.free_bytes()-self.reserve-self._download_reserved()<needed:
            raise ProcessingDeferred("Insufficient processing headroom")

    def _durable_output(self,path,root):
        p=self._regular(path,root)
        with p.open("rb") as f:
            os.fsync(f.fileno())
        _fsync_dir(p.parent)
        return p,sha256_file(p)

    def _register(self,job,member,key,path,sha,generated):
        with self.db.tx():
            self._assert_claim(job)
            self.db._part(key)
            self.db.conn.execute("""INSERT OR IGNORE INTO outputs(part_key,chat_id,message_id,path,sha256)
                VALUES(?,?,?,?,?)""",(key,job["chat_id"],job["message_id"],str(path),sha))
            out=self.db.conn.execute("SELECT id,path,sha256 FROM outputs WHERE chat_id=? AND message_id=? AND part_key=?",
                                     (job["chat_id"],job["message_id"],key)).fetchone()
            if out["path"]==str(path) and out["sha256"]==sha:
                self.db.conn.execute("INSERT OR IGNORE INTO output_validation(output_id,sha256,generated) VALUES(?,?,?)",
                                     (out["id"],sha,int(generated)))
            self.db.conn.execute("INSERT OR IGNORE INTO member_parts VALUES(?,?,?,?)",
                                 (job["id"],member["ordinal"],key,out["id"]))

    def _original_member(self,job,member,source,folder):
        key=file_key(member["name"])
        with self.db.tx():
            self._assert_claim(job)
            registered=self.db.conn.execute("""SELECT o.id,o.path,o.sha256 FROM outputs o
                WHERE o.chat_id=? AND o.message_id=? AND o.part_key=?""",(job["chat_id"],job["message_id"],key)).fetchone()
            if registered:
                if not has_name(self.db,self.destination_id,key):
                    old=Path(registered["path"])
                    if not old.is_file() or old.is_symlink() or not old.resolve().is_relative_to(self.work) or sha256_file(old)!=registered["sha256"]:
                        raise ProcessingHeld("Previously registered original EDZ changed")
                self.db.conn.execute("INSERT OR IGNORE INTO member_parts VALUES(?,?,?,?)",(job["id"],member["ordinal"],key,registered["id"]))
                self.db.conn.execute("UPDATE process_members SET state='done',reason=NULL WHERE job_id=? AND ordinal=?",(job["id"],member["ordinal"]))
                return
            if has_name(self.db,self.destination_id,key):
                self.db.conn.execute("INSERT OR IGNORE INTO archive_member_skips VALUES(?,?,?)",(job["id"],member["ordinal"],key))
                self.db.conn.execute("UPDATE process_members SET state='done',reason=NULL WHERE job_id=? AND ordinal=?",(job["id"],member["ordinal"]))
                LOG.warning("ARCHIVE_SKIP_NAME job=%s member=%s",job["id"],member["ordinal"])
                return
        if member["size_bytes"]>self.budget:
            raise ProcessingHeld("Member exceeds processing budget")
        self._space(member["size_bytes"])
        attempt=folder/("member-"+str(member["ordinal"])+"-"+uuid.uuid4().hex)
        attempt.mkdir(mode=0o700)
        _fsync_dir(folder)
        from .archive import safe_basename
        path=attempt/safe_basename(member["name"])
        self.backend.extract(source,member["name"],member["size_bytes"],path)
        if path.stat().st_size!=member["size_bytes"]:
            raise ProcessingHeld("Extracted member size mismatch")
        path,sha=self._durable_output(path,self.work)
        self._register(job,member,key,path,sha,False)
        with self.db.tx():
            self._assert_claim(job)
            self.db.conn.execute("UPDATE process_members SET state='done',reason=NULL WHERE job_id=? AND ordinal=?",(job["id"],member["ordinal"]))
        LOG.warning("ARCHIVE_ORIGINAL_READY job=%s member=%s bytes=%s",job["id"],member["ordinal"],member["size_bytes"])

    def _member(self,job,member,source,folder):
        if self.preserve_archive and member["name"]!="@direct":
            return self._original_member(job,member,source,folder)
        # New attempt path, never overwrite a previously registered output.
        attempt=folder/("member-"+str(member["ordinal"])+"-"+uuid.uuid4().hex)
        attempt.mkdir(mode=0o700)
        _fsync_dir(folder)
        direct=member["name"]=="@direct"
        if direct:
            edz=source
        else:
            if member["size_bytes"]>self.budget:
                raise ProcessingHeld("Member exceeds processing budget")
            self._space(member["size_bytes"])
            edz=attempt/"input.edz"
            self.backend.extract(source,member["name"],member["size_bytes"],edz)
            if edz.stat().st_size!=member["size_bytes"]:
                raise ProcessingHeld("Extracted member size mismatch")
        packages=validate_keys(self.backend.keys(edz),allow_duplicate_packages=True)
        keys=tuple(dict.fromkeys(packages))
        if len({k.casefold() for k in keys})!=len(keys):
            raise ProcessingHeld("Case-conflicting Part keys require review")
        if len(packages)!=len(keys):
            LOG.warning("PROCESS_DUPLICATE_PACKAGES job=%s member=%s packages=%s unique_parts=%s; splitter applies legacy duplicate resolution",job["id"],member["ordinal"],len(packages),len(keys))
        completed={r[0] for r in self.db.conn.execute("SELECT part_key FROM member_parts WHERE job_id=? AND ordinal=?",(job["id"],member["ordinal"]))}
        if not completed.issubset(keys):
            raise ProcessingHeld("Manifest changed during recovery")
        batch_parts=0
        batch_bytes=0
        started=time.monotonic()
        for i,key in enumerate(keys):
            if key in completed:
                continue
            # A direct EDZ is one member but potentially thousands of Parts.
            # Yield only between durable registrations, never interrupt a splitter.
            if direct and batch_parts and (batch_parts>=DIRECT_BATCH_PARTS
                    or batch_bytes>=DIRECT_BATCH_BYTES
                    or time.monotonic()-started>=DIRECT_BATCH_SECONDS):
                LOG.warning("PROCESS_DIRECT_BATCH_YIELD job=%s parts=%s bytes=%s remaining=%s",
                            job["id"],batch_parts,batch_bytes,len(keys)-len(completed)-batch_parts)
                return False
            self._space()
            output=edz if len(packages)==1 else self.backend.split_one(edz,key,attempt/("split-"+str(i)))
            root=self.incoming if direct and len(packages)==1 else self.work
            output=self._regular(output,root)
            self.backend.verify(output)
            if validate_keys(self.backend.keys(output))!=(key,):
                raise ProcessingHeld("Split output Part mismatch")
            path,sha=self._durable_output(output,root)
            self._register(job,member,key,path,sha,len(packages)>1)
            batch_parts+=1
            batch_bytes+=path.stat().st_size
        with self.db.tx():
            self._assert_claim(job)
            self.db.conn.execute("UPDATE process_members SET state='done',reason=NULL WHERE job_id=? AND ordinal=?",(job["id"],member["ordinal"]))

    def _release(self,job,state):
        with self.db.tx():
            self._assert_claim(job)
            self.db.conn.execute("UPDATE jobs SET state=?,token=NULL WHERE id=?",(state,job["id"]))
            self.db.conn.execute("DELETE FROM process_reservation WHERE job_id=?",(job["id"],))

    def execute(self,job):
        self._assert_claim(job)
        folder=self.work/str(job["id"])
        try:
            folder.mkdir(mode=0o700,exist_ok=True)
            if folder.is_symlink():
                raise ProcessingHeld("Unsafe job directory")
            _fsync_dir(self.work)
            source,identity=self._input(job,folder)
            self._plan(job,source,identity)
            batch=self.db.conn.execute("""SELECT * FROM process_members WHERE job_id=? AND state='queued'
                ORDER BY ordinal LIMIT 20""",(job["id"],)).fetchall()
            for member in batch:
                try:
                    if self._member(job,member,source,folder) is False:
                        break
                except ProcessingDeferred as exc:
                    reason=(type(exc).__name__+": "+str(exc))[:1200]
                    LOG.warning("PROCESS_MEMBER_DEFERRED_SPACE job=%s member=%s reason=%r",
                                job["id"],member["ordinal"],reason)
                    with self.db.tx():
                        self._assert_claim(job)
                        self.db.conn.execute("UPDATE process_members SET state='queued',reason=? WHERE job_id=? AND ordinal=?",
                                             (reason,job["id"],member["ordinal"]))
                    self._release(job,"queued")
                    return "queued"
                except (ValueError, OSError, StateError, subprocess.SubprocessError) as exc:
                    reason=(type(exc).__name__+": "+str(exc))[:1200]
                    LOG.warning("PROCESS_MEMBER_HELD job=%s source=%s message=%s member=%s reason=%r",
                        job["id"],job["chat_id"],job["message_id"],member["ordinal"],reason)
                    with self.db.tx():
                        self._assert_claim(job)
                        self.db.conn.execute("UPDATE process_members SET state='held',reason=? WHERE job_id=? AND ordinal=?",
                                             (reason,job["id"],member["ordinal"]))
            states={r[0] for r in self.db.conn.execute("SELECT state FROM process_members WHERE job_id=?",(job["id"],))}
            state="queued" if "queued" in states else "held" if "held" in states else "done"
            self._release(job,state)
            return state
        except (ValueError,OSError,StateError,subprocess.SubprocessError,sqlite3.Error) as exc:
            LOG.warning("PROCESS_JOB_HELD job=%s source=%s message=%s reason=%r",
                job["id"],job["chat_id"],job["message_id"],(type(exc).__name__+": "+str(exc))[:1200])
            self._release(job,"held")
            return "held"

    def run_once(self):
        job=self.claim()
        return None if job is None else self.execute(job)
