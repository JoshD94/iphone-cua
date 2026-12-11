#!/bin/zsh
set -e
cd "${0:A:h}/.."
ROOT=$PWD
OUT=${1:?usage: lab/sim_lab.sh OUT.jsonl LABEL=REF ... (REF: a git ref, or . for the working tree)}
shift
SIM=${SIM_UDID:-46377799-726F-4146-8890-97262566B2CD}
REPS=${REPS:-3}
WDA_PORT=8101
mkdir -p .sim
pids=()
cleanup() {
  for p in $pids; do kill $p 2>/dev/null || true; done
  xcrun simctl shutdown $SIM 2>/dev/null || true
}
trap cleanup EXIT
.venv/bin/python tools/wda_inject.py
xcodebuild build-for-testing -project wda/WebDriverAgent.xcodeproj -scheme WebDriverAgentRunner \
  -destination "platform=iOS Simulator,id=$SIM" -derivedDataPath .sim/dd CODE_SIGNING_ALLOWED=NO \
  GCC_TREAT_WARNINGS_AS_ERRORS=NO OTHER_CFLAGS='$(inherited) -Wno-poison-system-directories' > .sim/build.log 2>&1 \
  || { grep -E "error:" .sim/build.log | head -20; exit 1; }
echo "sim runner built"
xcrun simctl boot $SIM 2>/dev/null || true
xcrun simctl bootstatus $SIM -b > /dev/null
TEST_RUNNER_USE_PORT=$WDA_PORT xcodebuild test-without-building -xctestrun .sim/dd/Build/Products/*iphonesimulator*.xctestrun \
  -destination "id=$SIM" > .sim/runner.log 2>&1 &
pids+=($!)
for i in {1..300}; do curl -sf -m 2 127.0.0.1:$WDA_PORT/status > /dev/null && break; sleep 1; done
curl -sf -m 2 127.0.0.1:$WDA_PORT/status > /dev/null || { tail -20 .sim/runner.log; exit 1; }
echo "sim runner up"
port=8790
for spec in "$@"; do
  label=${spec%%=*} ref=${spec#*=}
  dir=$ROOT
  if [[ $ref != "." ]]; then
    dir=$ROOT/.sim/src-$label
    rm -rf $dir && mkdir -p $dir
    git archive $ref | tar -x -C $dir
  fi
  (cd $dir && exec $ROOT/.venv/bin/python $ROOT/lab/sim.py $port > $ROOT/.sim/daemon-$label.log 2>&1) &
  dpid=$!
  pids+=($dpid)
  for i in {1..60}; do curl -sf -m 2 127.0.0.1:$port/status > /dev/null && break; sleep 0.5; done
  echo "== $label ($ref)"
  .venv/bin/python lab/sim_cpu.py http://127.0.0.1:$port $label $OUT $REPS http://127.0.0.1:$WDA_PORT $port
  kill $dpid 2>/dev/null || true
  port=$((port + 1))
done
.venv/bin/python - $OUT "$@" <<'EOF'
import json, sys
out, labels = sys.argv[1], [s.split("=")[0] for s in sys.argv[2:]]
steps = {}
for line in open(out.replace(".jsonl", "-steps.jsonl")):
    r = json.loads(line)
    if r.get("kind") == "summary" and r["state"] in labels:
        steps[r["state"]] = r["steps"]
names = list(next(iter(steps.values())))
print("step".ljust(34) + "".join(l.rjust(16) for l in labels))
for n in names:
    cells = [steps.get(l, {}).get(n, {}) for l in labels]
    print(n.ljust(34) + "".join(f"{c.get('median_ms')!s:>8} {c.get('ok')}/{c.get('n')} s{c.get('stale')}".rjust(16) for c in cells))
EOF
