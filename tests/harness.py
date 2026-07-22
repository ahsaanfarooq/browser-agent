"""Lightweight async test harness for the browser-agent MCP.

Matches the repo's plain-asyncio style (see smoke.py / mcp_drive.py) rather than pulling in
pytest: connects Playwright over CDP to the ALREADY-RUNNING shared Chrome (config.CDP_URL),
opens its OWN throwaway tab, loads the deterministic file:// fixture, and hands the page to a
test coroutine. Never touches the user's other tabs; always closes the tab it opened.

Usage in a test file:

    from harness import run, case

    async def test(page, t):
        await case(t, "title is fixture", (await page.title()) == "BA Fixture")

    if __name__ == "__main__":
        run(test)

`run` exits non-zero if any case fails, so `python tests/test_x.py && echo PASS` works in CI.
"""
import os, sys, asyncio

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from playwright.async_api import async_playwright
import config

FIXTURE = "file://" + os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "page.html")


class Tally:
    def __init__(self):
        self.passed = 0
        self.failed = 0


async def case(t, name, cond, detail=""):
    """Assert one behavior. Prints PASS/FAIL; records the result. `cond` is a bool."""
    if cond:
        t.passed += 1
        print(f"  \033[32mPASS\033[0m {name}")
    else:
        t.failed += 1
        print(f"  \033[31mFAIL\033[0m {name}" + (f"  — {detail}" if detail else ""))


async def _load_fixture(page):
    await page.goto(FIXTURE, wait_until="load", timeout=15000)
    # custom element upgrade + srcdoc iframe are synchronous here, but give a tick to be safe
    await page.wait_for_timeout(150)


def run(test_coro, load_fixture=True):
    async def main():
        t = Tally()
        async with async_playwright() as pw:
            browser = await pw.chromium.connect_over_cdp(config.CDP_URL)
            ctx = browser.contexts[0] if browser.contexts else await browser.new_context()
            page = await ctx.new_page()          # our own tab; leaves the user's tabs alone
            try:
                if load_fixture:
                    await _load_fixture(page)
                await test_coro(page, t)
            finally:
                try:
                    await page.close()
                except Exception:
                    pass
                await browser.close()
        print(f"\n{'='*48}\n{test_coro.__module__}: {t.passed} passed, {t.failed} failed")
        sys.exit(1 if t.failed else 0)

    asyncio.run(main())
