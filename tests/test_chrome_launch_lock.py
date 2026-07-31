"""#49: two concurrent server.py processes (two Claude Code sessions) racing ensure_infra() on
the SAME cold/idle-closed profile could both observe cdp_up() == False and both launch their own
Xvfb+Chrome pointed at the identical --user-data-dir/--remote-debugging-port — the same class of
bug as 2026-07-13's duplicate-websockify incident (#38/#41/#46), which start_vnc() already fixed
with a cross-process flock. Session._launch_infra_locked() applies the same fix to Chrome/Xvfb
launch. Uses REAL fcntl.flock (advisory locks are per open-file-description, so this genuinely
exercises the lock across threads standing in for concurrent processes) but fake cdp_up/
_start_xvfb/_start_chrome — no live Chrome/CDP needed."""
import sys, os, threading, time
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


def test_skips_launch_when_already_up(t):
    s = browser.Session()
    calls = {"xvfb": 0, "chrome": 0}
    s.cdp_up = lambda: True   # already up — nothing to launch
    s._start_xvfb = lambda: calls.__setitem__("xvfb", calls["xvfb"] + 1)
    s._start_chrome = lambda: calls.__setitem__("chrome", calls["chrome"] + 1)

    s._launch_infra_locked()
    case(t, "#49 cdp already up -> _start_xvfb/_start_chrome never called",
         calls == {"xvfb": 0, "chrome": 0}, detail=str(calls))


def test_launches_when_down(t):
    s = browser.Session()
    calls = {"xvfb": 0, "chrome": 0}
    s.cdp_up = lambda: False
    s._start_xvfb = lambda: calls.__setitem__("xvfb", calls["xvfb"] + 1)
    s._start_chrome = lambda: calls.__setitem__("chrome", calls["chrome"] + 1)

    s._launch_infra_locked()
    case(t, "#49 cdp down -> both _start_xvfb and _start_chrome are called exactly once",
         calls == {"xvfb": 1, "chrome": 1}, detail=str(calls))


def test_concurrent_racers_only_launch_chrome_once(t):
    """The actual race: N threads (standing in for N concurrent server.py processes on the same
    profile) all call _launch_infra_locked() at once while cdp_up() is False. Without the flock,
    every racer would see cdp_up()==False and call _start_chrome(); with it, only the FIRST one
    to acquire the lock launches — everyone else re-checks cdp_up() (now True) and no-ops."""
    s = browser.Session()
    calls = {"xvfb": 0, "chrome": 0}
    state = {"up": False}
    call_lock = threading.Lock()

    def fake_cdp_up():
        return state["up"]

    def fake_start_xvfb():
        with call_lock:
            calls["xvfb"] += 1

    def fake_start_chrome():
        time.sleep(0.08)   # widen the race window — a real Chrome launch takes seconds
        with call_lock:
            calls["chrome"] += 1
        state["up"] = True

    s.cdp_up = fake_cdp_up
    s._start_xvfb = fake_start_xvfb
    s._start_chrome = fake_start_chrome

    threads = [threading.Thread(target=s._launch_infra_locked) for _ in range(6)]
    for th in threads:
        th.start()
    for th in threads:
        th.join(timeout=5)

    case(t, "#49 six concurrent racers only actually launch Chrome ONCE",
         calls["chrome"] == 1, detail=str(calls))
    case(t, "#49 six concurrent racers only actually launch Xvfb ONCE",
         calls["xvfb"] == 1, detail=str(calls))


def test_lock_is_released_after_use(t):
    """A held lock that's never released would deadlock every future ensure_infra() call on this
    profile forever — confirm a SECOND, sequential call after the first completes doesn't hang."""
    s = browser.Session()
    s.cdp_up = lambda: True
    s._start_xvfb = lambda: None
    s._start_chrome = lambda: None

    done = threading.Event()

    def second_call():
        s._launch_infra_locked()
        done.set()

    s._launch_infra_locked()   # first call, should release the lock on exit
    th = threading.Thread(target=second_call)
    th.start()
    th.join(timeout=3)
    case(t, "#49 the lock is released after use — a later call doesn't deadlock",
         done.is_set())


def main():
    t = Tally()
    test_skips_launch_when_already_up(t)
    test_launches_when_down(t)
    test_concurrent_racers_only_launch_chrome_once(t)
    test_lock_is_released_after_use(t)
    print(f"\n{'='*48}\ntest_chrome_launch_lock: {t.passed} passed, {t.failed} failed")
    sys.exit(1 if t.failed else 0)


if __name__ == "__main__":
    main()
