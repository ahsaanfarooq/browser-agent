"""#35: a profile's Chrome may be shared with other bots (Phase 3 broker — e.g. qwen-bot and
chatgpt-api both connecting to the "malikahsaan634" profile's cdp_port). Session must never grab
a tab it didn't open (_find_owned_page only returns pages _mark_owned tagged) and the idle-sweep
close path (close_own_tabs_or_profile) must only ever close tabs THIS MCP marked as its own,
killing the whole Chrome process only when nothing else is left open afterward.

#49 (2026-07-18): the same profile can ALSO have multiple CONCURRENT browser-agent sessions
(two separate server.py processes, e.g. two Claude Code sessions both on the same safe-default
profile). The marker used to be the bare boolean `true` — "owned by *some* browser-agent
process" — so a second session's _find_owned_page() would happily reattach to the FIRST
session's tab and both would silently drive the same page. Ownership is now a per-process
session_id string; _find_owned_page only reclaims a tab matching ITS OWN id, while the
idle-sweep / abandoned-tab-sweep paths (which must close/skip tabs regardless of WHICH session
owns them) use a truthy check instead.

Fake Page/Context/Browser objects stand in for Playwright — standalone, no live Chrome/CDP."""
import sys, os, asyncio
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


class FakePage:
    def __init__(self, url="about:blank", owner=None):
        self.url = url
        self._owner = owner   # None = unowned; else the exact session_id string that marked it
        self._closed = False
        self.init_scripts = []

    def is_closed(self):
        return self._closed

    async def add_init_script(self, script):
        self.init_scripts.append(script)

    async def evaluate(self, script, arg=None):
        if "!!window.__ba_owner" in script:
            return bool(self._owner)
        if "window.__ba_owner === sid" in script:
            return self._owner == arg
        if "window.__ba_owner || null" in script:
            return self._owner
        raise AssertionError(f"unexpected evaluate call: {script!r} arg={arg!r}")

    async def close(self):
        self._closed = True


class FakeContext:
    def __init__(self, pages):
        self.pages = pages

    async def new_page(self):
        p = FakePage()
        self.pages.append(p)
        return p


class FakeBrowser:
    def __init__(self, contexts):
        self.contexts = contexts
        self.closed = False

    async def close(self):
        self.closed = True


SESSION_A = "session-aaaa"
SESSION_B = "session-bbbb"


async def test_find_owned_page_ignores_unmarked_tabs(t):
    other_bots_tab = FakePage(url="https://chatgpt.com/", owner=None)
    our_tab = FakePage(url="https://chat.qwen.ai/", owner=SESSION_A)
    ctx = FakeContext([other_bots_tab, our_tab])

    found = await browser._find_owned_page(ctx, SESSION_A)
    case(t, "#35 _find_owned_page returns the marked page, not the first one",
         found is our_tab, detail=f"found url={found.url if found else None}")


async def test_find_owned_page_returns_none_when_nothing_owned(t):
    ctx = FakeContext([FakePage(url="https://chatgpt.com/", owner=None),
                        FakePage(url="https://gsc.example/", owner=None)])
    found = await browser._find_owned_page(ctx, SESSION_A)
    case(t, "#35 _find_owned_page returns None when no tab is ours", found is None)


async def test_find_owned_page_skips_closed_tabs(t):
    closed_owned = FakePage(url="https://chat.qwen.ai/", owner=SESSION_A)
    closed_owned._closed = True
    ctx = FakeContext([closed_owned])
    found = await browser._find_owned_page(ctx, SESSION_A)
    case(t, "#35 _find_owned_page never returns an already-closed page", found is None)


async def test_find_owned_page_ignores_a_DIFFERENT_sessions_tab(t):
    """#49 — the actual fix: two concurrent browser-agent sessions on the same shared profile
    must never reattach to each other's tab. Before the fix, any truthy marker was "ours"."""
    session_a_tab = FakePage(url="https://chatgpt.com/", owner=SESSION_A)
    ctx = FakeContext([session_a_tab])

    found_by_b = await browser._find_owned_page(ctx, SESSION_B)
    case(t, "#49 a DIFFERENT session's marked tab is never mistaken for our own",
         found_by_b is None, detail=f"found={found_by_b}")

    found_by_a = await browser._find_owned_page(ctx, SESSION_A)
    case(t, "#49 the SAME session correctly reclaims its own marked tab",
         found_by_a is session_a_tab)


