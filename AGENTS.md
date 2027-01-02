# iphone-cua

Lets an AI agent drive a real iPhone over MCP, gated by the owner's consent on the phone. Mac daemon + WebDriverAgent (XCUITest) runner + optional Agent Gate consent app. Newcomer setup: `README.md`.

## Layout
- `iphone_cua/daemon.py`: Mac daemon on port 8765. Owns the device tunnel (pymobiledevice3), starts the runner, unlocks, keeps the phone awake while the agent acts, serves `/act`, the consent page and in-memory metrics. `via: "quiet"` (or `config driver=quiet`) works without the runner: CoreDevice app launch + HID input, screen text by OCR (`quiet.py`, `tools/ocr.swift`). Session end kills the runner, locks the phone (unless the owner stopped it from the phone) and closes the tunnel.
- `iphone_cua/gate.py`: consent. Allow 30 min / 1 h / Later / Deny; `propose_at` proposals; one repeating rule per agent (API only). `app/`: Agent Gate iOS app (`scripts/build-app`; `sim` for the simulator, `check` to compile only). Icons in `design/icon-v2/`.
- `iphone_cua/mcp_server.py`: thin stdio MCP server forwarding to the daemon (`IPHONE_CUA_URL`, default `http://127.0.0.1:8765`). Start with `./run-mcp`.
- `iphone_cua/phone.py`: tunnel, HID, unlock, runner launch, UI Automation prompt answer (`keylog.py`). `wda.py` client, `compact.py`/`screen.py` element rows with stable ids, `directory.py` + `directory/*.json` generic app maps, `phonemap.py` learned maps (in `state/phonemap` or `map_dir`).
- Fast path: `runner/CUACommands.m` adds `POST /cua` to WebDriverAgent (act and watch in one call). `tools/wda_inject.py` copies it in; `scripts/build-runner` clones WDA at a pinned commit, injects, builds, brands (`scripts/brand-runner`).
- `lab/`: offline tests (run by `scripts/verify`), simulator lab (`sim_lab.sh`, `sim.py`, `stepbench.py`), phone tools (`map_apps.py`, `install_app.py`, `runner_host.py`, `phone_proof.py`, `session_tests.py`, `bench.py`).
- `wda/`, `dd/`, `state/` are local and gitignored.

## Run
- `scripts/setup` checks prerequisites, makes `.venv`, writes `~/.config/iphone-cua/config.json` from `config.example.json` (`IPHONE_CUA_CONFIG` overrides; `state/config.json` overrides both). `python -m iphone_cua.config [key]` prints the resolved config.
- `scripts/build-runner` (`--unsigned` compile check), then `xcrun devicectl device install app --device <udid> dd/Build/Products/Debug-iphoneos/WebDriverAgentRunner-Runner.app`.
- Daemon: `./run-daemon` in a terminal that outlives the agent's turn (a `nohup` from an agent shell can die with it). `./ctl status`, `./ctl <op> '<json>'`, `./ctl stop`. Restarting drops consent.
- Checks: `scripts/verify` (lint, AGENTS.md size, leak check, offline tests; `--app` compiles the app). Phone tests: `lab/session_tests.py`, `lab/bench.py`.

## Config and secrets
- No personal values in tracked files: `lab/leak_check.py` fails on UDIDs, Tailscale/LAN addresses, home paths, hard-coded team ids, and any word in `~/.config/iphone-cua/private-words.txt`.
- `agent_cidrs` decides who may call `/act` (default localhost; add `100.64.0.0/10` for agents over Tailscale). The phone's own IPs are never agents. Keep `require_consent` true outside development.
- Agent token: `~/.config/iphone-cua/agent_token` (mode 600), read by the daemon at start. While it exists, agent routes need `X-Agent-Token` (constant-time compare) and an own Host (`127.0.0.1`, `localhost`, `daemon_host`, `consent_host`, `allowed_hosts`), else 403 before any work. `run-mcp`, `ctl` and the `lab/` phone tools send it from the same file on each call. No file: as before. `/status` shows `token_required`, never the value; `consent_log` only with a token. Never print, log, commit or put it in argv (`ctl` passes it with `curl -K`). README "Agent token" has rollout and rollback.
- Passcode: `~/.config/iphone-cua/passcode` (mode 600). Never print, log, commit or send it. `gate_key` (HMAC key shared with the app) lives beside it.

