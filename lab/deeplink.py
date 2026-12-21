import sys, time, httpx
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from iphone_cua.config import agent_headers
A = "http://127.0.0.1:8765/act"
st = httpx.post(A, json={"op": "status"}, headers=agent_headers()).json()["result"]
base = st["wda"]
sid = httpx.get(f"{base}/status").json()["sessionId"]
for url in sys.argv[1:]:
    t0 = time.time()
    r = httpx.post(f"{base}/session/{sid}/url", json={"url": url}, timeout=60)
    t1 = time.time()
    time.sleep(1.0)
    snap = httpx.post(A, json={"op": "snapshot"}, timeout=60, headers=agent_headers()).json()
    print(url, r.status_code, r.text[:120].replace("\n", " "), f"{(t1-t0)*1000:.0f}ms", (snap.get("result") or snap.get("error", ""))[:90].replace("\n", " | "))
