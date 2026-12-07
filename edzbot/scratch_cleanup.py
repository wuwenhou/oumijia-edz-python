"""Expire reproducible splitter scratch, never registered artifacts.

Private work root and exclusive EDZ runtime ownership are required.
Untracked scratch of DONE members is disposable; no HELD or queued member
is removed by age. This is intentionally separate from receipt-based cleanup.
"""
from __future__ import annotations

import os
import logging
import re
import stat
import time
from pathlib import Path

from .archive import sha256_file
from .download_manager import _fsync_dir
from .state_v2 import StateV2

log=logging.getLogger(__name__)

TTL_SECONDS = 72 * 3600
ATTEMPT = re.compile(r"member-(0|[1-9][0-9]*)-[0-9a-f]{32}")


class ScratchCursor:
    """A resumable directory iterator used by a single serialized worker."""
    def __init__(self):
        self.iterator=None

    def close(self):
        if self.iterator is not None:
            self.iterator.close()
            self.iterator=None

    def take(self,work):
        if self.iterator is None:
            self.iterator=self._entries(work)
        try:
            return next(self.iterator)
        except StopIteration:
            self.close()
            return None

    @staticmethod
    def _entries(work):
        # Yield each raw directory entry, including non-candidates, so that
        # filtering cannot hide an unbounded directory scan inside one turn.
        with os.scandir(work) as folders:
            for entry in folders:
                folder=Path(entry.path)
                yield folder,None
                try:
                    if (not re.fullmatch(r"[1-9][0-9]*",folder.name)
                        or folder.is_symlink() or not folder.is_dir() or folder.is_mount()):
                        continue
                    with os.scandir(folder) as attempts:
                        for attempt in attempts:
                            yield folder,Path(attempt.path)
                except (OSError,ValueError):
                    continue


