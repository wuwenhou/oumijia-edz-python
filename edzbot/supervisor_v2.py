"""Exclusive runtime ownership, startup recovery and persistent watchdog.

No subprocess restarts or automatic claim reassignment while a worker may live.
The future runtime must use this owner for its entire lifetime.
"""
from __future__ import annotations
import fcntl
import os
import stat
import time
from pathlib import Path

from .state_v2 import StateError, StateV2


class InstanceLock:
    def __init__(self,path):
        self.path=Path(path)
        self.fd=None

    def __enter__(self):
        if self.fd is not None:
            raise StateError("Lock already owned")
        self.path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
        fd=os.open(self.path,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW|os.O_CLOEXEC,0o600)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode) or os.fstat(fd).st_nlink!=1:
                raise StateError("Unsafe lock file")
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BaseException:
            os.close(fd)
            raise
        self.fd=fd
        return self

    def __exit__(self,*args):
        if self.fd is not None:
            os.close(self.fd)
            self.fd=None
        # Never unlink the lock file: another process could lock a new inode.


class Supervisor:
    def __init__(self,db: StateV2, owner: InstanceLock, *, clock=time.time):
        self.db,self.owner,self.clock=db,owner,clock
        self.started=False
        self.expected={}

    def _owned(self):
        if self.owner.fd is None:
            raise StateError("Exclusive instance lock required")

    def check_db(self):
        self._owned()
        result=self.db.conn.execute("PRAGMA quick_check").fetchall()
        if [r[0] for r in result]!=["ok"] or self.db.conn.execute("PRAGMA foreign_key_check").fetchone():
            raise StateError("SQLite integrity check failed")

    def pause(self):
        self._owned()
        with self.db.tx():
            self.db.conn.execute("UPDATE runtime_control SET paused=1 WHERE id=1")

    def _incident(self,worker,reason):
        with self.db.tx():
            self.db.conn.execute("UPDATE runtime_control SET paused=1 WHERE id=1")
            if not self.db.conn.execute("SELECT 1 FROM incidents WHERE worker=? AND reason=? AND resolved=0",(worker,reason)).fetchone():
                self.db.conn.execute("INSERT INTO incidents(worker,reason,created_at) VALUES(?,?,?)",(worker,reason,self.clock()))

    def startup(self,cleanup=None):
        self._owned()
        if self.started:
            raise StateError("Recovery already ran in this owner")
        self.check_db()
        self.pause()
        self.db.recover_exclusive()
        with self.db.tx():
            self.db.conn.execute("DELETE FROM worker_heartbeats")
            self.db.conn.execute("DELETE FROM process_reservation")
            self.db.conn.execute("UPDATE download_state SET reserved_bytes=0 WHERE job_id IN (SELECT id FROM jobs WHERE state<>'active')")
        if cleanup is not None:
            for path,result in cleanup.recover_pending().items():
                if result!="cleaned":
                    self._incident("cleanup","Blocked delete intent: "+path)
        for row in self.db.conn.execute("SELECT path FROM cleanup_journal WHERE state='pending'").fetchall():
            self._incident("cleanup","Blocked delete intent: "+row["path"])
        # Check tracked files, not untracked scratch space. Hash verification is
        # repeated by each worker before consuming its own input.
        rows=self.db.conn.execute("""SELECT candidate.path,c.state AS cleanup_state
            FROM (SELECT path FROM outputs UNION SELECT path FROM jobs WHERE stage='download' AND state='done') AS candidate
            LEFT JOIN cleanup_journal c ON c.path=candidate.path WHERE candidate.path IS NOT NULL""").fetchall()
        for row in rows:
            p=Path(row["path"])
            if row["cleanup_state"]=="cleaned":
                if p.exists() or p.is_symlink():
                    self._incident("storage","Cleaned path reused: "+str(p))
            elif row["cleanup_state"]!="pending" and (p.is_symlink() or not p.is_file()):
                self._incident("storage","Tracked file missing or unsafe: "+str(p))
        self.started=True

    def expect(self,worker,timeout):
        self._owned()
        if not worker or timeout<=0:
            raise ValueError("Invalid watchdog registration")
        self.expected[worker]=float(timeout)
        self.heartbeat(worker,"starting")

    def heartbeat(self,worker,state="running"):
        self._owned()
        if worker not in self.expected:
            raise StateError("Worker not registered")
        with self.db.tx():
            self.db.conn.execute("""INSERT INTO worker_heartbeats VALUES(?,?,?)
                ON CONFLICT(worker) DO UPDATE SET state=excluded.state,last_seen=excluded.last_seen""",(worker,state,self.clock()))

    def watchdog(self):
        self._owned()
        stale=[]
        now=self.clock()
        for worker,timeout in self.expected.items():
            row=self.db.conn.execute("SELECT last_seen FROM worker_heartbeats WHERE worker=?",(worker,)).fetchone()
            if row is None or now<row[0] or now-row[0]>timeout:
                stale.append(worker)
                self._incident(worker,"Heartbeat missing or stale")
        return stale

    def resume(self):
        """Operator/supervisor calls only after external health checks."""
        self._owned()
        if not self.started:
            raise StateError("Startup recovery required")
        self.check_db()
        if self.watchdog():
            raise StateError("Worker unhealthy")
        with self.db.tx():
            if self.db.conn.execute("SELECT 1 FROM incidents WHERE resolved=0").fetchone():
                raise StateError("Unresolved incident")
            self.db.conn.execute("UPDATE runtime_control SET paused=0 WHERE id=1")
