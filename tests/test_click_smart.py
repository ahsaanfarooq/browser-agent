"""2B: click_smart — robust click-by-accessible-name + trusted gesture + overlay-neutralize.
Closes the long-standing 'click_text brittle on nested-span buttons / SPA-anchor flows' backlog:
verifies click_smart finds a button whose label is only on a nested <span> AND fires it through a
full-page click-eating overlay (pointer-events:auto z-index:9999)."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from server_harness import run_server, case


async def test(srv, page, t):
    # inject a full-page click-eating overlay at runtime (kept out of the static fixture so it can't
    # interfere with other suites sharing the page)
    await page.evaluate("""() => {
        const o = document.createElement('div');
        o.id = 'smartoverlay';
        o.style.cssText = 'position:fixed;inset:0;z-index:99999;pointer-events:auto;background:transparent';
        document.body.appendChild(o);
    }""")
    # a plain click_text on the nested-span button is unreliable (label is on the span, and the
    # overlay eats the click). click_smart should still succeed (neutralizes the overlay + trusted xy).
    r = await srv.browser_do([{"op": "click_smart", "name": "Go Now", "expect": "clicked"}])
    res = (r.get("results") or [{}])[0]
    await case(t, "click_smart returns ok", res.get("ok") is True, detail=str(r)[:300])

    fired = await page.evaluate("() => document.getElementById('smartresult').textContent")
    await case(t, "click_smart actually fired the button through the overlay", fired == "clicked",
               detail=f"smartresult={fired!r}")


if __name__ == "__main__":
    run_server(test)
