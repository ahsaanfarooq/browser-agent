"""#7: element-scoped screenshot — capture one control instead of the whole viewport."""
import sys, os, struct
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import run, case
import browser as browsermod

TMP = "/root/tmp/claude-0/-/003c2c5a-8c7f-4a43-8bdd-29f4e329d0e7/scratchpad"


def png_size(path):
    with open(path, "rb") as f:
        head = f.read(24)
    return struct.unpack(">II", head[16:24])   # width, height


async def test(page, t):
    full = os.path.join(TMP, "ba_full.png")
    await browsermod.screenshot(page, full, full_page=False)
    fw, fh = png_size(full)
    await case(t, "#7 full screenshot is viewport-wide", fw >= 1000, detail=f"{fw}x{fh}")

    el = os.path.join(TMP, "ba_el.png")
    await browsermod.screenshot(page, el, selector="#b1")   # the small "Save" button
    await case(t, "#7 element screenshot file created", os.path.exists(el))
    ew, eh = png_size(el)
    await case(t, "#7 element shot is far smaller than full", ew < fw and ew < 500,
               detail=f"element {ew}x{eh} vs full {fw}x{fh}")

    # by ref too
    await browsermod.ensure_helpers(page)
    scan = await page.evaluate("() => window.__ba.scan('save')")
    ref = scan["elements"][0]["ref"]
    elr = os.path.join(TMP, "ba_ref.png")
    await browsermod.screenshot(page, elr, ref=ref)
    await case(t, "#7 screenshot by ref works", os.path.exists(elr) and png_size(elr)[0] < 500)


if __name__ == "__main__":
    run(test)
