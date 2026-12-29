#!/bin/zsh
cd "${0:A:h}"
case "$1" in
  -h|--help|help|"")
    print -r -- "usage: ./ctl status|stop|restart|<op> [json-args]"
    exit 0 ;;
esac
if [[ -n "$IPHONE_CUA_URL" ]]; then
  URL="$IPHONE_CUA_URL"
else
  URL="$(.venv/bin/python -c 'from iphone_cua.config import Config; c=Config.load(derive=False); h=c.daemon_host; h="127.0.0.1" if not h or h=="0.0.0.0" else h; print(f"http://{h}:{c.daemon_port}")')"
fi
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
