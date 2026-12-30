import asyncio
import plistlib
import tempfile
from pathlib import Path

from iphone_cua import pair, web


class Broken:
    async def stop_session(self):
        raise RuntimeError("gone")


async def main():
    calls = []

    async def release(bundle):
        calls.append(bundle)

    w = web.Web(None, release=release)
    await w.close()
    assert calls == []
    w.session = Broken()
    await w.close()
    assert calls == [web.SAFARI] and w.session is None
    with tempfile.TemporaryDirectory() as d:
        p = Path(d) / "r.plist"
        p.write_bytes(plistlib.dumps({"private_key": b"x"}))
        assert pair.pin_host(p, "A") and not pair.pin_host(p, "A")
        assert plistlib.loads(p.read_bytes()) == {"private_key": b"x", "host_identifier": "A"}
        assert p.stat().st_mode & 0o777 == 0o600
    print("pair_test: PASS")


asyncio.run(main())
