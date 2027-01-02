import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOME = Path(os.path.expanduser(os.environ.get("IPHONE_CUA_HOME", "~/.config/iphone-cua")))
PATTERNS = {
    "device udid": re.compile(r"\b0000[0-9]{4}-[0-9A-F]{16}\b"),
    "tailscale address": re.compile(r"\b100\.(?!64\.0\.)(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.[0-9]{1,3}\.[0-9]{1,3}\b"),
    "private LAN address": re.compile(r"\b(10\.(?!0\.0\.)[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}|192\.168\.[0-9]{1,3}\.[0-9]{1,3})\b"),
    "home path": re.compile(r"(/Users/|/home/)[a-z][a-z0-9_-]+/"),
    "apple team id in signing": re.compile(r"DEVELOPMENT_TEAM[ =:]+(?!\$)[A-Z0-9]{10}\b"),
}
SKIP = {"lab/leak_check.py"}


PATTERNS_ANY = re.compile("|".join(f"(?:{rx.pattern})" for rx in PATTERNS.values()))


def words():
    p = HOME / "private-words.txt"
    if not p.exists():
        return []
    return [w.strip() for w in p.read_text().splitlines() if w.strip() and not w.startswith("#")]


def main():
    files = subprocess.run(["git", "ls-files", "-co", "--exclude-standard"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
    ws = words()
    private = [re.compile(re.escape(w), re.I) for w in ws]
    private_any = re.compile("|".join(re.escape(w) for w in ws), re.I) if ws else None
    hits = []
    for f in files:
        if f in SKIP:
            continue
        try:
            text = (ROOT / f).read_text(errors="ignore")
        except (IsADirectoryError, FileNotFoundError):
            continue
        has_pat = PATTERNS_ANY.search(text) is not None
        has_priv = private_any is not None and private_any.search(text) is not None
        if not has_pat and not has_priv:
            continue
        for n, line in enumerate(text.splitlines(), 1):
            if has_pat and PATTERNS_ANY.search(line):
                for name, rx in PATTERNS.items():
                    if rx.search(line):
                        hits.append(f"{f}:{n}: {name}")
            if has_priv and private_any.search(line):
                for rx in private:
                    if rx.search(line):
                        hits.append(f"{f}:{n}: private word")
    for h in hits:
        print(h)
    print(f"leak check: {len(files)} files, {len(private)} private words, {len(hits)} hits")
    sys.exit(1 if hits else 0)


if __name__ == "__main__":
    main()
