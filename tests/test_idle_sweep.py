"""#27 (updated #35, 2026-07-12): the idle sweep must (a) close a profile that's running+idle,
(b) skip one that's running+recently-active, (c) skip one that isn't running at all, and (d)
NEVER call profiles.activate() / touch config.ACTIVE_PROFILE while sweeping a DIFFERENT profile
than whichever this process is on. profiles.list_profiles()/browser.profile_is_running are
monkeypatched, and (as of #35, since a profile may now be shared with other bots via the Phase 3
broker) browser.close_own_tabs_or_profile is monkeypatched too — the sweep no longer calls
kill_profile directly; it delegates the "only close our own tab(s), kill the process only if
nothing else remains" decision to that function (tested separately in
test_own_tab_ownership.py). Standalone, no live Chrome/CDP. Supersedes test_idle_shared_activity.py
(2026-07-11), which tested the old single-global-clock mechanism this replaces."""
import sys, os, time, asyncio
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config
import server as srv

FAKE_PROFILES = {
    "profile-a-idle":  {"cdp_port": 9401, "display": ":81", "vnc_port": 6001, "ws_port": 6002, "ws_public_port": 6003},
    "profile-b-fresh": {"cdp_port": 9402, "display": ":82", "vnc_port": 6004, "ws_port": 6005, "ws_public_port": 6006},
    "profile-c-down":  {"cdp_port": 9403, "display": ":83", "vnc_port": 6007, "ws_port": 6008, "ws_public_port": 6009},
    "profile-d-shared": {"cdp_port": 9404, "display": ":84", "vnc_port": 6010, "ws_port": 6011, "ws_public_port": 6012},
}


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


async def main():
    t = Tally()

    prev_list_profiles = srv.profiles.list_profiles
    prev_is_running = srv.browsermod.profile_is_running
    prev_close = srv.browsermod.close_own_tabs_or_profile
    prev_active = config.ACTIVE_PROFILE
    prev_enabled = srv._idle_autoclose_enabled

    old = time.time() - (config.IDLE_TIMEOUT_SECONDS + 5)
    fresh = time.time()

    for name, ts in (("profile-a-idle", old), ("profile-b-fresh", fresh),
                     ("profile-c-down", old), ("profile-d-shared", old)):
        with open(srv._activity_file_for(name), "w") as f:
            f.write(repr(ts))

    close_calls = []
    srv.profiles.list_profiles = lambda: FAKE_PROFILES
    srv.browsermod.profile_is_running = lambda ports: ports["cdp_port"] != 9403   # c is "down"

    async def fake_close(name):
        close_calls.append(name)
        if name == "profile-d-shared":
            return False   # simulate: another bot's tab is still open, Chrome is left running
        return True         # simulate: our tab was the only one, so the process got fully killed

    srv.browsermod.close_own_tabs_or_profile = fake_close
    config.ACTIVE_PROFILE = "profile-b-fresh"   # this process is "on" b — must never be disturbed
    srv._idle_autoclose_enabled = True

    try:
        closed = await srv._idle_check_once()
        case(t, "#27 closes the idle+running profile", "profile-a-idle" in closed, detail=str(closed))
        case(t, "#27 does not close the recently-active profile", "profile-b-fresh" not in closed, detail=str(closed))
        case(t, "#27 does not close the not-running profile", "profile-c-down" not in closed, detail=str(closed))
        case(t, "#35 shared profile (other bot's tab still open) is NOT reported as closed",
             "profile-d-shared" not in closed, detail=str(closed))
        case(t, "#35 close_own_tabs_or_profile was attempted on both idle+running profiles",
             set(close_calls) == {"profile-a-idle", "profile-d-shared"}, detail=str(close_calls))
        case(t, "#27 sweeping a different profile never touches config.ACTIVE_PROFILE",
             config.ACTIVE_PROFILE == "profile-b-fresh")
    finally:
        srv.profiles.list_profiles = prev_list_profiles
        srv.browsermod.profile_is_running = prev_is_running
        srv.browsermod.close_own_tabs_or_profile = prev_close
        config.ACTIVE_PROFILE = prev_active
        srv._idle_autoclose_enabled = prev_enabled
        for name in FAKE_PROFILES:
            try:
                os.remove(srv._activity_file_for(name))
            except OSError:
                pass

    print(f"\n{'='*48}\ntest_idle_sweep: {t.passed} passed, {t.failed} failed")
    sys.exit(1 if t.failed else 0)


if __name__ == "__main__":
    asyncio.run(main())
