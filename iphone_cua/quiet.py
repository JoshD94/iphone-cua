import asyncio
import contextlib
import json
import struct
import subprocess
import time

from pymobiledevice3.services.accessibilityaudit import AccessibilityAudit, Direction

from . import prof
from .config import ROOT, STATE

OCR_BIN = STATE / "ocr"
OCR_SRC = ROOT / "tools" / "ocr.swift"
STATUS_BAR_PT = 54


def ensure_ocr():
    if not OCR_BIN.exists() or OCR_BIN.stat().st_mtime < OCR_SRC.stat().st_mtime:
        subprocess.run(["swiftc", "-O", str(OCR_SRC), "-o", str(OCR_BIN)], check=True, capture_output=True)
    return OCR_BIN


_ocr_proc = None
_ocr_lock = asyncio.Lock()


async def close_ocr():
    global _ocr_proc
    p, _ocr_proc = _ocr_proc, None
    if p is not None and p.returncode is None:
        with contextlib.suppress(Exception):
            p.stdin.close()
        with contextlib.suppress(Exception):
            p.terminate()
        with contextlib.suppress(Exception):
            await asyncio.wait_for(p.wait(), 2)


async def ocr(png):
    global _ocr_proc
    ensure_ocr()
    t0 = time.time()
    async with _ocr_lock:
        for attempt in range(2):
            if _ocr_proc is None or _ocr_proc.returncode is not None:
                _ocr_proc = await asyncio.create_subprocess_exec(
                    str(OCR_BIN), "--server", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE)
            try:
                _ocr_proc.stdin.write(struct.pack(">I", len(png)) + png)
                await _ocr_proc.stdin.drain()
                out = await _ocr_proc.stdout.readline()
                if not out:
                    raise EOFError("ocr server closed")
                prof.add("ocr", time.time() - t0)
                return json.loads(out)
            except Exception:
                await close_ocr()
                if attempt:
                    raise


def ocr_targets(res, size=(402.0, 874.0)):
    W, H = size
    rows = []
    for it in res.get("items", []):
        x, y, w, h = it["x"] * W, it["y"] * H, it["w"] * W, it["h"] * H
        if y + h < STATUS_BAR_PT or not it["t"].strip():
            continue
        rows.append({"label": it["t"].strip(), "x": x + w / 2, "y": y + h / 2, "rect": [x, y, w, h],
                     "type": "Text", "ident": None, "value": None, "conf": it.get("c")})
    rows.sort(key=lambda r: (round(r["rect"][1] / 8), r["rect"][0]))
    return {f"o{i + 1}": r for i, r in enumerate(rows)}


def render_ocr(targets, header="app=? (screen text; no runner)"):
    return "\n".join([header] + [f'{k} text "{t["label"]}"' for k, t in targets.items()])


def keyboard_visible(targets, size=(402.0, 874.0)):
    labels = {t["label"].lower() for t in targets.values() if t["y"] > size[1] * 0.55}
    return bool(labels & {"space", "return", "search", "go", "done", "send", "next", "123"}) or \
        sum(1 for lab in labels if lab.replace(" ", "") in ("qwertyuiop", "asdfghjkl", "zxcvbnm")) >= 1 or \
        sum(1 for lab in labels if len(lab) == 1 and lab.isalpha()) >= 6


async def ax_captions(rsd, limit=80, timeout=1.5):
    out = []
    t0 = time.time()
    try:
        async with AccessibilityAudit(rsd) as ax:
            f = await ax.move_focus_and_wait(Direction.First, timeout=timeout)
            seen = set()
            for _ in range(limit):
                cap = (f.caption or "").strip()
                key = f.element.identifier if f.element else cap
                if key in seen:
                    break
                seen.add(key)
                if cap:
                    out.append(cap)
                f = await ax.move_focus_and_wait(Direction.Next, timeout=timeout)
    except TimeoutError:
        pass
    prof.add("ax", time.time() - t0)
    return out


def ax_captions_text(caps):
    return "\n".join([f"accessibility order, {len(caps)} elements"] + [f'a{i + 1} "{c}"' for i, c in enumerate(caps)])
