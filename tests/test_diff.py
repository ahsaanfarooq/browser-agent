"""#3: snapshot_diff — what appeared/disappeared since the last snapshot (ref-agnostic)."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import run, case
import browser as browsermod


async def test(page, t):
    await browsermod.ensure_helpers(page)

    first = await page.evaluate("() => window.__ba.snapshotDiff(400)")
    await case(t, "#3 first diff treats page as all-added",
               first["added_count"] > 0 and first["removed_count"] == 0)
    await case(t, "#3 first diff includes a known control",
               any('button "Save"' in l for l in first["added"]), detail=str(first["added"][:5]))

    # no DOM change -> empty diff (proves ref churn does NOT masquerade as change)
    same = await page.evaluate("() => window.__ba.snapshotDiff(400)")
    await case(t, "#3 unchanged DOM yields empty diff",
               same["added_count"] == 0 and same["removed_count"] == 0,
               detail=f"added={same['added']} removed={same['removed']}")

    # reveal a hidden panel -> it shows up as ADDED
    await page.locator('#reveal').click()
    await page.wait_for_timeout(100)
    after = await page.evaluate("() => window.__ba.snapshotDiff(400)")
    await case(t, "#3 revealed content appears as added",
               any("Now visible panel" in l for l in after["added"]),
               detail=str(after["added"]))


if __name__ == "__main__":
    run(test)
