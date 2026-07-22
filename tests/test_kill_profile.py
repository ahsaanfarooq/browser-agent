"""#25: kill_profile()/profile_is_running() must act on an explicit ports dict, never config.*
— this is what lets the idle sweep and admin_cli.py close a profile OTHER than whichever one
the calling process is currently on, without disturbing that process's own active profile.
subprocess is monkeypatched so this never touches real processes. Standalone - no live Chrome."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import browser
import config

FAKE_PORTS = {"cdp_port": 9399, "display": ":99", "vnc_port": 5999,
              "ws_port": 6999, "ws_public_port": 6998}


class Tally:
    def __init__(self):
        self.passed = 0
        self.failed = 0


def case(t, name, cond, detail=""):
    if cond:
        t.passed += 1
        print(f"  PASS {name}")
    else:
        t.failed += 1
        print(f"  FAIL {name}" + (f"  — {detail}" if detail else ""))


def test_kill_profile_uses_explicit_ports_not_config(t):
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        class _R:
            returncode = 1
        return _R()

    orig_run, orig_cdp_port = browser.subprocess.run, config.CDP_PORT
    browser.subprocess.run = fake_run
    config.CDP_PORT = 1111   # deliberately different from FAKE_PORTS — proves kill_profile
                             # ignores config.* entirely and only uses the passed dict
    try:
        browser.kill_profile("/tmp/fake-profile-dir", FAKE_PORTS, keep_display=True)
    finally:
        browser.subprocess.run, config.CDP_PORT = orig_run, orig_cdp_port

    joined = [" ".join(c) for c in calls]
    case(t, "#25 kills by the PASSED cdp_port (9399), not config.CDP_PORT (1111)",
         any("remote-debugging-port=9399" in c for c in joined), detail=str(joined))
    case(t, "#25 kills by the passed profile_dir",
         any("user-data-dir=/tmp/fake-profile-dir" in c for c in joined), detail=str(joined))
    case(t, "#25 kills by the passed vnc_port", any("rfbport 5999" in c for c in joined), detail=str(joined))
    case(t, "#25 kills by the passed ws_port", any("127.0.0.1:6999" in c for c in joined), detail=str(joined))
    case(t, "#25 kills by the passed ws_public_port", any("0.0.0.0:6998" in c for c in joined), detail=str(joined))
    case(t, "#25 keep_display=True never touches Xvfb",
         not any("Xvfb" in c for c in joined), detail=str(joined))


def test_kill_profile_keep_display_false_kills_xvfb(t):
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        class _R:
            returncode = 1
        return _R()

    orig_run = browser.subprocess.run
    browser.subprocess.run = fake_run
    try:
        browser.kill_profile("/tmp/fake-profile-dir", FAKE_PORTS, keep_display=False)
    finally:
        browser.subprocess.run = orig_run

    joined = [" ".join(c) for c in calls]
    case(t, "#25 keep_display=False kills Xvfb on the passed display",
         any("Xvfb :99" in c for c in joined), detail=str(joined))


def test_profile_is_running_probes_passed_cdp_port(t):
    case(t, "#25 profile_is_running returns False for an unreachable cdp_port",
         browser.profile_is_running(FAKE_PORTS) is False)


def main():
    t = Tally()
    test_kill_profile_uses_explicit_ports_not_config(t)
    test_kill_profile_keep_display_false_kills_xvfb(t)
    test_profile_is_running_probes_passed_cdp_port(t)
    print(f"\n{'='*48}\ntest_kill_profile: {t.passed} passed, {t.failed} failed")
    sys.exit(1 if t.failed else 0)


if __name__ == "__main__":
    main()