class ScratchCleaner:
    def __init__(self, db: StateV2, work: Path, *, enabled=False, clock=time.time, cleaned_only=False):
        self.db = db
        raw = Path(work)
        if raw.is_symlink() or not raw.is_dir():
            raise ValueError("Unsafe work root")
        self.work = raw.resolve(strict=True)
        self.enabled, self.clock = enabled, clock
        self.cleaned_only=cleaned_only

    def _tracked(self):
        return {Path(r[0]) for r in self.db.conn.execute(
            "SELECT path FROM outputs UNION SELECT path FROM jobs WHERE path IS NOT NULL"
            ) if r[0] is not None}

    def _member_safe(self, job, ordinal):
        row = self.db.conn.execute("""SELECT m.state FROM process_members m
            JOIN jobs j ON j.id=m.job_id
            WHERE m.job_id=? AND m.ordinal=? AND j.stage='process'
            AND j.state IN ('queued','held','done')""", (job, ordinal)).fetchone()
        if row is None or row[0] != "done":
            return False
        outputs = self.db.conn.execute("""SELECT o.path,o.sha256,c.state,c.sha256 AS cleaned_sha
            FROM member_parts m JOIN outputs o ON o.id=m.output_id
            LEFT JOIN cleanup_journal c ON c.path=o.path
            WHERE m.job_id=? AND m.ordinal=?""", (job, ordinal)).fetchall()
        if not outputs:
            return False
        if self.cleaned_only and any(out["state"]!="cleaned" for out in outputs):
            return False
        for out in outputs:
            p=Path(out["path"])
            if out["state"] == "cleaned":
                if p.exists() or p.is_symlink() or out["cleaned_sha"]!=out["sha256"]:
                    return False
            elif self.cleaned_only:
                # Conservative deferral: never rehash a large registered
                # member during sliced scratch maintenance. Wait for its
                # normal receipt-based cleanup, retaining all scratch meanwhile.
                return False
            elif p.is_symlink() or not p.is_file() or sha256_file(p)!=out["sha256"]:
                return False
        return True

    def _tree(self, root, cutoff):
        """Preflight the entire attempt; refuse special files and links."""
        files, dirs = [], []
        def onerror(exc):
            raise exc
        for current, subdirs, names in os.walk(root, topdown=True, followlinks=False,onerror=onerror):
            p = Path(current)
            st = p.lstat()
            if not stat.S_ISDIR(st.st_mode) or p.resolve()!=p or st.st_mtime>cutoff:
                return None
            dirs.append(p)
            for name in subdirs:
                child=p/name
                st=child.lstat()
                if not stat.S_ISDIR(st.st_mode) or child.is_mount():
                    return None
            for name in names:
                child=p/name
                st=child.lstat()
                if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1 or st.st_mtime>cutoff:
                    return None
                files.append((child,st))
        return files,dirs

    def _sweep_attempt(self, folder, attempt, ordinal, cutoff):
        # Avoid hashing any output for a fresh attempt. The old order hashed
        # every output for every split attempt before checking the 72h TTL.
        if attempt.stat().st_mtime>cutoff:
            return 0
        if not self._member_safe(int(folder.name),ordinal):
            return 0
        tree=self._tree(attempt,cutoff)
        if tree is None:
            return 0
        with self.db.tx():
            if self.db.conn.execute("SELECT 1 FROM jobs WHERE stage='process' AND state='active'").fetchone():
                return 0
            # Recheck metadata under the lock; no hashing or traversal here.
            row=self.db.conn.execute("SELECT state FROM process_members WHERE job_id=? AND ordinal=?",(int(folder.name),ordinal)).fetchone()
            if row is None or row[0]!="done":
                return 0
            if folder.is_symlink() or folder.resolve()!=folder or attempt.is_symlink() or attempt.is_mount() or attempt.resolve()!=attempt:
                return 0
            tracked=self._tracked()
            files,dirs=tree
            removed=0
            for path,old in files:
                if path in tracked:
                    continue
                # Never follow a link, remove a tracked output or overwrite a file.
                now=path.lstat()
                if (now.st_dev,now.st_ino,now.st_size,now.st_mtime_ns,now.st_ctime_ns)!=(old.st_dev,old.st_ino,old.st_size,old.st_mtime_ns,old.st_ctime_ns):
                    continue
                path.unlink()
                _fsync_dir(path.parent)
                removed+=1
            for path in reversed(dirs):
                if path in tracked or any(path.iterdir()):
                    continue
                path.rmdir()
                _fsync_dir(path.parent)
            return removed

    def _sweep_volumes(self, folder, cutoff):
        stage=folder/"volumes"
        with self.db.tx():
            if self.db.conn.execute("SELECT 1 FROM jobs WHERE stage='process' AND state='active'").fetchone():
                return 0
            job=self.db.conn.execute("SELECT * FROM jobs WHERE id=? AND stage='process' AND state='done'",(int(folder.name),)).fetchone()
            if job is None or not stage.is_dir() or stage.is_symlink() or stage.is_mount() or stage.stat().st_mtime>cutoff:
                return 0
            rows=self.db.conn.execute("""SELECT m.volume_index,j.path
                FROM jobs d JOIN volume_plan_members first ON first.job_id=d.id
                JOIN volume_plan_members m ON m.chat_id=first.chat_id AND m.group_name=first.group_name
                JOIN jobs j ON j.id=m.job_id
                WHERE d.chat_id=? AND d.message_id=? AND d.stage='download'
                AND first.volume_index=1 AND j.state='done'""",(job["chat_id"],job["message_id"])).fetchall()
            expected={"archive.7z."+str(r["volume_index"]).zfill(3):Path(r["path"]) for r in rows if r["path"]}
            if not expected:
                return 0
            links=list(stage.iterdir())
            for link in links:
                if (link.name not in expected or not link.is_symlink() or
                    link.lstat().st_mtime>cutoff or link.resolve()!=expected[link.name] or link in self._tracked()):
                    return 0
            for link in links:
                link.unlink()  # only private aliases, never their targets
            _fsync_dir(stage)
            stage.rmdir()
            _fsync_dir(folder)
            return len(links)

    def sweep(self, limit=20):
        if not self.enabled:
            return {}
        if limit<1:
            raise ValueError("Invalid scratch sweep limit")
        cutoff=self.clock()-TTL_SECONDS
        result={}
        for folder in sorted(self.work.iterdir()):
            if not re.fullmatch(r"[1-9][0-9]*",folder.name) or folder.is_symlink() or not folder.is_dir() or folder.is_mount():
                continue
            try:
                count=self._sweep_volumes(folder,cutoff)
                if count:
                    result[str(folder/"volumes")]=count
                    if len(result)>=limit:
                        return result
            except (OSError,ValueError):
                pass
            for attempt in sorted(folder.iterdir()):
                match=ATTEMPT.fullmatch(attempt.name)
                if not match or attempt.is_symlink() or not attempt.is_dir():
                    continue
                try:
                    if attempt.stat().st_mtime>cutoff:
                        continue
                    count=self._sweep_attempt(folder,attempt,int(match[1]),cutoff)
                except (OSError,ValueError):
                    continue
                if count or not attempt.exists():
                    result[str(attempt)]=count
                    if len(result)>=limit:
                        return result
        return result

    def sweep_slice(self,cursor,*,limit=20,scan_limit=16,seconds=2.0,monotonic=time.monotonic):
        """Bound directory candidates; do not interrupt an atomic sweep."""
        if limit<1 or scan_limit<1 or seconds<=0:
            raise ValueError("Invalid scratch slice budget")
        if not self.enabled:
            return {}
        if not self.cleaned_only:
            raise ValueError("Sliced scratch requires cleaned-only eligibility")
        started=monotonic()
        cutoff=self.clock()-TTL_SECONDS
        visited=0
        result={}
        while visited<scan_limit and len(result)<limit:
            if visited and monotonic()-started>=seconds:
                break
            item=cursor.take(self.work)
            if item is None:
                break
            visited+=1
            folder,attempt=item
            try:
                if (not re.fullmatch(r"[1-9][0-9]*",folder.name)
                    or folder.is_symlink() or not folder.is_dir() or folder.is_mount()):
                    continue
                if attempt is None:
                    count=self._sweep_volumes(folder,cutoff)
                    if count:
                        result[str(folder/"volumes")]=count
                    continue
                match=ATTEMPT.fullmatch(attempt.name)
                if not match or attempt.is_symlink() or not attempt.is_dir() or attempt.is_mount():
                    continue
                if attempt.stat().st_mtime>cutoff:
                    continue
                count=self._sweep_attempt(folder,attempt,int(match[1]),cutoff)
                if count or not attempt.exists():
                    result[str(attempt)]=count
            except (OSError,ValueError):
                continue
        log.warning("SCRATCH_V19_SLICE visited=%d cleaned=%d elapsed_ms=%d",
                    visited,len(result),round((monotonic()-started)*1000))
        return result
