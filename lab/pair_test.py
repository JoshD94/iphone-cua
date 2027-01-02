import plistlib
import tempfile
from pathlib import Path

from iphone_cua import daemon, pair, web
from iphone_cua.config import Config
from lab import clock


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
    closed = []

    class FakeWeb:
        async def run(self, step):
            return "ran"

        async def close(self):
            closed.append(1)

    daemon.web = FakeWeb()
    daemon.consent_active = lambda: True
    assert await daemon.web_run({}) == "ran" and closed == []
    daemon.consent_active = lambda: False
    assert await daemon.web_run({}) == "ran" and closed == [1]

    class Unpaired:
        paired = False
        udid = "x"

        async def close(self):
            closed.append("ld")

    async def unpaired(*a, **k):
        return Unpaired()

    async def no_record(*a, **k):
        return None

    pair.create_using_usbmux = pair.create_using_tcp = unpaired
    pair.get_preferred_pair_record = no_record
    try:
        await pair.lockdown(Config(udid="x"), ["h"])
        raise AssertionError("accepted an unpaired phone")
    except ConnectionError:
        assert closed == [1, "ld", "ld"]
    print("pair_test: PASS")


clock.run(main())
