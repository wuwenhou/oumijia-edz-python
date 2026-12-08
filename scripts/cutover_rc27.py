"""Controlled RC25 -> RC26 cutover and rollback; never restore stale SQLite.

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
import http.client
import socket
from urllib.parse import urlencode

LIVE="edz-v2-production"
OLD="edz-v2-production-rc26-rollback"
NEW="edz-v2-production-rc27-candidate"
LEGACY="edz-v2-production-rc17-rollback"
LEGACY_IMAGE="sha256:d96c52f8584eff079c7ed8f2bdd240223c56fdfa658acb0ce2eb1db604fc5607"
OLD_IMAGE=None
OLD_REV="3d3c630b092958cb692578ce82c59fbb7b753fc0"
NEW_IMAGE=None
ACCEPTED_TAG="oumijia/edz-production-v2:3d3c630b0929"
LEGACY25="edz-v2-production-rc25-rollback"
LEGACY25_IMAGE="sha256:2a625e9037e219207372b5227f5f579538ec5a5a15c71b5154b3a03e536edd81"
LEGACY24="edz-v2-production-rc24-rollback"
LEGACY24_IMAGE="sha256:731c3d00608aaab5b8b8cc834c627e4db90e8c14580f9a741e5bf6334f20df87"
LEGACY23="edz-v2-production-rc23-rollback"
LEGACY23_IMAGE="sha256:1dcff648062ca215717a886ee80c1145fe70b6773daacfa0e15d7a7bb95f411b"
LEGACY22="edz-v2-production-rc22-rollback"
LEGACY22_IMAGE="sha256:be9c1e2b97240d6c7bab8a58b8ed996e33972549493f255396f3ae05e952beb1"
LEGACY21="edz-v2-production-rc21-rollback"
LEGACY21_IMAGE="sha256:1f6898936fdd00d863ddec9e46e47b2fc55eab395d8fb6ee0dda18e5b2682580"
LEGACY20="edz-v2-production-rc20-rollback"
LEGACY20_IMAGE="sha256:4609ba7bbe4d498f0ea6edb210be3a55ff90e146178993a022e05d35d21d25ba"
LEGACY19="edz-v2-production-rc19-rollback"
LEGACY19_IMAGE="sha256:529fe7640a3c435b15ef9389d0bca48e8e1c028cad6168d3851abbf12ecfeea5"
LEGACY18="edz-v2-production-rc18-rollback"
LEGACY18_IMAGE="sha256:0e2551ec42ed846b25fe0c696f223799e89b0d4853c0d10135d7b219e3d44da7"
REV="929f309589da8a1225dc1db6ca7d2016907fa0bb"
BASE=Path("/opt/oumijia/edz")
DATA=BASE/"data"
CMD=["python","-m","edzbot.production_runtime_v2"]
FLAGS={"PYTHONPATH":"/app-rc27"}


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


def environment_groups(entries):
    # Retain order of repeated values for each key. Never print values or keys.
    groups={}
    for entry in entries:
        require(isinstance(entry,str) and "=" in entry and "\x00" not in entry,
                "Invalid environment entry")
        key,value=entry.split("=",1)
        require(bool(key),"Empty environment key")
        groups.setdefault(key,[]).append(value)
    return groups


def candidate_env(old):
    entries=old["Config"]["Env"]
    groups=environment_groups(entries)
    print("ENV_LAYOUT entries=",len(entries),
          "duplicate_keys=",sum(len(v)>1 for v in groups.values()),
          "multiline_values=",sum("\n" in v or "\r" in v for vs in groups.values() for v in vs),
          flush=True)
    # Do not normalize, strip or rewrite unmodified credentials/configuration.
    result=[entry for entry in entries if entry.split("=",1)[0] not in FLAGS]
    return result+[k+"="+v for k,v in FLAGS.items()]


def equivalent_env(expected,actual):
    # Distinct-key ordering is irrelevant. Identical repeated values may be
    # normalized by Docker; conflicting duplicates must retain exact ordering.
    def normalized(entries):
        return {k:vs[:1] if all(v==vs[0] for v in vs) else vs
                for k,vs in environment_groups(entries).items()}
    return normalized(expected)==normalized(actual)


class UnixHTTP(http.client.HTTPConnection):
    def __init__(self):
        super().__init__("localhost",timeout=30)

    def connect(self):
        self.sock=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect("/var/run/docker.sock")


def engine(method,path,payload=None):
    conn=UnixHTTP()
    try:
        body=None if payload is None else json.dumps(payload).encode("utf-8")
        conn.request(method,path,body=body,headers={"Content-Type":"application/json"})
        response=conn.getresponse()
        data=response.read()
        # Engine error body may include configuration; never print it.
        require(200<=response.status<300,"Docker Engine API HTTP "+str(response.status))
        return json.loads(data) if data else None
    finally:
        conn.close()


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


def host_config_differences(expected,actual):
    """Only normalize Docker's unset/false OOM-killer flag; reject other changes."""
    different=[]
    for key in sorted(set(expected)|set(actual)):
        before,after=expected.get(key),actual.get(key)
        if key=="OomKillDisable":
            if (before is None or before is False) and (after is None or after is False):
                continue
            if before is True and after is True:
                continue
            different.append(key)
        elif before!=after:
            different.append(key)
    return different


