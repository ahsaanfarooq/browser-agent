"""#39 (2026-07-13, peer-agent audit follow-up to browser_request): native CDP-level network
capture (browser.attach_network) — request+response paired into ONE entry via Playwright's
page.on('request'/'requestfinished'/'requestfailed'), NOT a page-JS window.fetch/XHR patch. The
whole point is that this can't be raced (capture starts the instant the tab exists) or evaded
(there's no page-JS surface to bypass — it observes the browser process itself), unlike the
eval-patch workaround the audit reported using. Hits real httpbin.org through the real residential
proxy (same as test_http_request.py) since data: URLs never hit the Network domain at all."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import run, case
import browser as browsermod


async def test(page, t):
    buf = []
    browsermod.attach_network(page, buf)
    browsermod.attach_network(page, buf)   # idempotent: second attach must NOT double-register

    await page.goto("about:blank", wait_until="load")

    # ---- GET: paired into one entry with status/ok/body ----
    await page.evaluate("() => fetch('https://httpbin.org/get').then(r => r.text())")
    await page.wait_for_timeout(2500)
    get_entries = [e for e in buf if e["url"] == "https://httpbin.org/get"]
    await case(t, "GET request+response paired into exactly one entry", len(get_entries) == 1,
               detail=str(get_entries))
    if get_entries:
        e = get_entries[0]
        await case(t, "GET entry has method fetch/resource_type", e["method"] == "GET" and e["resource_type"] == "fetch",
                   detail=str(e))
        await case(t, "GET entry reports ok=True status=200", e["ok"] is True and e["status"] == 200, detail=str(e))
        await case(t, "GET response body captured", "httpbin.org" in (e.get("response_body") or ""), detail=str(e)[:200])

    # ---- POST with a JSON body: method + request_body captured ----
    await page.evaluate(
        """() => fetch('https://httpbin.org/post', {method: 'POST',
            headers: {'Content-Type': 'application/json'}, body: JSON.stringify({a: 1})
        }).then(r => r.text())""")
    await page.wait_for_timeout(2500)
    post_entries = [e for e in buf if e["url"] == "https://httpbin.org/post"]
    await case(t, "POST captured as its own entry", len(post_entries) == 1, detail=str(post_entries))
    if post_entries:
        e = post_entries[0]
        await case(t, "POST method captured", e["method"] == "POST", detail=str(e))
        await case(t, "POST request body captured", '"a":1' in (e.get("request_body") or ""), detail=str(e))
        await case(t, "POST response body captured", '"a": 1' in (e.get("response_body") or ""), detail=str(e)[:200])

    # ---- a genuine network failure is captured with ok=False, not silently dropped ----
    await page.evaluate("() => fetch('http://127.0.0.1:1/nope').catch(() => {})")
    await page.wait_for_timeout(1500)
    fail_entries = [e for e in buf if e["url"] == "http://127.0.0.1:1/nope"]
    await case(t, "failed request captured", len(fail_entries) == 1, detail=str(fail_entries))
    if fail_entries:
        await case(t, "failed request reports ok=False, status=None, has a failure reason",
                   fail_entries[0]["ok"] is False and fail_entries[0]["status"] is None
                   and fail_entries[0].get("failure"), detail=str(fail_entries[0]))

    # ---- raw capture includes Cookie header (all_headers, NOT the CORS-limited .headers) ----
    await page.context.add_cookies([{"name": "ba_net_test", "value": "v123",
                                     "domain": "httpbin.org", "path": "/"}])
    await page.goto("https://httpbin.org/", wait_until="domcontentloaded", timeout=15000)
    await page.wait_for_timeout(500)   # goto() only waits for domcontentloaded, not our async response.body() fetch
    doc_entries = [e for e in buf if e["url"].rstrip("/") == "https://httpbin.org" and e["resource_type"] == "document"]
    await case(t, "top-level navigation captured as resource_type=document", len(doc_entries) >= 1,
               detail=str(buf)[:300])
    if doc_entries:
        await case(t, "#39 document response body is capped MUCH smaller than the general body_cap "
                      "(caught live: 2 Wikipedia navs alone produced >499k chars and blew the tool's "
                      "own MCP response budget)",
                   len(doc_entries[0].get("response_body") or "") <= browsermod._DOCUMENT_BODY_CAP,
                   detail=f"len={len(doc_entries[0].get('response_body') or '')} cap={browsermod._DOCUMENT_BODY_CAP}")
    await page.evaluate("() => fetch('/cookies').then(r => r.text())")
    await page.wait_for_timeout(2000)
    cookie_entries = [e for e in buf if e["url"].endswith("/cookies")]
    await case(t, "same-origin cookie-carrying request captured", len(cookie_entries) >= 1, detail=str(cookie_entries))
    if cookie_entries:
        headers = cookie_entries[-1].get("request_headers") or {}
        await case(t, "raw request_headers include Cookie (buffer never redacts at capture time)",
                   any(k.lower() == "cookie" and "ba_net_test" in v for k, v in headers.items()), detail=str(headers))


if __name__ == "__main__":
    run(test, load_fixture=False)
