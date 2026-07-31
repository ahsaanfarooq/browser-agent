"""#48: a real click can make Chrome open a genuine new tab as a side effect (target=_blank
links, window.open() from ads/share widgets) completely outside ensure()'s one "owned" page —
confirmed live 2026-07-18 (a single click on a target=_blank link left a second, totally
untracked about:blank tab that nothing ever cleaned up). A second, independent cause: multiple
server.py processes can be connected to the SAME shared profile's CDP port at once, each racing
its own ensure()/_mark_owned(), also producing extra about:blank tabs. close_abandoned_blank_tabs
must close an about:blank tab once it's been observed sitting blank past the grace window AND
isn't owned AND isn't `keep` — and must NEVER touch an owned tab, a tab with a real (even
error-page) URL, `keep` itself, or a tab still inside its grace window. Standalone, no live
Chrome/CDP; the module clock is monkeypatched so grace-period timing is deterministic."""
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
    def __init__(self, url="about:blank", owned=False):
        self.url = url
        self._owned = owned
        self._closed = False

    def is_closed(self):
        return self._closed

    async def evaluate(self, script):
        if "__ba_owner" in script:
            return self._owned
        raise AssertionError(f"unexpected evaluate call: {script}")

    async def close(self):
        self._closed = True


class FakeContext:
    def __init__(self, pages):
        self.pages = pages
        self.on_calls = []

    def on(self, event, handler):
        self.on_calls.append((event, handler))


class FakeClock:
    def __init__(self, t0=1000.0):
        self.t = t0

    def time(self):
        return self.t

    def advance(self, secs):
        self.t += secs


async def _reset(t):
    """Every test gets a clean module-level tracking dict/clock — these are process-global state
    by design (must survive across ensure_infra() reconnects), so tests must not leak into each
    other."""
    browser._page_first_seen.clear()
    browser._page_listener_contexts.clear()
    orig_time = browser.time
    return orig_time


async def test_blank_tab_untouched_within_grace_window(t):
    orig_time = browser.time
    clock = FakeClock()
    browser.time = clock
    try:
        stray = FakePage(url="about:blank", owned=False)
        ctx = FakeContext([stray])
        closed = await browser.close_abandoned_blank_tabs(ctx, keep=None)
        case(t, "#48 first sighting starts the grace timer, doesn't close immediately",
             stray.is_closed() is False)
        clock.advance(browser._BLANK_TAB_GRACE_SECONDS - 1)
        closed = await browser.close_abandoned_blank_tabs(ctx, keep=None)
        case(t, "#48 still inside the grace window — not closed yet",
             stray.is_closed() is False, detail=f"closed={closed}")
    finally:
        browser.time = orig_time
        browser._page_first_seen.clear()


async def test_blank_tab_closed_after_grace_window(t):
    orig_time = browser.time
    clock = FakeClock()
    browser.time = clock
    try:
        stray = FakePage(url="about:blank", owned=False)
        ctx = FakeContext([stray])
        await browser.close_abandoned_blank_tabs(ctx, keep=None)   # first sighting
        clock.advance(browser._BLANK_TAB_GRACE_SECONDS + 1)
        closed = await browser.close_abandoned_blank_tabs(ctx, keep=None)
        case(t, "#48 unowned about:blank tab past the grace window IS closed",
             stray.is_closed() is True, detail=f"closed={closed}")
    finally:
        browser.time = orig_time
        browser._page_first_seen.clear()


async def test_owned_blank_tab_never_closed(t):
    orig_time = browser.time
    clock = FakeClock()
    browser.time = clock
    try:
        owned_blank = FakePage(url="about:blank", owned=True)
        ctx = FakeContext([owned_blank])
        await browser.close_abandoned_blank_tabs(ctx, keep=None)
        clock.advance(browser._BLANK_TAB_GRACE_SECONDS * 5)
        await browser.close_abandoned_blank_tabs(ctx, keep=None)
        case(t, "#48 an OWNED about:blank tab is never closed, no matter how long it sits blank",
             owned_blank.is_closed() is False)
    finally:
        browser.time = orig_time
        browser._page_first_seen.clear()


