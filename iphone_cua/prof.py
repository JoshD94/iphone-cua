import asyncio
import contextlib
import contextvars
import time

PROF = contextvars.ContextVar("prof", default=None)


def start():
    d = {}
    PROF.set(d)
    return d


def add(key, secs):
    d = PROF.get()
    if d is not None:
        d[key] = round(d.get(key, 0.0) + secs * 1000.0, 2)
        d[f"{key}#"] = d.get(f"{key}#", 0) + 1


def note(key, val):
    d = PROF.get()
    if d is not None:
        d.setdefault(key, []).append(val)


@contextlib.asynccontextmanager
async def span(key):
    t0 = time.perf_counter()
    try:
        yield
    finally:
        add(key, time.perf_counter() - t0)


async def nap(secs):
    if secs > 0:
        async with span("sleep"):
            await asyncio.sleep(secs)


def summary(d):
    return {k: v for k, v in d.items() if not k.endswith("#")} | {"calls": {k[:-1]: v for k, v in d.items() if k.endswith("#")}}


class Laps:
    def __init__(self):
        self.t0 = self.last = time.monotonic()
        self.secs = {}

    def lap(self, name):
        now = time.monotonic()
        self.secs[name] = self.secs.get(name, 0.0) + now - self.last
        self.last = now

    def total(self):
        return self.last - self.t0

    def stages(self):
        return {k: round(v, 2) for k, v in self.secs.items()}

    def line(self):
        return ", ".join(f"{k} {v:.2f}" for k, v in self.secs.items())
