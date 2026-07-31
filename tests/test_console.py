"""#6: console + page-error + failed-request capture into a bounded buffer."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import run, case
import browser as browsermod


async def test(page, t):
    buf = []
    browsermod.attach_console(page, buf)

    # idempotent: a second attach must NOT double-register handlers
    browsermod.attach_console(page, buf)

    await page.evaluate("() => console.error('boom-xyz')")
    await page.wait_for_timeout(150)
    await case(t, "#6 console.error captured",
               any("boom-xyz" in e["text"] for e in buf), detail=str(buf))

    # each console line is captured once (proves no double-registration)
    hits = [e for e in buf if "boom-xyz" in e["text"]]
    await case(t, "#6 attach is idempotent (single capture)", len(hits) == 1, detail=str(buf))

    await page.evaluate("() => { setTimeout(() => { throw new Error('kaboom-xyz'); }, 0); }")
    await page.wait_for_timeout(200)
    await case(t, "#6 uncaught pageerror captured",
               any("kaboom-xyz" in e["text"] for e in buf), detail=str(buf))

    # a failed subresource request is captured
    await page.evaluate("() => fetch('http://127.0.0.1:1/nope').catch(() => {})")
    await page.wait_for_timeout(300)
    await case(t, "#6 failed request captured",
               any(e["type"] == "requestfailed" for e in buf), detail=str(buf))


if __name__ == "__main__":
    run(test)
