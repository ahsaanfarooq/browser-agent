"""#39 backlog triage follow-up: the browser_do 'navigate' op must surface download_started/note
from goto_with_retry (browser.py) rather than swallowing or dropping them. Uses server_harness's
real _do_step, with browsermod.goto_with_retry monkeypatched to simulate the download-intercept
case deterministically (no real Google Drive link needed)."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from server_harness import run_server, case


async def test(srv, page, t):
    import browser as browsermod
    orig = browsermod.goto_with_retry

    async def fake_goto_with_retry(page, url, wait_until="domcontentloaded", **kw):
        return {"ok": True, "url": page.url, "attempts": 1, "timed_out": False,
                "download_started": True,
                "note": "this URL triggered a download instead of loading a page — "
                        "check browser_list_downloads"}

    browsermod.goto_with_retry = fake_goto_with_retry
    try:
        res = await srv._do_step(page, {"op": "navigate", "url": "https://example.com/file.pdf"})
    finally:
        browsermod.goto_with_retry = orig

    await case(t, "#39 navigate op surfaces download_started", res.get("download_started") is True,
               detail=str(res))
    await case(t, "#39 navigate op surfaces the actionable note",
               "browser_list_downloads" in res.get("note", ""), detail=str(res))
    await case(t, "#39 navigate op still reports ok=True (soft success)", res.get("ok") is True,
               detail=str(res))


if __name__ == "__main__":
    run_server(test)
