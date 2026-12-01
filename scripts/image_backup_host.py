#!/usr/bin/env python3
"""Host-only monthly backup of explicitly approved deployed Docker images.

Do not run in a container. Never docker commit/export volumes or inspect
container environments. Registry credentials are provisioned on the host.
"""
from __future__ import annotations

import argparse
import datetime as dt
import fcntl
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from zoneinfo import ZoneInfo

DIGEST=re.compile(r"sha256:[0-9a-f]{64}")
TARGETS={"edz":"oumijia-edz-backup","opencode":"oumijia-opencode-backup"}


class ImageBackupError(RuntimeError):
    pass


class Docker:
    def __init__(self,config):
        self.config=str(config)

    def run(self,*args,missing_ok=False):
        result=subprocess.run(["/usr/bin/docker","--config",self.config,*args],
                              stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE,text=True,timeout=3600)
        if result.returncode:
            error=result.stderr.casefold()
            if missing_ok and ("manifest unknown" in error or "no such manifest" in error):
                return None
            raise ImageBackupError("Docker operation failed: "+args[0])
        return result.stdout.strip()

    def deployed(self,name):
        # Read only image identity; do not expose container environment or mounts.
        value=self.run("container","inspect","--format","{{.Image}}",name)
        if not DIGEST.fullmatch(value):
            raise ImageBackupError("Invalid deployed image ID")
        return value

    def platform(self,image):
        value=self.run("image","inspect","--format","{{.Os}}/{{.Architecture}}",image)
        if value!="linux/amd64":
            raise ImageBackupError("Only approved linux/amd64 image is supported")
        return value

    def manifest(self,ref):
        raw=self.run("manifest","inspect","--verbose",ref,missing_ok=True)
        if raw is None:
            return None
        doc=json.loads(raw)
        if not isinstance(doc,dict):
            raise ImageBackupError("Expected single-platform registry manifest")
        descriptor=doc.get("Descriptor",{})
        manifest=doc.get("SchemaV2Manifest") or doc.get("OCIManifest") or {}
        config=manifest.get("config",{}).get("digest")
        digest=descriptor.get("digest")
        if not isinstance(config,str) or not isinstance(digest,str) or not DIGEST.fullmatch(config) or not DIGEST.fullmatch(digest):
            raise ImageBackupError("Registry manifest identity unavailable")
        return config,digest

    def publish(self,image,ref):
        current=self.manifest(ref)
        if current is None:
            platform=self.platform(image)
            self.run("image","tag",image,ref)
            self.run("image","push","--platform",platform,ref)
            current=self.manifest(ref)
        if current is None or current[0]!=image:
            raise ImageBackupError("Registry reference missing or conflicts with pinned image")
        digest=current[1]
        immutable=self.manifest(ref.rsplit(":",1)[0]+"@"+digest)
        if immutable!=current:
            raise ImageBackupError("Digest verification failed")
        return digest


def save(path,record):
    fd,tmp=tempfile.mkstemp(prefix=".image-backup-",dir=path.parent)
    try:
        with os.fdopen(fd,"w",encoding="utf-8") as out:
            json.dump(record,out,indent=2,sort_keys=True)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp,path)
        directory=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def cycle(docker,approved,state_dir,namespace,*,now=None):
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,38}",namespace):
        raise ImageBackupError("Invalid fixed GitHub namespace")
    if set(approved)!=set(TARGETS) or any(not isinstance(x,str) or not DIGEST.fullmatch(x) for x in approved.values()):
        raise ImageBackupError("Exact reviewed image IDs required for both containers")
    now=now or dt.datetime.now(ZoneInfo("Asia/Ho_Chi_Minh"))
    month=now.astimezone(ZoneInfo("Asia/Ho_Chi_Minh")).strftime("%Y-%m")
    path=Path(state_dir)/("images-"+month+".json")
    if path.exists():
        if path.is_symlink():
            raise ImageBackupError("Unsafe monthly journal")
        record=json.loads(path.read_text(encoding="utf-8"))
        if record.get("month")!=month or record.get("namespace")!=namespace or set(record.get("images",{}))!=set(TARGETS):
            raise ImageBackupError("Monthly journal invalid or registry changed")
    else:
        ids={name:docker.deployed(name) for name in TARGETS}
        if ids!=approved:
            raise ImageBackupError("Deployed images are not the reviewed images")
        for image in ids.values():
            docker.platform(image)
        record={"month":month,"namespace":namespace,"images":{
            name:{"image_id":image,"digest":None} for name,image in ids.items()}}
        save(path,record)
    for name,entry in record["images"].items():
        image=entry.get("image_id")
        digest=entry.get("digest")
        if not isinstance(image,str) or not DIGEST.fullmatch(image):
            raise ImageBackupError("Invalid journal image")
        if digest is not None:
            if not isinstance(digest,str) or not DIGEST.fullmatch(digest):
                raise ImageBackupError("Invalid recorded remote digest")
            continue
        if approved[name]!=image:
            raise ImageBackupError("Pinned image no longer approved; operator review required")
        ref=f"ghcr.io/{namespace}/{TARGETS[name]}:{month}-{image.split(':')[1]}"
        digest=docker.publish(image,ref)
        if not DIGEST.fullmatch(digest):
            raise ImageBackupError("Missing confirmed registry digest")
        entry.update(digest=digest,ref=ref,restore=f"ghcr.io/{namespace}/{TARGETS[name]}@{digest}")
        save(path,record)
    return record


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--approved",type=Path,required=True)
    p.add_argument("--state-dir",type=Path,required=True)
    p.add_argument("--docker-config",type=Path,required=True)
    p.add_argument("--namespace",required=True)
    a=p.parse_args()
    a.state_dir.mkdir(mode=0o700,parents=True,exist_ok=True)
    if a.state_dir.is_symlink():
        raise ImageBackupError("Unsafe journal directory")
    fd=os.open(a.state_dir/"worker.lock",os.O_CREAT|os.O_RDWR|os.O_NOFOLLOW|os.O_CLOEXEC,0o600)
    try:
        fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        approved=json.loads(a.approved.read_text(encoding="utf-8"))
        result=cycle(Docker(a.docker_config),approved,a.state_dir,a.namespace)
        print(json.dumps(result,sort_keys=True))
    finally:
        os.close(fd)


if __name__=="__main__":
    main()
