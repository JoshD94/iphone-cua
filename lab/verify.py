import os
import runpy
import shutil
import signal
import subprocess
import sys
import tempfile
import traceback
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

OFFLINE = [
    ("type_check", "typing check (offline)"),
    ("gate_test", "consent gate (offline)"),
    ("token_test", "agent token, Host check, trimmed status (offline)"),
    ("script_test", "script runner + phone map (offline)"),
    ("prompt_test", "UI Automation prompt: one confirmed answer, no relaunch loop (offline)"),
    ("start_test", "cold start on a simulated phone: stage times, digit checks, hung screenshots, Stop (offline)"),
    ("screen_test", "screen rows, ids and diffs (offline)"),
    ("fast_test", "fast path: watch with the tap, settle after transitions, clean proof hand-back (offline)"),
    ("rp_test", "RemotePairing port discovery (offline)"),
    ("pair_test", "pairing keeps its host ID, web close frees the phone (offline)"),
    ("safety_test", "no log streams, HID always released, one guarded passcode entry (offline)"),
    ("reliability_test", "races, hangs, reconnects, no repeated actions, nothing after Stop (offline)"),
    ("idle_test", "event-driven idle server and expiry watch (offline)"),
]


def _preload():
    import asyncio
    import ast
    import contextlib
    import hashlib
    import hmac
    import io
    import ipaddress
    import json
    import logging
    import plistlib
    import re
    import socket
    import threading
    import time
    import uuid
    import httpx
    import jwt
    from PIL import Image
    import pyflakes.api
    import pyflakes.reporter
    import starlette.applications
    import starlette.requests
    import starlette.responses
    import starlette.routing
    import starlette.testclient
    import uvicorn
    import iphone_cua.compact
    import iphone_cua.prof
    import iphone_cua.screen
    import iphone_cua.script
    import iphone_cua.wda
    import iphone_cua.web
    _ = (
        asyncio, ast, contextlib, hashlib, hmac, io, ipaddress, json, logging,
        plistlib, re, socket, threading, time, uuid, httpx, jwt, Image,
        pyflakes.api, pyflakes.reporter, starlette.applications, starlette.requests,
        starlette.responses, starlette.routing, starlette.testclient, uvicorn,
        iphone_cua.compact, iphone_cua.prof, iphone_cua.screen, iphone_cua.script,
        iphone_cua.wda, iphone_cua.web,
    )


def _run_lint():
    from pyflakes.api import checkPath
    from pyflakes.reporter import Reporter

    files = []
    for folder in ("iphone_cua", "lab", "tools"):
        base = ROOT / folder
        if base.is_dir():
            files.extend(sorted(str(p) for p in base.rglob("*.py")))
    if not files:
        return 0
    shards = 4 if len(files) >= 12 and hasattr(os, "fork") else 1
    if shards == 1:
        rep = Reporter(sys.stdout, sys.stderr)
        warnings = sum(checkPath(f, rep) for f in files)
        return 1 if warnings else 0
    chunks = [files[i::shards] for i in range(shards)]
    pipes = []
    pids = []
    for chunk in chunks:
        r_fd, w_fd = os.pipe()
        pid = os.fork()
        if pid == 0:
            os.close(r_fd)
            os.dup2(w_fd, 1)
            os.dup2(w_fd, 2)
            os.close(w_fd)
            rep = Reporter(sys.stdout, sys.stderr)
            warnings = sum(checkPath(f, rep) for f in chunk)
            sys.stdout.flush()
            sys.stderr.flush()
            os._exit(1 if warnings else 0)
        os.close(w_fd)
        pipes.append(r_fd)
        pids.append(pid)
    rc = 0
    for pid, r_fd in zip(pids, pipes):
        data = []
        while True:
            b = os.read(r_fd, 65536)
            if not b:
                break
            data.append(b)
        os.close(r_fd)
        _, st = os.waitpid(pid, 0)
        if data:
            os.write(1, b"".join(data))
        if not os.WIFEXITED(st) or os.WEXITSTATUS(st) != 0:
            rc = 1
    return rc


def _run_agents():
    size = (ROOT / "AGENTS.md").stat().st_size
    print(f"AGENTS.md is {size} of at most 9000 bytes")
    return 0 if size <= 9000 else 1


def _run_leaks():
    from lab import leak_check
    leak_check.main()
    return 0


