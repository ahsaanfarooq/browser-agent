"""#1/#4/#9/#8: injected window.__ba, ref-stamped snapshot, broadened roles, shadow piercing,
stale-ref generation guard."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import run, case
import browser as browsermod


async def test(page, t):
    # #4: helpers inject on demand
    await browsermod.ensure_helpers(page)
    has = await page.evaluate("() => typeof window.__ba === 'object'")
    await case(t, "#4 window.__ba injected", has)

    snap = await page.evaluate("() => window.__ba.snapshot(400)")
    text = snap["text"]

    # #1: ref stamped INLINE with role+name in one artifact
    await case(t, "#1 snapshot has button with inline ref",
               'button "Save"' in text and "[ref=" in text.split('button "Save"')[1][:12],
               detail=text[:200])

    # #9: broadened roles — role=checkbox and role=switch surface
    await case(t, "#9 role=checkbox surfaced", "Accept role checkbox" in text, detail=text)
    await case(t, "#9 role=switch surfaced", "Notifications" in text, detail=text)

    # shadow DOM pierced
    await case(t, "shadow-DOM button surfaced", "Shadow Action" in text, detail=text)

    # ref resolves via Playwright (shadow-piercing locator) and actually clicks
    scan = await page.evaluate("() => window.__ba.scan('reveal')")
    reveal = [e for e in scan["elements"] if e["text"].strip().lower() == "reveal"]
    await case(t, "scan finds Reveal button", len(reveal) == 1, detail=str(scan["elements"]))
    if reveal:
        ref = reveal[0]["ref"]
        await page.locator(f'[data-ba-ref="{ref}"]').first.click()
        revealed = await page.evaluate("() => !document.getElementById('revealed').hidden")
        await case(t, "clicking a scanned ref works", revealed)

    # a shadow-DOM ref is resolvable by Playwright's piercing locator
    sscan = await page.evaluate("() => window.__ba.scan('shadow action')")
    sref = sscan["elements"][0]["ref"] if sscan["elements"] else None
    cnt = await page.locator(f'[data-ba-ref="{sref}"]').count() if sref is not None else 0
    await case(t, "shadow ref resolvable by piercing locator", cnt == 1, detail=str(sscan["elements"]))

    # 1A: name-hoisting — a ref link whose only name is on a child span is emitted as ONE line
    # `link "Wrapped Label" [ref=N]`, not a nameless `link [ref=N]` + separate `span "Wrapped Label"`.
    snap2 = await page.evaluate("() => window.__ba.snapshot(400)")
    lines = snap2["text"].split("\n")
    hoisted = [l for l in lines if 'link "Wrapped Label"' in l and "[ref=" in l]
    await case(t, "1A name hoisted onto ref line", len(hoisted) == 1, detail=str(hoisted))
    # the child span must NOT be emitted as its own separate line (would duplicate the label)
    dup_span = [l for l in lines if l.strip() == 'span "Wrapped Label"']
    await case(t, "1A child span not duplicated", len(dup_span) == 0, detail=str(dup_span))
    # the hoisted ref must still resolve + click
    wl = [l for l in hoisted]
    import re as _re
    m = _re.search(r"\[ref=(\d+)\]", hoisted[0]) if hoisted else None
    cnt2 = await page.locator(f'[data-ba-ref="{m.group(1)}"]').count() if m else 0
    await case(t, "1A hoisted ref still resolves", cnt2 == 1, detail=str(m and m.group(0)))
    # a truly nameless icon link (img alt="") stays a single nameless ref line — not dropped
    icon = [l for l in lines if _re.search(r"^\s*link \[ref=\d+\]\s*$", l)]
    await case(t, "1A nameless icon link still present", len(icon) >= 1, detail=str(icon[:3]))

    # #8: re-scanning bumps generation and CLEARS old refs -> a stale ref no longer resolves
    old_scan = await page.evaluate("() => window.__ba.scan('save')")
    old_ref = old_scan["elements"][0]["ref"]
    old_gen = old_scan["gen"]
    new_scan = await page.evaluate("() => window.__ba.scan('save')")
    await case(t, "#8 generation increments on re-scan", new_scan["gen"] > old_gen)
    stale_cnt = await page.locator(f'[data-ba-ref="{old_ref}"]').count()
    await case(t, "#8 stale ref cleared after re-scan", stale_cnt == 0,
               detail=f"old_ref={old_ref} still present")


if __name__ == "__main__":
    run(test)
