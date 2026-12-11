import json
import subprocess
import sys
import time

sys.path.insert(0, __file__.rsplit("/", 1)[0])
import stepbench


def procs():
    out = subprocess.run(["ps", "-axo", "pid=,ppid=,cputime=,rss=,command="], capture_output=True, text=True).stdout
    rows = {}
    for line in out.splitlines():
        parts = line.split(None, 4)
        if len(parts) < 5:
            continue
        pid, _, cpu, rss, cmd = parts
        m, s = cpu.split(":", 1)
        h = 0
        if "-" in m:
            d, m = m.split("-")
            h += int(d) * 24
        if m.count(":"):
            hh, m = m.split(":")
            h += int(hh)
        rows[int(pid)] = (h * 3600 + int(m) * 60 + float(s), int(rss), cmd)
    return rows


def group(cmd, daemon_port):
    if f"lab/sim.py {daemon_port}" in cmd:
        return "mac daemon"
    if "WebDriverAgentRunner" in cmd and "CoreSimulator" in cmd:
        return "sim runner"
    if "CoreSimulator/Devices" in cmd or "/Library/Developer/CoreSimulator/Volumes" in cmd or "RuntimeRoot" in cmd:
        return "sim other"
    return None


if __name__ == "__main__":
    url, label, out, reps, runner, port = sys.argv[1], sys.argv[2], sys.argv[3], int(sys.argv[4]), sys.argv[5], sys.argv[6]
    a = procs()
    t0 = time.perf_counter()
    with open(out.replace(".jsonl", "-steps.jsonl"), "a") as f:
        stepbench.run(url, label, reps, f, stepbench.PLAN, runner=runner, reset=stepbench.sim_reset)
    wall = time.perf_counter() - t0
    b = procs()
    cpu, rss = {}, {}
    for pid, (c, r, cmd) in b.items():
        g = group(cmd, port)
        if not g:
            continue
        cpu[g] = cpu.get(g, 0.0) + c - (a.get(pid, (0.0,))[0] if pid in a and a[pid][2] == cmd else 0.0)
        if g == "mac daemon":
            rss[g] = r
    row = {"state": label, "reps": reps, "wall_s": round(wall, 2),
           "cpu_s_per_rep": {k: round(v / reps, 2) for k, v in cpu.items()},
           "cpu_pct_during": {k: round(100 * v / wall, 1) for k, v in cpu.items()},
           "daemon_rss_mb": round(rss.get("mac daemon", 0) / 1024, 1)}
    with open(out, "a") as f:
        f.write(json.dumps(row) + "\n")
    print(json.dumps(row))
