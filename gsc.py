"""GSC driver helper. Reattaches to the live Chrome each run (state persists via CDP).
Usage: python gsc.py <step>
  props   - open property switcher, list every property
  perf    - go to performance report for TARGET, dump metric chips + date/export refs
"""
import sys, asyncio, logging_setup; logging_setup.setup()
import browser as b

TARGET_SUBSTR = "shipworkflow"

def sel(ref):
    return '[data-ba-ref="%s"]' % ref

async def find(page, text_eq=None, text_in=None):
    els = await page.evaluate(b.SCAN_JS)
    for e in els:
        t = e.get("text") or ""
        if text_eq is not None and t == text_eq:
            return e
        if text_in is not None and text_in.lower() in t.lower():
            return e
    return None

async def props():
    s = b.Session(); page = await s.ensure()
    if "search-console" not in page.url:
        await page.goto("https://search.google.com/search-console", wait_until="networkidle", timeout=60000)
        await page.wait_for_timeout(2000)
    sw = await find(page, text_eq="Search property")
    print("switcher ref:", sw and sw["ref"])
    if sw:
        await s.human_click(page.locator(sel(sw["ref"])).first)
        await page.wait_for_timeout(2500)
    txt = await page.evaluate("() => document.body.innerText")
    print("--- ALL property lines ---")
    for line in txt.splitlines():
        line = line.strip()
        if line.startswith(("http", "sc-domain", "Domain", "URL prefix")) or "." in line and len(line) < 60:
            print("P:", line)

async def perf():
    s = b.Session(); page = await s.ensure()
    url = "https://search.google.com/search-console/performance/search-analytics?resource_id=https://%s/" % "shipworkflow.com"
    await page.goto(url, wait_until="networkidle", timeout=60000)
    await page.wait_for_timeout(3500)
    print("URL:", page.url)
    print("TITLE:", await page.title())
    txt = await page.evaluate("() => document.body.innerText")
    print("--- metric / date lines ---")
    for line in txt.splitlines():
        l = line.strip().lower()
        if any(k in l for k in ["clicks", "impressions", "ctr", "position", "last 7", "date", "/2026", "month"]):
            print("M:", line.strip()[:80])
    els = await page.evaluate(b.SCAN_JS)
    print("--- controls ---")
    for e in els:
        t = (e.get("text") or "").lower()
        if any(k in t for k in ["date", "export", "last ", "day"]):
            print("EL", e["ref"], e["tag"], "|", (e.get("text") or "")[:50])

PERF_URL = "https://search.google.com/search-console/performance/search-analytics?resource_id=https://shipworkflow.com/"

async def _open_perf(s, page):
    if "performance/search-analytics" not in page.url or "shipworkflow.com" not in page.url:
        await page.goto(PERF_URL, wait_until="networkidle", timeout=60000)
    await page.wait_for_timeout(3000)

import re
async def _read_totals(page):
    els = await page.evaluate(b.SCAN_JS)
    out = {}
    pats = {"Total clicks": "clicks", "Total impressions": "impressions",
            "Average CTR": "ctr", "Average position": "position"}
    for label, kw in pats.items():
        for e in els:
            t = (e.get("text") or "").strip()
            tl = t.lower()
            if kw in tl and ("total" in tl or "average" in tl):
                m = re.search(r"([0-9][0-9.,]*\s*[KMB]?%?)\s*$", t)
                out[label] = m.group(1) if m else t
                break
    return out

async def _set_7days(s, page):
    await _open_perf(s, page)
    if "num_of_days=7" in page.url:
        return page                      # already on last-7-days; don't re-click
    r = await find(page, text_eq="7 days")
    if not r:
        raise RuntimeError("could not find '7 days' radio")
    await s.human_click(page.locator(sel(r["ref"])).first)
    await page.wait_for_timeout(3500)   # let the report refetch
    return page

async def seven():
    s = b.Session(); page = await s.ensure()
    await _set_7days(s, page)
    print("URL:", page.url)
    print("TOTALS (last 7 days):", await _read_totals(page))

import os
DOWNLOAD_DIR = "/root/browser-agent/downloads"

async def export():
    s = b.Session(); page = await s.ensure()
    await _set_7days(s, page)
    print("URL:", page.url)
    print("TOTALS (last 7 days):", await _read_totals(page))
    os.makedirs(DOWNLOAD_DIR, exist_ok=True)

    async def menu_has(label):
        return await page.evaluate(
            """(t) => [...document.querySelectorAll('*')].some(e =>
                e.childElementCount===0 && e.innerText && e.innerText.trim()===t
                && e.getBoundingClientRect().width>0)""", label)

    # open EXPORT menu; retry until the CSV item is actually visible
    for attempt in range(5):
        await s.click_text("EXPORT", exact=True)
        await page.wait_for_timeout(1000)
        if await menu_has("Download CSV"):
            print("menu open on attempt", attempt + 1)
            break
    else:
        await page.screenshot(path="/root/browser-agent/logs/shots/export_menu.png")
        raise RuntimeError("EXPORT menu would not stay open")

    # capture the download triggered by clicking the CSV menu item
    async with page.expect_download(timeout=45000) as di:
        await s.click_text("Download CSV", exact=True)
    dl = await di.value
    dest = os.path.join(DOWNLOAD_DIR, dl.suggested_filename)
    await dl.save_as(dest)
    print("DOWNLOADED:", dest, os.path.getsize(dest), "bytes")

async def exmenu():
    s = b.Session(); page = await s.ensure()
    await _set_7days(s, page)
    opened = await s.click_text("EXPORT", exact=True)
    print("export opened:", opened)
    await page.wait_for_timeout(1200)
    await page.screenshot(path="/root/browser-agent/logs/shots/exmenu.png")
    # dump every visible leaf text (the menu items)
    leaves = await page.evaluate("""() => [...document.querySelectorAll('*')]
        .filter(e => e.childElementCount===0 && e.innerText && e.getBoundingClientRect().width>0)
        .map(e => e.innerText.trim()).filter(t => t.length && t.length<30)""")
    print("VISIBLE_LEAVES:", leaves[-25:])

async def dump():
    s = b.Session(); page = await s.ensure()
    await _open_perf(s, page)
    els = await page.evaluate(b.SCAN_JS)
    print("URL:", page.url, "| els:", len(els))
    for e in els:
        print("EL", e["ref"], e["tag"], (e.get("type") or ""), "|", (e.get("text") or "")[:55])

STEPS = {"props": props, "perf": perf, "seven": seven, "dump": dump, "export": export, "exmenu": exmenu}

if __name__ == "__main__":
    step = sys.argv[1] if len(sys.argv) > 1 else "props"
    asyncio.run(STEPS[step]())