def validate_candidate(old,new):
    assert_layout(new,NEW_IMAGE,False)
    require(new["Config"]["WorkingDir"]=="/app-rc27","Wrong source directory")
    require(new["Config"]["Labels"].get("org.opencontainers.image.revision")==REV,
            "Wrong candidate source revision")
    require(equivalent_env(candidate_env(old),new["Config"]["Env"]),
            "Candidate environment differs; no cutover")
    h=old["HostConfig"]
    expected=dict(h)
    expected["RestartPolicy"]={"Name":"no","MaximumRetryCount":0}
    actual=new["HostConfig"]
    print("OOM_POLICY old=",json.dumps(expected.get("OomKillDisable")),
          "candidate=",json.dumps(actual.get("OomKillDisable")),flush=True)
    different=host_config_differences(expected,actual)
    require(not different,"HostConfig differs: "+",".join(different))
    for key in ("User","Cmd","Entrypoint","Healthcheck","ExposedPorts","Volumes",
                "StopSignal","StopTimeout","Tty","OpenStdin"):
        require(new["Config"].get(key)==old["Config"].get(key),"Config differs: "+key)
    require(new["State"]["Status"]=="created","Candidate has already been started")
    print("CANDIDATE_CONFIG_OK",flush=True)


def create_candidate(old):
    h=old["HostConfig"]
    require(h["RestartPolicy"]["Name"]=="unless-stopped","Unexpected RC26 restart policy")
    require(h["LogConfig"]["Type"]=="json-file","Unexpected log driver")
    require(h.get("SecurityOpt") and all(x in ("no-new-privileges","no-new-privileges:true") for x in h["SecurityOpt"]),"Unexpected security options")
    require(set(h.get("Tmpfs") or {})=={"/tmp"},"Unexpected tmpfs configuration")
    # JSON preserves newlines and exact values. No secret in argv or env file.
    info=engine("GET","/info")
    require(info.get("ID")==docker("info","--format","{{.ID}}"),
            "Docker CLI and Engine socket do not refer to the same daemon")
    config=dict(old["Config"])
    # Docker-generated default hostnames must not be copied from an old ID.
    if config.get("Hostname")==old["Id"][:12]:
        config["Hostname"]=""
    config.update(Image=NEW_IMAGE,WorkingDir="/app-rc27",Env=candidate_env(old))
    config["Labels"]={**(config.get("Labels") or {}),"org.opencontainers.image.revision":REV}
    config["HostConfig"]={**h,"RestartPolicy":{"Name":"no","MaximumRetryCount":0}}
    engine("POST","/containers/create?"+urlencode({"name":NEW}),config)
    validate_candidate(old,inspect(NEW))


