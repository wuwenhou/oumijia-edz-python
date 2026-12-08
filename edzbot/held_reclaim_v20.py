"""Offline, explicit reclamation of verified redundant Held copies only.

Requires both existing runtime locks and no active work. The original must be a
registered, stable pipeline artifact with matching durable DB hash. Never
touches the original, updates pipeline state, or removes an untracked copy.
Default is report only. No automatic recovery deletion: reruns revalidate.
"""
import argparse
from collections import Counter
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import stat
import time
import uuid

from .held_inventory_v20 import CASE, GIB, digest, fingerprint, original_for, safe_stat


@contextmanager
def owner(data):
    fds=[]
    try:
        for name in ("edzbot.lock","runtime.lock"):
            fd=os.open(data/name,os.O_RDWR|os.O_NOFOLLOW|os.O_CLOEXEC)
            fds.append(fd)
            s=os.fstat(fd)
            if not stat.S_ISREG(s.st_mode) or s.st_nlink!=1:
                raise ValueError("unsafe lock")
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        yield
    finally:
        for fd in reversed(fds):
            os.close(fd)


def verified_held_output(db,path,sha,size):
    """Exact durable publication of THIS output, not a same-name receipt.

    Only legacy disk-space holds; original still required by the caller.
    Any unresolved publication or owner update for the identity fences reclaim.
    No automatic use of this exception; the offline operator must opt in.
    """
    rows=db.execute("""SELECT o.id,o.part_key,o.chat_id,o.message_id,j.id
        FROM outputs o JOIN jobs j ON j.chat_id=o.chat_id
        AND j.message_id=o.message_id AND j.stage='process'
        WHERE o.path=? AND o.sha256=? AND j.state='held'""",(path,sha)).fetchall()
    if len(rows)!=1 or db.execute("SELECT count(*) FROM outputs WHERE path=?",(path,)).fetchone()[0]!=1:
        return False
    oid,key,chat,mid,jid=rows[0]
    if not db.execute("""SELECT 1 FROM member_parts mp
        JOIN process_members m ON m.job_id=mp.job_id AND m.ordinal=mp.ordinal
        JOIN output_validation v ON v.output_id=mp.output_id
        WHERE mp.job_id=? AND mp.output_id=? AND mp.part_key=?
        AND m.state='held' AND m.reason='ProcessingHeld: Insufficient processing headroom'
        AND v.sha256=?""",(jid,oid,key,sha)).fetchone():
        return False
    if db.execute("""SELECT 1 FROM process_members
        WHERE job_id=? AND state='held'
        AND (reason IS NULL OR reason<>'ProcessingHeld: Insufficient processing headroom')""",(jid,)).fetchone():
        return False
    dests=db.execute("SELECT chat_id FROM destination").fetchall()
    if len(dests)!=1:
        return False
    dest=dests[0][0]
    name=db.execute("SELECT name_key FROM publisher_v4_names WHERE output_id=?",(oid,)).fetchone()
    if name is None:
        return False
    if db.execute("""SELECT 1 FROM publish p
        LEFT JOIN publisher_v4_names n ON n.output_id=p.output_id
        WHERE p.state<>'posted' AND (p.part_key=? OR n.name_key=? OR n.output_id IS NULL)""",
        (key,name[0])).fetchone():
        return False
    # Conservatively exclude any owner update for this source, Part or name.
    if db.execute("""SELECT 1 FROM update_requests u
        LEFT JOIN publisher_v4_names n ON n.output_id=u.output_id
        WHERE (u.chat_id=? AND u.message_id=?) OR u.part_key=?
        OR n.name_key=? OR (u.output_id IS NOT NULL AND n.output_id IS NULL)""",
        (chat,mid,key,name[0])).fetchone():
        return False
    return db.execute("""SELECT 1 FROM publish p
        JOIN publish_attempts a ON a.token=p.token
        JOIN upload_proofs u ON u.destination_id=p.destination_id
          AND u.part_key=p.part_key AND u.message_id=a.candidate_message_id
        JOIN receipts r ON r.destination_id=u.destination_id
          AND r.message_id=u.message_id AND r.part_key=u.part_key
        WHERE p.output_id=? AND p.part_key=? AND p.destination_id=?
          AND p.state='posted' AND a.stage='posted' AND r.origin='upload'
          AND u.sha256=? AND u.size_bytes=?""",(oid,key,dest,sha,size)).fetchone() is not None


