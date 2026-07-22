"""Activation: a one-time orientation pointer on the FIRST tool result per process, so a Claude
that dives straight in still learns the guide exists and the tool hierarchy."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from server_harness import run_server, case


async def test(srv, page, t):
    srv._oriented = False   # simulate a fresh process

    r1 = await srv.browser_snapshot()
    await case(t, "first tool result carries orientation", "orientation" in r1, detail=str(list(r1.keys())))
    await case(t, "orientation points to the guide",
               "browser_guide" in r1.get("orientation", ""), detail=r1.get("orientation", ""))

    r2 = await srv.browser_snapshot()
    await case(t, "second tool result does NOT repeat it", "orientation" not in r2)

    # even an un-guarded read tool (status) consumes/carries the one-time nudge if it's first
    srv._oriented = False
    st = await srv.browser_status()
    await case(t, "status also surfaces orientation when first", "orientation" in st)


if __name__ == "__main__":
    run_server(test)
