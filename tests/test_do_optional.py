"""#10: per-step optional/continue_on_error in browser_do (real tool fn, in-process)."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from server_harness import run_server, case


async def test(srv, page, t):
    # optional failing step must NOT abort the batch
    r = await srv.browser_do([
        {"op": "click", "selector": "#does-not-exist", "optional": True},
        {"op": "has_text", "text": "Fixture Page"},
    ])
    await case(t, "#10 batch completes past an optional failure", r.get("ok") is True, detail=str(r)[:400])
    res = r.get("results", [])
    await case(t, "#10 optional step recorded as failed+optional",
               len(res) == 2 and res[0].get("ok") is False and res[0].get("optional") is True,
               detail=str(res[:1]))
    await case(t, "#10 subsequent step still ran",
               len(res) == 2 and res[1].get("found") is True, detail=str(res[1:]))

    # a NON-optional failure still aborts (regression guard)
    r2 = await srv.browser_do([
        {"op": "click", "selector": "#does-not-exist"},
        {"op": "has_text", "text": "Fixture Page"},
    ])
    await case(t, "#10 non-optional failure still aborts at step 0",
               r2.get("ok") is False and r2.get("failed_at") == 0, detail=str(r2)[:300])


if __name__ == "__main__":
    run_server(test)
