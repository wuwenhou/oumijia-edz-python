"""Report-only storage retention inventory. Never deletes files or images."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import time

ACCEPTANCE=re.compile(r"before-production-(\d{8}T\d{6})(?:\d{1,6})?Z\.sqlite3")
WEEKLY=re.compile(r"\d{4}-W\d{2}\.sqlite3")
IMAGE_REPO="oumijia/edz-production-v2"
IMAGE_TAG=re.compile(re.escape(IMAGE_REPO)+r":[0-9a-f]{12}")
IMAGE_ID=re.compile(r"sha256:[0-9a-f]{64}")
RC17_TAG=IMAGE_REPO+":80e9d4c29c0f"


def backup_report(root,*,now=None):
    """Only inspect known backup directories, never recurse into EDZ data."""
    root=Path(root)
    now=time.time() if now is None else now
    if not root.is_absolute() or root.resolve()!=root or root.is_symlink():
        raise ValueError("Unsafe storage root")
    if not root.is_dir():
        raise ValueError("Missing storage root")
    rows=[]
    for directory,pattern,keep,min_age in (
        (root/"acceptance-backups",ACCEPTANCE,5,7*86400),
        (root/"data"/"backups",WEEKLY,4,28*86400),
    ):
        if directory.resolve()!=directory or directory.is_symlink():
            raise ValueError("Unsafe backup directory")
        if not directory.exists():
            continue
        if not directory.is_dir():
            raise ValueError("Invalid backup directory")
        group=[]
        for p in directory.iterdir():
            st=p.lstat()
            if not stat.S_ISREG(st.st_mode) or st.st_nlink!=1:
                continue
            matched=pattern.fullmatch(p.name)
            date_valid=False
            if matched:
                try:
                    if pattern is ACCEPTANCE:
                        dt.datetime.strptime(matched.group(1),"%Y%m%dT%H%M%S")
                    else:
                        y,w=map(int,(p.name[:4],p.name[6:8]))
                        dt.date.fromisocalendar(y,w,1)
                    date_valid=True
                except ValueError:
                    pass
            sidecars=any(os.path.lexists(str(p)+suffix) for suffix in ("-wal","-shm","-journal"))
            row=dict(path=str(p),bytes=st.st_size,allocated_bytes=st.st_blocks*512,
                     modified_at=st.st_mtime,decision="keep",reason="unrecognized_or_recovery")
            if date_valid and st.st_size>0:
                if sidecars:
                    row["reason"]="sqlite_sidecar"
                else:
                    row["reason"]="retention_window"
                    group.append(row)
            rows.append(row)
        group.sort(key=lambda r:(r["modified_at"],r["path"]),reverse=True)
        for index,row in enumerate(group):
            if index>=keep and now-row["modified_at"]>=min_age:
                row["decision"]="review"
                row["reason"]="outside_retention_window"
    return sorted(rows,key=lambda r:r["path"])


def image_report(images,container_image_ids,*,protected_tags=(RC17_TAG,),keep=3):
    """Protect all container references, explicit rollback tags and recent IDs."""
    used=set(container_image_ids)
    if any(not IMAGE_ID.fullmatch(i) for i in used):
        raise ValueError("Unrecognized container image identity")
    protected=set(protected_tags)
    by_id={}
    for item in images:
        ident=item["Id"]
        if not IMAGE_ID.fullmatch(ident):
            raise ValueError("Unrecognized image identity")
        tags=set(item.get("RepoTags") or [])
        if not any(IMAGE_TAG.fullmatch(t) for t in tags):
            continue
        if ident in by_id:
            by_id[ident]["tags"].update(tags)
            continue
        by_id[ident]=dict(id=ident,tags=tags,created=item["Created"],
                          virtual_bytes=int(item["Size"]))
    ordered=sorted(by_id.values(),key=lambda r:(r["created"],r["id"]),reverse=True)
    for index,row in enumerate(ordered):
        tags=row["tags"]
        reason=("container_reference" if row["id"] in used else
                "explicit_rollback" if tags & protected else
                "other_tags" if any(not IMAGE_TAG.fullmatch(t) for t in tags) else
                "recent_image" if index<keep else "outside_retention_window")
        row["reason"]=reason
        row["decision"]="review" if reason=="outside_retention_window" else "keep"
        row["tags"]=sorted(tags)
    return ordered


def docker(*args):
    return subprocess.run(["docker",*args],check=True,capture_output=True,text=True,timeout=30).stdout


def docker_inventory():
    ids=sorted(set(docker("image","ls","--no-trunc","--quiet",IMAGE_REPO).split()))
    images=[]
    for ident in ids:
        # Select only image metadata; never emit environment variables or secrets.
        result=docker("image","inspect","--format",
                      '{"Id":{{json .Id}},"RepoTags":{{json .RepoTags}},"Created":{{json .Created}},"Size":{{json .Size}}}',ident)
        images.append(json.loads(result))
    containers=docker("ps","-aq","--no-trunc").split()
    used=[docker("container","inspect","--format","{{.Image}}",ident).strip()
          for ident in containers]
    return images,used


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root",default="/opt/oumijia/edz")
    parser.add_argument("--skip-docker",action="store_true")
    parser.add_argument("--protect-tag",action="append",default=[])
    args=parser.parse_args()
    backups=backup_report(args.root)
    report=dict(mode="report_only",free_bytes=shutil.disk_usage(args.root).free,
                backup_review_allocated_bytes=sum(r["allocated_bytes"] for r in backups if r["decision"]=="review"),
                backups=backups,images=None,
                note="Review only. Backup integrity and restore compatibility are not verified. Image sizes are not reclaimable bytes.")
    if not args.skip_docker:
        images,used=docker_inventory()
        report["images"]=image_report(images,used,protected_tags=(RC17_TAG,*args.protect_tag))
    print(json.dumps(report,indent=2))


if __name__=="__main__":
    main()
