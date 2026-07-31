"""#11: navigation retry/backoff on transient net::ERR_* (proxy blips), via injected navigate."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import run, case
import browser as browsermod


async def test(page, t):
    # classifier: transient vs permanent
    await case(t, "#11 TIMED_OUT is transient",
               browsermod._is_transient_net_error("net::ERR_TIMED_OUT at ..."))
    await case(t, "#11 TUNNEL_CONNECTION_FAILED is transient",
               browsermod._is_transient_net_error("net::ERR_TUNNEL_CONNECTION_FAILED"))
    await case(t, "#11 NAME_NOT_RESOLVED is NOT transient (don't retry)",
               not browsermod._is_transient_net_error("net::ERR_NAME_NOT_RESOLVED"))

    # retries a transient failure then succeeds
    calls = {"n": 0}
    async def flaky(url, wait_until, timeout):
        calls["n"] += 1
        if calls["n"] < 3:
            raise RuntimeError("net::ERR_TIMED_OUT")
        return None
    slept = []
    async def rec_sleep(s):
        slept.append(s)
    res = await browsermod.goto_with_retry(page, "http://x", retries=2,
                                           _navigate=flaky, _sleep=rec_sleep)
    await case(t, "#11 succeeds after 2 transient failures", res["ok"] and calls["n"] == 3, detail=str(res))
    await case(t, "#11 backed off between attempts", len(slept) == 2 and slept[0] < slept[1], detail=str(slept))
    await case(t, "#11 reports attempts", res.get("attempts") == 3)

    # permanent error is NOT retried
    calls2 = {"n": 0}
    async def perm(url, wait_until, timeout):
        calls2["n"] += 1
        raise RuntimeError("net::ERR_NAME_NOT_RESOLVED")
    raised = False
    try:
        await browsermod.goto_with_retry(page, "http://x", retries=2,
                                         _navigate=perm, _sleep=lambda s: None)
    except Exception:
        raised = True
    await case(t, "#11 permanent error raises immediately (1 attempt)", raised and calls2["n"] == 1)


if __name__ == "__main__":
    run(test)
