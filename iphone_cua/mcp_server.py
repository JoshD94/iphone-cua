import base64
import json
import os
from typing import Any, Optional

import httpx
from mcp.server.mcpserver import Image, MCPServer

from iphone_cua.config import agent_headers

import logging
logging.getLogger("httpx").setLevel(logging.WARNING)
URL = os.environ.get("IPHONE_CUA_URL", "http://127.0.0.1:8765")
mcp = MCPServer("iphone", instructions=(
    "Drive the owner's real iPhone. Work from text snapshots (ids like e12), not screenshots; only call iphone_screenshot when text has no usable labels. "
    "Actions already wait for screen settle and return a fresh screen. "
    "Batch multi-step flows in ONE iphone_script call, and NEVER add sleep or trailing snapshot steps inside iphone_script (it already settles and returns the final screen). "
    "Use iphone_open('Settings > Wi-Fi'), iphone_do('<shortcut>'), iphone_route, and iphone_web (Safari DOM) when they fit. "
    "Plan and ask the owner any confirmation question BEFORE iphone_request_session (or end the session first)—never hold the phone open while waiting on user input. "
    "If a call says 'no consent', call iphone_request_session then iphone_wait_for_consent. End with iphone_end_session immediately when done. "
    "Never use Phone CUA while the owner is actively using the iPhone; if a call returns state='owner_in_use', stop immediately and do not retry in a loop—wait until the phone is locked with screen off or ask the owner. "
    "If that reply has locked=true (or says the iPhone is locked but its screen is lit), only check again later; do NOT ask the owner to lock the phone, it is already locked. "
    "Never send, post, pay, delete or change account or security settings without the owner's explicit OK."))


def _auth(request):
    request.headers.update(agent_headers())


client = httpx.Client(
    timeout=httpx.Timeout(200.0, connect=5.0),
    limits=httpx.Limits(max_connections=8, max_keepalive_connections=4, keepalive_expiry=120.0),
    event_hooks={"request": [_auth]},
)


def _get(path, params=None, timeout=10.0):
    req_timeout = httpx.Timeout(timeout, connect=5.0) if isinstance(timeout, (int, float)) else timeout
    for attempt in range(2):
        try:
            return client.get(f"{URL}{path}", params=params, timeout=req_timeout)
        except (httpx.RemoteProtocolError, httpx.ReadError):
            if attempt:
                raise


def _send(op, args):
    try:
        r = client.post(f"{URL}/act", json={"op": op, "args": args})
    except httpx.ConnectError:
        return {}, "ERROR: the iphone-cua daemon is not reachable; nothing was done"
    except httpx.TransportError as e:
        return {}, f"ERROR: lost the iphone-cua daemon mid-call ({type(e).__name__}); the action may have run, take a snapshot first"
    try:
        d = r.json()
    except ValueError:
        return {}, f"ERROR: the daemon replied {r.status_code}: {r.text[:200]}"
    return d, None if d.get("ok") else f"ERROR: {d.get('error')}" + (f" ({d.get('hint')})" if d.get("hint") else "")


def _act(op, **args):
    d, err = _send(op, {k: v for k, v in args.items() if v is not None})
    if err:
        return err
    res = d.get("result")
    return res if isinstance(res, str) else str(res)


@mcp.tool()
def iphone_status() -> str:
    """Runner, transport and consent state."""
    return _get("/status", timeout=10.0).text


@mcp.tool()
def iphone_request_session(reason: str, minutes: int = 30, agent: str = "Claude", propose_at: Optional[float] = None) -> str:
    """Ask the owner for permission to control the iPhone. The owner gets an Agent Gate notification
    (Allow 30 min / Allow 1 h / Later / Deny). To propose a time instead ("I'll do it at 6 PM"), pass propose_at
    (unix seconds); he answers accept / decline / now. A matching repeating rule he set starts the session at once.
    Every request is logged in the app, even in Always-allowed mode."""
    body: dict[str, Any] = {"reason": reason, "minutes": minutes, "agent": agent}
    if propose_at:
        body["propose_at"] = propose_at
    return client.post(f"{URL}/session/request", json=body).text


@mcp.tool()
def iphone_wait_for_consent(seconds: int = 120, rid: Optional[str] = None, follow: bool = False) -> str:
    """Block until the owner allows (or denies, schedules, or the timeout passes). Pass the rid from iphone_request_session.
    follow=True keeps waiting through a scheduled time until the session starts (or is cancelled)."""
    params: dict[str, Any] = {"secs": seconds, "follow": int(follow)}
    if rid:
        params["rid"] = rid
    return _get("/session/wait", params=params, timeout=max(seconds + 15.0, 30.0)).text


