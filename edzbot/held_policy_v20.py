"""RC20 held storage policy. Default is metadata-only; no automatic reclamation."""
import os
from pathlib import Path
import stat

GIB=1024**3

def configuration(env=None):
    env=os.environ if env is None else env
    mode=env.get("EDZ_HELD_MODE_V20","metadata").strip().lower()
    if mode not in ("metadata","copy","off"):
        raise ValueError("EDZ_HELD_MODE_V20 must be metadata, copy or off")
    try:
        quota=int(env.get("EDZ_HELD_QUOTA_GIB","5"))
    except ValueError:
        raise ValueError("Invalid Held quota") from None
    if not 1<=quota<=32:
        raise ValueError("Held quota outside 1..32 GiB")
    return mode,quota*GIB

def allocated_bytes(root):
    root=Path(root)
    if root.resolve()!=root or not root.is_dir():
        raise ValueError("unsafe Held root")
    device=root.stat().st_dev
    total=0
    def fail(exc):
        raise exc
    for directory,dirs,files in os.walk(root,followlinks=False,onerror=fail):
        p=Path(directory)
        for name in dirs:
            s=(p/name).lstat()
            if not stat.S_ISDIR(s.st_mode) or s.st_dev!=device or (p/name).is_mount():
                raise ValueError("unsafe Held subdirectory")
        for name in files:
            s=(p/name).lstat()
            if not stat.S_ISREG(s.st_mode) or s.st_nlink!=1 or s.st_dev!=device:
                raise ValueError("unsafe Held file")
            total+=s.st_blocks*512
    return total

def describe(db):
    """Only aggregate DB status; never walk, hash, pause, or create files."""
    sql=(
        ("held_jobs","SELECT count(*) FROM jobs WHERE state='held'"),
        ("held_members","SELECT count(*) FROM process_members WHERE state='held'"),
        ("ambiguous_publications","SELECT count(*) FROM publish WHERE state='ambiguous'"),
        ("held_or_ambiguous_updates","SELECT count(*) FROM update_requests WHERE state IN ('held','ambiguous')"),
    )
    return {name:db.conn.execute(query).fetchone()[0] for name,query in sql}