def _run_pmd_imports():
    from pymobiledevice3.remote.core_device.hid_service import (
        ASCII_TO_HID,
        DIGITIZER_EVENT_END,
        DIGITIZER_EVENT_POSITION,
        DIGITIZER_EVENT_START,
        HID_BUTTON_STATE_DOWN,
        HID_BUTTON_STATE_UP,
        KEY_LEFT_SHIFT,
    )
    from pymobiledevice3.services.accessibilityaudit import Direction
    from iphone_cua import keylog, pair, phone, quiet

    assert phone.DIGITIZER_EVENT_START == DIGITIZER_EVENT_START
    assert phone.DIGITIZER_EVENT_POSITION == DIGITIZER_EVENT_POSITION
    assert phone.DIGITIZER_EVENT_END == DIGITIZER_EVENT_END
    assert phone.HID_BUTTON_STATE_DOWN == HID_BUTTON_STATE_DOWN
    assert phone.HID_BUTTON_STATE_UP == HID_BUTTON_STATE_UP
    assert phone.KEY_LEFT_SHIFT == KEY_LEFT_SHIFT
    assert phone.ASCII_TO_HID == ASCII_TO_HID
    assert [(d.name, d.value) for d in phone.Direction] == [(d.name, d.value) for d in Direction]
    phone._load_pmd()
    quiet._load_pmd()
    keylog._load_pmd()
    pair._load_pmd()
    print("pymobiledevice3 imports and constants ok")
    return 0


def _run_reliability(out):
    os.environ["TMPDIR"] = out
    os.environ["IPHONE_CUA_HOME"] = f"{out}/reliability_test.home"
    os.environ["IPHONE_CUA_CONFIG"] = f"{out}/none.json"
    os.environ["IPHONE_CUA_LOCAL_CONFIG"] = f"{out}/none.json"
    from lab import clock, reliability_test as rt

    total = len(rt.CASES)
    if total >= 4 and hasattr(os, "fork"):
        mcp_cases = [c for c in rt.CASES if c[0].startswith("MCP:")]
        shut_cases = [c for c in rt.CASES if c[0].startswith("shutdown:")]
        rest_cases = [c for c in rt.CASES if not c[0].startswith(("MCP:", "shutdown:"))]
        shards = [s for s in (mcp_cases, shut_cases) if s]
        children = []
        for shard in shards:
            r_fd, w_fd = os.pipe()
            pid = os.fork()
            if pid == 0:
                os.close(r_fd)
                os.dup2(w_fd, 1)
                os.dup2(w_fd, 2)
                os.close(w_fd)
                bad_s = clock.run(rt.main(shard, exit_proc=False))
                sys.stdout.flush()
                sys.stderr.flush()
                os._exit(min(bad_s, 125))
            os.close(w_fd)
            children.append((pid, r_fd, len(shard)))
        bad = clock.run(rt.main(rest_cases, exit_proc=False))
        sys.stdout.flush()
        for pid, r_fd, count in children:
            chunks = []
            while True:
                b = os.read(r_fd, 65536)
                if not b:
                    break
                chunks.append(b)
            os.close(r_fd)
            _, st = os.waitpid(pid, 0)
            if chunks:
                os.write(1, b"".join(chunks))
            bad += os.WEXITSTATUS(st) if os.WIFEXITED(st) else count
        print(f"reliability tests: {total - bad}/{total} passed", flush=True)
        os._exit(1 if bad else 0)
    clock.run(rt.main())
    return 0


def _run_start(out):
    os.environ["TMPDIR"] = out
    os.environ["IPHONE_CUA_HOME"] = f"{out}/start_test.home"
    os.environ["IPHONE_CUA_CONFIG"] = f"{out}/none.json"
    os.environ["IPHONE_CUA_LOCAL_CONFIG"] = f"{out}/none.json"
    os.environ["IPHONE_CUA_VERIFY_PARALLEL"] = "1"
    from lab import start_test as st

    total = len(st.CASES)
    if total >= 4 and hasattr(os, "fork"):
        stop_cases = [c for c in st.CASES if c[0].startswith("Stop at any moment")]
        other_cases = [c for c in st.CASES if not c[0].startswith("Stop at any moment")]

        def run_list(items):
            import inspect
            bad_n = 0
            for name, knobs, fn in items:
                err = None
                try:
                    st.on_phone(fn, **knobs) if inspect.iscoroutinefunction(fn) else fn()
                except Exception as e:
                    err = f"{type(e).__name__}: {e}"[:200]
                bad_n += err is not None
                print("FAIL" if err else "PASS", name, err or "")
            return bad_n

        r_fd, w_fd = os.pipe()
        pid = os.fork()
        if pid == 0:
            os.close(r_fd)
            os.dup2(w_fd, 1)
            os.dup2(w_fd, 2)
            os.close(w_fd)
            bad_b = run_list(stop_cases)
            sys.stdout.flush()
            sys.stderr.flush()
            os._exit(min(bad_b, 125))
        os.close(w_fd)
        bad_a = run_list(other_cases)
        sys.stdout.flush()
        chunks = []
        while True:
            b = os.read(r_fd, 65536)
            if not b:
                break
            chunks.append(b)
        os.close(r_fd)
        _, st_code = os.waitpid(pid, 0)
        if chunks:
            os.write(1, b"".join(chunks))
        bad_b = os.WEXITSTATUS(st_code) if os.WIFEXITED(st_code) else len(stop_cases)
        bad = bad_a + bad_b
        print(f"cold start tests: {total - bad}/{total} passed", flush=True)
        return 1 if bad else 0
    st.main()
    return 0


