"""Offline telemetry tests: preserve outcomes, exceptions and lock semantics."""
import asyncio
import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from edzbot.performance_v18 import Profiler, note_proof_read
from edzbot.hash_proof_v6 import compare_ranges


class PerformanceV18(unittest.IsolatedAsyncioTestCase):
    def setup_profiler(self, enabled=True):
        self.now=0
        self.io=dict(rchar=100,wchar=10,read_bytes=20,write_bytes=5)
        return Profiler(enabled,clock=lambda:self.now,io_reader=lambda:dict(self.io))

    async def test_disabled_passthrough(self):
        p=self.setup_profiler(False)
        async def op():
            note_proof_read(123)
            return "posted"
        self.assertEqual(await p.run("worker",op),"posted")
        self.assertEqual(p.snapshot(),{"enabled":False})
        self.assertEqual(p.workers,{})
        self.assertIs(type(p.lock("local")),asyncio.Lock)

    async def test_worker_counts_and_io_delta(self):
        p=self.setup_profiler()
        async def op():
            self.now+=2
            note_proof_read(11)
            return "posted"
        async def idle():
            self.now+=1
            return None
        self.assertEqual(await p.run("verifier1",op),"posted")
        await p.run("verifier1",idle)
        self.io["rchar"]+=30
        a=p.snapshot()
        row=a["workers"]["verifier1"]
        self.assertEqual((row["calls"],row["nonidle"],row["idle"],row["seconds"],row["max_seconds"],row["proof_local_bytes"]),(2,1,1,3,2,11))
        self.assertEqual(a["process_io_delta"]["rchar"],30)
        self.assertEqual(a["io_interval_seconds"],3)
        self.assertEqual(p.snapshot()["process_io_delta"]["rchar"],0)

    async def test_errors_and_cancel_propagate(self):
        p=self.setup_profiler()
        async def bad():
            raise ValueError("test")
        with self.assertRaises(ValueError):
            await p.run("bad",bad)
        async def cancelled():
            raise asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await p.run("cancelled",cancelled)
        a=p.snapshot()["workers"]
        self.assertEqual(a["bad"]["errors"],1)
        self.assertEqual(a["cancelled"]["cancelled"],1)
        self.assertIsNone(a["cancelled"]["inflight_seconds"])

    async def test_lock_wait_hold_and_cancel(self):
        p=self.setup_profiler()
        lock=p.lock("verify")
        async with lock:
            task=asyncio.create_task(lock.acquire())
            await asyncio.sleep(0)
            self.now=2
            self.assertEqual(lock.snapshot()["waiters"],1)
            self.assertEqual(lock.snapshot()["current_hold_seconds"],2)
        self.now=3
        await task
        self.now=5
        lock.release()
        a=lock.snapshot()
        self.assertEqual(a["acquisitions"],2)
        self.assertEqual(a["wait_seconds"],3)
        self.assertEqual(a["hold_seconds"],4)
        async with lock:
            task=asyncio.create_task(lock.acquire())
            await asyncio.sleep(0)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertEqual(lock.snapshot()["waiters"],0)
        self.assertFalse(lock.locked())

    async def test_proof_bytes_are_attributed_to_worker(self):
        p=self.setup_profiler()
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"one.edz"
            data=b"abcdef"
            path.write_bytes(data)
            digest=hashlib.sha256(data).digest()
            async def fetch(offset):
                return [SimpleNamespace(offset=0,limit=len(data),hash=digest)]
            async def op():
                await compare_ranges(fetch,path,len(data),digest.hex(),lambda:None)
                return "posted"
            await p.run("verifier1",op)
            self.assertEqual(p.snapshot()["workers"]["verifier1"]["proof_local_bytes"],6)
            self.assertNotIn("verifier2",p.workers)

    async def test_unavailable_io_and_counter_reset(self):
        p=self.setup_profiler()
        self.io["rchar"]=1
        self.assertIsNone(p.snapshot()["process_io_delta"])
        p.io_reader=lambda:None
        self.assertIsNone(p.snapshot()["process_io_delta"])


    async def test_v19_lock_owner_and_max_hold(self):
        p=self.setup_profiler()
        lock=p.lock("local")
        async def op():
            async with lock:
                self.now+=3
                snap=lock.snapshot()
                self.assertEqual(snap["owner"],"cleanup")
                self.assertEqual(snap["current_hold_seconds"],3)
        await p.run("cleanup",op)
        snap=lock.snapshot()
        self.assertIsNone(snap["owner"])
        self.assertEqual(snap["last_owner"],"cleanup")
        self.assertEqual(snap["max_hold_seconds"],3)
        async def other():
            async with lock:
                self.now+=1
                self.assertEqual(lock.snapshot()["owner"],"processor")
        await p.run("processor",other)
        self.assertEqual(lock.snapshot()["max_hold_seconds"],3)
        self.assertEqual(lock.snapshot()["last_owner"],"processor")

    async def test_v19_thread_hash_attribution(self):
        from edzbot.archive import sha256_file
        p=self.setup_profiler()
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/"test.edz"
            data=b"abc"*100
            path.write_bytes(data)
            async def op():
                return await asyncio.to_thread(sha256_file,path)
            for name in ("cleanup","scratch_cleanup","processor"):
                self.assertEqual(await p.run(name,op),hashlib.sha256(data).hexdigest())
            rows=p.snapshot()["workers"]
            for name in ("cleanup","scratch_cleanup","processor"):
                self.assertEqual(rows[name]["archive_hash_bytes"],len(data))
                self.assertEqual(rows[name]["proof_local_bytes"],0)
            sha256_file(path)
            self.assertEqual(p.snapshot()["workers"]["cleanup"]["archive_hash_bytes"],len(data))