def tracked(db,path,sha,size,*,allow_verified_held=False):
    # Container paths are /data/...; caller maps host path to this prefix.
    if db.execute("SELECT 1 FROM cleanup_journal WHERE path=?",(path,)).fetchone():
        return False
    outputs=db.execute("""SELECT o.sha256,j.state FROM outputs o
        LEFT JOIN jobs j ON j.chat_id=o.chat_id AND j.message_id=o.message_id
        AND j.stage='process' WHERE o.path=?""",(path,)).fetchall()
    downloads=db.execute("""SELECT d.final_sha,j.state,d.durable_bytes,f.size_bytes
        FROM jobs j LEFT JOIN download_state d ON d.job_id=j.id
        JOIN source_files f USING(chat_id,message_id)
        WHERE j.stage='download' AND j.path=?""",(path,)).fetchall()
    if not outputs and not downloads:
        return False
    ordinary=(all(h==sha and state=='done' for h,state in outputs)
            and all(h==sha and state=='done' and durable==size==expected
                    for h,state,durable,expected in downloads))
    if ordinary:
        return True
    return bool(allow_verified_held and outputs and not downloads
                and verified_held_output(db,path,sha,size))


def idle(db):
    for sql in ("SELECT 1 FROM jobs WHERE state='active'",
                "SELECT 1 FROM publish_attempts WHERE stage IN ('preparing','sending')",
                "SELECT 1 FROM update_requests WHERE state IN ('preparing','sending')"):
        if db.execute(sql).fetchone():
            raise RuntimeError("active or interrupted work; reclaim refused")


def fsync_dir(path):
    fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def record(f,row):
    f.write(json.dumps(row,sort_keys=True)+"\n")
    f.flush()
    os.fsync(f.fileno())


