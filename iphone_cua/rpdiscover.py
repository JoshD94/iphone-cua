import asyncio
import json
import resource
import struct

from .config import STATE

CACHE = STATE / "rp_port.json"
FIRST = 49152
LAST = 65535
HELLO = {"message": {"plain": {"_0": {"request": {"_0": {"handshake": {"_0": {
    "hostOptions": {"attemptPairVerify": True}, "wireProtocolVersion": 19}}}}}}},
    "originatedBy": "host", "sequenceNumber": 0}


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
    CACHE.write_text(json.dumps(data))


async def speaks_rp(host, port, timeout=2.0):
    writer = None
    try:
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
        body = json.dumps(HELLO).encode()
        writer.write(b"RPPairing" + struct.pack(">H", len(body)) + body)
        await writer.drain()
        return await asyncio.wait_for(reader.readexactly(9), timeout) == b"RPPairing"
    except Exception:
        return False
    finally:
        if writer:
            writer.close()


async def _open(host, port, sem, timeout):
    async with sem:
        try:
            _, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
            writer.close()
            return port
        except Exception:
            return None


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
    sem = asyncio.Semaphore(_width(width))
    found = await asyncio.gather(*(_open(host, p, sem, timeout) for p in range(lo, hi + 1)))
    for port in (p for p in found if p):
        if await speaks_rp(host, port):
            return port
    return 0


async def find_port(host, configured=0, scans=2):
    tried = []
    for port in (configured, cached(host), FIRST):
        if port and port not in tried:
            tried.append(port)
            if await speaks_rp(host, port):
                return port
    for _ in range(scans):
        port = await scan(host)
        if port:
            remember(host, port)
            return port
    raise ConnectionError(f"no RemotePairing listener on {host} (tried {tried} and ports {FIRST}-{LAST})")
