"""#39 follow-up: the browser_do 'click' and 'click_text' ops must surface an ambiguous-match
failure as a RuntimeError whose message actually lists the candidates (tag/role/text/coords) —
not just "click failed" — and must accept `nth` to resolve it in the SAME batch without a
separate disambiguation round-trip. Uses server_harness (real server.py _do_step, real page)."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from server_harness import run_server, case


async def test(srv, page, t):
    # Ambiguous click{text} step stops the batch with a candidate-listing error.
    res = await srv._run_steps(page, [{"op": "click", "text": "Duplicate Label"}])
    await case(t, "#39 ambiguous click{text} fails the step", res["ok"] is False, detail=str(res))
    err = res.get("error", "")
    await case(t, "#39 error message lists candidate coords (not just 'not found')",
               "matched 2 visible elements" in err and "@(" in err, detail=err)

    # nth resolves it in one call.
    res2 = await srv._run_steps(page, [{"op": "click", "text": "Duplicate Label", "nth": 1}])
    await case(t, "#39 click{text,nth} succeeds", res2["ok"] is True, detail=str(res2))

    # click_text op: same contract.
    res3 = await srv._run_steps(page, [{"op": "click_text", "text": "Duplicate Label"}])
    await case(t, "#39 ambiguous click_text op fails the step", res3["ok"] is False, detail=str(res3))
    res4 = await srv._run_steps(page, [{"op": "click_text", "text": "Duplicate Label", "nth": 0}])
    await case(t, "#39 click_text{nth} succeeds", res4["ok"] is True, detail=str(res4))

    # Unambiguous, unique text with a decorative trailing glyph works with no nth needed.
    res5 = await srv._run_steps(page, [{"op": "click_text", "text": "Continue"}])
    await case(t, "#39 unique text with decorative glyph suffix still just works",
               res5["ok"] is True, detail=str(res5))


if __name__ == "__main__":
    run_server(test)
