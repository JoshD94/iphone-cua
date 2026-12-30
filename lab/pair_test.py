import asyncio
import plistlib
import tempfile
from pathlib import Path

from iphone_cua import daemon, pair, web
from iphone_cua.config import Config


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
    seen = []

    class FakePhone:
        def __init__(self, cfg):
            self.transport = cfg.transport
            seen.append(cfg.transport)

        async def connect(self):
            raise ConnectionError("rejected")

        async def close(self):
            pass

    pair.Phone = FakePhone
    assert await pair.works(Config(transport="auto")) is None and seen == ["rp"]
    assert daemon.busy_reply(daemon.UNREACHABLE).status_code == 503
    assert daemon.busy_reply("iPhone is unlocked (owner in use)", "r").status_code == 409
    print("pair_test: PASS")


asyncio.run(main())
