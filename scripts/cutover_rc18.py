"""Controlled RC17 -> RC18 cutover and rollback; never restore stale SQLite.

Run on the Ubuntu host as root, only with an explicit deploy or rollback action.
No image/file deletion, no credential output, no Telegram test posts.
"""
import argparse
import datetime as dt
import fcntl
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import tempfile

LIVE="edz-v2-production"
OLD="edz-v2-production-rc17-rollback"
NEW="edz-v2-production-rc18-candidate"
OLD_IMAGE="sha256:d96c52f8584eff079c7ed8f2bdd240223c56fdfa658acb0ce2eb1db604fc5607"
NEW_IMAGE="sha256:0e2551ec42ed846b25fe0c696f223799e89b0d4853c0d10135d7b219e3d44da7"
REV="882db2885fc49df763f030280f2d3998b8d2f39d"
BASE=Path("/opt/oumijia/edz")
DATA=BASE/"data"
CMD=["python","-m","edzbot.production_runtime_v2"]
FLAGS={"EDZ_HASH_CONTEXT_V18":"true","EDZ_CLEANUP_REUSE_V18":"true",
       "EDZ_PERFORMANCE_V18":"true","EDZ_V2_DISK_RESERVE_GIB":"20",
       "EDZ_V2_PROCESS_HEADROOM_GIB":"8","PYTHONPATH":"/app-rc18",
       "PYTHONDONTWRITEBYTECODE":"1"}


def docker(*args):
    # Capture stderr too: do not accidentally print credentials from inspect.
    r=subprocess.run(["docker",*args],capture_output=True,text=True)
    if r.returncode:
        raise RuntimeError("Docker command failed: "+args[0]+" (exit "+str(r.returncode)+")")
    return r.stdout.strip()


def inspect(name,optional=False):
    r=subprocess.run(["docker","container","inspect",name],capture_output=True,text=True)
    if r.returncode:
        if optional and ("No such container" in r.stderr or "No such object" in r.stderr):
            return None
        raise RuntimeError("Container inspect failed: "+name)
    return json.loads(r.stdout)[0]


def require(condition,message):
    if not condition:
        raise RuntimeError(message)


def env_map(container):
    env={}
    for entry in container["Config"]["Env"]:
        k,v=entry.split("=",1)
        require(k not in env and "\n" not in v and "\r" not in v,"Unsupported environment format")
        env[k]=v
    return env


def mount_set(container):
    return {(m["Type"],m["Source"],m["Destination"],m["RW"]) for m in container["Mounts"]}


def assert_layout(c,image,running):
    require(c["Image"]==image,"Unexpected container image")
    require(c["State"]["Running"]==running,"Unexpected running state")
    require(c["Config"]["Cmd"]==CMD and not c["Config"]["Entrypoint"],"Unexpected runtime command")
    require(c["Config"]["User"]=="10001:10001","Unexpected runtime UID")
    require(mount_set(c)=={("bind",str(DATA),"/data",True),
                          ("bind",str(BASE/"held"),"/data/held",True)},"Unexpected mounts")
    h=c["HostConfig"]
    require(not h["Privileged"] and h["ReadonlyRootfs"],"Unexpected container security settings")
    require(h["Memory"]==5*1024**3 and h["NanoCpus"]==2*10**9,"Unexpected CPU/RAM limits")
    require(h["NetworkMode"] in ("default","bridge"),"Unexpected network")
    require(not h.get("PortBindings") and not h.get("Devices"),"Unexpected exposed ports or devices")


def assert_no_other_owner(allowed):
    for ident in docker("ps","-q").splitlines():
        c=inspect(ident)
        if c["Id"] in allowed:
            continue
        for m in c["Mounts"]:
            if m["RW"] and m["Type"]=="bind":
                p=Path(m["Source"]).resolve()
                if p==DATA or p.is_relative_to(DATA) or DATA.is_relative_to(p) or p==BASE/"held":
                    raise RuntimeError("Another running container has overlapping writable storage: "+c["Name"])


def backup(label):
    require(shutil.disk_usage(DATA).free>=2*1024**3,"Insufficient free space for backup")
    fds=[]
    try:
        for name in ("edzbot.lock","runtime.lock"):
            fd=os.open(DATA/name,os.O_RDWR|os.O_NOFOLLOW)
            fds.append(fd)
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
        root=BASE/"acceptance-backups"
        root.mkdir(mode=0o700,exist_ok=True)
        require(root.resolve()==root and not root.is_symlink(),"Unsafe backup directory")
        stamp=dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        path=root/(label+"-"+stamp+".sqlite3")
        fd=os.open(path,os.O_CREAT|os.O_EXCL|os.O_WRONLY|os.O_NOFOLLOW,0o600)
        os.close(fd)
        src=sqlite3.connect((DATA/"state-v2.sqlite3").as_uri()+"?mode=ro",uri=True)
        dst=sqlite3.connect(path)
        try:
            src.backup(dst)
            require(dst.execute("PRAGMA integrity_check").fetchall()==[("ok",)],"Backup integrity failed")
            require(dst.execute("PRAGMA foreign_key_check").fetchone() is None,"Backup foreign key check failed")
            posted=dst.execute("SELECT count(*) FROM publish WHERE state='posted'").fetchone()[0]
        finally:
            dst.close()
            src.close()
        with path.open("rb") as f:
            os.fsync(f.fileno())
        fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        print("BACKUP_OK",path,"posted=",posted,flush=True)
    finally:
        for fd in reversed(fds):
            os.close(fd)


