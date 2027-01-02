import asyncio
import time

OsTraceService = None


def _load_pmd():
    global OsTraceService
    if OsTraceService is None:
        from pymobiledevice3.services.os_trace import OsTraceService as _ots
        OsTraceService = _ots

PROMPT_PROC = "LocalAuthenticationUIService"
KEY_NOTE = "(1008)"
TUI_KEY = "-[TUIKeyboardInputManagerMux forwardInvocation:]"
APPEARED = ("PasscodeViewController", "viewDidAppear")
SETUP_S = 1.5


class KeyLog:
    def __init__(self, rsd, proc=PROMPT_PROC):
        self.rsd = rsd
        self.proc = proc
        self.keys = 0
        self.ax_keys = 0
        self.tui_keys = 0
        self._base_ax = 0
        self._base_tui = 0
        self.events = 0
        self.pid = None
        self.flowing = asyncio.Event()
        self.appeared = asyncio.Event()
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

    def reset_count(self):
        self._base_ax = self.ax_keys
        self._base_tui = self.tui_keys
        self.keys = 0

    def diag(self):
        ax = self.ax_keys - self._base_ax
        tui = self.tui_keys - self._base_tui
        return f"ax={ax} tui={tui} ev={self.events} appeared={self.appeared.is_set()}"

    def _bump(self):
        self.keys = max(self.ax_keys - self._base_ax, self.tui_keys - self._base_tui)
        self.changed.set()

    async def _run(self):
        if OsTraceService is None:
            _load_pmd()
        pids = await OsTraceService(self.rsd).get_pid_list()
        procs = pids.get("Payload", pids)
        matches = [int(k) for k, v in procs.items() if v.get("ProcessName") == self.proc]
        self.pid = max(matches) if matches else None
        if self.pid is None:
            return
        async for e in OsTraceService(self.rsd).syslog(pid=self.pid):
            if not e.filename.endswith(self.proc):
                continue
            self.events += 1
            self.flowing.set()
            msg = e.message or ""
            if all(w in msg for w in APPEARED):
                self.appeared.set()
            if msg.startswith("Did post notification.") and KEY_NOTE in msg:
                self.ax_keys += 1
                self._bump()
            elif TUI_KEY in msg:
                self.tui_keys += 1
                self._bump()

    async def wait_flowing(self, secs):
        try:
            await asyncio.wait_for(self.flowing.wait(), secs)
            return True
        except TimeoutError:
            return False

    async def wait_ready(self, secs=1.5, seen_at=None):
        # Why: a log opened after the keypad is ready never hears it. The slowest of 3 logged keypads took 0.9 s, and a tap on one not ready costs the one answer.
        if seen_at is not None:
            secs = min(secs, max(0.0, seen_at + SETUP_S - time.time()))
        try:
            await asyncio.wait_for(self.appeared.wait(), secs)
            await asyncio.sleep(0.12)
        except TimeoutError:
            pass

    async def wait_keys(self, target, secs, settle=0.06):
        end = time.time() + secs
        while self.keys < target and time.time() < end:
            self.changed.clear()
            try:
                await asyncio.wait_for(self.changed.wait(), max(0.05, end - time.time()))
            except TimeoutError:
                pass
        await asyncio.sleep(settle)
        return self.keys