def run(base,case_name,read_budget,*,apply=False,max_files=1000,max_seconds=120,
        allow_verified_held=False):
    base=Path(base).absolute()
    held,data=base/"held",base/"data"
    if not CASE.fullmatch(case_name):
        raise ValueError("invalid case")
    case=held/case_name
    for p in (base,data,held,case,data/"incoming",data/"work"):
        if p.resolve()!=p or not p.is_dir():
            raise ValueError("unsafe root")
    if case.is_mount() or case.stat().st_dev!=held.stat().st_dev:
        raise ValueError("unsafe case filesystem")
    if read_budget<=0 or max_files<=0 or max_seconds<=0:
        raise ValueError("invalid budget")
    counts=Counter()
    budget=[read_budget]
    deadline=time.monotonic()+max_seconds
    journal_path=None
    journal=None
    def check_time():
        if time.monotonic()>=deadline:
            raise TimeoutError("reclaim time budget")
    with owner(data):
        dbpath=data/"state-v2.sqlite3"
        safe_stat(dbpath)
        db=sqlite3.connect(dbpath.as_uri()+"?mode=ro",uri=True,timeout=5)
        try:
            db.execute("PRAGMA query_only=ON")
            idle(db)
            if apply:
                journal_path=data/("held-reclaim-v20-"+uuid.uuid4().hex+".jsonl")
                fd=os.open(journal_path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
                journal=os.fdopen(fd,"w",encoding="utf-8")
                record(journal,{"state":"started","case":case_name,"ts":time.time()})
                fsync_dir(data)
            try:
                for current,dirs,names in os.walk(case,followlinks=False):
                    check_time()
                    directory=Path(current)
                    dirs[:]=sorted(d for d in dirs if not (directory/d).is_symlink()
                        and not (directory/d).is_mount()
                        and (directory/d).stat().st_dev==held.stat().st_dev)
                    for name in sorted(names):
                        check_time()
                        if counts["visited"]>=max_files:
                            raise TimeoutError("file budget")
                        p=directory/name
                        if p==case/"manifest.json":
                            continue
                        counts["visited"]+=1
                        try:
                            rel=p.relative_to(case)
                            orig=original_for(rel,data)
                            sha=rel.parts[-2]
                            a,b=safe_stat(p),safe_stat(orig)
                            if a.st_dev!=held.stat().st_dev or a.st_size<=0 or a.st_size!=b.st_size:
                                raise ValueError("ineligible file")
                            dbname="/data/"+orig.relative_to(data).as_posix()
                            if not tracked(db,dbname,sha,a.st_size,allow_verified_held=allow_verified_held):
                                counts["untracked_or_unstable"]+=1
                                continue
                            if 2*a.st_size>budget[0]:
                                counts["hash_deferred"]+=1
                                continue
                            af,bf=fingerprint(a),fingerprint(b)
                            if digest(p,af,budget,check_time)!=sha or digest(orig,bf,budget,check_time)!=sha:
                                counts["hash_mismatch"]+=1
                                continue
                            if fingerprint(safe_stat(p))!=af or fingerprint(safe_stat(orig))!=bf:
                                raise ValueError("file changed")
                            counts["verified"]+=1
                            counts["verified_allocated_bytes"]+=a.st_blocks*512
                        except TimeoutError:
                            raise
                        except (OSError,ValueError):
                            counts["protected_or_changed"]+=1
                            continue
                        if apply:
                            # Persist the intent before unlink, recheck the DB and both
                            # identities under the same exclusive owner. A failed or
                            # interrupted intent is never automatically replayed.
                            idle(db)
                            if not tracked(db,dbname,sha,a.st_size,allow_verified_held=allow_verified_held):
                                raise RuntimeError("DB evidence changed")
                            entry={"held":str(p),"original":dbname,"sha256":sha,
                                   "size":a.st_size,"held_identity":af,"original_identity":bf}
                            record(journal,{"state":"intent",**entry})
                            if fingerprint(safe_stat(p))!=af or fingerprint(safe_stat(orig))!=bf:
                                raise RuntimeError("file changed after intent")
                            p.unlink()
                            fsync_dir(p.parent)
                            record(journal,{"state":"removed",**entry})
                            counts["removed"]+=1
                            counts["removed_allocated_bytes"]+=a.st_blocks*512
                        if budget[0]<=0:
                            raise TimeoutError("hash budget")
                counts["complete"]=1
            except TimeoutError as exc:
                counts["budget_stop"]=1
                print("HELD_RECLAIM_STOP",str(exc),flush=True)
            if journal:
                record(journal,{"state":"finished","counts":dict(counts)})
        finally:
            if journal:
                journal.close()
            db.close()
    return {"mode":"apply" if apply else "report","case":case_name,
            "counts":dict(counts),"hash_read_bytes":read_budget-budget[0],
            "journal":str(journal_path) if journal_path else None}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--base",default="/opt/oumijia/edz")
    p.add_argument("--case",required=True)
    p.add_argument("--hash-read-gib",type=float,default=2)
    p.add_argument("--max-files",type=int,default=1000)
    p.add_argument("--max-seconds",type=int,default=120)
    p.add_argument("--apply",action="store_true")
    p.add_argument("--allow-verified-held",action="store_true",help="Include exact proven uploads in known disk-space holds; original copy still required")
    args=p.parse_args()
    if not 0<args.hash_read_gib<=32 or not 0<args.max_files<=100000 or not 0<args.max_seconds<=3600:
        p.error("invalid bounds")
    print(json.dumps(run(args.base,args.case,int(args.hash_read_gib*GIB),
          apply=args.apply,max_files=args.max_files,max_seconds=args.max_seconds,
          allow_verified_held=args.allow_verified_held),indent=2))


if __name__=="__main__":
    main()
