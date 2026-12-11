import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NAME = "CUACommands.m"
ANCHOR = "FBCustomCommands.m"
REF = "CA0C0A000000000000000001"
KB_CALL = "  [FBConfiguration.sharedInstance configureDefaultKeyboardPreferences];\n"
KB_METHOD = "- (void)configureDefaultKeyboardPreferences\n{"
KB_GUARD = "- (void)configureDefaultKeyboardPreferences\n{\n  if (YES) { return; }"


def preserve_keyboard_prefs(wda):
    changed = []
    tests = wda / "WebDriverAgentRunner" / "UITestingUITests.m"
    if tests.exists():
        t = tests.read_text()
        if KB_CALL in t:
            tests.write_text(t.replace(KB_CALL, "", 1))
            changed.append("UITestingUITests.m")
    cfg = wda / "WebDriverAgentLib" / "Utilities" / "FBConfiguration.m"
    if cfg.exists():
        c = cfg.read_text()
        if KB_GUARD not in c:
            if KB_METHOD not in c:
                raise RuntimeError("configureDefaultKeyboardPreferences not found in FBConfiguration.m")
            cfg.write_text(c.replace(KB_METHOD, KB_GUARD, 1))
            changed.append("FBConfiguration.m")
    return "keyboard prefs preserved" + (f" ({', '.join(changed)})" if changed else "")


def inject(wda):
    kb = preserve_keyboard_prefs(wda)
    shutil.copy(ROOT / "runner" / NAME, wda / "WebDriverAgentLib" / "Commands" / NAME)
    proj = wda / "WebDriverAgent.xcodeproj" / "project.pbxproj"
    s = proj.read_text()
    if NAME in s:
        return f"already injected; {kb}"
    ref_line = next(l for l in s.splitlines() if f"/* {ANCHOR} */ = {{isa = PBXFileReference" in l)
    anchor_ref = ref_line.strip().split()[0]
    s = s.replace(ref_line, ref_line + "\n" + ref_line.replace(anchor_ref, REF).replace(ANCHOR, NAME), 1)
    s = s.replace(f"{anchor_ref} /* {ANCHOR} */,", f"{anchor_ref} /* {ANCHOR} */,\n\t\t\t\t{REF} /* {NAME} */,", 1)
    builds = re.findall(rf"(\w+) /\* {re.escape(ANCHOR)} in Sources \*/ = \{{isa = PBXBuildFile; fileRef = {anchor_ref}", s)
    for i, b in enumerate(builds, start=2):
        nb = f"CA0C0A0000000000000000{i:02d}"
        line = next(l for l in s.splitlines() if l.strip().startswith(f"{b} /* {ANCHOR} in Sources */ = {{isa = PBXBuildFile"))
        s = s.replace(line, line + "\n" + line.replace(b, nb).replace(anchor_ref, REF).replace(ANCHOR, NAME), 1)
        s = s.replace(f"\t{b} /* {ANCHOR} in Sources */,", f"\t{b} /* {ANCHOR} in Sources */,\n\t\t\t\t{nb} /* {NAME} in Sources */,", 1)
    proj.write_text(s)
    return f"injected into {len(builds)} targets; {kb}"


if __name__ == "__main__":
    print(inject(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "wda"))