@mcp.tool()
def iphone_script(steps: list[dict]) -> str:
    """Run several steps in one call; stops at the first failure and returns per-step ms plus the final screen.
    Every action already waits for screen settle and the final screen is always returned—do NOT add sleep or trailing snapshot steps.
    Steps (one key each, extra keys are options):
    {"open": "Settings > General", "expect": "About"}, {"tap": "Wi-Fi", "expect": "Networks"}, {"tap": {"id": "e5"}},
    {"type": "About", "into": "Search", "submit": true}, {"wait_for": "About", "timeout": 5}, {"wait_gone": "Loading"},
    {"assert": "Bluetooth"}, {"assert_not": "Error"}, {"read": {"until": "Dessert", "max_pages": 10}}, {"find": "Battery"},
    {"back": true}, {"home": true}, {"swipe": "up"}, {"route": "Clock > Timers"},
    {"web": {"goto": "https://example.com"}}, {"web": {"click": "More information"}},
    {"web": {"fill": "q", "text": "hello", "submit": true}}, {"web": {"read": true}}, {"web": {"eval": "return document.title"}}.
    Taps on send/post/pay/delete/purchase labels are refused; do those one at a time with iphone_tap after the owner says yes."""
    r, err = _send("script", {"steps": steps})
    if err:
        return err
    res = r["result"]
    return json.dumps({k: v for k, v in res.items() if k != "screen"}, ensure_ascii=False) + "\n" + (res.get("screen") or "")


@mcp.tool()
def iphone_route(path: str) -> str:
    """Go to a mapped screen in one call, checking each screen's anchors before tapping (by label, never coordinates):
    'Settings > General > About', 'Clock > Timers'. On a mismatch it stops, re-learns the map and shows the screen."""
    return _act("route", path=path)


@mcp.tool()
def iphone_map(app: Optional[str] = None) -> str:
    """Phone map: mapped apps and versions, or one app's screens (anchor labels) and routes."""
    return _act("map", app=app)


@mcp.tool()
def iphone_web(goto: Optional[str] = None, click: Optional[str] = None, fill: Optional[str] = None, text: Optional[str] = None,
               submit: bool = False, read: bool = False, snapshot: bool = False, eval: Optional[str] = None,
               wait_for: Optional[str] = None, back: bool = False, close: bool = False) -> str:
    """Drive a Safari automation window on the iPhone through WebKit remote automation (no screenshots).
    goto=url returns numbered controls (w1 link "Docs"); click/fill take a w-number, CSS selector or visible label;
    read=True returns page text; eval runs JS (use 'return ...'). close=True ends the web session."""
    step: dict[str, Any] = {}
    for k, v in (("goto", goto), ("click", click), ("fill", fill), ("eval", eval), ("wait_for", wait_for)):
        if v is not None:
            step[k] = v
    if fill is not None:
        step["text"] = text or ""
        step["submit"] = submit
    for k, v in (("read", read), ("snapshot", snapshot), ("back", back), ("close", close)):
        if v:
            step[k] = True
    if not step:
        step = {"snapshot": True}
    return _act("web", **step)


@mcp.tool()
def iphone_end_session() -> str:
    """Finish: lock the phone and stop the runner."""
    return client.post(f"{URL}/consent/revoke", json={}).text[:200]


@mcp.tool()
def iphone_snapshot(full: bool = False) -> str:
    """Compact list of on-screen elements: 'e7 btn "Wi-Fi, HomeNet"'. full=True includes more items."""
    return _act("snapshot", full=full)


@mcp.tool()
def iphone_tap(id: Optional[str] = None, label: Optional[str] = None, x: Optional[float] = None,
               y: Optional[float] = None) -> str:
    """Tap an element by snapshot id (preferred), by label text, or by point (x,y in points)."""
    return _act("tap", id=id, label=label, x=x, y=y)


@mcp.tool()
def iphone_type(text: str, id: Optional[str] = None, label: Optional[str] = None, submit: bool = False) -> str:
    """Type text, optionally tapping a field first (id/label). submit=True presses Return."""
    return _act("type", text=text, id=id, label=label, submit=submit)


@mcp.tool()
def iphone_swipe(dir: str = "up") -> str:
    """Swipe up/down/left/right (up scrolls content down), or 'back' for the edge-swipe back gesture."""
    return _act("swipe", dir=dir)


@mcp.tool()
def iphone_back() -> str:
    """Go back one screen."""
    return _act("back")


@mcp.tool()
def iphone_home() -> str:
    """Go to the home screen."""
    return _act("home")


@mcp.tool()
def iphone_open(target: str) -> str:
    """Open an app or a mapped path: 'Safari', 'Settings > Wi-Fi', 'Settings > General > About'."""
    return _act("open", app=target)


@mcp.tool()
def iphone_do(name: str) -> str:
    """Run a named shortcut from the app directory (e.g. 'wifi settings', 'battery level')."""
    return _act("do", name=name)


@mcp.tool()
def iphone_find(label: str) -> str:
    """Search the whole current screen tree (including off-screen items) for a label."""
    return _act("find", label=label)


@mcp.tool()
def iphone_screenshot(scale: float = 0.4):
    """Screenshot as JPEG. Costs far more tokens than a snapshot; use only when layout or images matter."""
    r, err = _send("screenshot", {"scale": scale, "observe": False})
    if err:
        return err
    return Image(data=base64.b64decode(r["result"]["image_jpeg_b64"]), format="jpeg")


@mcp.tool()
def iphone_directory(app: Optional[str] = None) -> str:
    """List mapped apps, routes and shortcuts (or one app's map)."""
    return _get("/directory", params={"app": app} if app else None, timeout=10.0).text


def main():
    mcp.run()


if __name__ == "__main__":
    main()
