#!/bin/zsh
cd "${0:A:h}"
HOST="$(.venv/bin/python -m iphone_cua.config daemon_host)"
[[ -z "$HOST" || "$HOST" == "0.0.0.0" ]] && HOST="127.0.0.1"
URL="${IPHONE_CUA_URL:-http://$HOST:$(.venv/bin/python -m iphone_cua.config daemon_port)}"
TOKEN="${IPHONE_CUA_HOME:-$HOME/.config/iphone-cua}/agent_token"
curl() {
  if [[ -r "$TOKEN" ]]; then
    command curl -K <(print -r -- "header = \"X-Agent-Token: $(<"$TOKEN")\"") "$@"
  else
    command curl "$@"
  fi
}
case "$1" in
  restart)
    "$0" stop
    nohup ./run-daemon > state/daemon.log 2>&1 &
    /bin/sleep 3 ; curl -s "$URL/status" ; echo ;;
  stop)
    pkill -f "iphone_cua.daemon"
    for i in {1..30}; do pgrep -f "iphone_cua.daemon" >/dev/null || break; /bin/sleep 0.5; done
    pgrep -f "iphone_cua.daemon" >/dev/null && echo "daemon still running" || echo "stopped" ;;
  status) curl -s "$URL/status" ; echo ;;
  *)
    op="$1" ; args="${2:-{\}}"
    curl -s -m 180 "$URL/act" -H 'Content-Type: application/json' -d "{\"op\":\"$op\",\"args\":$args}" | .venv/bin/python -c 'import json,sys; d=json.load(sys.stdin); r=d.get("result"); print("ms", d.get("ms"), d.get("error","")); print(r if isinstance(r,str) else json.dumps(r)[:800])' ;;
esac
