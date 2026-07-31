"""Smoke test: drives the Session directly (no MCP layer) through Rung 0 + Rung 1."""
import asyncio, logging
import logging_setup; logging_setup.setup()
import browser as browsermod

log = logging.getLogger("ba.smoke")


async def main():
    s = browsermod.Session()

    # --- Rung 0: plumbing (no login, no anti-bot) ---
    page = await s.ensure()
    await page.goto("https://example.com", wait_until="load", timeout=45000)
    log.info("RUNG0 title=%r", await page.title())
    body = await page.evaluate("() => document.body.innerText")
    log.info("RUNG0 text[:80]=%r", body[:80].replace("\n", " "))

    # verify the proxy egress IP (should be the residential IP, NOT the VPS)
    await page.goto("https://api.ipify.org?format=json", wait_until="load", timeout=45000)
    ip = await page.evaluate("() => document.body.innerText")
    log.info("RUNG0 egress IP via proxy = %s", ip)

    # --- Rung 1: one action on a benign site (DuckDuckGo Lite) ---
    await page.goto("https://lite.duckduckgo.com/lite/", wait_until="load", timeout=45000)
    els = await page.evaluate(browsermod.SCAN_JS)
    log.info("RUNG1 found %d actionable elements", len(els))
    box = next((e for e in els if e["tag"] in ("input", "textarea")
                and e["type"] in ("text", "search", "")), None)
    log.info("RUNG1 search box = %s", box)
    if not box:
        raise SystemExit("no search box found on DDG lite")

    loc = page.locator(f'[data-ba-ref="{box["ref"]}"]').first
    await s.human_type(loc, "claude code anthropic")
    async with page.expect_navigation(wait_until="load", timeout=45000):
        await page.keyboard.press("Enter")
    await page.wait_for_load_state("networkidle", timeout=15000)
    results = await page.locator("body").inner_text(timeout=8000)
    log.info("RUNG1 results title=%r chars=%d", await page.title(), len(results))
    log.info("RUNG1 results[:200]=%r", results[:200].replace("\n", " "))
    log.info("SMOKE PASSED")


if __name__ == "__main__":
    asyncio.run(main())
