import asyncio
import time

from pymobiledevice3.services.os_trace import OsTraceService

PROMPT_PROC = "LocalAuthenticationUIService"
KEY_NOTE = "(1008)"


class KeyLog:
    def __init__(self, rsd, proc=PROMPT_PROC):
        self.rsd = rsd
        self.proc = proc
        self.keys = 0
        self.pid = None
        self.flowing = asyncio.Event()
        self.changed = asyncio.Event()
        self.task = None

    async def __aenter__(self):
        self.task = asyncio.create_task(self._run(), name="keylog")
        return self

    async def __aexit__(self, *exc):
        self.task.cancel()
        await asyncio.wait([self.task], timeout=3)
        if self.task.done() and not self.task.cancelled():
            self.task.exception()
        return False

    def open(self):
        return self.task is not None and not self.task.done()

    async def _run(self):
        pids = await OsTraceService(self.rsd).get_pid_list()
        procs = pids.get("Payload", pids)
        self.pid = next((int(k) for k, v in procs.items() if v.get("ProcessName") == self.proc), None)
        if self.pid is None:
            return
        async for e in OsTraceService(self.rsd).syslog(pid=self.pid):
            if not e.filename.endswith(self.proc):
                continue
            self.flowing.set()
            if e.message.startswith("Did post notification.") and KEY_NOTE in e.message:
                self.keys += 1
                self.changed.set()

    async def wait_flowing(self, secs):
        try:
            await asyncio.wait_for(self.flowing.wait(), secs)
            return True
        except TimeoutError:
            return False

    async def wait_keys(self, target, secs, settle=0.3):
        end = time.time() + secs
        while self.keys < target and time.time() < end:
            self.changed.clear()
            try:
                await asyncio.wait_for(self.changed.wait(), max(0.05, end - time.time()))
            except TimeoutError:
                pass
        await asyncio.sleep(settle)
        return self.keys
