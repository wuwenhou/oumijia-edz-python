"""Read-only held inventory, including historical files absent from the latest manifest.

No deletion, move, DB write or Telegram access. A successful hash comparison is
a point-in-time diagnostic, NOT authorization to delete either copy.
"""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import re
import stat

GIB=1024**3
CASE=re.compile(r"source_[0-9]+_msg_([0-9]+)")
SHA=re.compile(r"[0-9a-f]{64}")


def fingerprint(s):
    return s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns,s.st_nlink


def safe_stat(p):
    if p.resolve()!=p:
        raise ValueError("noncanonical path")
    s=p.lstat()
    if not stat.S_ISREG(s.st_mode) or s.st_nlink!=1:
        raise ValueError("not a single-link regular file")
    return s


def digest(p,expected,budget):
    fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as f:
        if fingerprint(os.fstat(f.fileno()))!=expected:
            raise ValueError("changed before hash")
        h=hashlib.sha256()
        remaining=expected[2]
        while remaining:
            n=min(1024**2,remaining)
            if n>budget[0]:
                raise ValueError("hash budget exhausted")
            chunk=f.read(n)
            budget[0]-=len(chunk)
            if not chunk:
                raise ValueError("short read")
            h.update(chunk)
            remaining-=len(chunk)
        if fingerprint(os.fstat(f.fileno()))!=expected:
            raise ValueError("changed during hash")
    return h.hexdigest()


def original_for(relative,data):
    parts=relative.parts
    if (len(parts)<4 or parts[0] not in ("downloads","work")
            or not parts[1].isdigit() or not SHA.fullmatch(parts[-2])
            or ".." in parts):
        raise ValueError("unknown export layout")
    return data/("incoming" if parts[0]=="downloads" else "work")/Path(
        parts[1],*parts[2:-2],parts[-1])


def audit(base,hash_read_bytes=0,case_filter=None):
    base=Path(base).absolute()
    held,data=base/"held",base/"data"
    for p in (base,held,data,data/"incoming",data/"work"):
        if p.resolve()!=p or not p.is_dir():
            raise ValueError("unsafe storage root")
    if hash_read_bytes<0:
        raise ValueError("negative hash budget")
    budget=[hash_read_bytes]
    total=Counter()
    reports=[]
    held_dev=held.stat().st_dev
    for case in sorted(held.iterdir()):
        if not CASE.fullmatch(case.name) or case.is_symlink() or not case.is_dir() or case.is_mount():
            total["unscanned_root_entries"]+=1
            continue
        if case.stat().st_dev!=held_dev:
            total["unscanned_root_entries"]+=1
            continue
        counts=Counter()
        listed=set()
        manifest=case/"manifest.json"
        try:
            safe_stat(manifest)
            raw=json.loads(manifest.read_text(encoding="utf-8"))
            listed={f["path"] for f in raw["files"] if isinstance(f,dict) and isinstance(f.get("path"),str)}
            counts["manifest_ok"]=1
        except (OSError,ValueError,KeyError,TypeError):
            counts["manifest_invalid_or_missing"]=1
        actual=set()
        def walk_error(exc):
            counts["walk_errors"]+=1
        for current,dirs,names in os.walk(case,followlinks=False,onerror=walk_error):
            here=Path(current)
            kept=[]
            for d in sorted(dirs):
                p=here/d
                try:
                    if p.is_symlink() or p.is_mount() or p.stat().st_dev!=held_dev:
                        counts["unscanned_dirs"]+=1
                    else:
                        kept.append(d)
                except OSError:
                    counts["walk_errors"]+=1
            dirs[:]=kept
            for name in sorted(names):
                p=here/name
                rel=p.relative_to(case)
                if p==manifest:
                    continue
                actual.add(rel.as_posix())
                try:
                    s=p.lstat()
                    allocated=s.st_blocks*512
                    counts["observed_allocated_bytes"]+=allocated
                    counts["files"]+=1
                    if rel.as_posix() not in listed:
                        counts["unlisted_allocated_bytes"]+=allocated
                    s=safe_stat(p)
                    if s.st_dev!=held_dev:
                        raise ValueError("different filesystem")
                    original=original_for(rel,data)
                except (OSError,ValueError):
                    counts["unknown_or_unsafe_files"]+=1
                    continue
                try:
                    orig=safe_stat(original)
                except FileNotFoundError:
                    counts["missing_original_bytes"]+=allocated
                    continue
                except (OSError,ValueError):
                    counts["unsafe_original_bytes"]+=allocated
                    continue
                if orig.st_size!=s.st_size:
                    counts["size_mismatch_bytes"]+=allocated
                    continue
                counts["same_size_bytes"]+=allocated
                if case_filter is not None and CASE.fullmatch(case.name).group(1)!=str(case_filter):
                    continue
                if 2*s.st_size>budget[0] or hash_read_bytes==0:
                    counts["hash_deferred_files"]+=1
                    continue
                try:
                    a,b=fingerprint(s),fingerprint(orig)
                    h1=digest(p,a,budget)
                    h2=digest(original,b,budget)
                    if fingerprint(safe_stat(p))!=a or fingerprint(safe_stat(original))!=b:
                        raise ValueError("changed after hash")
                    if h1==h2==rel.parts[-2]:
                        counts["verified_duplicate_bytes"]+=allocated
                        counts["verified_duplicate_files"]+=1
                    else:
                        counts["hash_mismatch_bytes"]+=allocated
                        counts["hash_mismatch_files"]+=1
                except (OSError,ValueError):
                    counts["hash_changed_or_error_files"]+=1
        counts["manifest_entries_missing"]=len(listed-actual)
        total.update(counts)
        reports.append({"case":case.name,**counts})
    return {"mode":"read_only_not_delete_authorization","cases":reports,
            "total":dict(total),"hash_read_bytes":hash_read_bytes-budget[0],
            "hash_budget_bytes":hash_read_bytes}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--base",default="/opt/oumijia/edz")
    p.add_argument("--hash-read-gib",type=float,default=0)
    p.add_argument("--case",type=int,help="Only hash this message ID; inventory all cases")
    args=p.parse_args()
    if not 0<=args.hash_read_gib<=16:
        p.error("hash-read-gib must be between 0 and 16")
    report=audit(args.base,int(args.hash_read_gib*GIB),args.case)
    print(json.dumps(report,indent=2))


if __name__=="__main__":
    main()
