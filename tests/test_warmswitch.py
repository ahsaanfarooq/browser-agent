"""#12: warm profile switching — reconnect to a running Chrome instead of kill+cold-start,
without killing the other profile's Chrome. Uses the in-process session harness."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from server_harness import run_server, case
import browser as browsermod


async def test(srv, page, t):
    # decision planner
    await case(t, "#12 warm + target up -> reconnect (no coldstart)",
               browsermod._plan_switch(target_cdp_up=True, warm=True) == "reconnect")
    await case(t, "#12 warm + target down -> coldstart",
               browsermod._plan_switch(target_cdp_up=False, warm=True) == "coldstart")
    await case(t, "#12 cold mode always kills+coldstarts",
               browsermod._plan_switch(target_cdp_up=True, warm=False) == "kill_coldstart")

    # detach() drops the Playwright refs but must NOT kill the running Chrome (that's the whole
    # point of "warm"): CDP stays up so a switch back is a fast reconnect.
    await case(t, "#12 precondition: CDP up", srv.sess.cdp_up())
    await srv.sess.detach()
    await case(t, "#12 detach clears page/context/browser refs",
               srv.sess.page is None and srv.sess.context is None and srv.sess.browser is None)
    await case(t, "#12 detach leaves Chrome ALIVE (CDP still up)", srv.sess.cdp_up())


if __name__ == "__main__":
    run_server(test, load_fixture=False)
