import asyncio
import base64
import time

import httpx

from . import prof


class WdaError(Exception):
    pass


class WdaTimeout(WdaError):
    pass


MAX_GESTURE_S = 5.0


def gesture_secs(v):
    return max(0.0, min(MAX_GESTURE_S, float(v)))


READS = ("/session", "/appium/settings", "/elements", "/wda/apps/state")


class Wda:
    def __init__(self, cfg):
        self.cfg = cfg
        self.base = None
        self.sid = None
        self._client = None
        self.last = {}
        self.ok_at = 0.0
        self.has_cua = None
        self.moves = 0
        self.check = lambda: None

    @property
    def client(self):
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=httpx.Timeout(30, connect=3))
        return self._client

    @client.setter
    def client(self, value):
        self._client = value

    async def ping(self):
        async with prof.span("ping"):
            return await self._ping()

    async def _probe(self, h, timeout=0.8):
        try:
            r = await self.client.get(f"{h}/status", timeout=httpx.Timeout(timeout, connect=min(0.4, timeout)))
            if r.status_code == 200 and r.json()["value"].get("ready"):
                return h
        except Exception:
            pass
        return None

    async def _ping(self):
        if self.base:
            hit = await self._probe(self.base, timeout=1.0)
            if hit:
                self.ok_at = time.time()
                return True
        raw_hosts = [self.cfg.wda_bind_ip] if (self.cfg.transport == "rp" and self.cfg.wda_bind_ip) else list(self.cfg.wda_hosts)
        hosts = [f"http://{h}:{self.cfg.wda_port}" for h in raw_hosts if f"http://{h}:{self.cfg.wda_port}" != self.base]
        if len(hosts) == 1:
            hit = await self._probe(hosts[0], timeout=0.8)
            if hit:
                self.base = hit
                self.ok_at = time.time()
                return True
        elif hosts:
            pending = {asyncio.create_task(self._probe(h, timeout=0.8)) for h in hosts}
            hit = None
            try:
                while pending and hit is None:
                    done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_COMPLETED)
                    for t in done:
                        res = t.result()
                        if res:
                            hit = res
                            break
            finally:
                for t in pending:
                    t.cancel()
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)
            if hit:
                self.base = hit
                self.ok_at = time.time()
                return True
        self.base = None
        return False

    async def _req(self, method, path, body=None, session=True, raw=False, timeout=30, renewed=False):
        if not self.base and not await self.ping():
            raise WdaError("runner not reachable")
        if session and not self.sid:
            await self.new_session()
        self.check()
        url = f"{self.base}/session/{self.sid}{path}" if session else f"{self.base}{path}"
        t0 = time.time()
        acts = method == "POST" and path not in READS and not (path == "/cua" and (body or {}).get("do") == "look")
        self.moves += acts
        try:
            r = await self.client.request(method, url, json=body, timeout=timeout)
        except (httpx.NetworkError, httpx.ConnectTimeout, httpx.RemoteProtocolError) as e:
            if isinstance(e, (httpx.ConnectError, httpx.ConnectTimeout)):
                self.moves -= acts
            self.base = None
            self.ok_at = 0.0
            raise WdaError(f"runner not reachable ({type(e).__name__})") from e
        except httpx.TimeoutException as e:
            self.ok_at = 0.0
            raise WdaTimeout(f"the runner did not answer {path.split('?')[0]} in {timeout} s; take a snapshot before trying again") from e
        finally:
            prof.add("wda", time.time() - t0)
        self.ok_at = time.time()
        self.last = {"path": path, "ms": round((time.time() - t0) * 1000), "bytes": len(r.content)}
        if r.status_code == 404 and session and not renewed and b"invalid session" in r.content.lower():
            self.sid = None
            return await self._req(method, path, body, session, raw, timeout, renewed=True)
        if r.status_code >= 400:
            raise WdaError(f"{method} {path} -> {r.status_code}: {r.text[:300]}")
        return r if raw else r.json().get("value")

    async def new_session(self):
        r = await self._req("POST", "/session", {"capabilities": {"alwaysMatch": {"shouldWaitForQuiescence": False}}}, session=False, raw=True)
        try:
            v = r.json()
            self.sid = v.get("sessionId") or v["value"]["sessionId"]
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            raise WdaError(f"the runner gave no session: {r.text[:200]}") from e
        await self._req("POST", "/appium/settings", {"settings": {
            "snapshotMaxDepth": 28, "customSnapshotTimeout": 3, "waitForIdleTimeout": 0,
            "animationCoolOffTimeout": 0, "shouldUseCompactResponses": True}}, renewed=True)
        return self.sid

    async def close_session(self):
        if self.sid and self.base:
            try:
                await self.client.delete(f"{self.base}/session/{self.sid}", timeout=3)
            except Exception:
                pass
        self.sid = None

    async def settings(self, s):
        return await self._req("POST", "/appium/settings", {"settings": s})

    async def source_xml(self, excluded="visible,accessible"):
        path = f"/source?format=xml&excluded_attributes={excluded}"
        try:
            return await self._req("GET", path, timeout=12)
        except WdaTimeout:
            return await self._req("GET", path, timeout=20)

    async def source_json(self):
        return await self._req("GET", "/source?format=json")

    async def source_raw(self, fmt="xml"):
        r = await self._req("GET", f"/source?format={fmt}", raw=True)
        return r.content

    def mjpeg_url(self):
        if not self.base:
            return None
        host = self.base.split("://", 1)[1].split(":", 1)[0]
        return f"http://{host}:9100"

    async def screenshot_png(self):
        return base64.b64decode(await self._req("GET", "/screenshot"))

    async def grab_mjpeg(self, timeout=1.2):
        url = self.mjpeg_url()
        if not url:
            return None
        t0 = time.perf_counter()
        async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=min(0.6, timeout))) as c:
            async with c.stream("GET", url) as r:
                buf = bytearray()
                async for chunk in r.aiter_bytes(chunk_size=16384):
                    buf.extend(chunk)
                    s = buf.find(b"\xff\xd8")
                    if s < 0:
                        buf.clear()
                        continue
                    e = buf.find(b"\xff\xd9", s + 2)
                    if e >= 0:
                        prof.add("mjpeg", time.perf_counter() - t0)
                        return bytes(buf[s:e + 2])
        return None

    async def swipe_w3c(self, x1, y1, x2, y2, secs=0.25):
        secs = gesture_secs(secs)
        acts = [{"type": "pointerMove", "duration": 0, "x": x1, "y": y1}, {"type": "pointerDown", "button": 0},
                {"type": "pointerMove", "duration": int(secs * 1000), "x": x2, "y": y2},
                {"type": "pause", "duration": 150}, {"type": "pointerUp", "button": 0}]
        return await self._req("POST", "/actions", {"actions": [{"type": "pointer", "id": "f1",
                                                                  "parameters": {"pointerType": "touch"}, "actions": acts}]})

    async def tap_w3c(self, x, y, hold_ms=50):
        acts = [{"type": "pointerMove", "duration": 0, "x": x, "y": y}, {"type": "pointerDown", "button": 0},
                {"type": "pause", "duration": hold_ms}, {"type": "pointerUp", "button": 0}]
        return await self._req("POST", "/actions", {"actions": [{"type": "pointer", "id": "f1",
                                                                  "parameters": {"pointerType": "touch"}, "actions": acts}]})

    async def tap(self, x, y):
        return await self._req("POST", "/wda/tap", {"x": x, "y": y})

    async def double_tap(self, x, y):
        return await self._req("POST", "/wda/doubleTap", {"x": x, "y": y})

    async def long_press(self, x, y, secs=1.0):
        return await self._req("POST", "/wda/touchAndHold", {"x": x, "y": y, "duration": gesture_secs(secs)})

    async def drag(self, x1, y1, x2, y2, secs=0.3):
        return await self._req("POST", "/wda/dragfromtoforduration",
                               {"fromX": x1, "fromY": y1, "toX": x2, "toY": y2, "duration": gesture_secs(secs)})

    async def active_element(self):
        try:
            v = await self._req("GET", "/element/active")
        except WdaError as e:
            if "no such element" in str(e).lower() or "-> 404" in str(e):
                return None
            raise
        return (v or {}).get("ELEMENT")

    async def keyboard_up(self):
        v = await self._req("POST", "/elements", {"using": "class name", "value": "XCUIElementTypeKeyboard"})
        return bool(v)

    async def attr(self, el, name):
        return await self._req("GET", f"/element/{el}/attribute/{name}")

    async def set_value(self, el, text):
        return await self._req("POST", f"/element/{el}/value", {"value": list(text)})

    async def clear(self, el):
        return await self._req("POST", f"/element/{el}/clear")

    async def keys(self, text, frequency=None):
        body = {"value": list(text)} | ({"frequency": int(frequency)} if frequency else {})
        return await self._req("POST", "/wda/keys", body)

    async def activate(self, bundle_id):
        return await self._req("POST", "/wda/apps/activate", {"bundleId": bundle_id})

    async def launch(self, bundle_id, args=None):
        return await self._req("POST", "/wda/apps/launch", {"bundleId": bundle_id, "arguments": args or []})

    async def terminate(self, bundle_id):
        return await self._req("POST", "/wda/apps/terminate", {"bundleId": bundle_id})

    async def app_state(self, bundle_id):
        return await self._req("POST", "/wda/apps/state", {"bundleId": bundle_id})

    async def active_app(self):
        return await self._req("GET", "/wda/activeAppInfo", session=False)

    async def home(self):
        return await self._req("POST", "/wda/homescreen", session=False)

    async def lock(self):
        return await self._req("POST", "/wda/lock")

    async def locked(self):
        return await self._req("GET", "/wda/locked", session=False)

    async def press_button(self, name):
        return await self._req("POST", "/wda/pressButton", {"name": name})

    async def window_size(self):
        return await self._req("GET", "/window/size")

    async def battery(self):
        return await self._req("GET", "/wda/batteryInfo")

    async def open_url(self, url):
        return await self._req("POST", "/url", {"url": url})

    async def cua(self, body, timeout=30):
        return await self._req("POST", "/cua", body, session=False, timeout=timeout)


