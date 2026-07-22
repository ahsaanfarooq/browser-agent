"""#39 (2026-07-13, peer-agent audit): a genuine out-of-band HTTP primitive (browser.http_request /
browser_request tool / browser_do 'request' op) — carries the SAME cookies as the live browser
session and routes through the SAME residential proxy as Chrome, but fires as a real HTTP call
(httpx[socks]), not through page JS. Lets POST/PUT/PATCH/DELETE-with-body become one clean
round-trip instead of a UI click-through, for sites whose real REST endpoint has been identified.

Two failure modes were confirmed and ruled out BEFORE landing this (see http_request's docstring):
Playwright's own context.request doesn't inherit a CDP-attached Chrome's proxy at all (verified via
a live api.ipify.org call returning an unrelated site's cert), and request.new_context(proxy=...)
can't authenticate to our SOCKS5 proxy. httpx[socks] was the one that actually worked end-to-end.

Hits httpbin.org (a stable public echo service) over the REAL residential proxy — this is an
integration test of the exact proxy+cookie plumbing the tool depends on, not something fakeable
with a data: URL (the whole point is verifying real egress)."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import run, case
import browser as browsermod
import config


async def test(page, t):
    # GET through the real residential proxy actually reaches httpbin and gets a normal response.
    res = await browsermod.http_request(page.context, "GET", "https://httpbin.org/get")
    await case(t, "GET succeeds", res["ok"] is True and res["status"] == 200, detail=str(res)[:200])
    await case(t, "GET response parsed as JSON", isinstance(res.get("json"), dict), detail=str(res.get("json")))

    # Egress IP is the residential proxy's IP, not the VPS's own IP (the whole safety point).
    ip_res = await browsermod.http_request(page.context, "GET", "https://api.ipify.org")
    await case(t, "egress IP matches the configured residential proxy host",
               ip_res["body"].strip() == config.PROXY_HOST, detail=ip_res["body"])

    # POST with json_body round-trips a real body + sets Content-Type automatically.
    post_res = await browsermod.http_request(page.context, "POST", "https://httpbin.org/post",
                                              json_body={"hello": "world", "n": 7})
    await case(t, "POST succeeds", post_res["ok"] is True, detail=str(post_res)[:200])
    await case(t, "POST body round-tripped", post_res.get("json", {}).get("json") == {"hello": "world", "n": 7},
               detail=str(post_res.get("json")))

    # Cookies set on the LIVE browser context are forwarded on the out-of-band request.
    await page.context.add_cookies([{"name": "ba_test_cookie", "value": "xyz789",
                                     "domain": "httpbin.org", "path": "/"}])
    cookie_res = await browsermod.http_request(page.context, "GET", "https://httpbin.org/cookies")
    await case(t, "browser context cookie was forwarded on the out-of-band request",
               cookie_res.get("json", {}).get("cookies", {}).get("ba_test_cookie") == "xyz789",
               detail=str(cookie_res.get("json")))

    # Custom headers are forwarded.
    hdr_res = await browsermod.http_request(page.context, "GET", "https://httpbin.org/headers",
                                             headers={"X-BA-Test": "marker123"})
    await case(t, "custom header was forwarded",
               hdr_res.get("json", {}).get("headers", {}).get("X-Ba-Test") == "marker123",
               detail=str(hdr_res.get("json")))

    # A non-2xx status is reported via ok=False, not raised as an exception.
    err_res = await browsermod.http_request(page.context, "GET", "https://httpbin.org/status/404")
    await case(t, "4xx status reported as ok=False, not raised", err_res["ok"] is False and err_res["status"] == 404,
               detail=str(err_res)[:150])


if __name__ == "__main__":
    run(test, load_fixture=False)
