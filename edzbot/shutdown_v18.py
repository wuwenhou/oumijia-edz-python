"""Cooperative runtime shutdown; durable state remains the recovery authority."""
import asyncio
import signal
from contextlib import contextmanager


class Shutdown:
    def __init__(self):
        self.event=asyncio.Event()
        self.ready=False

    def request(self):
        self.event.set()

    @property
    def requested(self):
        return self.event.is_set()

    async def sleep(self,seconds):
        if self.requested:
            return
        if seconds<=0:
            await asyncio.sleep(0)
            return
        try:
            await asyncio.wait_for(self.event.wait(),seconds)
        except TimeoutError:
            pass

    @contextmanager
    def signals(self):
        loop=asyncio.get_running_loop()
        installed=[]
        try:
            for sig in (signal.SIGTERM,signal.SIGINT):
                previous=signal.getsignal(sig)
                loop.add_signal_handler(sig,self.request)
                installed.append((sig,previous))
            yield
        finally:
            for sig,previous in reversed(installed):
                loop.remove_signal_handler(sig)
                signal.signal(sig,previous)


async def supervise_startup(stop, operation):
    """Allow SIGTERM during connecting/preflight as well as normal operation."""
    task=asyncio.create_task(operation)
    waiter=asyncio.create_task(stop.event.wait())
    try:
        await asyncio.wait((task,waiter),return_when=asyncio.FIRST_COMPLETED)
        if stop.requested and not stop.ready and not task.done():
            task.cancel()
            await asyncio.gather(task,return_exceptions=True)
        else:
            await task
    finally:
        waiter.cancel()
        if not task.done():
            task.cancel()
        await asyncio.gather(waiter,task,return_exceptions=True)


async def drain_workers(stop,tasks,scanner,writer,pause,log,*,grace=40):
    """Stop new iterations, then drain positive receipts only after producers exit.

    Never recover/reassign live claims here. On timeout leave durable ACKs and
    journals for exclusive startup recovery. asyncio.run still joins executor
    threads before the outer owner lock is released.
    """
    loop=asyncio.get_running_loop()
    waiter=asyncio.create_task(stop.event.wait())
    try:
        done,_=await asyncio.wait([*tasks,waiter],return_when=asyncio.FIRST_COMPLETED)
        if not stop.requested:
            for task in done:
                if task is not waiter:
                    task.result()
            raise RuntimeError("Runtime worker exited unexpectedly")
        deadline=loop.time()+grace
        log(stage="shutdown_v18",state="draining")
        # Pause admission without changing the operator's persistent preference.
        pause()
        if scanner is not None:
            scanner.cancel()
        done,pending=await asyncio.wait(tasks,timeout=max(0,deadline-loop.time()))
        errors=[t for t in done if not t.cancelled() and t.exception() is not None]
        if pending or errors:
            for task in pending:
                task.cancel()
            await asyncio.gather(*tasks,return_exceptions=True)
            pause()
            log(stage="shutdown_v18",state="recovery_required",
                cancelled_workers=len(pending),failed_workers=len(errors),
                pending_receipts=len(writer.pending) if writer is not None else 0)
            return False
        if writer is not None:
            try:
                while writer.pending:
                    remaining=deadline-loop.time()
                    if remaining<=0:
                        raise TimeoutError("Receipt drain deadline")
                    await asyncio.wait_for(writer.run_once(),remaining)
            except Exception as exc:
                log(stage="shutdown_v18",state="receipt_recovery_required",
                    reason=type(exc).__name__,pending_receipts=len(writer.pending))
                pause()
                return False
        pause()
        log(stage="shutdown_v18",state="workers_drained",pending_receipts=0)
        return True
    finally:
        waiter.cancel()
        await asyncio.gather(waiter,return_exceptions=True)
