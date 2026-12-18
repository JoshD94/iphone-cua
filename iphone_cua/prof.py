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
