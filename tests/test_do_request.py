"""#39 follow-up: the browser_do 'request' op must expose http_request through the real server.py
_do_step machinery (server_harness), not just the browser.py primitive tested directly in
tests/test_http_request.py."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from server_harness import run_server, case


async def test(srv, page, t):
    res = await srv._do_step(page, {"op": "request", "method": "GET", "url": "https://httpbin.org/get"})
    await case(t, "#39 request op GET succeeds", res.get("ok") is True and res.get("status") == 200,
               detail=str(res)[:200])

    res2 = await srv._do_step(page, {"op": "request", "method": "POST", "url": "https://httpbin.org/post",
                                     "json_body": {"a": 1}})
    await case(t, "#39 request op POST with json_body round-trips",
               res2.get("json", {}).get("json") == {"a": 1}, detail=str(res2.get("json")))


if __name__ == "__main__":
    run_server(test, load_fixture=False)
