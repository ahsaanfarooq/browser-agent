"""#13: cookie + localStorage export/import to seed a login across profiles."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import run, case
import browser as browsermod

TMP = "/root/tmp/claude-0/-/003c2c5a-8c7f-4a43-8bdd-29f4e329d0e7/scratchpad/ba_session.json"


async def test(page, t):
    ctx = page.context

    state = await browsermod.export_session(ctx)
    await case(t, "#13 export returns storage_state shape",
               isinstance(state.get("cookies"), list) and isinstance(state.get("origins"), list),
               detail=str(list(state.keys())))

    # cookie round-trip (the core login-seeding use case)
    seed = {"cookies": [{"name": "ba_seed", "value": "abc123", "domain": "example.org",
                         "path": "/", "httpOnly": False, "secure": False}], "origins": []}
    imp = await browsermod.import_session(ctx, seed)
    await case(t, "#13 import reports cookies added", imp.get("cookies") == 1, detail=str(imp))
    got = await ctx.cookies("http://example.org/")
    await case(t, "#13 imported cookie present in context",
               any(c["name"] == "ba_seed" and c["value"] == "abc123" for c in got), detail=str(got))

    # export -> file -> import from file
    await browsermod.export_session(ctx, path=TMP)
    imp2 = await browsermod.import_session(ctx, TMP)
    await case(t, "#13 export/import via file round-trips", os.path.exists(TMP) and imp2.get("cookies") >= 1)

    # localStorage apply for the current origin
    await page.evaluate("() => localStorage.clear()")
    await browsermod.apply_local_storage(page, [{"name": "bk", "value": "bv"}])
    val = await page.evaluate("() => localStorage.getItem('bk')")
    await case(t, "#13 localStorage apply works", val == "bv", detail=str(val))


if __name__ == "__main__":
    run(test)