async def test_mark_owned_sets_page_and_context_init_script(t):
    p = FakePage()
    await browser._mark_owned(p, SESSION_A)
    case(t, "#35 _mark_owned registers a page-scoped init script (survives this page's own future navigations)",
         any("__ba_owner" in s for s in p.init_scripts), detail=str(p.init_scripts))
    case(t, "#49 the init script embeds THIS session's own id, not a bare boolean",
         any(SESSION_A in s for s in p.init_scripts), detail=str(p.init_scripts))


async def test_close_own_tabs_or_profile_kills_process_when_only_owned_tab_existed(t):
    our_tab = FakePage(url="https://chat.qwen.ai/", owner=SESSION_A)
    ctx = FakeContext([our_tab])
    fake_browser = FakeBrowser([ctx])

    import profiles as real_profiles
    orig_pf_list = real_profiles.list_profiles
    orig_pf_dir = real_profiles.profile_dir
    orig_running = browser.profile_is_running
    orig_pw_start = browser.async_playwright
    orig_kill = browser.kill_profile

    kill_calls = []

    class FakePW:
        async def start(self):
            return self
        async def stop(self):
            pass
        class chromium:
            @staticmethod
            async def connect_over_cdp(url):
                return fake_browser

    real_profiles.list_profiles = lambda: {"shared-profile": {"cdp_port": 9410, "display": ":85",
                                                                 "vnc_port": 6020, "ws_port": 6021,
                                                                 "ws_public_port": 6022}}
    real_profiles.profile_dir = lambda name: f"/fake/{name}"
    browser.profile_is_running = lambda ports: True
    browser.async_playwright = lambda: FakePW()
    browser.kill_profile = lambda profile_dir, ports, keep_display=True: kill_calls.append((profile_dir, ports))

    try:
        result = await browser.close_own_tabs_or_profile("shared-profile")
        case(t, "#35 our owned tab was closed", our_tab.is_closed())
        case(t, "#35 close_own_tabs_or_profile kills the process when nothing else remains",
             result is True)
        case(t, "#35 kill_profile called with the right profile dir",
             kill_calls and kill_calls[0][0] == "/fake/shared-profile", detail=str(kill_calls))
    finally:
        real_profiles.list_profiles = orig_pf_list
        real_profiles.profile_dir = orig_pf_dir
        browser.profile_is_running = orig_running
        browser.async_playwright = orig_pw_start
        browser.kill_profile = orig_kill


async def test_close_own_tabs_or_profile_leaves_process_running_when_other_tabs_remain(t):
    our_tab = FakePage(url="https://chat.qwen.ai/", owner=SESSION_A)
    other_bots_tab = FakePage(url="https://chatgpt.com/", owner=None)
    ctx = FakeContext([our_tab, other_bots_tab])
    fake_browser = FakeBrowser([ctx])

    import profiles as real_profiles
    orig_pf_list = real_profiles.list_profiles
    orig_pf_dir = real_profiles.profile_dir
    orig_running = browser.profile_is_running
    orig_pw_start = browser.async_playwright
    orig_kill = browser.kill_profile

    kill_calls = []

    class FakePW:
        async def start(self):
            return self
        async def stop(self):
            pass
        class chromium:
            @staticmethod
            async def connect_over_cdp(url):
                return fake_browser

    real_profiles.list_profiles = lambda: {"shared-profile": {"cdp_port": 9411, "display": ":86",
                                                                 "vnc_port": 6030, "ws_port": 6031,
                                                                 "ws_public_port": 6032}}
    real_profiles.profile_dir = lambda name: f"/fake/{name}"
    browser.profile_is_running = lambda ports: True
    browser.async_playwright = lambda: FakePW()
    browser.kill_profile = lambda profile_dir, ports, keep_display=True: kill_calls.append((profile_dir, ports))

    try:
        result = await browser.close_own_tabs_or_profile("shared-profile")
        case(t, "#35 our owned tab was closed even though another bot's tab remains",
             our_tab.is_closed())
        case(t, "#35 the OTHER bot's tab was never touched", not other_bots_tab.is_closed())
        case(t, "#35 close_own_tabs_or_profile leaves the process running when another tab remains",
             result is False)
        case(t, "#35 kill_profile was NEVER called — another consumer still depends on this Chrome",
             kill_calls == [], detail=str(kill_calls))
    finally:
        real_profiles.list_profiles = orig_pf_list
        real_profiles.profile_dir = orig_pf_dir
        browser.profile_is_running = orig_running
        browser.async_playwright = orig_pw_start
        browser.kill_profile = orig_kill