async def test_keep_page_never_closed_even_if_blank(t):
    orig_time = browser.time
    clock = FakeClock()
    browser.time = clock
    try:
        current = FakePage(url="about:blank", owned=False)
        ctx = FakeContext([current])
        await browser.close_abandoned_blank_tabs(ctx, keep=current)
        clock.advance(browser._BLANK_TAB_GRACE_SECONDS * 5)
        await browser.close_abandoned_blank_tabs(ctx, keep=current)
        case(t, "#48 `keep` (the caller's current page) is never closed even past the grace window",
             current.is_closed() is False)
    finally:
        browser.time = orig_time
        browser._page_first_seen.clear()


async def test_navigated_tab_never_closed(t):
    orig_time = browser.time
    clock = FakeClock()
    browser.time = clock
    try:
        real = FakePage(url="https://example.com/", owned=False)
        ctx = FakeContext([real])
        await browser.close_abandoned_blank_tabs(ctx, keep=None)
        clock.advance(browser._BLANK_TAB_GRACE_SECONDS * 5)
        await browser.close_abandoned_blank_tabs(ctx, keep=None)
        case(t, "#48 a tab with a real URL (even a failing/slow one) is never touched",
             real.is_closed() is False)
    finally:
        browser.time = orig_time
        browser._page_first_seen.clear()


async def test_tab_that_navigates_away_before_grace_expires_is_spared(t):
    """The exact scenario the fix must NOT break: a legit new tab (e.g. an 'Apply now' link, an
    OAuth popup) that starts at about:blank and then genuinely navigates somewhere before the
    grace window elapses must survive."""
    orig_time = browser.time
    clock = FakeClock()
    browser.time = clock
    try:
        popup = FakePage(url="about:blank", owned=False)
        ctx = FakeContext([popup])
        await browser.close_abandoned_blank_tabs(ctx, keep=None)   # first sighting, still blank
        clock.advance(5)
        popup.url = "https://jobs.example.com/apply"               # real navigation lands
        await browser.close_abandoned_blank_tabs(ctx, keep=None)
        clock.advance(browser._BLANK_TAB_GRACE_SECONDS * 5)
        await browser.close_abandoned_blank_tabs(ctx, keep=None)
        case(t, "#48 a tab that navigates away before the grace window elapses is never closed",
             popup.is_closed() is False)
    finally:
        browser.time = orig_time
        browser._page_first_seen.clear()


async def test_closed_pages_skipped(t):
    orig_time = browser.time
    clock = FakeClock()
    browser.time = clock
    try:
        already_closed = FakePage(url="about:blank", owned=False)
        already_closed._closed = True
        ctx = FakeContext([already_closed])
        closed = await browser.close_abandoned_blank_tabs(ctx, keep=None)
        case(t, "#48 an already-closed page is skipped without error", closed == [])
    finally:
        browser.time = orig_time
        browser._page_first_seen.clear()


async def test_attach_page_tracking_is_idempotent(t):
    browser._page_listener_contexts.clear()
    ctx = FakeContext([])
    browser._attach_page_tracking(ctx)
    browser._attach_page_tracking(ctx)
    case(t, "#48 _attach_page_tracking registers the listener exactly once per context object",
         len(ctx.on_calls) == 1, detail=str(ctx.on_calls))
    browser._page_listener_contexts.clear()


async def test_track_new_page_records_first_seen(t):
    orig_time = browser.time
    clock = FakeClock(t0=42.0)
    browser.time = clock
    browser._page_first_seen.clear()
    try:
        p = FakePage(url="about:blank")
        browser._track_new_page(p)
        case(t, "#48 _track_new_page timestamps a page the moment context.on('page',...) fires",
             browser._page_first_seen.get(id(p)) == 42.0)
    finally:
        browser.time = orig_time
        browser._page_first_seen.clear()


async def main():
    t = Tally()
    await test_blank_tab_untouched_within_grace_window(t)
    await test_blank_tab_closed_after_grace_window(t)
    await test_owned_blank_tab_never_closed(t)
    await test_keep_page_never_closed_even_if_blank(t)
    await test_navigated_tab_never_closed(t)
    await test_tab_that_navigates_away_before_grace_expires_is_spared(t)
    await test_closed_pages_skipped(t)
    await test_attach_page_tracking_is_idempotent(t)
    await test_track_new_page_records_first_seen(t)
    print(f"\n{'='*48}\ntest_abandoned_blank_tabs: {t.passed} passed, {t.failed} failed")
    sys.exit(1 if t.failed else 0)


if __name__ == "__main__":
    asyncio.run(main())
