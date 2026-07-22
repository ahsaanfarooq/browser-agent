"""#39 follow-up: browser_network / the browser_do 'network' op's dump-time behavior — resource_type
filtering (default {xhr,fetch,document}, widenable via resource_types=['all'] or a custom list),
url_contains filtering, newest-first ordering, limit, and default Cookie/Authorization redaction
(reveal_auth to disable it). Deterministic: seeds sess.network_log directly rather than depending on
real network timing, since this only tests the dump/filter/redact logic, not capture itself (that's
tests/test_network_capture.py)."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from server_harness import run_server, case


def _entry(url, resource_type, i, cookie="secret-cookie-value"):
    return {
        "method": "GET", "url": url, "resource_type": resource_type,
        "request_headers": {"cookie": cookie, "x-plain": "visible"},
        "request_body": None, "ok": True, "status": 200,
        "response_headers": {"set-cookie": "sid=abc; HttpOnly", "content-type": "text/plain"},
        "response_body": f"body-{i}", "response_truncated": False,
    }


async def test(srv, page, t):
    srv.sess.network_log = [
        _entry("https://example.com/api/a", "xhr", 0),
        _entry("https://example.com/img/logo.png", "image", 1),
        _entry("https://example.com/api/b", "fetch", 2),
        _entry("https://other.com/api/c", "xhr", 3),
        _entry("https://example.com/", "document", 4),
    ]

    # default resource_type filter excludes 'image'
    dumped = srv._dump_network()
    urls = [e["url"] for e in dumped]
    await case(t, "default filter keeps xhr/fetch/document, excludes image",
               "https://example.com/img/logo.png" not in urls and len(dumped) == 4, detail=str(urls))

    # newest-first ordering (insertion order 0..4, so newest is index 4)
    await case(t, "results are newest-first", dumped[0]["url"] == "https://example.com/",
               detail=str(urls))

    # resource_types=['all'] widens to include everything
    wide = srv._dump_network(resource_types=["all"])
    await case(t, "resource_types=['all'] includes the image entry", len(wide) == 5, detail=str(wide))

    # custom resource_types list narrows further
    only_xhr = srv._dump_network(resource_types=["xhr"])
    await case(t, "custom resource_types=['xhr'] returns only xhr entries",
               all(e["resource_type"] == "xhr" for e in only_xhr) and len(only_xhr) == 2, detail=str(only_xhr))

    # url_contains filters by substring, case-insensitive
    other_only = srv._dump_network(url_contains="OTHER.COM")
    await case(t, "url_contains filters case-insensitively", len(other_only) == 1
               and other_only[0]["url"] == "https://other.com/api/c", detail=str(other_only))

    # limit caps the result count
    limited = srv._dump_network(limit=2)
    await case(t, "limit caps result count", len(limited) == 2, detail=str(limited))

    # default: Cookie/Set-Cookie redacted to a length marker; everything else untouched
    redacted = srv._dump_network()
    e0 = redacted[0]
    await case(t, "Cookie header redacted by default",
               e0["request_headers"]["cookie"].startswith("<redacted"), detail=str(e0["request_headers"]))
    await case(t, "Set-Cookie header redacted by default",
               e0["response_headers"]["set-cookie"].startswith("<redacted"), detail=str(e0["response_headers"]))
    await case(t, "non-sensitive headers are untouched",
               e0["request_headers"]["x-plain"] == "visible"
               and e0["response_headers"]["content-type"] == "text/plain", detail=str(e0))
    await case(t, "response body is never redacted", e0["response_body"] == "body-4", detail=str(e0))

    # reveal_auth=True bypasses redaction entirely
    revealed = srv._dump_network(reveal_auth=True)
    await case(t, "reveal_auth=True shows the real cookie value",
               revealed[0]["request_headers"]["cookie"] == "secret-cookie-value", detail=str(revealed[0]))

    # the browser_do 'network' op exposes the same filters through _do_step
    op_res = await srv._do_step(page, {"op": "network", "resource_types": ["xhr"], "limit": 10})
    await case(t, "browser_do network op returns filtered entries",
               op_res["ok"] is True and op_res["count"] == 2
               and all(e["resource_type"] == "xhr" for e in op_res["entries"]), detail=str(op_res))
    await case(t, "browser_do network op redacts by default",
               op_res["entries"][0]["request_headers"]["cookie"].startswith("<redacted"), detail=str(op_res))


if __name__ == "__main__":
    run_server(test, load_fixture=False)
