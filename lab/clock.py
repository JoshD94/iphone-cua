"""Virtual time for the offline tests: it stands still while code runs, and once every task only waits for a timer it
jumps to that timer, so no test sleeps and a busy computer changes nothing. A loop that holds a socket, a pipe or a
child process waits for real, unless `idle()` says nobody will call."""
import asyncio
import contextlib
import faulthandler
import selectors
import time

LIMIT_S = 60
_real = {name: getattr(time, name) for name in ("time", "monotonic", "perf_counter")}
_frozen = {}
_running = 0
_ahead = 0.0
_idle = False
wakeups = 0


class _Jump(selectors.DefaultSelector):
    def select(self, timeout=None):
        global _ahead, wakeups
        wakeups += 1
        ready = super().select(0)
        if ready or (timeout is not None and timeout <= 0):
            return ready
        if timeout is None or (len(self.get_map()) > 1 and not _idle):
            began = _real["monotonic"]()
            ready = super().select(timeout)
            _ahead += _real["monotonic"]() - began
        else:
            _ahead += timeout
        return ready


class _Loop(asyncio.SelectorEventLoop):
    def __init__(self):
        super().__init__(_Jump())

    def run_forever(self):
        global _running
        if not _running:
            _frozen.update({name: real() for name, real in _real.items()})
        _running += 1
        try:
            super().run_forever()
        finally:
            _running -= 1


@contextlib.contextmanager
def idle():
    global _idle
    _idle = True
    try:
        yield
    finally:
        _idle = False


def stopwatch():
    """Seconds since this call in virtual or real time, whichever is more: code that really blocks the loop counts too."""
    virtual, real = time.monotonic(), _real["monotonic"]()
    return lambda: max(time.monotonic() - virtual, _real["monotonic"]() - real)


def run(main):
    with asyncio.Runner(loop_factory=_Loop) as runner:
        return runner.run(main)


for _name in _real:
    setattr(time, _name, lambda _name=_name: (_frozen[_name] if _running else _real[_name]()) + _ahead)
TESTCLIENT = {"backend_options": {"loop_factory": _Loop}}
faulthandler.dump_traceback_later(LIMIT_S, exit=True)
