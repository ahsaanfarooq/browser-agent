"""#22: Session._start_xvfb() must POLL for the X lock file instead of a flat 1.5s sleep.
Before this fix it Popen'd Xvfb, slept a fixed 1.5s, and returned unconditionally — no
confirmation Xvfb actually came up. Under VPS load, Xvfb sometimes wasn't ready in 1.5s, so the
very next start_vnc() call (inside ensure()) raised "Xvfb not running", which ensure() swallows
into a bare log.warning — the live view silently never started for that ensure() call (7
occurrences found in logs/mcp.log across 2026-07). This test never touches the real Xvfb/display —
subprocess.Popen and xvfb_up() are monkeypatched so it's a pure control-flow check, safe to run
standalone (no CDP, no shared Chrome, no shared display :60)."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import browser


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


def test_polls_until_up(t):
    sess = browser.Session()
    calls = {"popen": 0, "xvfb_up": 0}
    up_after = 3   # simulate Xvfb becoming ready on the 4th xvfb_up() call

    def fake_popen(*a, **kw):
        calls["popen"] += 1
        class _P:
            pid = 1
        return _P()

    def fake_xvfb_up():
        calls["xvfb_up"] += 1
        return calls["xvfb_up"] > up_after

    orig_popen, orig_sleep = browser.subprocess.Popen, browser.time.sleep
    browser.subprocess.Popen = fake_popen
    sess.xvfb_up = fake_xvfb_up
    browser.time.sleep = lambda s: None
    try:
        sess._start_xvfb()   # must not raise
    except Exception as e:
        case(t, "#22 _start_xvfb polls instead of raising unexpectedly", False, detail=repr(e))
        return
    finally:
        browser.subprocess.Popen, browser.time.sleep = orig_popen, orig_sleep

    case(t, "#22 _start_xvfb polls xvfb_up() more than once before returning",
         calls["xvfb_up"] > 1, detail=str(calls))
    case(t, "#22 _start_xvfb only Popens Xvfb once", calls["popen"] == 1, detail=str(calls))


def test_raises_if_never_up(t):
    sess = browser.Session()
    orig_popen, orig_sleep = browser.subprocess.Popen, browser.time.sleep

    def fake_popen(*a, **kw):
        class _P:
            pid = 1
        return _P()

    browser.subprocess.Popen = fake_popen
    sess.xvfb_up = lambda: False   # never comes up
    browser.time.sleep = lambda s: None
    raised = False
    try:
        sess._start_xvfb()
    except RuntimeError:
        raised = True
    finally:
        browser.subprocess.Popen, browser.time.sleep = orig_popen, orig_sleep

    case(t, "#22 _start_xvfb raises RuntimeError if Xvfb never comes up", raised)


def main():
    t = Tally()
    test_polls_until_up(t)
    test_raises_if_never_up(t)
    print(f"\n{'='*48}\ntest_xvfb_poll: {t.passed} passed, {t.failed} failed")
    sys.exit(1 if t.failed else 0)


if __name__ == "__main__":
    main()