def preflight():
    legacy25=inspect(LEGACY25)
    assert_layout(legacy25,LEGACY25_IMAGE,False)
    require(legacy25["HostConfig"]["RestartPolicy"]["Name"]=="no","RC25 rollback must remain stopped")
    legacy24=inspect(LEGACY24)
    assert_layout(legacy24,LEGACY24_IMAGE,False)
    require(legacy24["HostConfig"]["RestartPolicy"]["Name"]=="no","RC24 rollback must remain stopped")
    legacy23=inspect(LEGACY23)
    assert_layout(legacy23,LEGACY23_IMAGE,False)
    require(legacy23["HostConfig"]["RestartPolicy"]["Name"]=="no","RC23 rollback must remain stopped")
    legacy22=inspect(LEGACY22)
    assert_layout(legacy22,LEGACY22_IMAGE,False)
    require(legacy22["HostConfig"]["RestartPolicy"]["Name"]=="no","RC22 rollback must remain stopped")
    legacy21=inspect(LEGACY21)
    assert_layout(legacy21,LEGACY21_IMAGE,False)
    require(legacy21["HostConfig"]["RestartPolicy"]["Name"]=="no","RC21 rollback must remain stopped")
    legacy20=inspect(LEGACY20)
    assert_layout(legacy20,LEGACY20_IMAGE,False)
    require(legacy20["HostConfig"]["RestartPolicy"]["Name"]=="no","RC20 rollback must remain stopped")
    legacy19=inspect(LEGACY19)
    assert_layout(legacy19,LEGACY19_IMAGE,False)
    require(legacy19["HostConfig"]["RestartPolicy"]["Name"]=="no","RC19 rollback must remain stopped")
    legacy18=inspect(LEGACY18)
    assert_layout(legacy18,LEGACY18_IMAGE,False)
    require(legacy18["HostConfig"]["RestartPolicy"]["Name"]=="no","RC18 rollback must remain stopped")
    legacy=inspect(LEGACY)
    assert_layout(legacy,LEGACY_IMAGE,False)
    require(legacy["HostConfig"]["RestartPolicy"]["Name"]=="no","RC17 rollback must remain stopped")
    old=inspect(LIVE)
    assert_layout(old,OLD_IMAGE,True)
    old_image=json.loads(docker("image","inspect",OLD_IMAGE))[0]
    require(old_image["Id"]==OLD_IMAGE,"Wrong RC26 image identity")
    require(old_image["Config"]["Labels"].get("org.opencontainers.image.revision")==OLD_REV,"Live image is not the accepted RC26 source")
    require(old_image["Config"]["WorkingDir"]=="/app-rc26","Live image is not RC26")
    require(inspect(OLD,True) is None,"Rollback name already exists")
    image=json.loads(docker("image","inspect",NEW_IMAGE))[0]
    require(image["Id"]==NEW_IMAGE,"Wrong RC26 image identity")
    require(image["Config"]["Labels"]["org.opencontainers.image.revision"]==REV,"Wrong RC27 source revision")
    require(image["Config"]["WorkingDir"]=="/app-rc27","Wrong RC27 image workdir")
    require("EDZ_ACK_COMMIT_V24=true" in old["Config"]["Env"],"RC26 ACK mode must be enabled")
    assert_no_other_owner({old["Id"]})
    require(shutil.disk_usage(DATA).free>=21*1024**3,"Insufficient free space for RC27 preparation (21 GiB)")
    candidate=inspect(NEW,True)
    if candidate is None:
        create_candidate(old)
    else:
        validate_candidate(old,candidate)
    status()
    print("PREFLIGHT_COMPLETE: RC26 RUNNING; RC27 NEVER STARTED",flush=True)


def deploy():
    preflight()
    old=inspect(LIVE)
    assert_layout(old,OLD_IMAGE,True)
    validate_candidate(old,inspect(NEW))
    print("STOPPING_RC26 (SIGTERM, 120s timeout)",flush=True)
    docker("stop","--signal","SIGTERM","--timeout","120",LIVE)
    stopped=inspect(LIVE)
    assert_layout(stopped,OLD_IMAGE,False)
    print("RC26_STOPPED exit=",stopped["State"]["ExitCode"],"oom=",stopped["State"]["OOMKilled"],flush=True)
    if stopped["State"]["ExitCode"]!=0:
        raise RuntimeError("RC26 did not exit cleanly; cutover refused, inspect before restarting")
    assert_no_other_owner(set())
    backup("before-rc27-cutover")
    docker("update","--restart=no",LIVE)
    docker("rename",LIVE,OLD)
    docker("rename",NEW,LIVE)
    docker("start",LIVE)
    docker("update","--restart=unless-stopped",LIVE)
    print("RC27_START_REQUESTED",flush=True)
    status()