async def test_close_own_tabs_or_profile_closes_ANY_sessions_owned_tab(t):
    """#49: the idle sweep's job is 'close everything browser-agent (any session of it) ever
    made', unlike _find_owned_page — a tab marked by session B must still be closed by a sweep
    that has no session_id of its own."""
    session_b_tab = FakePage(url="https://chat.qwen.ai/", owner=SESSION_B)
    ctx = FakeContext([session_b_tab])
    fake_browser = FakeBrowser([ctx])

    import profiles as real_profiles
    orig_pf_list = real_profiles.list_profiles
    orig_pf_dir = real_profiles.profile_dir
    orig_running = browser.profile_is_running
    orig_pw_start = browser.async_playwright
    orig_kill = browser.kill_profile

    class FakePW:
        async def start(self):
            return self
        async def stop(self):
            pass
        class chromium:
            @staticmethod
            async def connect_over_cdp(url):
                return fake_browser

    real_profiles.list_profiles = lambda: {"shared-profile": {"cdp_port": 9413, "display": ":88",
                                                                 "vnc_port": 6050, "ws_port": 6051,
                                                                 "ws_public_port": 6052}}
    real_profiles.profile_dir = lambda name: f"/fake/{name}"
    browser.profile_is_running = lambda ports: True
    browser.async_playwright = lambda: FakePW()
    browser.kill_profile = lambda profile_dir, ports, keep_display=True: None

    try:
        result = await browser.close_own_tabs_or_profile("shared-profile")
        case(t, "#49 a DIFFERENT session's owned tab is still closed by the idle sweep",
             session_b_tab.is_closed())
        case(t, "#49 the whole profile is killed since nothing else remained", result is True)
    finally:
        real_profiles.list_profiles = orig_pf_list
        real_profiles.profile_dir = orig_pf_dir
        browser.profile_is_running = orig_running
        browser.async_playwright = orig_pw_start
        browser.kill_profile = orig_kill


async def test_close_own_tabs_or_profile_noop_when_not_running(t):
    import profiles as real_profiles
    orig_pf_list = real_profiles.list_profiles
    orig_running = browser.profile_is_running

    real_profiles.list_profiles = lambda: {"down-profile": {"cdp_port": 9412, "display": ":87",
                                                               "vnc_port": 6040, "ws_port": 6041,
                                                               "ws_public_port": 6042}}
    browser.profile_is_running = lambda ports: False

    try:
        result = await browser.close_own_tabs_or_profile("down-profile")
        case(t, "#35 close_own_tabs_or_profile is a no-op (False) for a profile that isn't running",
             result is False)
    finally:
        real_profiles.list_profiles = orig_pf_list
        browser.profile_is_running = orig_running


async def test_list_other_consumer_tabs_excludes_our_own(t):
    our_tab = FakePage(url="https://chatgpt.com/", owner=SESSION_A)
    ctx = FakeContext([our_tab])
    out = await browser.list_other_consumer_tabs(ctx, SESSION_A)
    case(t, "#49 list_other_consumer_tabs never reports our own tab as a disruption", out == [])


async def test_list_other_consumer_tabs_reports_other_session(t):
    session_b_tab = FakePage(url="https://gsc.example/", owner=SESSION_B)
    ctx = FakeContext([session_b_tab])
    out = await browser.list_other_consumer_tabs(ctx, SESSION_A)
    case(t, "#49 a DIFFERENT session's owned tab is reported as a disruption",
         len(out) == 1 and out[0]["url"] == "https://gsc.example/", detail=str(out))
    case(t, "#49 it's labeled as another browser-agent session, not external",
         out[0]["owner"] == "another browser-agent session", detail=str(out))


async def test_list_other_consumer_tabs_reports_external_bot(t):
    bot_tab = FakePage(url="https://chat.qwen.ai/", owner=None)
    ctx = FakeContext([bot_tab])
    out = await browser.list_other_consumer_tabs(ctx, SESSION_A)
    case(t, "#49 an unmarked (external bot/manual) tab is reported too",
         len(out) == 1 and out[0]["url"] == "https://chat.qwen.ai/", detail=str(out))
    case(t, "#49 it's labeled external, not 'another session'",
         out[0]["owner"] == "external (bot or manual use)", detail=str(out))


