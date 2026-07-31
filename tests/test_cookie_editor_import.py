"""#39 gap 1 (2026-07-13, peer-agent audit): browser_import_session only accepted its own
export_session format, forcing a hand-rolled conversion script every time a user handed off a
logged-in session via the cookie-editor browser extension's raw JSON-array export. import_session
now auto-detects a bare cookie-editor export and converts it (browser.py: _looks_like_cookie_editor_
export, _cookie_editor_to_playwright). Exercises the real conversion + the real context.add_cookies
call over CDP, connected to the live shared Chrome (own tab, never touches other tabs)."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from harness import run, case

RAW_COOKIE_EDITOR_EXPORT = [
    {
        "domain": ".example.com", "expirationDate": 2000000000.5, "httpOnly": True,
        "name": "session_id", "path": "/", "sameSite": "lax", "secure": True,
        "session": False, "value": "abc123", "storeId": "0",
    },
    {
        "domain": "example.com", "hostOnly": True, "httpOnly": False,
        "name": "csrf", "path": "/app", "sameSite": "no_restriction", "secure": True,
        "session": True, "value": "tok", "storeId": "0",
    },
    {
        "domain": "example.com", "httpOnly": False,
        "name": "pref", "path": "/", "sameSite": "unspecified", "secure": False,
        "session": False, "value": "dark", "storeId": "0",
        # no expirationDate key at all — some exports omit it for odd cookies
    },
]


async def test(page, t):
    import browser

    await case(t, "#39 cookie-editor export is detected (bare list, name+value)",
               browser._looks_like_cookie_editor_export(RAW_COOKIE_EDITOR_EXPORT) is True)
    await case(t, "#39 our own storage_state shape is NOT misdetected",
               browser._looks_like_cookie_editor_export({"cookies": [], "origins": []}) is False)
    await case(t, "#39 empty list is not misdetected as anything special (still a valid empty export)",
               browser._looks_like_cookie_editor_export([]) is True)

    converted = browser._cookie_editor_to_playwright(RAW_COOKIE_EDITOR_EXPORT)
    await case(t, "#39 converts all 3 cookies", len(converted) == 3, detail=str(converted))

    c0 = converted[0]
    await case(t, "#39 persistent cookie keeps expirationDate as expires",
               c0["expires"] == 2000000000.5, detail=str(c0))
    await case(t, "#39 sameSite 'lax' -> 'Lax'", c0["sameSite"] == "Lax", detail=str(c0))
    await case(t, "#39 httpOnly/secure booleans preserved",
               c0["httpOnly"] is True and c0["secure"] is True, detail=str(c0))

    c1 = converted[1]
    await case(t, "#39 session cookie gets expires=-1 regardless of expirationDate",
               c1["expires"] == -1, detail=str(c1))
    await case(t, "#39 sameSite 'no_restriction' -> 'None'", c1["sameSite"] == "None", detail=str(c1))
    await case(t, "#39 path preserved", c1["path"] == "/app", detail=str(c1))

    c2 = converted[2]
    await case(t, "#39 sameSite 'unspecified' -> 'Lax' (Chrome's own default)",
               c2["sameSite"] == "Lax", detail=str(c2))
    await case(t, "#39 cookie with no expirationDate/session key has no 'expires' key",
               "expires" not in c2, detail=str(c2))

    # End-to-end: import_session auto-detects the raw list and actually seeds the real
    # browser context via a real context.add_cookies() call.
    result = await browser.import_session(page.context, RAW_COOKIE_EDITOR_EXPORT)
    await case(t, "#39 import_session auto-converts and reports 3 cookies imported",
               result["cookies"] == 3, detail=str(result))
    all_cookies = await page.context.cookies()
    names = {c["name"] for c in all_cookies if c["domain"] in ("example.com", ".example.com")}
    await case(t, "#39 cookies actually landed in the real browser context",
               {"session_id", "csrf", "pref"} <= names, detail=str(all_cookies))


if __name__ == "__main__":
    run(test)