def rollback():
    live=inspect(LIVE)
    old=inspect(OLD)
    assert_layout(old,OLD_IMAGE,False)
    require(old["HostConfig"]["RestartPolicy"]["Name"]=="no","RC26 rollback restart policy changed")
    legacy25=inspect(LEGACY25)
    assert_layout(legacy25,LEGACY25_IMAGE,False)
    require(legacy25["HostConfig"]["RestartPolicy"]["Name"]=="no","RC25 rollback must remain stopped")
    legacy24=inspect(LEGACY24)
    assert_layout(legacy24,LEGACY24_IMAGE,False)
    require(legacy24["HostConfig"]["RestartPolicy"]["Name"]=="no","RC24 rollback must remain stopped")
    legacy23=inspect(LEGACY23)
    assert_layout(legacy23,LEGACY23_IMAGE,False)
    require(legacy23["HostConfig"]["RestartPolicy"]["Name"]=="no","RC23 rollback must remain stopped")
    legacy22=inspect(LEGACY22)
    assert_layout(legacy22,LEGACY22_IMAGE,False)
    require(legacy22["HostConfig"]["RestartPolicy"]["Name"]=="no","RC22 rollback must remain stopped")
    assert_layout(inspect(LEGACY),LEGACY_IMAGE,False)
    assert_layout(inspect(LEGACY18),LEGACY18_IMAGE,False)
    assert_layout(inspect(LEGACY19),LEGACY19_IMAGE,False)
    assert_layout(inspect(LEGACY20),LEGACY20_IMAGE,False)
    legacy21=inspect(LEGACY21)
    assert_layout(legacy21,LEGACY21_IMAGE,False)
    require(legacy21["HostConfig"]["RestartPolicy"]["Name"]=="no","RC21 rollback must remain stopped")
    assert_layout(live,NEW_IMAGE,live["State"]["Running"])
    require(inspect(NEW,True) is None,"Candidate name already occupied")
    assert_no_other_owner({live["Id"]})
    if live["State"]["Running"]:
        docker("stop","--timeout","120",LIVE)
    require(not inspect(LIVE)["State"]["Running"],"RC27 did not stop")
    assert_no_other_owner(set())
    # RC26 and RC27 use the same typed ACK schema and cleanup logic.
    backup("before-rc27-rollback")
    docker("update","--restart=no",LIVE)
    docker("rename",LIVE,NEW)
    docker("rename",OLD,LIVE)
    docker("update","--restart=unless-stopped",LIVE)
    docker("start",LIVE)
    print("RC26_ROLLBACK_START_REQUESTED (current database preserved)",flush=True)
    status()


def status():
    for name in (LIVE,OLD,NEW,LEGACY25,LEGACY24,LEGACY23,LEGACY22,LEGACY21,LEGACY20,LEGACY19,LEGACY18,LEGACY):
        c=inspect(name,True)
        if c:
            s=c["State"]
            print(name,"image="+c["Image"],"running="+str(s["Running"]),
                  "exit="+str(s["ExitCode"]),"restarts="+str(c["RestartCount"]),flush=True)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action",choices=("preflight","deploy","rollback","status"))
    parser.add_argument("--image",required=True,help="Exact RC27 SHA256 image ID from successful prepare output")
    parser.add_argument("--old-image",required=True,help="Exact running RC26 image ID from Docker inspect")
    args=parser.parse_args()
    global OLD_IMAGE,NEW_IMAGE
    import re
    require(re.fullmatch(r"sha256:[0-9a-f]{64}",args.image),"Expected exact RC27 image ID")
    require(re.fullmatch(r"sha256:[0-9a-f]{64}",args.old_image),"Expected exact RC26 image ID")
    require(args.image==docker("image","inspect","-f","{{.Id}}",ACCEPTED_TAG),"Image differs from locally prepared RC27 tag")
    current=inspect(LIVE)
    if args.action in ("preflight","deploy"):
        require(current["Image"]==args.old_image,"Live container image changed; refresh preflight")
        old_meta=json.loads(docker("image","inspect",args.old_image))[0]
    else:
        require(current["Image"]==args.image,"Live container is not the accepted RC27 image")
        old_container=inspect(OLD)
        require(old_container["Image"]==args.old_image,"RC26 rollback container image changed")
        old_meta=json.loads(docker("image","inspect",args.old_image))[0]
    require(old_meta["Config"]["Labels"].get("org.opencontainers.image.revision")==OLD_REV and old_meta["Config"]["WorkingDir"]=="/app-rc26","Rollback image is not accepted RC26")
    OLD_IMAGE=args.old_image
    NEW_IMAGE=args.image
    require(os.geteuid()==0,"Run with sudo")
    os.umask(0o077)
    with open("/run/lock/oumijia-edz-runtime-install.lock","a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        try:
            {"preflight":preflight,"deploy":deploy,"rollback":rollback,"status":status}[args.action]()
        except Exception as exc:
            print("ABORT:",type(exc).__name__,str(exc),flush=True)
            print("Do not start another runtime until container and lock state are checked.",flush=True)
            status()
            raise SystemExit(1) from None


if __name__=="__main__":
    main()
