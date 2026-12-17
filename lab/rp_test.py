import asyncio
import tempfile
from pathlib import Path

from iphone_cua import rpdiscover


async def serve(reply):
    async def handle(reader, writer):
        await reader.read(64)
        if reply:
            writer.write(reply)
            await writer.drain()
        writer.close()
    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1]


async def main():
    rpdiscover.CACHE = Path(tempfile.mkdtemp()) / "rp_port.json"
    other, other_port = await serve(b"HTTP/1.1 400\r\n\r\n")
    rp, rp_port = await serve(b"RPPairing\x00\x02{}")
    assert await rpdiscover.speaks_rp("127.0.0.1", rp_port)
    assert not await rpdiscover.speaks_rp("127.0.0.1", other_port)
    lo, hi = min(rp_port, other_port) - 20, max(rp_port, other_port) + 20
    assert await rpdiscover.scan("127.0.0.1", lo, hi) == rp_port
    rpdiscover.remember("127.0.0.1", rp_port)
    assert rpdiscover.cached("127.0.0.1") == rp_port
    assert await rpdiscover.find_port("127.0.0.1") == rp_port
    assert await rpdiscover.find_port("127.0.0.1", configured=other_port) == rp_port
    other.close()
    rp.close()
    print("rp port discovery ok")


asyncio.run(main())
