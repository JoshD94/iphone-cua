import asyncio
import tempfile
from pathlib import Path

from iphone_cua import rpdiscover
from lab import clock


async def serve(reply, delay=0.0):
    async def handle(reader, writer):
        await reader.read(64)
        if delay:
            await asyncio.sleep(delay)
        if reply:
            writer.write(reply)
            await writer.drain()
        writer.close()
    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1]


async def main():
    import time
    rpdiscover.CACHE = Path(tempfile.mkdtemp()) / "rp_port.json"
    other, other_port = await serve(b"HTTP/1.1 400\r\n\r\n")
    slow, slow_port = await serve(b"HTTP/1.1 400\r\n\r\n", delay=1.5)
    rp, rp_port = await serve(b"RPPairing\x00\x02{}")
    assert await rpdiscover.speaks_rp("127.0.0.1", rp_port)
    assert not await rpdiscover.speaks_rp("127.0.0.1", other_port)
    lo, hi = min(rp_port, other_port) - 20, max(rp_port, other_port) + 20
    assert await rpdiscover.scan("127.0.0.1", lo, hi) == rp_port
    rpdiscover.remember("127.0.0.1", rp_port)
    assert rpdiscover.cached("127.0.0.1") == rp_port
    assert (rpdiscover.CACHE.stat().st_mode & 0o777) == 0o600
    assert await rpdiscover.find_port("127.0.0.1") == rp_port
    t0 = time.monotonic()
    assert await rpdiscover.find_port("127.0.0.1", configured=slow_port) == rp_port
    assert time.monotonic() - t0 < 0.8
    other.close()
    slow.close()
    rp.close()
    print("rp port discovery ok")


clock.run(main())
