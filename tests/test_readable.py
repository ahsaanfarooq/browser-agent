"""#5: read_text readability mode — main content, nav/footer chrome stripped."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import run, case
import browser as browsermod


async def test(page, t):
    await browsermod.ensure_helpers(page)
    res = await page.evaluate("() => window.__ba.readable(20000)")
    text = res["text"]

    await case(t, "#5 keeps primary article content",
               "primary article body" in text and "Second paragraph of real content" in text,
               detail=text[:300])
    await case(t, "#5 strips nav links", "Pricing" not in text and "Blog" not in text, detail=text)
    await case(t, "#5 strips footer boilerplate", "Footer boilerplate" not in text, detail=text)
    await case(t, "#5 reports char count", isinstance(res["chars"], int) and res["chars"] == len(text))


if __name__ == "__main__":
    run(test)
