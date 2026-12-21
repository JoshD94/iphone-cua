import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "lab"))

import stepbench
from lag_probe import summarize

from iphone_cua.config import STATE, Config, agent_headers

LIVE = "http://127.0.0.1:8765"
PROOF_PORT = 8775
PROOF = f"http://127.0.0.1:{PROOF_PORT}"
APP = ROOT / "dd/Build/Products/Debug-iphoneos/WebDriverAgentRunner-Runner.app"
MAIN = Path(os.path.expanduser(os.environ.get("MAIN_CHECKOUT", str(ROOT))))
PY = str(ROOT / ".venv/bin/python")
c = httpx.Client(timeout=30, headers=agent_headers())


def say(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


def status(url):
    try:
        return c.get(f"{url}/status").json()
    except Exception:
        return {}


def has_cua(app):
    for p in app.rglob("*"):
        if p.is_file() and p.stat().st_size > 100_000 and b"CUACommands" in p.read_bytes():
            return True
    return False


def probe(label, secs, out):
    return subprocess.Popen([PY, "-m", "lab.lag_probe", "load", label, str(secs), out, "light"], cwd=ROOT,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def stop(p):
    if p.poll() is None:
        p.send_signal(signal.SIGINT)
        try:
            p.wait(15)
        except subprocess.TimeoutExpired:
            p.kill()


def cpu_rows(out, label):
    rows = []
    for line in open(out):
        r = json.loads(line)
        if r.get("state") == label and r.get("kind") == "cpu":
            rows.append(r)
    if len(rows) < 3:
        return {}
    out = summarize(rows)
    span = rows[-1]["t"] - rows[0]["t"]
    secs = {}
    for r in rows:
        for k, v in r["procs"].items():
            secs[k] = secs.get(k, 0.0) + (v if isinstance(v, (int, float)) else 0.0)
    out["span_s"] = round(span, 1)
    out["cpu_s"] = {k: round(v / len(rows) * span / 100, 1) for k, v in sorted(secs.items(), key=lambda kv: -kv[1])[:12]}
    out["cpu_s_total"] = round(sum(r["total"] for r in rows) / len(rows) * span / 100, 1)
    out["cpu_s_total_ex_sysmond"] = round(out["cpu_s_total"] - secs.get("sysmond", 0.0) / len(rows) * span / 100, 1)
    return out


def new_runner(url):
    try:
        v = c.post(f"{url}/cua", json={"do": "look", "wait": 0}).json()["value"]
    except Exception:
        return False
    return "head" in v and "tl" in v


def prime_ready(url):
    for _ in range(24):
        r = stepbench.act(url, "snapshot")
        if r.get("ok"):
            return True
        if "needs the owner" in (r.get("error") or "") or "locked" in (r.get("error") or ""):
            say("BLOCKED on the owner: unlock the phone by hand; waiting up to 2 min")
        time.sleep(5)
    return False


def phase(name, url, reps, out):
    p = probe(f"{name}-active", 900, out)
    time.sleep(3)
    t0 = time.time()
    with open(out, "a") as f:
        if not prime_ready(url):
            stop(p)
            raise SystemExit(f"{name}: phone not ready")
        runner = status(url).get("wda")
        summ = stepbench.run(url, name, reps, f, stepbench.PLAN, runner=runner, keep_text=False)
    took = time.time() - t0
    stop(p)
    return {"phase": name, "bench_s": round(took, 1), "steps": summ, "cpu_active": cpu_rows(out, f"{name}-active")}


def table(a, b):
    lines = ["| step | before median ms | after median ms | x | before bytes | after bytes | ok before/after | stale replies before/after |",
             "|---|---|---|---|---|---|---|---|"]
    for k in b["steps"]:
        sb, sa = b["steps"][k], a["steps"].get(k, {})
        x = round(sb["median_ms"] / sa["median_ms"], 1) if sb.get("median_ms") and sa.get("median_ms") else "-"
        lines.append(f"| {k} | {sb.get('median_ms')} | {sa.get('median_ms')} | {x} | {sb.get('bytes_median')} | {sa.get('bytes_median')} "
                     f"| {sb.get('ok')}/{sb.get('n')} · {sa.get('ok')}/{sa.get('n')} | {sb.get('stale')} · {sa.get('stale')} |")
    for side, s in (("before", b), ("after", a)):
        cpu = s["cpu_active"]
        top = ", ".join(f"{k} {v}" for k, v in list((cpu.get("cpu_s") or {}).items())[:6])
        lines.append(f"| phone CPU-seconds ({side}, {s['bench_s']} s run) | total {cpu.get('cpu_s_total')}, without the probe's sysmond "
                     f"{cpu.get('cpu_s_total_ex_sysmond')} | {top} | | | | | |")
    return "\n".join(lines)


def main():
    out = sys.argv[1] if len(sys.argv) > 1 else str(ROOT / "state/phone-proof.jsonl")
    reps = int(sys.argv[2]) if len(sys.argv) > 2 else 3
    live = status(LIVE)
    if not live.get("consent_active"):
        raise SystemExit("BLOCKED: no active consent on the live daemon; request a session first (iphone_request_session)")
    if not APP.exists() or not has_cua(APP):
        raise SystemExit(f"BLOCKED: build the /cua runner first: {ROOT}/scripts/build-runner")
    if not (STATE / "config.json").exists() and (MAIN / "state/config.json").exists():
        shutil.copy(MAIN / "state/config.json", STATE / "config.json")
    install_s = None
    if not os.environ.get("SKIP_INSTALL"):
        say("installing the new /cua runner over the tunnel (lab/install_app.py; the live daemon relaunches it)")
        t0 = time.time()
        subprocess.run([PY, "-m", "lab.install_app", str(APP), Config.load().runner_bundle], cwd=ROOT, check=True)
        install_s = round(time.time() - t0, 1)
    say("before: live daemon on 8765")
    if not prime_ready(LIVE):
        raise SystemExit("live daemon not ready")
    runner = status(LIVE).get("wda")
    if not new_runner(runner):
        raise SystemExit("BLOCKED: the runner on the phone is not this build (no head/tl in /cua); run without SKIP_INSTALL")
    before = phase("phone-before", LIVE, reps, out)
    if not status(LIVE).get("consent_active"):
        raise SystemExit("consent ended during the before phase; after phase not run")
    log = open(ROOT / "state/proof-daemon.log", "a")
    d = subprocess.Popen([PY, "lab/proof_daemon.py", str(PROOF_PORT)], cwd=ROOT, stdout=log, stderr=log)
    try:
        for _ in range(60):
            if status(PROOF).get("consent_active"):
                break
            time.sleep(0.5)
        say("after: branch daemon on 127.0.0.1:%d, consent follows the live daemon, never launches, stops or kills the runner" % PROOF_PORT)
        after = phase("phone-after", PROOF, reps, out)
    finally:
        say("handing back: stopping the proof daemon (closes only its own HID channel and tunnel)")
        d.send_signal(signal.SIGINT)
        try:
            d.wait(20)
        except subprocess.TimeoutExpired:
            d.kill()
    r = stepbench.act(LIVE, "snapshot")
    handback = {"ok": bool(r.get("ok")), "ms": r["wall_ms"], "runner_start": (r.get("prof") or {}).get("calls", {}).get("runner_start")}
    say(f"hand-back snapshot on the live daemon: ok={handback['ok']} in {handback['ms']} ms")
    row = {"kind": "proof", "install_s": install_s, "handback": handback, "after": after, "before": before}
    with open(out, "a") as f:
        f.write(json.dumps(row) + "\n")
    print(table(after, before))
    say(f"done; rows in {out}")


if __name__ == "__main__":
    main()