class MjpegStream:
    def __init__(self, url):
        self.url = url
        self.seq = 0
        self.frame = None
        self.ev = asyncio.Event()
        self._task = None

    async def __aenter__(self):
        self._task = asyncio.create_task(self._run())
        return self

    async def __aexit__(self, *a):
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except BaseException:
                pass
        self._task = None

    async def _run(self):
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(10.0, connect=1.5)) as c:
                async with c.stream("GET", self.url) as r:
                    buf = bytearray()
                    async for chunk in r.aiter_bytes(chunk_size=16384):
                        buf.extend(chunk)
                        while True:
                            s = buf.find(b"\xff\xd8")
                            if s < 0:
                                buf.clear()
                                break
                            e = buf.find(b"\xff\xd9", s + 2)
                            if e < 0:
                                if s > 0:
                                    del buf[:s]
                                break
                            self.frame = bytes(buf[s:e + 2])
                            del buf[:e + 2]
                            self.seq += 1
                            self.ev.set()
        except asyncio.CancelledError:
            raise
        except Exception:
            self.ev.set()

    async def next_frame(self, after_seq=None, timeout=1.0):
        want = (self.seq if after_seq is None else after_seq) + 1
        end = time.monotonic() + timeout
        while self.seq < want:
            rem = end - time.monotonic()
            if rem <= 0 or (self._task and self._task.done()):
                break
            self.ev.clear()
            if self.seq >= want:
                break
            try:
                await asyncio.wait_for(self.ev.wait(), rem)
            except asyncio.TimeoutError:
                break
        return (self.frame if self.seq >= want else None), self.seq
