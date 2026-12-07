"""Offline shutdown tests, including actual SIGTERM on the test process."""
import asyncio
import os
import signal
import unittest

from edzbot.shutdown_v18 import Shutdown, supervise_startup, drain_workers


class FakeWriter:
    def __init__(self,pending):
        self.pending=list(pending)
        self.flushed=[]
    async def run_once(self):
        self.flushed.append(self.pending.pop(0))
        return 1


class ShutdownV18(unittest.IsolatedAsyncioTestCase):
    async def test_sigterm_wakes_long_sleep(self):
        stop=Shutdown()
        previous=signal.getsignal(signal.SIGTERM)
        with stop.signals():
            os.kill(os.getpid(),signal.SIGTERM)
            await asyncio.wait_for(stop.sleep(3600),2)
            self.assertTrue(stop.requested)
        self.assertEqual(signal.getsignal(signal.SIGTERM),previous)

    async def test_startup_cancelled_before_ready(self):
        stop=Shutdown()
        entered=asyncio.Event()
        exited=asyncio.Event()
        async def startup():
            entered.set()
            try:
                await asyncio.sleep(3600)
            finally:
                exited.set()
        task=asyncio.create_task(supervise_startup(stop,startup()))
        await entered.wait()
        stop.request()
        await asyncio.wait_for(task,1)
        self.assertTrue(exited.is_set())

    async def test_ready_runtime_not_cancelled_by_supervisor(self):
        stop=Shutdown()
        entered=asyncio.Event()
        finished=[]
        async def runtime():
            stop.ready=True
            entered.set()
            await stop.sleep(3600)
            finished.append(True)
        task=asyncio.create_task(supervise_startup(stop,runtime()))
        await entered.wait()
        stop.request()
        await asyncio.wait_for(task,1)
        self.assertEqual(finished,[True])

    async def test_workers_finish_before_receipts_drain(self):
        stop=Shutdown()
        writer=FakeWriter([])
        paused=[]
        events=[]
        async def producer():
            await stop.event.wait()
            await asyncio.sleep(0)
            writer.pending.append("positive_receipt")
        scanner=asyncio.create_task(asyncio.sleep(3600))
        worker=asyncio.create_task(producer())
        stop.request()
        ok=await drain_workers(stop,[scanner,worker],scanner,writer,
                               lambda:paused.append(True),lambda **x:events.append(x),grace=1)
        self.assertTrue(ok)
        self.assertTrue(scanner.cancelled())
        self.assertTrue(worker.done())
        self.assertEqual(writer.flushed,["positive_receipt"])
        self.assertEqual(paused,[True,True])
        self.assertEqual(events[-1]["state"],"workers_drained")

    async def test_timeout_keeps_durable_receipts_for_recovery(self):
        stop=Shutdown()
        writer=FakeWriter(["positive_receipt"])
        events=[]
        worker=asyncio.create_task(asyncio.sleep(3600))
        stop.request()
        ok=await drain_workers(stop,[worker],None,writer,lambda:None,
                               lambda **x:events.append(x),grace=0.01)
        self.assertFalse(ok)
        self.assertTrue(worker.cancelled())
        self.assertEqual(writer.pending,["positive_receipt"])
        self.assertEqual(writer.flushed,[])
        self.assertEqual(events[-1]["state"],"recovery_required")

    async def test_receipt_flush_error_preserves_pending(self):
        stop=Shutdown()
        events=[]
        writer=FakeWriter(["positive_receipt"])
        async def bad():
            raise OSError("disk")
        writer.run_once=bad
        worker=asyncio.create_task(asyncio.sleep(0))
        stop.request()
        ok=await drain_workers(stop,[worker],None,writer,lambda:None,
                               lambda **x:events.append(x),grace=1)
        self.assertFalse(ok)
        self.assertEqual(writer.pending,["positive_receipt"])
        self.assertEqual(events[-1]["state"],"receipt_recovery_required")

    async def test_unexpected_worker_failure_propagates(self):
        stop=Shutdown()
        async def fail():
            raise ValueError("worker failure")
        worker=asyncio.create_task(fail())
        with self.assertRaisesRegex(ValueError,"worker failure"):
            await drain_workers(stop,[worker],None,None,lambda:None,lambda **x:None,grace=1)
