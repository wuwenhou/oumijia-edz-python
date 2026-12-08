"""Phase 7: conservative, journaled deletion of tracked local artifacts only.

Call under the exclusive runtime owner. No recursive removal, no remote
deletion, no deletion of untracked work. The destination writer interlock
must be maintained by the supervisor.
"""
from __future__ import annotations
import hashlib
import json
import logging
import os
import stat
import time
from pathlib import Path

from .archive import sha256_file
from .destination_inventory import verified_manifest_keys
from .download_manager import VOLUME, MAX_GROUP, _fsync_dir
from .publisher_v2 import _inventory_ready
from .filename_inventory_v2 import file_key, is_file_key, name_ready, publication_name_key
from .state_v2 import StateError, StateV2
from .scratch_cleanup import ScratchCleaner


log=logging.getLogger(__name__)


class CleanupHeld(StateError):
    pass


class CleanupCursor:
    """Volatile high-water ID sweep; no change to durable delete eligibility.

    Alternate output and download rows so an expanding output backlog cannot
    starve downloads. Rows skipped or blocked are revisited on the next sweep.
    """
    def __init__(self):
        self.last={"outputs":0,"downloads":0}
        self.high={"outputs":None,"downloads":None}
        self.next="outputs"

    def batch(self,db,limit):
        source=self.next
        self.next="downloads" if source=="outputs" else "outputs"
        if source=="outputs":
            table="outputs"
            predicate="1=1"
        else:
            table="jobs"
            predicate="t.stage='download' AND t.state='done'"
        if self.high[source] is None:
            self.high[source]=db.conn.execute(
                f"SELECT COALESCE(MAX(t.id),0) FROM {table} t WHERE {predicate}").fetchone()[0]
        # Bound raw rows, including already-cleaned rows, not just successful
        # deletes. IDs are indexed; avoid sorting the full 52k-path union.
        rows=db.conn.execute(f"""SELECT t.id,t.path,c.state AS cleanup_state
            FROM {table} t LEFT JOIN cleanup_journal c ON c.path=t.path
            WHERE {predicate} AND t.id>? AND t.id<=?
            ORDER BY t.id LIMIT ?""",
            (self.last[source],self.high[source],limit)).fetchall()
        if not rows:
            self.last[source]=0
            self.high[source]=None
        return source,rows

    def advance(self,source,row_id):
        self.last[source]=row_id


