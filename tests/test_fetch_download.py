"""CSP-bypassing throwaway-tab fetch + download-capture (fixes the two top auto-captured frictions:
in-page fetch 'Failed to fetch' under CSP, and 'Download is starting' export URLs).

Fully offline/deterministic: uses data: URLs (the proxied browser can't reach a localhost server)."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import run, case
import browser as browsermod

TMP = "/root/tmp/claude-0/-/003c2c5a-8c7f-4a43-8bdd-29f4e329d0e7/scratchpad"
JSON_URL = "data:application/json,%7B%22n%22%3A42%2C%22ok%22%3Atrue%7D"   # {"n":42,"ok":true}


class _FakeResp:
    def __init__(self, headers): self.headers = headers


async def test(page, t):
    # ---- unit: _download_name (offline) ----
    n1 = browsermod._download_name(_FakeResp({"content-disposition": 'attachment; filename="report.csv"'}), "http://x/export")
    await case(t, "_download_name uses Content-Disposition", n1 == "report.csv", detail=n1)
    n2 = browsermod._download_name(_FakeResp({}), "http://x/a/data.pdf?q=1")
    await case(t, "_download_name falls back to URL basename", n2 == "data.pdf", detail=n2)
    n3 = browsermod._download_name(_FakeResp({"content-type": "text/csv; charset=utf-8"}), "http://x/export")
    await case(t, "_download_name guesses ext from content-type", n3.endswith(".csv"), detail=n3)

    # ---- CSP page blocks in-page fetch; ctx_fetch (throwaway tab) bypasses it ----
    await page.goto("data:text/html,<meta http-equiv=\"Content-Security-Policy\" "
                    "content=\"default-src 'none'\"><body>csp</body>", wait_until="load", timeout=15000)
    blocked = False
    try:
        await page.evaluate("(u) => fetch(u).then(r => r.text())", JSON_URL)
    except Exception:
        blocked = True
    await case(t, "in-page fetch is CSP-blocked (reproduces the friction)", blocked)

    res = await browsermod.ctx_fetch(page, JSON_URL)
    await case(t, "ctx_fetch bypasses CSP (got a response)", res["ok"] is True, detail=str(res)[:120])
    await case(t, "ctx_fetch parsed JSON body", res.get("json", {}).get("n") == 42, detail=str(res.get("json")))

    # ---- download_url captures a browser download and writes bytes to disk ----
    await page.goto("about:blank", wait_until="load")
    csv = "data:text/csv,name%2Cval%0Aalpha%2C1%0Abeta%2C2%0A"   # name,val\nalpha,1\nbeta,2
    dl = await browsermod.download_url(page, csv, TMP, filename="ba_test_report.csv")
    ok = os.path.exists(dl["path"]) and dl["bytes"] > 0
    body = open(dl["path"]).read() if os.path.exists(dl["path"]) else ""
    await case(t, "download_url wrote the file to disk", ok, detail=str(dl))
    await case(t, "downloaded file has the exact content", "alpha,1" in body and "beta,2" in body, detail=body[:60])


if __name__ == "__main__":
    run(test, load_fixture=False)
