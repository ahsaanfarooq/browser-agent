"""#39 (2026-07-13, peer-agent audit): click_text used to silently .find() the FIRST visible
element matching `text` and click it — no signal at all when multiple elements share a label.
Confirmed as this MCP's #2 friction category by raw error count (11 click_text|RuntimeError hits
in knowledge/friction.json) and hit directly in a real session (two identically-labeled sidebar
links, two "Save" buttons in one view). Also covers two more real failures from the same/a
follow-up session:
  - exact match failed on a uniquely-labeled button with a purely decorative trailing arrow glyph
    IN THE SAME TEXT RUN (e.g. "Continue →").
  - exact match ALSO failed when the arrow lives in a separate nested <span> child instead (e.g.
    login.sendpulse.com's real "Edit the flow" button: `<a>Edit the flow<span>→</span></a>` with
    whitespace/newlines around both nodes) — the original leaf-only fix never even considered the
    <a> a candidate since it has a child element. Fixed by also matching clickable-role elements
    (button/[role=button]/a/etc.) via their fully-flattened (recursive textContent) own text, then
    dropping any match that CONTAINS another match so a plain `<button><span>Label</span></button>`
    still yields exactly one candidate (regression guard, not two).

Fixture additions (tests/fixtures/page.html): #dup1/#dup2 both say "Duplicate Label"; #arrowbtn
says "Continue →" (arrow in the same text run) and sets #arrowresult's text when clicked;
#editflowlink is an <a> with the arrow in a nested <span> (real-world shape) and sets
#editflowresult's text when clicked; #wrapbtn is a <button> whose entire label comes from one
nested <span> child, guarding against the broadened matching double-counting button+span.

Uses the real Session.click_text (browser.py), connected over CDP to the live shared Chrome —
opens its own tab, never touches any other bot's tab."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import run, case


async def test(page, t):
    from browser import Session
    sess = Session()
    sess.page = page

    # Ambiguous: two elements share the exact label "Duplicate Label" -> must NOT click, must
    # return both candidates so the caller can disambiguate without falling back to click_xy.
    hit = await sess.click_text("Duplicate Label", exact=True)
    await case(t, "#39 ambiguous text is NOT clicked", hit["clicked"] is False, detail=str(hit))
    await case(t, "#39 ambiguous text reports matches=2", hit["matches"] == 2, detail=str(hit))
    await case(t, "#39 ambiguous text returns 2 candidates with coords",
               len(hit.get("candidates", [])) == 2
               and all("x" in c and "y" in c for c in hit["candidates"]),
               detail=str(hit))

    # nth resolves deterministically without needing click_xy/raw coordinates.
    hit0 = await sess.click_text("Duplicate Label", exact=True, nth=0)
    await case(t, "#39 nth=0 clicks despite ambiguity", hit0["clicked"] is True, detail=str(hit0))

    # nth out of range reports a clear error instead of clicking the wrong thing.
    hit_bad = await sess.click_text("Duplicate Label", exact=True, nth=5)
    await case(t, "#39 out-of-range nth does not click", hit_bad["clicked"] is False, detail=str(hit_bad))
    await case(t, "#39 out-of-range nth reports an error", "error" in hit_bad, detail=str(hit_bad))

    # Unique label with a trailing decorative arrow glyph — exact match on the CLEAN text works.
    hit_arrow = await sess.click_text("Continue", exact=True)
    await case(t, "#39 exact match tolerates a trailing decorative arrow", hit_arrow["clicked"] is True,
               detail=str(hit_arrow))
    fired = await page.evaluate("() => document.getElementById('arrowresult').textContent")
    await case(t, "#39 the arrow button's onclick actually fired", fired == "clicked", detail=fired)

    # No match at all still reports matches=0 with no candidates (not an ambiguity case).
    hit_none = await sess.click_text("Totally Not Present XYZ", exact=True)
    await case(t, "#39 no-match reports matches=0", hit_none["matches"] == 0, detail=str(hit_none))

    # Real-world shape: arrow lives in a SEPARATE nested <span>, with whitespace/newlines around
    # both text nodes — the leaf-only matcher never even considered the <a> a candidate before.
    hit_editflow = await sess.click_text("Edit the flow", exact=True)
    await case(t, "#39 exact match tolerates a decorative arrow in a nested span",
               hit_editflow["clicked"] is True, detail=str(hit_editflow))
    await case(t, "#39 exact match on the nested-span shape is unambiguous (matches=1)",
               hit_editflow["matches"] == 1, detail=str(hit_editflow))
    fired2 = await page.evaluate("() => document.getElementById('editflowresult').textContent")
    await case(t, "#39 the nested-span arrow button's onclick actually fired", fired2 == "clicked", detail=fired2)

    # Regression guard: a button whose entire label comes from ONE nested span child must still
    # yield exactly 1 candidate (the button itself, via ancestor-dedup), not 2 (span + button).
    hit_wrap = await sess.click_text("Wrapped Only", exact=True)
    await case(t, "#39 button-wrapping-a-single-span is NOT double-counted (matches=1)",
               hit_wrap["matches"] == 1, detail=str(hit_wrap))
    await case(t, "#39 button-wrapping-a-single-span click succeeds unambiguously",
               hit_wrap["clicked"] is True, detail=str(hit_wrap))
    fired3 = await page.evaluate("() => document.getElementById('wrapresult').textContent")
    await case(t, "#39 the wrapped-span button's onclick actually fired", fired3 == "clicked", detail=fired3)


if __name__ == "__main__":
    run(test)
