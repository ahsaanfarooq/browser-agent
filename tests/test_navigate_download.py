"""#39 backlog triage (2026-07-13): navigate|Error was the single largest friction category on the
box (44 hits, knowledge/friction.json) — every hit was Playwright's 'Page.goto: Download is
starting' when a URL turned out to be a direct-download link (e.g. a Google Drive export=download
link) instead of a page. goto_with_retry used to let this propagate as a hard exception; it's now
treated as soft success (the download DID start) with download_started=True, mirroring how a
load-timeout is already treated as soft success rather than failure."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import run, case
import browser as browsermod


async def test(page, t):
    async def download_intercept(url, wait_until, timeout):
        raise RuntimeError("Page.goto: Download is starting\nCall log:\n  - navigating to "
                            f'"{url}", waiting until "{wait_until}"\n')

    res = await browsermod.goto_with_retry(page, "https://drive.google.com/uc?export=download&id=x",
                                           _navigate=download_intercept, _sleep=lambda s: None)
    await case(t, "#39 download-triggering navigate is soft success, not a raised exception",
               res.get("ok") is True, detail=str(res))
    await case(t, "#39 result flags download_started", res.get("download_started") is True, detail=str(res))
    await case(t, "#39 result carries an actionable note", "browser_list_downloads" in res.get("note", ""),
               detail=str(res))
    await case(t, "#39 does not retry a download-start (only 1 attempt)", res.get("attempts") == 1,
               detail=str(res))

    # A genuinely different error message must NOT be misclassified as a download.
    async def real_dns_fail(url, wait_until, timeout):
        raise RuntimeError("net::ERR_NAME_NOT_RESOLVED at " + url)
    raised = False
    try:
        await browsermod.goto_with_retry(page, "http://nonexistent.invalid",
                                         _navigate=real_dns_fail, _sleep=lambda s: None)
    except Exception:
        raised = True
    await case(t, "#39 an unrelated permanent error still raises normally", raised)


if __name__ == "__main__":
    run(test)
