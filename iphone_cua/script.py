import asyncio
import re
import time

RISKY = ("send", "post", "pay", "buy", "purchase", "delete", "remove", "order", "checkout", "place order", "confirm payment", "submit order")
RISKY_START = re.compile(rf"(?:{'|'.join(RISKY)})(?![\w-])")

STEP_OPS = ("open", "tap", "type", "wait_for", "wait_gone", "assert", "assert_not", "read", "snapshot", "back", "home",
            "swipe", "sleep", "route", "web", "find")


def _label_hit(targets, label):
    lab = label.lower()
    exact = None
    for t in targets.values():
        l = (t.get("label") or "").lower()
        if l == lab or l.split(",")[0].strip() == lab:
            return t
        if lab in l and exact is None:
            exact = t
    return exact


def risky(label):
    return bool(RISKY_START.match((label or "").lower().strip()))


class ScriptError(Exception):
    pass


def refuse_risky(hit):
    if hit and risky(hit.get("label")):
        raise ScriptError(f"refused: this lands on {hit['label']!r}, which looks like send/post/pay/delete; needs the owner's explicit yes")


class Runner:
    def __init__(self, act, snapshot, last, web=None, route=None, check=None):
        self.act = act
        self.snapshot = snapshot
        self.last = last
        self.web = web
        self.route = route
        self.check = check or (lambda: None)
        self.dirty = not bool(last.get("targets") and last.get("rows") is not None and not last.get("quiet"))

    async def fresh(self):
        if self.dirty or not self.last.get("targets"):
            await self.snapshot()
            self.dirty = False
        return self.last["targets"]

    async def wait(self, label, timeout, gone=False):
        if not self.dirty and self.last.get("targets"):
            hit = _label_hit(self.last["targets"], label)
            if (hit is None) == gone:
                return hit
        end = time.time() + timeout
        while True:
            await self.snapshot()
            self.dirty = False
            hit = _label_hit(self.last["targets"], label)
            if (hit is None) == gone:
                return hit
            if time.time() > end:
                raise ScriptError(f"{'still showing' if gone else 'never saw'} {label!r} after {timeout}s")
            await asyncio.sleep(0.04)

    async def step(self, s):
        op = next((k for k in s if k in STEP_OPS), None)
        if op is None:
            raise ScriptError(f"unknown step {s}")
        v = s[op]
        if op == "open":
            await self.act("open", {"app": v, "observe": False, "guard": True})
            self.dirty = not self.last.get("unread")
            if s.get("expect"):
                await self.wait(s["expect"], float(s.get("timeout", 6)))
            return None
        if op == "tap":
            args = v if isinstance(v, dict) else {"label": v}
            label = args.get("label")
            if label and risky(label):
                raise ScriptError(f"refused: {label!r} looks like send/post/pay/delete; needs the owner's explicit yes")
            if label:
                targets = await self.fresh()
                if _label_hit(targets, label) is None:
                    await self.wait(label, float(s.get("timeout", 3)))
            elif "x" in args:
                self.dirty = True
                await self.fresh()
            for hit in (self.last["targets"].get(args.get("id")), _label_hit(self.last["targets"], label) if label else None):
                refuse_risky(hit)
            await self.act("tap", {**args, "observe": False, "guard": True})
            self.dirty = not self.last.get("unread")
            if s.get("expect"):
                await self.wait(s["expect"], float(s.get("timeout", 5)))
            return None
        if op == "type":
            args = {"text": v, "submit": bool(s.get("submit")), "clear": bool(s.get("clear")), "observe": False, "guard": True}
            if s.get("into"):
                await self.fresh()
                if _label_hit(self.last["targets"], s["into"]) is None:
                    await self.wait(s["into"], float(s.get("timeout", 3)))
                args["label"] = s["into"]
            await self.act("type", args)
            self.dirty = not self.last.get("unread")
            return self.last.get("type")
        if op in ("wait_for", "wait_gone"):
            await self.wait(v, float(s.get("timeout", 5)), gone=op == "wait_gone")
            return None
        if op in ("assert", "assert_not"):
            targets = await self.fresh()
            hit = _label_hit(targets, v)
            if (hit is None) == (op == "assert"):
                raise ScriptError(f"assert{'_not' if op == 'assert_not' else ''} failed: {v!r}")
            return None
        if op == "find":
            await self.fresh()
            return await self.act("find", {"label": v})
        if op == "read":
            args = v if isinstance(v, dict) else {}
            res = await self.act("read", args)
            self.dirty = not bool(self.last.get("text"))
            return res
        if op == "snapshot":
            if self.dirty or s.get("force") or not self.last.get("text"):
                await self.snapshot()
                self.dirty = False
            return self.last.get("text")
        if op in ("back", "home"):
            await self.act(op, {"observe": False})
            self.dirty = not self.last.get("unread")
            return None
        if op == "swipe":
            await self.act("swipe", {"dir": v, "observe": False})
            self.dirty = not self.last.get("unread")
            return None
        if op == "sleep":
            await asyncio.sleep(min(float(v), 10))
            self.dirty = True
            return None
        if op == "route":
            if not self.route:
                raise ScriptError("no phone map loaded")
            self.dirty = True
            return await self.route(v)
        if op == "web":
            if not self.web:
                raise ScriptError("web inspector not available")
            return await self.web(v)
        raise ScriptError(f"unhandled {op}")

    async def run(self, steps, final_snapshot=True):
        t0 = time.time()
        out = []
        for i, s in enumerate(steps):
            st = time.time()
            try:
                self.check()
                res = await self.step(s)
            except Exception as e:
                out.append({"i": i, "step": s, "ok": False, "ms": round((time.time() - st) * 1000), "error": f"{type(e).__name__}: {e}"})
                screen = None
                try:
                    screen = await self.snapshot()
                except Exception:
                    pass
                return {"ok": False, "failed_at": i, "steps": out, "ms": round((time.time() - t0) * 1000), "screen": screen}
            rec = {"i": i, "ok": True, "ms": round((time.time() - st) * 1000)}
            if res is not None:
                rec["result"] = res
            out.append(rec)
        end = {"screen": None}
        if final_snapshot:
            try:
                end["screen"] = self.last.get("text") if not self.dirty else await self.snapshot()
            except Exception as e:
                end["screen_error"] = f"every step ran, but the last look failed ({type(e).__name__}: {e}); take a snapshot, do not run the script again"
        return {"ok": True, "steps": out, "ms": round((time.time() - t0) * 1000), **end}
