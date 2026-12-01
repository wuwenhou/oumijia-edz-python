#!/usr/bin/env python3
"""Host-only source snapshot worker. Run periodically under a dedicated host lock.

No Telegram credentials, SQLite contents, untracked files, or Git history are
pushed. The operator must configure and review a private backup repository,
a dedicated write key, and the exact deployed source commit. Never run inside
the EDZ or OpenCode container.
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
import subprocess
import tempfile
import time
from zoneinfo import ZoneInfo

OID=re.compile(r"[0-9a-f]{40}")
REMOTE=re.compile(r"git@github\.com:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\.git")
EXTENSIONS={".py",".md",".txt",".toml",".yaml",".yml",".sh",".json",".ini",
            ".cfg",".lock",".service",".timer",".rst",".csv",".sql"}
ROOT_NAMES={".gitignore",".gitattributes",".dockerignore",".env.example","LICENSE","LICENSE.md",
            "Dockerfile","Makefile","README","COPYING"}
DIRS={"edzbot","tests","docs","scripts","deploy","systemd",".github"}
FORBIDDEN={"data","downloads","incoming","work","logs","session","sessions","quarantine",
           "secrets","credentials",".git",".venv","__pycache__"}


class BackupError(RuntimeError):
    pass


def git(cwd,*args,env=None,binary=False):
    result=subprocess.run(["git","-c","core.hooksPath=/dev/null",
                           "-c","protocol.ext.allow=never",*args],cwd=cwd,
                          env=env,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE,timeout=300,check=False)
    if result.returncode:
        raise BackupError("Git operation failed: "+args[0])
    return result.stdout if binary else result.stdout.decode("utf-8").strip()


def audit_tree(tree):
    """Fail closed on unexpected paths, binary modes, known credential names.
    This is a path policy, not a substitute for reviewing committed contents.
    """
    for entry in tree.split(b"\0"):
        if not entry:
            continue
        meta,raw=entry.split(b"\t",1)
        mode,kind,_=meta.decode("ascii").split()
        name=raw.decode("utf-8")
        p=PurePosixPath(name)
        if mode not in ("100644","100755") or kind!="blob" or p.is_absolute() or ".." in p.parts:
            raise BackupError("Unsupported source tree object")
        if any(x.casefold() in FORBIDDEN for x in p.parts):
            raise BackupError("Data or credential path in committed tree")
        low=p.name.casefold()
        if (low.startswith(".env") and low!=".env.example") or any(x in low for x in ("token","password","secret","credential","private_key","id_rsa","id_ed25519")):
            raise BackupError("Possible credential path in committed tree")
        if len(p.parts)>1 and p.parts[0] not in DIRS:
            raise BackupError("Unreviewed source directory")
        if p.name not in ROOT_NAMES and p.suffix.lower() not in EXTENSIONS:
            raise BackupError("Unreviewed source file type")


def snapshot(source,commit,remote,*,env=None):
    if not OID.fullmatch(commit) or not REMOTE.fullmatch(remote):
        raise BackupError("Invalid pinned commit or fixed GitHub SSH remote")
    source=Path(source).resolve(strict=True)
    with tempfile.TemporaryDirectory(prefix="edz-source-backup-") as directory:
        git(directory,"init","--quiet",env=env)
        git(directory,"fetch","--quiet","--no-tags","--no-recurse-submodules",str(source),commit,env=env)
        if git(directory,"rev-parse","FETCH_HEAD",env=env)!=commit:
            raise BackupError("Pinned commit mismatch")
        audit_tree(git(directory,"ls-tree","-rz","--full-tree",commit,env=env,binary=True))
        tree=git(directory,"rev-parse",commit+"^{tree}",env=env)
        date=git(directory,"show","-s","--format=%cI",commit,env=env)
        identity=dict(os.environ if env is None else env,
                      GIT_AUTHOR_NAME="OUMIJIA Source Backup",GIT_AUTHOR_EMAIL="backup@localhost",
                      GIT_COMMITTER_NAME="OUMIJIA Source Backup",GIT_COMMITTER_EMAIL="backup@localhost",
                      GIT_AUTHOR_DATE=date,GIT_COMMITTER_DATE=date)
        # Parentless deterministic snapshot: no original commit history is pushed.
        snap=git(directory,"commit-tree",tree,"-m","Source snapshot "+commit,env=identity)
        ref="refs/heads/snapshot/"+commit
        def remote_oid():
            result=git(directory,"ls-remote","--refs",remote,ref,env=env)
            return result.split()[0] if result else None
        old=remote_oid()
        if old is not None and old!=snap:
            raise BackupError("Backup reference conflict; never force push")
        if old is None:
            git(directory,"push","--no-follow-tags",remote,snap+":"+ref,env=env)
        if remote_oid()!=snap:
            raise BackupError("Remote snapshot could not be verified")
        return snap


def run_cycle(conn,commit,perform,*,now=None):
    """Single host worker only. Running requests resume with the same pinned commit."""
    now=time.time() if now is None else now
    month=dt.datetime.fromtimestamp(now,ZoneInfo("Asia/Ho_Chi_Minh")).strftime("%Y-%m")
    conn.execute("INSERT OR IGNORE INTO source_backups(request_key,origin,requested_at) VALUES(?,'monthly',?)",
                 ("monthly:"+month,now))
    # One job per invocation; retry running/failed network operations safely
    # against deterministic source snapshot ref. Stop after five attempts.
    conn.execute("BEGIN IMMEDIATE")
    try:
        row=conn.execute("""SELECT request_key,source_commit,attempts FROM source_backups
            WHERE state IN ('queued','running') ORDER BY requested_at,request_key LIMIT 1""").fetchone()
        if row is None:
            conn.execute("COMMIT")
            return None
        key,pinned,attempts=row
        if attempts>=5:
            conn.execute("UPDATE source_backups SET state='failed',finished_at=?,reason='Retry limit' WHERE request_key=?",(now,key))
            conn.execute("COMMIT")
            return "failed"
        pinned=pinned or commit
        if not OID.fullmatch(pinned):
            raise BackupError("Invalid deployed commit")
        conn.execute("UPDATE source_backups SET state='running',source_commit=?,attempts=attempts+1,reason=NULL WHERE request_key=?",(pinned,key))
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    try:
        result=perform(pinned)
        if not OID.fullmatch(result):
            raise BackupError("Invalid snapshot confirmation")
    except Exception as exc:
        conn.execute("UPDATE source_backups SET state=?,reason=?,finished_at=? WHERE request_key=?",
                     ("failed" if attempts+1>=5 else "queued",type(exc).__name__,now if attempts+1>=5 else None,key))
        return "failed" if attempts+1>=5 else "queued"
    conn.execute("UPDATE source_backups SET state='done',snapshot_commit=?,finished_at=?,reason=NULL WHERE request_key=?",(result,now,key))
    return "done"


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--source",type=Path,required=True)
    p.add_argument("--database",type=Path,required=True)
    p.add_argument("--commit-file",type=Path,required=True)
    p.add_argument("--remote",required=True)
    p.add_argument("--lock",type=Path,required=True)
    args=p.parse_args()
    if not REMOTE.fullmatch(args.remote):
        raise BackupError("Fixed GitHub SSH remote required")
    commit=args.commit_file.read_text(encoding="ascii").strip()
    if not OID.fullmatch(commit):
        raise BackupError("Invalid deployed source pin")
    env=dict(os.environ,GIT_TERMINAL_PROMPT="0")
    # SSH key and strict known_hosts configuration are provisioned on host,
    # not taken from command messages or SQLite.
    fd=os.open(args.lock,os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW|os.O_CLOEXEC,0o600)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        uri=args.database.resolve(strict=True).as_uri()+"?mode=rw"
        conn=sqlite3.connect(uri,uri=True,isolation_level=None,timeout=5)
        try:
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("PRAGMA foreign_keys=ON")
            result=run_cycle(conn,commit,lambda sha:snapshot(args.source,sha,args.remote,env=env))
            print(result or "idle")
        finally:
            conn.close()
    finally:
        os.close(fd)


if __name__=="__main__":
    main()