## Landmines
- Passcode: one entry at a time inside a consent session, renewed only after a confirmed unlock (so a phone that auto-locks is unlocked again without the owner; locking it by hand does not stop the agent, Stop does, and Stop halts typing before the next digit), only when the phone is locked with its screen off (screen on means the owner may be using it), every digit confirmed before the next; any surprise stops before submit. At most 2 unverified submits ever (`state/passcode_guard.json`); if it trips, the owner unlocks by hand once. Never raise either limit (`lab/safety_test.py`).
- "Enable UI Automation" passcode prompt (after a reboot or fresh runner install): answered at most once per consent session under the same guard. iOS hides it from accessibility, so the daemon spots the lock icon in a screenshot and confirms each key in `keylog.py`. While it is up the runner is never relaunched (each relaunch re-prompts). Never raise the limit (`lab/prompt_test.py`).
- iPhone Mirroring on the Mac steals that prompt and runner launch fails; close it.
- Stop is checked right before every gesture, runner call, launch, screenshot and Safari call (`Phone.check_session`); only the lock button and cleanup run without a session. An action that may have reached the phone is never repeated: HID retries only if no press landed, `/act` only if nothing moved. Gate decisions re-check the request, mode, rule and session after every await (`lab/reliability_test.py`).
- Restarting the daemon kills the runner ~30-40 s later; the next action restarts it (3-15 s). Only the daemon that launched the runner stops it: another process killing it left the live daemon stuck at "requesting test configuration" for 120 s.
- No phone log streams except `keylog.py` during the prompt answer: an open stream kept diagnosticd at 33-100% phone CPU (`lab/safety_test.py` checks).
- The phone locks ~10-15 s after unlock with no face in view; a `PreventUserIdleDisplaySleep` assertion held only while the agent acted in the last `keepalive_idle_s` keeps it awake. Don't tap the Dynamic Island (scrolls lists to top).
- HID taps are ignored while the screen is dimmed; the first action after idle checks brightness and wakes it. Every HID press is released in a `finally`.
- Transports: `usb`, `rp` (remote pairing, e.g. over Tailscale), `lan` (needs lockdown `EnableWifiConnections`); `auto` tries them in that order. The RemotePairing port moves (it is not always 49152): `rpdiscover.py` tries `rp_port`, the last good port (`state/rp_port.json`), then 49152, then scans 49152-65535 for the `RPPairing` reply (~10 s over Tailscale). The runner listens on `phone_ip`; the Mac must reach it. `scripts/pair` tests the pairing and repairs it (phone unlocked, same Wi-Fi or cable); it pins `host_identifier`, because the default ID comes from the Mac hostname and a rename breaks it. An open Safari web session blocks every other app launch ("Guided Access active"), so `web_close` also quits Safari.
- The automation indicator outlives the runner for minutes; only quiet mode avoids it. Quiet OCR misses single digits and some labels; HID taps don't focus some SwiftUI search fields (typing taps via the runner).
- Right after an app opens, taps are dropped for ~0.35-0.5 s, and nav titles flip ~0.5 s before the screen settles: replies at a flip mark the screen unsettled and the next action re-reads (`nav_settle_s`, `switch_settle_s`, `steady_s`, `change_min_s`).
- Scrolls use cubic ease-out plus a 1 pt reverse micro-brake during the hold (identical hold samples still fling). A tap on a moving list only stops it: `reveal` waits for two agreeing reads before tapping.
- With the keyboard up, drags low on the screen type stray characters; scrolls stay above `kbtop`.
- Code changes need a daemon restart (drops consent); try phone fixes from a separate process (`lab/runner_host.py`).
- Safari driver needs Web Inspector and Remote Automation (Settings > Apps > Safari > Advanced).
- The daemon changes no phone settings. Phone safety: no sending, posting, paying, deleting, purchases or account/security changes; restore any toggled setting at once.
