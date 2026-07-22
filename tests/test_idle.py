"""#20 (updated 2026-07-12 for the per-profile sweep, #21/#25; updated again #35 for the
own-tab-only close): idle auto-close toggle + watchdog sweep-tick logic on the ACTIVE profile.
browser.close_own_tabs_or_profile is monkeypatched to a call-recorder so this test never touches
the real shared Chrome or needs a real page-ownership marker to be present — the "only close our
own tab, kill the process only if nothing else remains" decision itself is unit-tested against
fake Playwright objects in test_own_tab_ownership.py, and the sweep's per-profile
selection/skip logic against a multi-profile fake registry in test_idle_sweep.py. This file
covers only the toggle + activity-timestamp wiring on the single ACTIVE profile."""
import sys, os, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from server_harness import run_server, case
import config


async def test(srv, page, t):
    try:
        # --- toggle tool ---
        r_off = await srv.browser_idle_autoclose(False)
        await case(t, "#20 toggle off reports disabled",
                   r_off == {"ok": True, "idle_autoclose_enabled": False,
                             "idle_timeout_seconds": config.IDLE_TIMEOUT_SECONDS},
                   detail=str(r_off))

        srv._touch_activity(time.time() - 999999)   # force "very idle" while disabled
        closed = await srv._idle_check_once()
        await case(t, "#20 disabled sweep never fires even when very idle", closed == [])

        r_on = await srv.browser_idle_autoclose(True)
        await case(t, "#20 toggle on reports enabled", r_on["idle_autoclose_enabled"] is True)
        await case(t, "#20 re-enabling resets the idle clock to ~now",
                   time.time() - srv._last_activity() < 2)

        # --- status surfaces idle fields ---
        st = await srv.browser_status()
        await case(t, "#20 status carries idle fields",
                   {"idle_autoclose_enabled", "idle_seconds", "idle_timeout_seconds"} <= set(st.keys()),
                   detail=str(list(st.keys())))

        # --- sweep trigger path on the active profile (close_own_tabs_or_profile monkeypatched
        #     — never touches the real Chrome, never needs a real page-ownership marker) ---
        calls = []

        async def fake_close_own_tabs_or_profile(name):
            calls.append(name)
            return True   # simulate: our tab was the only one, so the process got fully killed

        # This box may genuinely have OTHER registered profiles idle+running right now too (e.g.
        # a human left "main" or another profile open) — stamp every non-active profile fresh so
        # only config.ACTIVE_PROFILE is actually idle when the sweep fires below. Without this,
        # the sweep would (correctly!) also select those other idle profiles, and the exact-match
        # assertions here would flake depending on unrelated box state.
        for other_name in srv.profiles.list_profiles():
            if other_name != config.ACTIVE_PROFILE:
                with open(srv._activity_file_for(other_name), "w") as f:
                    f.write(repr(time.time()))

        orig_close = srv.browsermod.close_own_tabs_or_profile
        srv.browsermod.close_own_tabs_or_profile = fake_close_own_tabs_or_profile
        try:
            srv._touch_activity(time.time() - (config.IDLE_TIMEOUT_SECONDS + 5))
            closed = await srv._idle_check_once()
            await case(t, "#20 sweep closes the active profile once idle >= timeout",
                       closed == [config.ACTIVE_PROFILE], detail=str(closed))
            await case(t, "#35 sweep calls close_own_tabs_or_profile exactly once",
                       calls == [config.ACTIVE_PROFILE], detail=str(calls))

            # close_own_tabs_or_profile is mocked, so profile_is_running() still reports it as
            # "running" — the sweep would keep re-selecting it every tick as long as activity
            # stays stale. Simulate fresh activity to stop it, matching how a real close
            # (profile_is_running -> False) would naturally stop the sweep from re-selecting it.
            srv._touch_activity()
            closed2 = await srv._idle_check_once()
            await case(t, "#20 sweep does not re-close once activity is fresh again",
                       closed2 == [], detail=str(closed2))

            await srv.browser_idle_autoclose(False)
            srv._touch_activity(time.time() - (config.IDLE_TIMEOUT_SECONDS + 5))
            closed3 = await srv._idle_check_once()
            await case(t, "#20 disabling suppresses the sweep even past the idle threshold",
                       closed3 == [], detail=str(closed3))
        finally:
            srv.browsermod.close_own_tabs_or_profile = orig_close
    finally:
        srv._idle_autoclose_enabled = True
        srv._touch_activity()


if __name__ == "__main__":
    run_server(test, load_fixture=False)
