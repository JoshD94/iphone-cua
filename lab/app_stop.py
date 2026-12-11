import hashlib
import hmac
import json
import os
import sys
import time
import uuid

import httpx

from iphone_cua.gate import KEY_FILE

A = os.environ.get("IPHONE_CUA_URL", "http://127.0.0.1:8765")


def signed(method, path, body=None):
    key = bytes.fromhex(KEY_FILE.read_text().strip())
    data = json.dumps(body).encode() if body is not None else b""
    ts, nonce = str(int(time.time())), str(uuid.uuid4())
    msg = f"{method}\n{path}\n{ts}\n{nonce}\n{hashlib.sha256(data).hexdigest()}"
    h = {"X-Gate-TS": ts, "X-Gate-Nonce": nonce, "X-Gate-Sig": hmac.new(key, msg.encode(), hashlib.sha256).hexdigest(),
         "Content-Type": "application/json"}
    return httpx.request(method, A + path, content=data, headers=h, timeout=60)


if __name__ == "__main__":
    path = sys.argv[1] if len(sys.argv) > 1 else "/app/stop"
    t0 = time.time()
    r = signed("POST", path, {})
    print(json.dumps({"path": path, "status": r.status_code, "ms": round((time.time() - t0) * 1000),
                      "session": (r.json() if r.headers.get("content-type", "").startswith("application/json") else r.text[:200]).get("session")
                      if r.status_code == 200 else r.text[:200]}))
