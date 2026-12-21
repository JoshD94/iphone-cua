import asyncio
import json
import sys
import time

import httpx

sys.path.insert(0, ".")


class FakeWda:
    def __init__(self, focus_delay):
        self.focus_delay = focus_delay
        self.focus_at = None
        self.text = ""
        self.ok_at = time.time()
        self.base = "fake"

    def tapped(self):
        self.focus_at = time.time() + self.focus_delay

    def focused(self):
        return self.focus_at is not None and time.time() >= self.focus_at

    async def tap(self, x, y):
        self.tapped()

    async def active_element(self):
        return "el1" if self.focused() else None

    async def keyboard_up(self):
        return self.focused()

    async def attr(self, el, name):
        return {"value": self.text or "Search", "placeholderValue": "Search", "type": "XCUIElementTypeSearchField"}[name]

    async def clear(self, el):
        self.text = ""

    async def keys(self, text, frequency=None):
        for ch in text:
            if self.focused() and ch != "\n":
                self.text += ch
            await asyncio.sleep(0.03)


async def offline():
    from iphone_cua import daemon
    results = {}
    for mode in ("legacy", "new"):
        ok = 0
        for rep in range(5):
            fw = FakeWda(focus_delay=0.45)
            daemon.phone.wda = fw

            async def smart_tap(x, y, fw=fw):
                fw.tapped()
                return "hid"

            async def tap_pt(x, y, fw=fw):
                fw.tapped()

            daemon.phone.smart_tap = smart_tap
            daemon.phone.tap_pt = tap_pt
            daemon.last["targets"] = {"e2": {"x": 200, "y": 120, "label": "Search", "type": "SearchField"}}
            args = {"id": "e2", "text": "Bluetooth"}
            if mode == "legacy":
                await daemon.phone.tap_pt(200, 120)
                await asyncio.sleep(0.4)
                await fw.keys(args["text"])
            else:
                await daemon.op_type_runner(args)
            ok += fw.text == "Bluetooth"
            results.setdefault(mode, []).append(fw.text)
        print(mode, f"{ok}/5 correct", results[mode])
    assert all(t == "Bluetooth" for t in results["new"]), results
    assert any(t != "Bluetooth" for t in results["legacy"]), "fake did not reproduce the bug"
    fw = FakeWda(focus_delay=0.0)
    daemon.phone.wda = fw
    real_keys = fw.keys
    first = [True]

    async def lossy_keys(text, frequency=None):
        if first[0]:
            first[0] = False
            text = text[2:]
        await real_keys(text)

    fw.keys = lossy_keys
    fw.tapped()
    await daemon.op_type_runner({"text": "Bluetooth"})
    print("verify-and-retry:", fw.text, daemon.last["type"])
    assert fw.text == "Bluetooth" and daemon.last["type"]["retries"] == 1
    print("PASS: legacy drops leading letters, new type waits for focus and verifies")


def device(n=5):
    A = "http://127.0.0.1:8765/act"
    from iphone_cua.config import agent_headers
    c = httpx.Client(timeout=120, headers=agent_headers())

    def act(op, **a):
        t0 = time.time()
        r = c.post(A, json={"op": op, "args": a}).json()
        return r, round((time.time() - t0) * 1000)

    rows = []
    for mode in ("legacy", "new"):
        for i in range(n):
            act("open", app="Settings", via="runner")
            snap, _ = act("snapshot", via="runner")
            field = next((ln.split()[0] for ln in snap["result"].splitlines() if " search " in f" {ln} " or ln.split()[1:2] == ["search"]), None)
            r, ms = act("type", id=field, text="Bluetooth", legacy=(mode == "legacy"), via="runner")
            val = act("find", label="Bluetooth", via="runner")[0].get("result", "")
            got = next((ln for ln in act("snapshot", via="runner")[0]["result"].splitlines() if ln.split()[1:2] == ["search"]), "")
            rows.append({"mode": mode, "ms": ms, "field": got, "ok": "=Bluetooth" in got.replace(" ", ""), "prof": r.get("prof"), "find": val[:60]})
            print(json.dumps(rows[-1]), flush=True)
            act("tap", label="Cancel", via="runner")
    return rows


if __name__ == "__main__":
    if sys.argv[1:] == ["device"]:
        device()
    else:
        asyncio.run(offline())