def create_candidate(old):
    env=env_map(old)
    env.update(FLAGS)
    h=old["HostConfig"]
    require(h["RestartPolicy"]["Name"]=="unless-stopped","Unexpected RC17 restart policy")
    require(h["LogConfig"]["Type"]=="json-file","Unexpected log driver")
    require(h.get("SecurityOpt") and all(x in ("no-new-privileges","no-new-privileges:true") for x in h["SecurityOpt"]),"Unexpected security options")
    require(set(h.get("Tmpfs") or {})=={"/tmp"},"Unexpected tmpfs configuration")
    # Private temporary file, never print the inherited tokens or API keys.
    fd,path=tempfile.mkstemp(prefix="edz-rc18-env-",dir="/run")
    try:
        with os.fdopen(fd,"w") as f:
            for k,v in env.items():
                f.write(k+"="+v+"\n")
        args=["create","--name",NEW,"--restart","unless-stopped","--read-only",
              "--memory",str(h["Memory"]),"--cpus","2",
              "--memory-swap",str(h["MemorySwap"]),
              "--network",h["NetworkMode"],
              "--log-driver",h["LogConfig"]["Type"],"--env-file",path,
              "--tmpfs","/tmp:"+h["Tmpfs"]["/tmp"]]
        for opt in h["SecurityOpt"]:
            args+=["--security-opt",opt]
        for key,value in h["LogConfig"]["Config"].items():
            args+=["--log-opt",key+"="+value]
        for bind in h["Binds"]:
            args+=["-v",bind]
        args += [NEW_IMAGE,*CMD]
        docker(*args)
    finally:
        os.unlink(path)
    new=inspect(NEW)
    assert_layout(new,NEW_IMAGE,False)
    require(new["Config"]["WorkingDir"]=="/app-rc18","Wrong source directory")
    require(env_map(new)==env,"Candidate environment differs from approved configuration")
    for key in ("Memory","MemorySwap","NanoCpus","ReadonlyRootfs","SecurityOpt","Tmpfs",
                "LogConfig","RestartPolicy","NetworkMode","CapAdd","CapDrop","PidsLimit",
                "Devices","PortBindings","Binds"):
        require(new["HostConfig"].get(key)==h.get(key),"HostConfig differs: "+key)
    print("CANDIDATE_CONFIG_OK",flush=True)


def deploy():
    old=inspect(LIVE)
    assert_layout(old,OLD_IMAGE,True)
    require(inspect(OLD,True) is None and inspect(NEW,True) is None,"Reserved container name already exists")
    image=json.loads(docker("image","inspect",NEW_IMAGE))[0]
    require(image["Config"]["Labels"]["org.opencontainers.image.revision"]==REV,"Wrong RC18 source revision")
    assert_no_other_owner({old["Id"]})
    create_candidate(old)
    print("STOPPING_RC17 (SIGINT, 120s timeout)",flush=True)
    docker("stop","--signal","SIGINT","--timeout","120",LIVE)
    stopped=inspect(LIVE)
    assert_layout(stopped,OLD_IMAGE,False)
    print("RC17_STOPPED exit=",stopped["State"]["ExitCode"],flush=True)
    assert_no_other_owner(set())
    backup("before-rc18-cutover")
    docker("update","--restart=no",LIVE)
    docker("rename",LIVE,OLD)
    docker("rename",NEW,LIVE)
    docker("start",LIVE)
    print("RC18_START_REQUESTED",flush=True)
    status()


def rollback():
    live=inspect(LIVE)
    old=inspect(OLD)
    assert_layout(old,OLD_IMAGE,False)
    assert_layout(live,NEW_IMAGE,live["State"]["Running"])
    require(inspect(NEW,True) is None,"Candidate name already occupied")
    assert_no_other_owner({live["Id"]})
    if live["State"]["Running"]:
        docker("stop","--timeout","120",LIVE)
    require(not inspect(LIVE)["State"]["Running"],"RC18 did not stop")
    assert_no_other_owner(set())
    backup("before-rc18-rollback")
    docker("update","--restart=no",LIVE)
    docker("rename",LIVE,NEW)
    docker("rename",OLD,LIVE)
    docker("update","--restart=unless-stopped",LIVE)
    docker("start",LIVE)
    print("RC17_ROLLBACK_START_REQUESTED (current database preserved)",flush=True)
    status()


def status():
    for name in (LIVE,OLD,NEW):
        c=inspect(name,True)
        if c:
            s=c["State"]
            print(name,"image="+c["Image"],"running="+str(s["Running"]),
                  "exit="+str(s["ExitCode"]),"restarts="+str(c["RestartCount"]),flush=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=("deploy","rollback","status"))
    args=parser.parse_args()
    require(os.geteuid()==0,"Run with sudo")
    os.umask(0o077)
    with open("/run/lock/oumijia-edz-runtime-install.lock","a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        try:
            {"deploy":deploy,"rollback":rollback,"status":status}[args.action]()
        except Exception as exc:
            print("ABORT:",type(exc).__name__,str(exc),flush=True)
            print("Do not start another runtime until container and lock state are checked.",flush=True)
            status()
            raise SystemExit(1) from None


if __name__=="__main__":
    main()
