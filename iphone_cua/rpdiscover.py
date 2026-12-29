import asyncio
import json
import os
import resource
import struct
import tempfile

from .config import STATE

CACHE = STATE / "rp_port.json"
FIRST = 49152
LAST = 65535
HELLO = {"message": {"plain": {"_0": {"request": {"_0": {"handshake": {"_0": {
    "hostOptions": {"attemptPairVerify": True}, "wireProtocolVersion": 19}}}}}}},
    "originatedBy": "host", "sequenceNumber": 0}
_HELLO_BODY = json.dumps(HELLO).encode()
_HELLO_PKT = b"RPPairing" + struct.pack(">H", len(_HELLO_BODY)) + _HELLO_BODY


def cached(host):
    try:
        return int(json.loads(CACHE.read_text()).get(host) or 0)
    except Exception:
        return 0


def remember(host, port):
    try:
        data = json.loads(CACHE.read_text())
    except Exception:
        data = {}
    data[host] = port
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=CACHE.parent, prefix=".rp_port.")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(data))
        os.chmod(tmp, 0o600)
        os.replace(tmp, CACHE)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


async def speaks_rp(host, port, timeout=2.0):
    writer = None
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
        if writer.get_extra_info("sockname") == writer.get_extra_info("peername"):
            return False
        writer.write(_HELLO_PKT)
        await writer.drain()
        return await asyncio.wait_for(reader.readexactly(9), max(timeout, 0.5)) == b"RPPairing"
    except Exception:
        return False
    finally:
        if writer:
            writer.close()


def _width(want=600):
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    if soft < want + 64:
        target = want + 64 if hard == resource.RLIM_INFINITY else min(want + 64, hard)
        try:
            resource.setrlimit(resource.RLIMIT_NOFILE, (target, hard))
            soft = target
        except (ValueError, OSError):
            pass
    return max(16, min(want, soft - 64))


async def scan(host, lo=FIRST, hi=LAST, width=600, timeout=1.5):
    if lo > hi:
        return 0
    ports = iter(range(lo, hi + 1))
    n_workers = min(_width(width), hi - lo + 1)
    found = 0
    tasks = []

    async def worker():
        nonlocal found
        while not found:
            port = next(ports, None)
            if port is None:
                return
            if await speaks_rp(host, port, timeout):
                found = port
                for t in tasks:
                    if not t.done() and t is not asyncio.current_task():
                        t.cancel()
                return

    tasks = [asyncio.create_task(worker()) for _ in range(n_workers)]
    await asyncio.gather(*tasks, return_exceptions=True)
    return found


async def find_port(host, configured=0, scans=2):
    tried = list(dict.fromkeys(p for p in (configured, cached(host), FIRST) if p))
    if len(tried) == 1:
        if await speaks_rp(host, tried[0]):
            return tried[0]
    elif tried:
        pending = {asyncio.create_task(speaks_rp(host, p)): p for p in tried}
        try:
            while pending:
                done, _ = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                for t in done:
                    port = pending.pop(t)
                    if not t.cancelled() and t.exception() is None and t.result():
                        return port
        finally:
            for t in pending:
                t.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
    for _ in range(scans):
        port = await scan(host)
        if port:
            remember(host, port)
            return port
    raise ConnectionError(f"no RemotePairing listener on {host} (tried {tried} and ports {FIRST}-{LAST})")