def _run_offline(name, out):
    if name == "reliability_test":
        return _run_reliability(out)
    if name == "start_test":
        return _run_start(out)
    os.environ["TMPDIR"] = out
    os.environ["IPHONE_CUA_HOME"] = f"{out}/{name}.home"
    os.environ["IPHONE_CUA_CONFIG"] = f"{out}/none.json"
    os.environ["IPHONE_CUA_LOCAL_CONFIG"] = f"{out}/none.json"
    sys.argv = [str(ROOT / "lab" / f"{name}.py")]
    runpy.run_module(f"lab.{name}", run_name="__main__")
    return 0


def _run_app():
    return subprocess.run([str(ROOT / "scripts" / "build-app"), "check"], cwd=ROOT).returncode


def _spawn(name, log_path, fn):
    sys.stdout.flush()
    sys.stderr.flush()
    pid = os.fork()
    if pid == 0:
        import faulthandler
        fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.dup2(fd, 1)
        os.dup2(fd, 2)
        os.close(fd)
        faulthandler.enable()
        if hasattr(signal, "SIGALRM"):
            faulthandler.register(signal.SIGALRM, chain=True)
            signal.alarm(60)
        code = 0
        try:
            res = fn()
            if isinstance(res, int):
                code = res
        except SystemExit as e:
            if isinstance(e.code, int):
                code = e.code
            elif e.code:
                print(e.code, file=sys.stderr)
                code = 1
        except BaseException:
            traceback.print_exc()
            code = 1
        finally:
            try:
                sys.stdout.flush()
                sys.stderr.flush()
            except Exception:
                pass
            os._exit(code)
    return pid


def main():
    os.chdir(ROOT)
    out = tempfile.mkdtemp(prefix="iphone-cua-verify.")
    active = {}

    def cleanup(signum=None, _frame=None):
        for pid in list(active.values()):
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
        shutil.rmtree(out, ignore_errors=True)
        if signum is not None:
            os._exit(128 + signum)

    signal.signal(signal.SIGINT, cleanup)
    signal.signal(signal.SIGTERM, cleanup)

    try:
        _preload()
        tasks = [
            ("lint", "lint", _run_lint),
            ("agents", "AGENTS.md stays short", _run_agents),
            ("leaks", "no personal values in tracked files", _run_leaks),
            ("pmd_imports", "pymobiledevice3 imports and HID constants", _run_pmd_imports),
        ]
        for name, title in OFFLINE:
            tasks.append((name, title, lambda n=name: _run_offline(n, out)))
        if "--app" in sys.argv[1:]:
            tasks.append(("app", "companion app compile", _run_app))

        priority = [
            "reliability_test", "token_test", "pmd_imports", "start_test", "prompt_test",
            "lint", "gate_test", "idle_test", "rp_test", "safety_test", "fast_test",
            "leaks", "pair_test", "type_check", "script_test", "screen_test", "agents", "app",
        ]
        order = {name: i for i, name in enumerate(priority)}
        queue = sorted(tasks, key=lambda item: order.get(item[0], 99))
        limit = max(4, min(os.cpu_count() or 8, 8))
        running = {}
        results = {}

        def launch_next():
            while queue and len(running) < limit:
                name, _title, fn = queue.pop(0)
                pid = _spawn(name, f"{out}/{name}.log", fn)
                active[name] = pid
                running[pid] = name

        launch_next()
        while running:
            pid, st = os.waitpid(-1, 0)
            name = running.pop(pid, None)
            if name is not None:
                active.pop(name, None)
                results[name] = os.WIFEXITED(st) and os.WEXITSTATUS(st) == 0
            launch_next()

        failed = []
        for name, title, _fn in tasks:
            ok = results.get(name, False)
            log_file = Path(f"{out}/{name}.log")
            text = log_file.read_text(errors="replace") if log_file.exists() else ""
            print(f"== {title}")
            if ok:
                lines = text.splitlines()
                if lines:
                    print(lines[-1])
            else:
                failed.append(name)
                if text:
                    sys.stdout.write(text)
                    if not text.endswith("\n"):
                        sys.stdout.write("\n")
        if failed:
            print(f"verify: FAIL ({' '.join(failed)})")
            return 1
        print("verify: PASS")
        return 0
    finally:
        cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
