import json
import os
import socket
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "state"
STATE.mkdir(exist_ok=True)
SECRET_DIR = Path(os.path.expanduser(os.environ.get("IPHONE_CUA_HOME", "~/.config/iphone-cua")))
CONFIG_FILE = Path(os.path.expanduser(os.environ.get("IPHONE_CUA_CONFIG", str(SECRET_DIR / "config.json"))))
LOCAL_CONFIG = Path(os.environ.get("IPHONE_CUA_LOCAL_CONFIG", str(STATE / "config.json")))
TOKEN_HEADER = "X-Agent-Token"


@dataclass
class Config:
    udid: str = ""
    team_id: str = ""
    bundle_prefix: str = ""
    phone_ip: str = ""
    runner_bundle: str = ""
    wda_hosts: list = field(default_factory=list)
    wda_port: int = 8100
    hid_idle_s: float = 45
    wda_bind_ip: str = ""
    consent_phone_ips: list = field(default_factory=list)
    agent_cidrs: list = field(default_factory=lambda: ["127.0.0.1/32"])
    lan_host: str = ""
    rp_host: str = ""
    rp_port: int = 0
    transport: str = "auto"
    daemon_host: str = "0.0.0.0"
    consent_host: str = ""
    map_dir: str = ""
    asc_key_id: str = ""
    asc_key_path: str = ""
    asc_issuer_id: str = ""
    daemon_port: int = 8765
    allowed_hosts: list = field(default_factory=list)
    auto_unlock: bool = True
    lock_key5: tuple = (0.5, 0.50)
    prompt_key5: tuple = (0.5, 0.615)
    lock_rows: tuple = (0.39, 0.50, 0.61, 0.72)
    prompt_rows: tuple = (0.505, 0.615, 0.725, 0.835)
    key_cols: tuple = (0.25, 0.5, 0.75)
    max_unverified_submits: int = 2
    prompt_log_wait_s: float = 8
    prompt_relaunch_s: float = 30
    prompt_dismiss_s: float = 6
    consent_minutes_default: int = 30
    require_consent: bool = True
    keepalive_idle_s: int = 180
    driver: str = "runner"
    runner_idle_s: int = 0
    ready_cache_s: float = 20.0
    prewarm: bool = True
    launch_stall_s: float = 35.0
    settle_s: float = 0.15
    type_frequency: int = 0
    type_via: str = "wda"
    open_cap_s: float = 1.5
    fast: bool = True
    tap_via: str = "hid"
    change_wait_s: float = 0.8
    switch_settle_s: float = 0.18
    scroll_wait_s: float = 1.6
    read_gap_s: float = 0.02
    change_min_s: float = 0.10
    home_first_s: float = 0.10
    steady_s: float = 0.03
    tap_first_s: float = 0.04
    nav_settle_s: float = 0.12
    drag_dur_s: float = 0.14
    drag_hold_s: float = 0.08
    scroll_read_s: float = 0.02

    @classmethod
    def load(cls, derive=True):
        c = cls()
        for p in (CONFIG_FILE, LOCAL_CONFIG):
            if p.exists():
                for k, v in json.loads(p.read_text()).items():
                    if hasattr(c, k):
                        setattr(c, k, tuple(v) if isinstance(getattr(c, k), tuple) else v)
        if derive:
            c.derive()
        return c

    def derive(self):
        if not self.runner_bundle and self.bundle_prefix:
            self.runner_bundle = f"{self.bundle_prefix}.WebDriverAgentRunner.xctrunner"
        if self.phone_ip:
            self.wda_hosts = self.wda_hosts or [self.phone_ip]
            self.wda_bind_ip = self.wda_bind_ip or self.phone_ip
            self.consent_phone_ips = self.consent_phone_ips or [self.phone_ip]
            self.lan_host = self.lan_host or self.phone_ip
            self.rp_host = self.rp_host or self.phone_ip
            self.consent_host = self.consent_host or route_ip(self.phone_ip)
        self.consent_host = self.consent_host or "127.0.0.1"
        return self

    def missing(self):
        return [k for k in ("udid", "team_id", "bundle_prefix", "phone_ip") if not getattr(self, k)]


def route_ip(target):
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect((target, 9))
            return s.getsockname()[0]
    except OSError:
        return ""


def passcode():
    p = SECRET_DIR / "passcode"
    return p.read_text().strip() if p.exists() else None


def agent_token():
    p = SECRET_DIR / "agent_token"
    try:
        return p.read_text().strip()
    except FileNotFoundError:
        return None


def agent_headers():
    t = agent_token()
    return {TOKEN_HEADER: t} if t else {}


if __name__ == "__main__":
    c = Config.load()
    if len(sys.argv) > 1:
        v = getattr(c, sys.argv[1])
        print(" ".join(map(str, v)) if isinstance(v, (list, tuple)) else v)
    else:
        print(json.dumps(c.__dict__, indent=1, default=list))