async def test_list_other_consumer_tabs_none_context(t):
    out = await browser.list_other_consumer_tabs(None, SESSION_A)
    case(t, "#49 list_other_consumer_tabs is a safe no-op when context is None (nothing connected yet)",
         out == [])


async def test_close_own_session_tabs_closes_only_matching_session(t):
    our_tab_1 = FakePage(url="https://a.example/", owner=SESSION_A)
    our_tab_2 = FakePage(url="https://b.example/", owner=SESSION_A)
    other_session_tab = FakePage(url="https://c.example/", owner=SESSION_B)
    external_tab = FakePage(url="https://d.example/", owner=None)
    ctx = FakeContext([our_tab_1, our_tab_2, other_session_tab, external_tab])

    closed = await browser.close_own_session_tabs(ctx, SESSION_A)

    case(t, "#49 close_own_tabs closes every tab owned by THIS session",
         our_tab_1.is_closed() and our_tab_2.is_closed())
    case(t, "#49 close_own_tabs reports the urls it closed",
         sorted(closed) == ["https://a.example/", "https://b.example/"], detail=str(closed))
    case(t, "#49 a DIFFERENT session's owned tab is never touched",
         not other_session_tab.is_closed())
    case(t, "#49 an external (bot/manual) tab is never touched",
         not external_tab.is_closed())


async def test_close_own_session_tabs_none_context(t):
    out = await browser.close_own_session_tabs(None, SESSION_A)
    case(t, "#49 close_own_session_tabs is a safe no-op when context is None", out == [])


async def test_close_own_session_tabs_skips_already_closed(t):
    already_closed = FakePage(url="https://a.example/", owner=SESSION_A)
    already_closed._closed = True
    ctx = FakeContext([already_closed])
    out = await browser.close_own_session_tabs(ctx, SESSION_A)
    case(t, "#49 close_own_session_tabs skips an already-closed page without error", out == [])


async def test_close_own_session_tabs_noop_when_nothing_owned(t):
    ctx = FakeContext([FakePage(url="https://c.example/", owner=SESSION_B),
                        FakePage(url="https://d.example/", owner=None)])
    out = await browser.close_own_session_tabs(ctx, SESSION_A)
    case(t, "#49 close_own_session_tabs closes nothing when this session owns no tab in context",
         out == [])


async def test_two_sessions_get_distinct_session_ids(t):
    """#49: Session() must generate a fresh random id per instance (per process) — two Session
    objects (standing in for two concurrent server.py processes) must never collide."""
    s1 = browser.Session()
    s2 = browser.Session()
    case(t, "#49 two Session instances get distinct session_ids",
         s1.session_id != s2.session_id, detail=f"{s1.session_id} vs {s2.session_id}")
    case(t, "#49 session_id is a non-empty string", bool(s1.session_id) and isinstance(s1.session_id, str))


async def main():
    t = Tally()
    await test_find_owned_page_ignores_unmarked_tabs(t)
    await test_find_owned_page_returns_none_when_nothing_owned(t)
    await test_find_owned_page_skips_closed_tabs(t)
    await test_find_owned_page_ignores_a_DIFFERENT_sessions_tab(t)
    await test_mark_owned_sets_page_and_context_init_script(t)
    await test_close_own_tabs_or_profile_kills_process_when_only_owned_tab_existed(t)
    await test_close_own_tabs_or_profile_leaves_process_running_when_other_tabs_remain(t)
    await test_close_own_tabs_or_profile_closes_ANY_sessions_owned_tab(t)
    await test_close_own_tabs_or_profile_noop_when_not_running(t)
    await test_list_other_consumer_tabs_excludes_our_own(t)
    await test_list_other_consumer_tabs_reports_other_session(t)
    await test_list_other_consumer_tabs_reports_external_bot(t)
    await test_list_other_consumer_tabs_none_context(t)
    await test_close_own_session_tabs_closes_only_matching_session(t)
    await test_close_own_session_tabs_none_context(t)
    await test_close_own_session_tabs_skips_already_closed(t)
    await test_close_own_session_tabs_noop_when_nothing_owned(t)
    await test_two_sessions_get_distinct_session_ids(t)
    print(f"\n{'='*48}\ntest_own_tab_ownership: {t.passed} passed, {t.failed} failed")
    sys.exit(1 if t.failed else 0)


if __name__ == "__main__":
    asyncio.run(main())