class Cleanup:
    def __init__(self, db: StateV2, incoming: Path, work: Path, destination_id: int,
                 *, enabled=False, manifest_reader=verified_manifest_keys, clock=time.time, caption_duplicates=False, filename_only=False):
        self.db,self.dest=db,destination_id
        self.incoming=Path(incoming).resolve(strict=True)
        self.work=Path(work).resolve(strict=True)
        if self.incoming==self.work or self.incoming.is_relative_to(self.work) or self.work.is_relative_to(self.incoming):
            raise ValueError("Cleanup roots must be separate")
        self.enabled,self.reader,self.clock=enabled,manifest_reader,clock
        self.caption_duplicates=bool(caption_duplicates)
        self.filename_only=bool(filename_only)
        self.last_scratch_result={}

    def _path(self, path):
        p=Path(path)
        if not p.is_absolute() or ".." in p.parts:
            raise CleanupHeld("Noncanonical path")
        root=next((r for r in (self.incoming,self.work) if p!=r and p.is_relative_to(r)),None)
        if root is None:
            raise CleanupHeld("Outside cleanup roots")
        # Reject links at every component, not only the leaf.
        for parent in p.parents:
            if parent==root:
                break
            if parent.is_symlink() or not parent.is_dir():
                raise CleanupHeld("Unsafe parent")
        if p.is_symlink() or p.resolve()!=p:
            raise CleanupHeld("Unsafe file path")
        return p

    def _receipt(self,key):
        # An unresolved send is never silently satisfied by another receipt.
        if self.db.conn.execute("SELECT 1 FROM publish WHERE part_key=? AND state<>'posted'",(key,)).fetchone():
            return False
        if self.filename_only and is_file_key(key):
            # An inventory observation is insufficient to release any local
            # artifact whose normalized filename still has an uncertain send.
            if self.db.conn.execute("""SELECT 1 FROM publish p JOIN outputs o ON o.id=p.output_id
                WHERE p.destination_id=? AND p.state<>'posted' AND edz_name_key(o.part_key,o.path)=?""",(self.dest,key)).fetchone():
                return False
            if self.db.conn.execute("""SELECT 1 FROM update_requests u JOIN outputs o ON o.id=u.output_id
                WHERE u.state IN ('requested','authorized','preparing','sending','ambiguous','held')
                AND edz_name_key(o.part_key,o.path)=?""",(key,)).fetchone():
                return False
        from .ack_commit_v24 import has_ack_receipt
        if has_ack_receipt(self.db,self.dest,key):
            return True
        return self.db.conn.execute("""SELECT 1 FROM receipts r
            WHERE r.destination_id=? AND r.part_key=? AND
            ((r.origin='inventory' AND (?=1 OR NOT EXISTS(SELECT 1 FROM inventory_caption_evidence e WHERE e.destination_id=r.destination_id AND e.message_id=r.message_id AND e.part_key=r.part_key))) OR EXISTS(
                SELECT 1 FROM upload_proofs u JOIN publish p ON p.destination_id=u.destination_id AND p.part_key=u.part_key
                JOIN publish_attempts a ON a.token=p.token JOIN outputs o ON o.id=p.output_id
                WHERE u.destination_id=r.destination_id AND u.message_id=r.message_id AND u.part_key=r.part_key
                AND p.state='posted' AND a.stage='posted' AND a.candidate_message_id=r.message_id
                AND u.sha256=o.sha256))
            LIMIT 1""",(self.dest,key,int(self.caption_duplicates))).fetchone() is not None

    def _output_receipt(self,key,path):
        if not self.filename_only:
            return self._receipt(key)
        if self.db.conn.execute("SELECT 1 FROM publish WHERE part_key=? AND state<>'posted'",(key,)).fetchone():
            return False
        name=publication_name_key(key,path)
        if self.db.conn.execute("""SELECT 1 FROM publish p JOIN outputs o ON o.id=p.output_id
            WHERE p.destination_id=? AND p.state<>'posted' AND edz_name_key(o.part_key,o.path)=?""",(self.dest,name)).fetchone():
            return False
        return self._receipt(name)

    def _parent_complete(self,chat,mid,identity):
        p=self.db.conn.execute("""SELECT j.id,p.input_sha,p.member_count
            FROM jobs j JOIN process_plan p ON p.job_id=j.id
            WHERE j.chat_id=? AND j.message_id=? AND j.stage='process' AND j.state='done'""",(chat,mid)).fetchone()
        if p is None or p["input_sha"]!=identity:
            return False
        members=self.db.conn.execute("SELECT ordinal,state FROM process_members WHERE job_id=?",(p["id"],)).fetchall()
        if len(members)!=p["member_count"] or any(m["state"]!="done" for m in members):
            return False
        for m in members:
            skipped=self.db.conn.execute("SELECT name_key FROM archive_member_skips WHERE job_id=? AND ordinal=?",(p["id"],m["ordinal"])).fetchone()
            if skipped:
                if not name_ready(self.db,self.dest) or not self._receipt(skipped[0]):
                    return False
                continue
            rows=self.db.conn.execute("""SELECT mp.part_key,o.part_key AS output_key,o.path
                FROM member_parts mp JOIN outputs o ON o.id=mp.output_id WHERE mp.job_id=? AND mp.ordinal=?""",
                (p["id"],m["ordinal"])).fetchall()
            if not rows or any(r["part_key"]!=r["output_key"] or not self._output_receipt(r["part_key"],r["path"]) for r in rows):
                return False
        return True

    def _download_eligible(self,row):
        if row["state"]!="done" or not row["final_sha"] or row["durable_bytes"]!=row["size_bytes"]:
            return False
        if row["kind"]!="volume":
            return self._parent_complete(row["chat_id"],row["message_id"],row["final_sha"])
        group=self.db.conn.execute("""SELECT v.* FROM volume_plan_members m
            JOIN volume_plan v USING(chat_id,group_name) WHERE m.job_id=?""",(row["id"],)).fetchone()
        if group is None or not group["admitted"]:
            return False
        rows=self.db.conn.execute("""SELECT m.volume_index,j.message_id,j.state,f.size_bytes,d.final_sha,d.durable_bytes
            FROM volume_plan_members m JOIN jobs j ON j.id=m.job_id
            JOIN source_files f ON f.chat_id=j.chat_id AND f.message_id=j.message_id
            LEFT JOIN download_state d ON d.job_id=j.id WHERE m.chat_id=? AND m.group_name=? ORDER BY m.volume_index""",
            (row["chat_id"],group["group_name"])).fetchall()
        observed=[]
        for f in self.db.conn.execute("SELECT name,size_bytes FROM source_files WHERE chat_id=? AND kind='volume'",(row["chat_id"],)):
            match=VOLUME.fullmatch(f["name"])
            if match and match.group(1).casefold()==group["group_name"]:
                observed.append((int(match.group(2)),f["size_bytes"]))
        if (len(rows)!=group["member_count"] or
            [r["volume_index"] for r in rows]!=list(range(1,group["member_count"]+1)) or
            sorted(observed)!=[(r["volume_index"],r["size_bytes"]) for r in rows] or
            sum(r["size_bytes"] for r in rows)!=group["total_bytes"] or group["total_bytes"]>MAX_GROUP or
            any(r["state"]!="done" or not r["final_sha"] or r["durable_bytes"]!=r["size_bytes"] for r in rows)):
            return False
        fingerprint=hashlib.sha256(json.dumps([(r["volume_index"],r["final_sha"]) for r in rows]).encode()).hexdigest()
        return self._parent_complete(row["chat_id"],rows[0]["message_id"],fingerprint)

    def _evidence(self,path):
        if not self.enabled:
            raise CleanupHeld("Cleanup disabled")
        if self.db.conn.execute("SELECT 1 FROM jobs WHERE stage='process' AND state='active'").fetchone():
            raise CleanupHeld("Processor active")
        out=self.db.conn.execute("SELECT * FROM outputs WHERE path=?",(str(path),)).fetchall()
        downloads=self.db.conn.execute("""SELECT j.*,f.kind,f.size_bytes,d.final_sha,d.durable_bytes
            FROM jobs j JOIN source_files f USING(chat_id,message_id)
            LEFT JOIN download_state d ON d.job_id=j.id WHERE j.stage='download' AND j.path=?""",(str(path),)).fetchall()
        if not out and not downloads:
            raise CleanupHeld("Untracked file")
        # Name-based cleanup never depends on completeness of legacy Part captions.
        raw_only=all(is_file_key(r["part_key"]) for r in out) and all(r["kind"] in ("7z","volume") for r in downloads)
        if not (name_ready(self.db,self.dest) if self.filename_only else (_inventory_ready(self.db,self.dest) or (raw_only and name_ready(self.db,self.dest)))):
            raise CleanupHeld("Cleanup or inventory gate closed")
        if path.is_relative_to(self.incoming) and not downloads:
            raise CleanupHeld("Incoming file lacks download record")
        for r in [*out,*downloads]:
            if self.db.conn.execute("""SELECT 1 FROM update_requests u WHERE u.chat_id=? AND u.message_id=? AND
                (u.state<>'posted' OR NOT EXISTS(SELECT 1 FROM upload_proofs p WHERE p.destination_id=?
                 AND p.message_id=u.candidate_message_id AND p.part_key=u.part_key AND p.sha256=u.sha256))""",
                (r["chat_id"],r["message_id"],self.dest)).fetchone():
                raise CleanupHeld("Manual update still pending")
        if any(not self._output_receipt(r["part_key"],r["path"]) for r in out):
            raise CleanupHeld("Unconfirmed Part")
        if any(not self._download_eligible(r) for r in downloads):
            raise CleanupHeld("Parent processing or delivery incomplete")
        hashes={r["sha256"] for r in out}|{r["final_sha"] for r in downloads}
        if len(hashes)!=1 or None in hashes:
            raise CleanupHeld("Conflicting file identity")
        # Every registered output at this physical path must be the same Part.
        parts={r["part_key"] for r in out}
        if len(parts)>1:
            raise CleanupHeld("Conflicting Part references")
        return next(iter(hashes)),parts

    def _stat_verified(self,path,sha,parts):
        st=path.lstat()
        if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1 or st.st_size<=0:
            raise CleanupHeld("Unsafe file type or hardlink")
        if sha256_file(path)!=sha:
            raise CleanupHeld("Local hash mismatch")
        if parts and (set((file_key(path.name),)) if all(is_file_key(k) for k in parts) else set(self.reader(path)))!=parts:
            raise CleanupHeld("Local Part mismatch")
        after=path.lstat()
        if (st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns)!=(after.st_dev,after.st_ino,after.st_size,after.st_mtime_ns,after.st_ctime_ns):
            raise CleanupHeld("File changed during verification")
        return st

    def clean(self,path):
        """Commit intent before unlink. Missing files without intent are incidents."""
        path=self._path(path)
        existing=self.db.conn.execute("SELECT * FROM cleanup_journal WHERE path=?",(str(path),)).fetchone()
        checked=None
        fresh_verified=None
        if existing is None:
            sha,parts=self._evidence(path)
            if not path.exists():
                raise CleanupHeld("Missing file without durable delete intent")
            checked=(sha,parts,self._stat_verified(path,sha,parts))
        with self.db.tx():
            existing=self.db.conn.execute("SELECT * FROM cleanup_journal WHERE path=?",(str(path),)).fetchone()
            if existing and existing["state"]=="cleaned":
                if path.exists():
                    raise CleanupHeld("Cleaned path was reused")
                return "cleaned"
            if existing and existing["state"]=="held":
                return "held"
            sha,parts=self._evidence(path)
            if existing is None:
                if not path.exists():
                    raise CleanupHeld("Missing file without durable delete intent")
                if checked is None or checked[:2]!=(sha,parts):
                    raise CleanupHeld("Delete evidence changed during verification")
                st=checked[2]
                now=path.lstat()
                if self._identity(st)!=self._identity(now):
                    raise CleanupHeld("File changed before delete intent")
                self.db.conn.execute("INSERT INTO cleanup_journal VALUES(?,?,?,?,?,'pending',NULL,?)",
                    (str(path),sha,st.st_size,st.st_dev,st.st_ino,self.clock()))
                if os.getenv("EDZ_CLEANUP_REUSE_V18","false").lower()=="true":
                    fresh_verified=checked
        # Never persist or reuse verification across an interrupted invocation.
        if fresh_verified is not None:
            return self._finish_pending(path,verified=fresh_verified)
        return self._finish_pending(path)

    @staticmethod
    def _identity(st):
        return (st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns)

    def _finish_pending(self,path,*,verified=None):
        # Hash outside the transaction, then fence claims and recheck inode.
        # Only the same invocation that just committed a fresh intent may
        # reuse its local verification. Recovery always takes the old path.
        path=self._path(path)
        sha,parts=self._evidence(path)
        if verified is not None:
            if verified[:2]!=(sha,parts) or not path.exists():
                raise CleanupHeld("Delete evidence changed after fresh intent")
            checked=verified[2]
            if self._identity(checked)!=self._identity(path.lstat()):
                raise CleanupHeld("File changed after fresh intent")
        else:
            checked=self._stat_verified(path,sha,parts) if path.exists() else None
        evidence=(sha,parts)
        with self.db.tx():
            row=self.db.conn.execute("SELECT * FROM cleanup_journal WHERE path=?",(str(path),)).fetchone()
            if row is None or row["state"]!="pending":
                raise CleanupHeld("No pending delete intent")
            sha,parts=self._evidence(path)
            if sha!=row["sha256"] or evidence!=(sha,parts):
                raise CleanupHeld("Delete intent identity changed")
            if verified is not None and not path.exists():
                raise CleanupHeld("File disappeared after fresh intent")
            if path.exists():
                st=path.lstat()
                if checked is None or self._identity(st)!=self._identity(checked):
                    raise CleanupHeld("File changed before unlink")
                if (st.st_size,st.st_dev,st.st_ino)!=(row["size_bytes"],row["device"],row["inode"]):
                    raise CleanupHeld("Delete intent inode changed")
                path.unlink()
            _fsync_dir(path.parent)
            self.db.conn.execute("UPDATE cleanup_journal SET state='cleaned',reason=NULL,updated_at=? WHERE path=?",(self.clock(),str(path)))
        if verified is not None:
            log.info("CLEANUP_V18_REUSED_LOCAL_PROOF bytes=%d",checked.st_size)
        return "cleaned"

    def recover_pending(self):
        """Retry durable intents; keep unsafe cases pending for review."""
        results={}
        for row in self.db.conn.execute("SELECT path FROM cleanup_journal WHERE state='pending'").fetchall():
            try:
                results[row["path"]]=self.clean(row["path"])
            except (OSError,ValueError,StateError):
                results[row["path"]]="blocked"
        return results

    def run_once(self,limit=20):
        if limit<1:
            raise ValueError("Invalid cleanup limit")
        if not self.enabled:
            return {}
        if self.filename_only and not name_ready(self.db,self.dest):
            return {}
        # Bound successful deletes per cycle. No filesystem glob or recursive unlink.
        rows=self.db.conn.execute("""SELECT candidate.path FROM (
            SELECT path FROM outputs UNION SELECT path FROM jobs WHERE stage='download' AND state='done'
            ) AS candidate WHERE candidate.path IS NOT NULL AND NOT EXISTS(
                SELECT 1 FROM cleanup_journal c WHERE c.path=candidate.path AND c.state IN ('cleaned','held')
            ) ORDER BY candidate.path""").fetchall()
        results={}
        completed=0
        for row in rows:
            if completed>=limit:
                break
            try:
                if self.clean(row["path"])=="cleaned":
                    results[row["path"]]="cleaned"
                    completed+=1
            except (OSError,ValueError,StateError):
                # Report blocked, but never delete or invent completion.
                continue
        self.last_scratch_result=ScratchCleaner(self.db,self.work,enabled=self.enabled,clock=self.clock).sweep(limit)
        return results

    def run_slice(self,cursor,*,limit=20,scan_limit=64,seconds=2.0,monotonic=time.monotonic):
        """Registered artifacts only; release the caller's lock between slices.

        The time budget is soft: never interrupt an in-progress clean() or
        unlink transaction. Scratch maintenance is scheduled separately.
        """
        if limit<1 or scan_limit<1 or seconds<=0:
            raise ValueError("Invalid cleanup slice budget")
        if not self.enabled or (self.filename_only and not name_ready(self.db,self.dest)):
            return {}
        started=monotonic()
        results={}
        visited=0
        checked=0
        blocked=0
        source,rows=cursor.batch(self.db,scan_limit)
        for row in rows:
            if len(results)>=limit or (visited and monotonic()-started>=seconds):
                break
            visited+=1
            if row["path"] is not None and row["cleanup_state"] not in ("cleaned","held"):
                checked+=1
                try:
                    if self.clean(row["path"])=="cleaned":
                        results[row["path"]]="cleaned"
                except (OSError,ValueError,StateError):
                    blocked+=1
            cursor.advance(source,row["id"])
        log.warning("CLEANUP_V19_SLICE source=%s visited=%d checked=%d cleaned=%d blocked=%d elapsed_ms=%d",
                    source,visited,checked,len(results),blocked,round((monotonic()-started)*1000))
        return results
