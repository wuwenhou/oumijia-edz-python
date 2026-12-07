"""Opt-in runtime telemetry; no scheduling, database or file mutations."""
import asyncio
import contextvars
import time
from pathlib import Path

_CURRENT=contextvars.ContextVar("edz_perf_worker",default=None)
_WORKER_NAME=contextvars.ContextVar("edz_perf_worker_name",default=None)
_IO_KEYS=("rchar","wchar","read_bytes","write_bytes")


def process_io():
    """Linux process counters, not per-worker or whole-device accounting."""
    try:
        lines=Path("/proc/self/io").read_text().splitlines()
        values={k:int(v) for k,v in (line.split(":",1) for line in lines)}
        return {k:values[k] for k in _IO_KEYS}
    except (OSError,ValueError,KeyError):
        return None


def note_proof_read(size):
    row=_CURRENT.get()
    if row is not None:
        row["proof_local_bytes"]+=size


def note_archive_hash_read(size):
    row=_CURRENT.get()
    if row is not None:
        row["archive_hash_bytes"]+=size


class MeasuredLock(asyncio.Lock):
    def __init__(self,clock):
        super().__init__()
        self.clock=clock
        self.acquired=None
        self.owner=None
        self.last_owner=None
        self.max_hold_seconds=0.0
        self.waiters=0
        self.acquisitions=0
        self.wait_seconds=0.0
        self.hold_seconds=0.0
        self.max_wait_seconds=0.0

    async def acquire(self):
        start=self.clock()
        self.waiters+=1
        try:
            result=await super().acquire()
        finally:
            self.waiters-=1
        elapsed=max(0,self.clock()-start)
        self.acquisitions+=1
        self.wait_seconds+=elapsed
        self.max_wait_seconds=max(self.max_wait_seconds,elapsed)
        self.acquired=self.clock()
        self.owner=_WORKER_NAME.get()
        return result

    def release(self):
        super().release()
        if self.acquired is not None:
            elapsed=max(0,self.clock()-self.acquired)
            self.hold_seconds+=elapsed
            self.max_hold_seconds=max(self.max_hold_seconds,elapsed)
            self.last_owner=self.owner
            self.owner=None
            self.acquired=None

    def snapshot(self):
        return dict(acquisitions=self.acquisitions,waiters=self.waiters,
                    wait_seconds=round(self.wait_seconds,3),
                    hold_seconds=round(self.hold_seconds,3),
                    max_wait_seconds=round(self.max_wait_seconds,3),
                    owner=self.owner,last_owner=self.last_owner,
                    max_hold_seconds=round(self.max_hold_seconds,3),
                    current_hold_seconds=round(max(0,self.clock()-self.acquired),3)
                    if self.acquired is not None else 0)


class Profiler:
    def __init__(self,enabled=False,*,clock=time.monotonic,io_reader=process_io):
        self.enabled=enabled
        self.clock=clock
        self.io_reader=io_reader
        self.started=self.clock()
        self.previous_at=self.started
        self.previous_io=self.io_reader() if enabled else None
        self.workers={}
        self.active={}
        self.locks={}

    def lock(self,name):
        if not self.enabled:
            return asyncio.Lock()
        lock=MeasuredLock(self.clock)
        self.locks[name]=lock
        return lock

    async def run(self,name,operation):
        if not self.enabled:
            return await operation()
        row=self.workers.setdefault(name,dict(calls=0,nonidle=0,idle=0,
            errors=0,cancelled=0,seconds=0.0,max_seconds=0.0,proof_local_bytes=0,archive_hash_bytes=0))
        start=self.clock()
        self.active[name]=start
        token=_CURRENT.set(row)
        name_token=_WORKER_NAME.set(name)
        try:
            result=await operation()
            row["idle" if result in (None,False,{},[]) else "nonidle"]+=1
            return result
        except asyncio.CancelledError:
            row["cancelled"]+=1
            raise
        except BaseException:
            row["errors"]+=1
            raise
        finally:
            _WORKER_NAME.reset(name_token)
            _CURRENT.reset(token)
            self.active.pop(name,None)
            elapsed=max(0,self.clock()-start)
            row["calls"]+=1
            row["seconds"]+=elapsed
            row["max_seconds"]=max(row["max_seconds"],elapsed)

    def snapshot(self):
        if not self.enabled:
            return {"enabled":False}
        now=self.clock()
        current=self.io_reader()
        interval=max(0,now-self.previous_at)
        delta=None
        if current is not None and self.previous_io is not None:
            delta={k:current[k]-self.previous_io[k] for k in _IO_KEYS}
            if any(v<0 for v in delta.values()):
                delta=None
        self.previous_io=current
        self.previous_at=now
        return dict(enabled=True,uptime_seconds=round(now-self.started,3),
                    io_interval_seconds=round(interval,3),process_io_delta=delta,
                    workers={name:{**row,"seconds":round(row["seconds"],3),
                        "max_seconds":round(row["max_seconds"],3),
                        "inflight_seconds":round(max(0,now-self.active[name]),3)
                        if name in self.active else None} for name,row in self.workers.items()},
                    locks={name:lock.snapshot() for name,lock in self.locks.items()})
