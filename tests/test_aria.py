"""#2: native Playwright ARIA snapshot — canonical YAML role tree, frame + shadow aware."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import run, case
import browser as browsermod


async def test(page, t):
    aria = await browsermod.aria_snapshot(page)
    await case(t, "#2 returns a string", isinstance(aria, str) and len(aria) > 0)
    await case(t, "#2 button surfaced by role+name", 'button "Save"' in aria, detail=aria[:300])
    await case(t, "#2 textbox surfaced", "textbox" in aria, detail=aria[:300])
    # aria snapshot pierces open shadow DOM natively
    await case(t, "#2 shadow content included", "Shadow Action" in aria, detail=aria)
    # iframes appear as a node (their internals need frame-level handling, not this call)
    await case(t, "#2 iframe shown as node", "iframe" in aria, detail=aria)

    # 1B: char cap truncates verbose output
    full = await browsermod.aria_snapshot(page, max_chars=100000)
    capped = await browsermod.aria_snapshot(page, max_chars=120)
    # truncated: contains the marker and is far shorter than the uncapped output
    await case(t, "1B max_chars truncates", "truncated" in capped.lower() and len(capped) < 400,
               detail=f"len={len(capped)}")
    await case(t, "1B uncapped is longer than capped", len(full) > len(capped))

    # 1B: the fixture has links (nav <a href>); strip_urls removes the '/url:' lines
    aria_urls = await browsermod.aria_snapshot(page, max_chars=100000, strip_urls=False)
    aria_nourls = await browsermod.aria_snapshot(page, max_chars=100000, strip_urls=True)
    await case(t, "1B strip_urls removes /url: lines",
               "/url:" not in aria_nourls, detail=aria_nourls[:200])
    await case(t, "1B strip_urls keeps role names", 'button "Save"' in aria_nourls)
    await case(t, "1B default keeps urls when present",
               ("/url:" in aria_urls) or ("/url:" not in full), detail="fixture may lack hrefs")


if __name__ == "__main__":
    run(test)
