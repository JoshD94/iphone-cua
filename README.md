# iphone-cua

Let an AI agent use your real iPhone: open apps, read the screen as compact text, tap, type and scroll, through an [MCP](https://modelcontextprotocol.io) server. Every session needs your OK on the phone first.

[![Claude using a real iPhone through iphone-cua to find ramen near Times Square in Apple Maps](design/demo.jpg)](https://x.com/joshua_dirga/status/2130913188590113269)

[Watch the demo on X](https://x.com/joshua_dirga/status/2130913188590113269): Claude finds a ramen spot near Times Square that's open now, reads its menu and maps the walk, on a real iPhone.

How it works: a small daemon on your Mac talks to the iPhone with [pymobiledevice3](https://github.com/doronz88/pymobiledevice3) and starts a [WebDriverAgent](https://github.com/appium/WebDriverAgent) XCUITest runner on the phone. An agent (Claude Code or any MCP client) calls the daemon through `run-mcp`. The optional **Agent Gate** app shows consent requests as notifications, a Live Activity and a Control Center toggle.

```
agent (MCP client) ──stdio──> run-mcp ──HTTP──> daemon (Mac) ──tunnel──────────> iPhone: WebDriverAgent runner
                                                     └──── consent page / push ──> iPhone: Agent Gate app (optional)
```

## Prerequisites

Tested with these exact versions (December 2026). Older ones may work but are untested.

| What | Tested | Notes |
|---|---|---|
| Mac | macOS 27.2.1, Apple silicon | The daemon and all builds run on the Mac. |
| Xcode | 27.2 (27B52) | From the App Store. Run it once, accept the license, sign in with your Apple ID (Xcode > Settings > Accounts). |
| iPhone | iPhone 17, iOS 27.2.1 | One phone per daemon. |
| Developer Mode | on | Settings > Privacy & Security > Developer Mode, then restart. The switch shows up after the phone has been connected to Xcode once. |
| UI Automation | on | Settings > Developer > Enable UI Automation. |
| Apple Developer account | paid team ($99/year) used here | See "Paid or free account" below. |
| Python | 3.15.2 for the daemon; 3.12.14 for a remote MCP client | `scripts/setup` asks uv for Python 3.12 or newer. |
| [uv](https://docs.astral.sh/uv/) | 0.13.9 (Mac), 0.12.19 (Linux) | `brew install uv` |
| pymobiledevice3 | 11.70.0 | Pinned in `requirements.txt`; installed by `scripts/setup`. |
| xcodegen | 2.45.4 | Only for the Agent Gate app: `brew install xcodegen`. |
| Network | Mac can reach the phone's IP | Same Wi-Fi, or [Tailscale](https://tailscale.com) on both (optional; also lets agents on other machines reach the daemon). |
| MCP client | Claude Code | Any MCP client that runs stdio servers works. |

### Paid or free account

- **Paid Apple Developer Program team**: signing lasts a year, and push notifications work, so Agent Gate can notify you. This is what the project was built and tested with.
- **Free Personal Team** (any Apple ID): the runner can be signed, but the profile expires after **7 days**. Then the runner stops launching and you rebuild and reinstall it (step 4 again). Free teams can't use push notifications, so skip Agent Gate and approve sessions on the consent web page instead. These are Apple's rules; the free path has not been tested end to end here.

## Install

### 1. Clone and set up

```sh
git clone https://github.com/JoshD94/iphone-cua.git
cd iphone-cua
scripts/setup
```

`scripts/setup` checks the prerequisites and tells you what's missing. It creates `.venv` with the pinned packages and writes your config to `~/.config/iphone-cua/config.json` (from `config.example.json`, mode 600). Run it again any time; it never overwrites your config.

### 2. Fill in your config

Edit `~/.config/iphone-cua/config.json`:

| Key | What to put | Where to find it |
|---|---|---|
| `udid` | your iPhone's identifier | Plug in the phone, then `xcrun devicectl list devices` (Identifier column) or `.venv/bin/pymobiledevice3 usbmux list` |
| `team_id` | your 10-character Apple team ID | Xcode > Settings > Accounts > your team, or developer.apple.com > Account > Membership |
| `bundle_prefix` | a reverse-DNS prefix you control, e.g. `com.yourname` | Your choice; app IDs become `<prefix>.WebDriverAgentRunner` and `<prefix>.agentgate` |
| `phone_ip` | the phone's IP the Mac can reach | Settings > Wi-Fi > (i) on your network, or the Tailscale app |
| `transport` | `auto` (USB, then remote pairing, then Wi-Fi), or `usb`, `rp`, `lan` | Start with `auto` and the cable plugged in |
| `agent_cidrs` | who may call the daemon | Default `["127.0.0.1/32"]` (agents on this Mac only). Add `"100.64.0.0/10"` to accept agents over Tailscale |
| `allowed_hosts` | extra names agents use to reach the daemon | Only checked once you add an agent token (see [Agent token](#agent-token)); e.g. your Mac's Tailscale name |

`.venv/bin/python -m iphone_cua.config` prints the resolved config. A `state/config.json` in the repo, if you make one, overrides the file above; it is good for local experiments.

### 3. Pair and trust

1. Plug the iPhone into the Mac, unlock it and tap **Trust**, then enter the passcode.
2. Turn on Developer Mode and Enable UI Automation (see Prerequisites).
3. Optional, for no cable: `lan` needs Wi-Fi developer connections; `rp` needs a one-time remote pairing (`.venv/bin/pymobiledevice3 remote --help`).

### 4. Build and install the runner

```sh
scripts/build-runner
xcrun devicectl device install app --device <udid> dd/Build/Products/Debug-iphoneos/WebDriverAgentRunner-Runner.app
```

`build-runner` clones WebDriverAgent at a pinned commit into `wda/`, adds `runner/CUACommands.m` (a faster one-call endpoint), builds it signed with your team and renames it "Agent Gate Engine". The first build takes a few minutes. With a free team, the first launch needs Settings > General > VPN & Device Management > trust your developer certificate.

`scripts/build-runner --unsigned` only checks that it compiles, with no Apple account.

### 5. Start the daemon

```sh
./run-daemon
```

Keep it running in its own terminal window. Check it from another window: `./ctl status`.

### 6. Register the MCP server

Claude Code:

```sh
claude mcp add iphone -- "$PWD/run-mcp"
```

Other MCP clients: run `<repo>/run-mcp` as a stdio server. For an agent on another machine, set up a checkout there with `scripts/setup --mcp-only`, register `run-mcp` with `IPHONE_CUA_URL=http://<mac-ip>:8765`, add that machine's network to `agent_cidrs`, and give it a copy of the agent token (see [Agent token](#agent-token)).

### 7. Optional: Agent Gate app

```sh
scripts/build-app
.venv/bin/python -m lab.install_app app/build/dd/Build/Products/Debug-iphoneos/AgentGate.app
```

It needs a paid team (push notifications). To get pushes, create an APNs key at developer.apple.com > Keys and save `state/apns.json`:

```json
{"key_id": "ABC123DEFG", "key_path": "/path/to/AuthKey_ABC123DEFG.p8", "host": "api.sandbox.push.apple.com"}
```

Without the app or a key, the agent gets a consent link instead: open `http://<mac-ip>:8765/consent` in Safari on the phone and tap Allow.

### 8. First command

Ask your agent:

> Use the iphone tools to open Settings > General > About and tell me my iOS version.

The agent calls `iphone_request_session`, you tap Allow on the phone, and it runs. The first action starts the runner, which takes 3-25 seconds.

You can also drive it by hand: `./ctl open '{"app":"Settings > General > About"}'` (after allowing a session).

## Safety model

- **Consent first.** Every action except status returns 403 until you allow a session on the phone: Allow 30 min / 1 h, Later, or Deny. Only the phone's own IP can approve. Stop it any time from Agent Gate, the Control Center toggle or the consent page.
- **Who can call.** Only addresses in `agent_cidrs` may use the agent endpoints, and only with JSON bodies, so a web page open on the Mac cannot post to them. The phone's own addresses can never act as an agent. With an [agent token](#agent-token), callers also need the token and the daemon's own address or name in the `Host` header, so another device on the same network, or a web page that points a name at the Mac, gets 403.
- **Passcode guard.** Optional auto-unlock reads the passcode from `~/.config/iphone-cua/passcode` (create it yourself, mode 600; leave it out to always unlock by hand). Inside an allowed session it unlocks again if the phone auto-locks, but stops after one entry that does not unlock it. To stop an agent, press Stop; locking the phone is not enough. It types only when the screen is off (screen on means you may be using the phone), and checks every digit before the next. After 2 unconfirmed submits it stops for good until you unlock by hand once, so iOS never counts up failed attempts.
- **No sending, paying or deleting.** Taps on labels that look like send, post, pay, delete or purchase are refused in batched scripts, and the agent instructions ask it to get your explicit yes first. The daemon changes no phone settings.
- **No background spying.** The agent works on the foreground app of an unlocked phone. Phone logs aren't streamed, and the runner stops when the session ends.

## Agent token

Recommended as soon as agents reach the daemon over a network. While `~/.config/iphone-cua/agent_token` exists on the Mac, every agent call must send that token in an `X-Agent-Token` header (compared in constant time) and use a `Host` the daemon knows as its own: `127.0.0.1`, `localhost`, `daemon_host`, `consent_host`, or a name in `allowed_hosts`. Anything else gets 403 before the daemon does any work. `run-mcp`, `./ctl` and the `lab/` phone tools read the same file on every call and send it. The Agent Gate app and the consent page keep their own checks.

The daemon reads the file when it starts. Without the file it works as before, except that `/status` no longer lists the recent consent log (the app still shows it). `/status` says `"token_required": true` or `false`, never the value. Keep the token out of the repo, command lines, logs and chat.

Turn it on, callers first, then the daemon:

1. On the Mac, create the token (nothing is printed):

   ```sh
   (umask 077; python3 -c 'import secrets; print(secrets.token_urlsafe(32))' > ~/.config/iphone-cua/agent_token)
   ```

   Callers on the Mac send it from now on; the running daemon ignores it until it restarts.
2. On every other machine that runs `run-mcp`, copy it over SSH without printing it:

   ```sh
   (umask 077; mkdir -p ~/.config/iphone-cua && ssh <mac> 'cat ~/.config/iphone-cua/agent_token' > ~/.config/iphone-cua/agent_token)
   ```

3. If an agent reaches the daemon by a name instead of an address, add that name to `allowed_hosts`.
4. Restart the daemon while no session is active (`./ctl restart`, or your LaunchAgent). Now it is enforced.

Check: `./ctl status` on the Mac and the MCP `iphone_status` tool on each caller show `"token_required": true`; a plain `curl -s -o /dev/null -w '%{http_code}' http://<mac-ip>:8765/status` gives `403`.

Rollback: delete `~/.config/iphone-cua/agent_token` on the Mac and restart the daemon. Callers that still hold a copy keep sending it, which the daemon then ignores. To rotate, write a new token on the Mac, copy it to the callers, and restart the daemon.

## Troubleshooting

| Symptom | Fix |
|---|---|
| Runner launch fails or hangs, "Enable UI Automation" asks for the passcode | Close **iPhone Mirroring** on the Mac: it takes over that prompt. Then enter the passcode on the phone (needed after a reboot or a fresh runner install). |
| "requesting test configuration" for minutes | Only one daemon may own the runner. Stop other daemons or `xcodebuild test` runs and retry. |
| Runner stopped working after a week | Free team: the profile expired. Run step 4 again. |
| `runner not reachable` | The Mac can't reach `phone_ip:8100`. Check the IP, that both are on the same network (or Tailscale), and that the phone is unlocked. |
| Taps ignored | The screen was dimmed or locked; the next action wakes it. Keep the phone awake on a stand while testing. |
| Agent gets 403 "no consent" | Expected until you tap Allow. From another machine: add its network to `agent_cidrs`. |
| Agent gets 403 "forbidden" after you added a token | That machine has no copy of `~/.config/iphone-cua/agent_token` or an old one, or it calls the daemon by a name missing from `allowed_hosts`. |
| `scripts/build-runner` signing errors | Check `team_id`, sign in to Xcode with that Apple ID, and pick a `bundle_prefix` nobody else has registered. |
| The automation indicator stays on screen | iOS keeps it up for a few minutes after the runner stops. Quiet mode (`via: "quiet"`) avoids it but reads the screen by OCR. |

## Limits

- macOS only for the daemon. One iPhone per daemon.
- The phone must be unlocked and awake; the agent uses whatever is in the foreground.
- Quiet mode (no runner) reads the screen by OCR and misses some labels and single digits.
- Some SwiftUI search fields ignore direct taps; typing goes through the runner.
- Control without the cable is proven over Tailscale on the same Wi-Fi; from another network (cellular) it is not proven yet.
- Research-grade code: expect rough edges, and read `AGENTS.md` before changing behavior.

## Development

`scripts/verify` runs lint, a leak check (no device IDs, private IPs or home paths in tracked files; add your own words to `~/.config/iphone-cua/private-words.txt`) and the offline tests. `scripts/verify --app` also compiles Agent Gate. The simulator lab (`lab/sim_lab.sh`) benchmarks without a phone. Agent-facing notes: `AGENTS.md`.

## License

GPL-3.0-or-later (`LICENSE`), because the daemon imports pymobiledevice3 (GPL-3.0-or-later). WebDriverAgent is BSD-3-Clause and is cloned at build time, not vendored. Details and credits: `THIRD_PARTY_NOTICES.md`.
