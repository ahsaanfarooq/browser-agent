"""In-process harness for testing the REAL server.py tool functions without spawning or the
proxy gate. Connects over CDP to the running shared Chrome, opens our own tab, and pins it onto
the module-global session (server.sess). Because sess.ensure() early-returns when sess.page is a
live page, the actual tool coroutines run end-to-end (guard + lock + _do_step) with no proxy
dependency — the faithful way to test browser_do / session tools while the residential tunnel is
down. Restores sess to its prior state on exit."""
import os, sys, asyncio
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from playwright.async_api import async_playwright
from harness import Tally, case, FIXTURE
import config
import server as srv


def run_server(test_coro, load_fixture=True):
    async def main():
        t = Tally()
        prev = (srv.sess.browser, srv.sess.context, srv.sess.page)
        async with async_playwright() as pw:
            browser = await pw.chromium.connect_over_cdp(config.CDP_URL)
            ctx = browser.contexts[0] if browser.contexts else await browser.new_context()
            page = await ctx.new_page()
            srv.sess.browser, srv.sess.context, srv.sess.page = browser, ctx, page
            try:
                if load_fixture:
                    await page.goto(FIXTURE, wait_until="load", timeout=15000)
                    await page.wait_for_timeout(120)
                await test_coro(srv, page, t)
            finally:
                srv.sess.browser, srv.sess.context, srv.sess.page = prev
                try:
                    await page.close()
                except Exception:
                    pass
                await browser.close()
        print(f"\n{'='*48}\n{test_coro.__module__}: {t.passed} passed, {t.failed} failed")
        sys.exit(1 if t.failed else 0)

    asyncio.run(main())
