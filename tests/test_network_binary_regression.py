"""#39 CRITICAL regression (2026-07-13, caught live on login.sendpulse.com): attach_network's
on_request handler used to read req.post_data — Playwright's OWN property, which does
base64.b64decode(...).decode() with NO errors= handling (strict utf-8). A binary POST body (file
upload, protobuf, any non-text payload) makes it raise UnicodeDecodeError SYNCHRONOUSLY from inside
Playwright's shared CDP message-dispatch loop. Worse: Playwright's own rewrite_error() then does
type(error)(message) to rewrap it, and UnicodeDecodeError's constructor needs exactly 5 positional
args (encoding, object, start, end, reason) — so the rewrap ITSELF raises a second, unrelated
'TypeError: function takes exactly 5 arguments (1 given)' that masks the real error. Because this
runs in the shared connection's dispatch loop rather than inside any one tool's coroutine, it was
observed corrupting whatever UNRELATED tool call happened to be in flight at that moment
(browser_click_text/browser_screenshot/browser_elements in the field report) — reproduced here
byte-for-byte (same traceback shape) against the OLD unsafe code before writing the fix.

Fix: use post_data_buffer (raw bytes, no decode) and do our OWN decode with errors='replace' (same
pattern the response-body path already used) — see browser._safe_post_data. AND, independent of
this specific root cause per the report's explicit ask: every attach_network handler body is now
wrapped in a blanket try/except that logs-and-drops rather than re-raising, so a capture-layer bug
can never again take down an unrelated in-flight tool call, whatever the next one turns out to be."""
import sys, os, asyncio
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import run, case
import browser as browsermod

INVALID_UTF8 = b"\xff\xfe\x00invalid utf8 \xc3\x28"


async def test(page, t):
    # ---- unit: _safe_post_data never raises, regardless of what post_data_buffer does ----
    class FakeReqBinary:
        post_data_buffer = INVALID_UTF8
    result = browsermod._safe_post_data(FakeReqBinary())
    await case(t, "_safe_post_data handles invalid utf-8 without raising", isinstance(result, str), detail=repr(result))

    class FakeReqNone:
        post_data_buffer = None
    await case(t, "_safe_post_data returns None for no post data",
               browsermod._safe_post_data(FakeReqNone()) is None)

    class FakeReqRaises:
        @property
        def post_data_buffer(self):
            raise RuntimeError("simulated property failure")
    await case(t, "_safe_post_data swallows a property-access failure",
               browsermod._safe_post_data(FakeReqRaises()) is None)

    # ---- reproduce the EXACT original crash against the OLD unsafe code path, to prove this
    #      really is the bug (not just a plausible-sounding guess) ----
    def on_request_unsafe(req):
        _ = req.post_data   # the ORIGINAL (pre-fix) line — no try/except

    page.on("request", on_request_unsafe)
    await page.goto("about:blank", wait_until="load")
    corrupted = False
    try:
        await page.evaluate(
            """() => fetch('https://httpbin.org/post', {method: 'POST',
                body: new Uint8Array([0xff, 0xfe, 0x00, 0x80, 0x81])}).catch(() => {})""")
        await page.wait_for_timeout(500)
        await page.evaluate("() => document.title")   # an UNRELATED call right after
    except Exception as e:
        corrupted = "5 arguments" in str(e) or "TypeError" in type(e).__name__
    await case(t, "UNPATCHED post_data access DOES corrupt an unrelated call (confirms root cause)",
               corrupted, detail="did not reproduce — root cause may differ" if not corrupted else "reproduced")
    page.remove_listener("request", on_request_unsafe)

    # ---- the real fix: attach_network + a binary-body POST must NOT corrupt concurrent activity ----
    # NOTE (2026-07-13): page2's cleanup MUST be try/finally. This test hits real httpbin.org, which
    # has been intermittently flaky (503s) this session — an exception from fire_binary_requests()
    # used to skip the unconditional page2.close() at the bottom entirely, leaking an orphaned
    # about:blank tab (page2 never does a real .goto() past the initial about:blank, so it has no
    # owner mark, no name, no opener, no history — found live on the shared malikahsaan634 profile
    # while dogfooding the MCP, traced back to exactly this test).
    page2 = await page.context.new_page()
    try:
        buf = []
        browsermod.attach_network(page2, buf)
        await page2.goto("about:blank", wait_until="load")

        async def concurrent_action():
            results = []
            for _ in range(15):
                try:
                    r = await page2.evaluate("() => document.title")
                    results.append(("ok", r))
                except Exception as e:
                    results.append(("FAIL", f"{type(e).__name__}: {e}"))
                await asyncio.sleep(0.03)
            return results

        async def fire_binary_requests():
            for i in range(5):
                await page2.evaluate(
                    """(i) => fetch('https://httpbin.org/post', {method: 'POST',
                        body: new Uint8Array([0xff, 0xfe, i, 0x80])}).catch(() => {})""", i)
                await asyncio.sleep(0.08)
            return "fired"

        results, fired = await asyncio.gather(concurrent_action(), fire_binary_requests())
        fails = [r for r in results if r[0] == "FAIL"]
        await case(t, "concurrent unrelated evaluate() calls all succeed while binary POSTs are captured",
                   len(fails) == 0, detail=str(fails))

        post_entries = [e for e in buf if e["url"] == "https://httpbin.org/post"]
        await case(t, "binary-body POSTs are still captured (not silently dropped, entry preserved)",
                   len(post_entries) == 5, detail=str(len(post_entries)))
        if post_entries:
            await case(t, "captured request_body used replacement chars instead of raising",
                       isinstance(post_entries[0].get("request_body"), str), detail=str(post_entries[0]))
    finally:
        try:
            await page2.close()
        except Exception:
            pass


if __name__ == "__main__":
    run(test, load_fixture=False)
