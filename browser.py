"""Browser session manager: detached Xvfb+Chrome (survives MCP restarts) + Playwright over CDP.

Design notes:
- Chrome is launched with start_new_session=True (setsid) so it lives outside the MCP
  process group and persists across reconnects.
- ensure() is idempotent: reuses a live page, reattaches to a live Chrome via CDP, or
  cold-starts Xvfb+Chrome. Proxy is fail-closed: if the residential tunnel is down we
  REFUSE to launch (never leak the bare VPS IP).
- capture_error() dumps url/title/screenshot/HTML on any failure for fast debugging.
"""
import os, time, asyncio, logging, subprocess, urllib.request, random, socket, signal, json, fcntl, resource, uuid
from playwright.async_api import async_playwright
import config, proxy

log = logging.getLogger("ba.browser")

# window.__ba page helper (ref-stamped snapshot/scan, shadow-piercing, generation-guarded). Loaded
# once at import; added as an init script so every navigation has it, and injected on-demand by
# ensure_helpers() for pages that were already loaded before the init script existed.
with open(os.path.join(config.BASE, "ba_helpers.js")) as _f:
    BA_HELPERS_SRC = _f.read()

# Parse the helper version (BA_V) from the source so ensure_helpers can detect a Chrome running
# STALE helpers (cached via add_init_script before a code update) and re-inject the new code.
import re as _re
_m = _re.search(r"var BA_V\s*=\s*(\d+)", BA_HELPERS_SRC)
BA_HELPERS_VERSION = int(_m.group(1)) if _m else 0


async def ensure_helpers(page):
    """Guarantee the CURRENT window.__ba matches the on-disk helper version (init scripts only apply
    to future navigations, and a long-running Chrome may hold an OLD cached helper). Re-injects the
    source when absent or version-mismatched; the IIFE's version guard makes a re-inject a no-op
    when already current."""
    ver = await page.evaluate("() => (window.__ba && window.__ba.v) || 0")
    if ver != BA_HELPERS_VERSION:
        await page.evaluate(f"() => {{ {BA_HELPERS_SRC} }}")


# Transient network errors worth a retry (usually a residential-proxy blip), vs. permanent ones
# (bad host, blocked) where retrying just wastes time.
_TRANSIENT_NET = (
    "ERR_TIMED_OUT", "ERR_CONNECTION_RESET", "ERR_CONNECTION_CLOSED", "ERR_CONNECTION_REFUSED",
    "ERR_CONNECTION_ABORTED", "ERR_EMPTY_RESPONSE", "ERR_TUNNEL_CONNECTION_FAILED",
    "ERR_PROXY_CONNECTION_FAILED", "ERR_SOCKS_CONNECTION_FAILED", "ERR_NETWORK_CHANGED",
    "ERR_NETWORK_IO_SUSPENDED",
)


def _is_transient_net_error(msg):
    """True if `msg` looks like a retryable network/proxy blip (not a permanent failure)."""
    return any(code in (msg or "") for code in _TRANSIENT_NET)


async def goto_with_retry(page, url, wait_until="domcontentloaded", timeout=45000, retries=2,
                          _navigate=None, _sleep=None):
    """Navigate with bounded retry+backoff on TRANSIENT net::ERR_* (residential-proxy hiccups).
    A Playwright load-timeout is treated as soft success (SPA that kept the socket busy). A URL
    that's actually a direct-download link (e.g. a Google Drive export=download link) makes
    Playwright abort the navigation with 'Download is starting' — that's ALSO soft success (the
    download did start; there's just no page to land on), not a failure, so it's returned with
    download_started=True instead of raising. (2026-07-13, peer-agent-audit backlog triage: this
    was the single largest friction category on the box — 44 navigate|Error hits — because every
    hit here raised a hard error the caller had to work around by hand.) A permanent error (e.g.
    NAME_NOT_RESOLVED) raises immediately — no point retrying. `_navigate` and `_sleep` are
    injectable for tests. Returns {ok, url, attempts, timed_out, download_started?}."""
    import asyncio as _asyncio
    from playwright.async_api import TimeoutError as PWTimeout
    nav = _navigate or (lambda u, w, tmo: page.goto(u, wait_until=w, timeout=tmo))
    sleep = _sleep or _asyncio.sleep
    attempt = 0
    while True:
        attempt += 1
        try:
            await nav(url, wait_until, timeout)
            return {"ok": True, "url": page.url, "attempts": attempt, "timed_out": False}
        except PWTimeout:
            return {"ok": True, "url": page.url, "attempts": attempt, "timed_out": True}
        except Exception as e:
            msg = str(e)
            if "Download is starting" in msg:
                return {"ok": True, "url": page.url, "attempts": attempt, "timed_out": False,
                        "download_started": True,
                        "note": "this URL triggered a download instead of loading a page — "
                                "check browser_list_downloads"}
            if attempt <= retries and _is_transient_net_error(msg):
                await sleep(0.8 * attempt)          # linear backoff: 0.8s, 1.6s, ...
                log.warning("goto_with_retry: transient net error (%s); retry %d/%d", e, attempt, retries)
                continue
            raise


def _plan_switch(target_cdp_up, warm):
    """Decide how to switch to a profile. warm=True keeps other profiles' Chrome ALIVE: if the
    target's Chrome is already running we just 'reconnect' (fast, no cold-start); else 'coldstart'
    it. warm=False forces the old 'kill_coldstart' path (needed to make Chrome re-read the proxy)."""
    if not warm:
        return "kill_coldstart"
    return "reconnect" if target_cdp_up else "coldstart"


# Cap on retained error dumps (screenshot+HTML per failure) so logs/errors doesn't grow unbounded.
ERROR_DUMP_KEEP = int(os.environ.get("BA_ERROR_DUMP_KEEP", "100"))

# Substrings marking an EXPECTED/retryable failure — a caller polling or probing, not a bug.
# capture_error skips the screenshot+HTML disk dump for these (context dict still returned).
_QUIET_ERROR_MARKERS = (
    "timeout", "timed out", "no element", "no visible element", "not found",
    "no node found", "waiting for selector", "waiting for locator",
    "element is not attached", "target closed", "no text",
)


def _is_quiet_error(err):
    """True if `err` is an expected/retryable failure not worth a disk dump. Errs toward NOISY
    (returns False) when unsure — a real bug always gets its dump; we only silence the obvious
    poll/probe misses."""
    if err is None:
        return False
    name = type(err).__name__.lower()
    if "timeout" in name:               # Playwright TimeoutError, asyncio.TimeoutError
        return True
    msg = str(err).lower()
    return any(m in msg for m in _QUIET_ERROR_MARKERS)


def collect_downloads(dirs, limit=10):
    """List downloaded files across several folders, newest-first, deduped, skipping .crdownload
    partials and subdirectories. Covers BOTH the agent's Playwright-routed folder AND Chrome's own
    default dir (e.g. /root/Downloads), where a file downloaded BY HAND in the live noVNC view lands
    — otherwise a manually-grabbed file is invisible to the agent. Returns [{path, bytes, mtime}]."""
    seen, out = set(), []
    for d in dirs:
        if not d or not os.path.isdir(d):
            continue
        for f in os.listdir(d):
            p = os.path.join(d, f)
            if p in seen or f.endswith(".crdownload") or not os.path.isfile(p):
                continue
            try:
                out.append({"path": p, "bytes": os.path.getsize(p), "mtime": int(os.path.getmtime(p))})
                seen.add(p)
            except OSError:
                continue
    out.sort(key=lambda e: e["mtime"], reverse=True)
    return out[:max(1, limit)]


def prune_error_dumps(err_dir, keep=100):
    """Keep only the newest `keep` error-dump PAIRS in err_dir, deleting older .png/.html. Groups by
    the shared basename (the `<ts>_<tag>` stem) so a screenshot and its HTML are kept/dropped together.
    Returns the number of pairs kept. Best-effort; never raises."""
    try:
        stems = {}
        for f in os.listdir(err_dir):
            if f.endswith(".png") or f.endswith(".html"):
                stem = f.rsplit(".", 1)[0]
                p = os.path.join(err_dir, f)
                stems.setdefault(stem, []).append(p)
                stems[stem + "\0mtime"] = max(stems.get(stem + "\0mtime", 0), os.path.getmtime(p))
        pairs = [(s, stems[s + "\0mtime"]) for s in stems if not s.endswith("\0mtime")]
        pairs.sort(key=lambda x: x[1], reverse=True)   # newest first
        for stem, _mt in pairs[keep:]:
            for p in stems[stem]:
                try: os.remove(p)
                except Exception: pass
        return min(len(pairs), keep)
    except Exception:
        return 0


# ---------- out-of-page HTTP via the browser context (bypasses page CSP, carries session cookies) ----------
# page.evaluate(fetch(...)) is subject to the PAGE's Content-Security-Policy — many sites (Google
# Sheets, banking, strict SPAs) block cross-origin/XHR fetch, so an in-page fetch dies with
# "Failed to fetch". page.request runs OUTSIDE the page (a real HTTP client sharing the context's
# cookies), so it ignores page CSP AND stays logged in. This is the right tool for reading an API /
# gviz endpoint / JSON the page won't let you fetch, and for pulling a file the site would only
# stream as a browser download.

async def ctx_fetch(page, url, timeout=30000):
    """GET a URL in a THROWAWAY browser tab and return its response body — the fix for
    'page.evaluate(fetch(...)) fails with Failed to fetch' when the current page's CSP blocks
    fetch/XHR (Google Sheets, strict SPAs, banking). A fresh top-level navigation isn't bound by
    the opener page's CSP and uses the real browser network + logged-in session/cookies. Returns
    {status, ok, url, content_type, chars, body(<=200k), json?}. GET-only (for reading APIs / a
    gviz endpoint / JSON). If the URL only streams as a file download, use download_url instead.
    (NB: page.request/APIRequestContext is NOT used — on a CDP-attached Chrome it exits via a
    different network path than the browser's proxy.)"""
    from playwright.async_api import TimeoutError as PWTimeout
    p2 = await page.context.new_page()
    try:
        try:
            resp = await p2.goto(url, wait_until="domcontentloaded", timeout=timeout)
        except Exception as e:
            if "Download is starting" in str(e):
                raise RuntimeError("URL triggers a file download, not a readable response — "
                                   "use browser_download for this URL")
            raise
        if resp is not None:
            body = await resp.text()
            status, ok, ct = resp.status, resp.ok, (resp.headers or {}).get("content-type", "")
        else:
            # some navigations (e.g. data: URLs) produce no Response object — read the rendered body
            body = await p2.evaluate(
                "() => document.documentElement.innerText || document.documentElement.textContent || ''")
            status, ok, ct = 200, True, ""
        out = {"status": status, "ok": ok, "url": p2.url,
               "content_type": ct, "chars": len(body), "body": body[:200000]}
        s = body.strip()
        if "json" in ct.lower() or (s[:1] in "{[" and s[-1:] in "}]"):
            try:
                out["json"] = json.loads(s)
            except Exception:
                pass
        return out
    finally:
        try:
            await p2.close()
        except Exception:
            pass


def _download_name(resp, url):
    """Pick a filename: Content-Disposition filename, else the URL's last path segment, else a
    timestamped name with an extension guessed from the content-type."""
    import re as _re, urllib.parse as _up
    cd = (resp.headers or {}).get("content-disposition", "")
    m = _re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)"?', cd, _re.I)
    if m:
        return os.path.basename(_up.unquote(m.group(1).strip()))
    base = os.path.basename(_up.urlparse(url).path)
    if base and "." in base:
        return base
    ct = (resp.headers or {}).get("content-type", "").split(";")[0].strip().lower()
    ext = {"text/csv": "csv", "application/pdf": "pdf", "application/json": "json",
           "image/png": "png", "image/jpeg": "jpg", "application/zip": "zip",
           "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
           "text/plain": "txt", "text/html": "html"}.get(ct, "bin")
    return f"{base or 'download'}_{time.strftime('%Y%m%d_%H%M%S')}.{ext}"


async def download_url(page, url, out_dir, filename=None, timeout=60000):
    """Download a URL to `out_dir` and return its local path — the reliable primitive for
    'navigating to an export URL just triggers a browser download I can't retrieve' (the
    "Download is starting" error). Uses Playwright's DOWNLOAD CAPTURE (an in-page anchor click +
    expect_download), so it works exactly where a plain navigate fails, through the browser's
    network + logged-in session. Returns {path, bytes, filename}."""
    os.makedirs(out_dir, exist_ok=True)
    async with page.expect_download(timeout=timeout) as di:
        await page.evaluate(
            """(u) => { const a = document.createElement('a'); a.href = u; a.download = '';
                        document.body.appendChild(a); a.click(); a.remove(); }""", url)
    dl = await di.value
    name = filename or dl.suggested_filename or os.path.basename(url.split("?")[0]) or "download.bin"
    path = os.path.join(out_dir, name)
    await dl.save_as(path)
    return {"path": path, "bytes": os.path.getsize(path), "filename": name}


async def http_request(context, method, url, body=None, json_body=None, headers=None, timeout=30000):
    """Fire a genuine OUT-OF-BAND HTTP request (any method, with a body) carrying the SAME cookies
    as `context`'s live browser session and routed through the SAME residential proxy Chrome uses —
    unlike ctx_fetch (a throwaway-tab navigation, GET-only), this doesn't touch page JS/CSP at all,
    so POST/PUT/PATCH/DELETE with a body become one clean round-trip instead of a UI click-through.
    (2026-07-13, peer-agent audit follow-up.) Runtime dependency: httpx WITH the socks extra
    (`pip install 'httpx[socks]'`, pulls in socksio) — plain httpx can't speak our authenticated
    SOCKS5 proxy. Confirmed BOTH failure modes empirically before landing this: (1) Playwright's
    own context.request/APIRequestContext does NOT inherit a CDP-attached Chrome's --proxy-server
    flag — it went out some other, unrelated network path entirely (a live check against
    api.ipify.org returned a completely different, uninvolved site's TLS certificate); (2)
    Playwright's request.new_context(proxy=...) DOES accept an explicit proxy dict, but its SOCKS5
    client doesn't support proxy authentication ('no accepted authentication type') and our proxy
    requires it. httpx[socks] was verified end-to-end against the real proxy: correct egress IP,
    cookie round-trip, and a JSON POST all confirmed working. Returns {status, ok, url, headers,
    body(<=200k), truncated, json?}."""
    import httpx
    cookies = await context.cookies()
    jar = httpx.Cookies()
    for c in cookies:
        jar.set(c["name"], c["value"], domain=c.get("domain") or None, path=c.get("path") or "/")
    proxy_url = None
    if config.PROXY_HOST:
        auth = f"{config.PROXY_USER}:{config.PROXY_PASS}@" if config.PROXY_USER else ""
        proxy_url = f"socks5://{auth}{config.PROXY_HOST}:{config.PROXY_PORT}"
    kwargs = {}
    if json_body is not None:
        kwargs["json"] = json_body
    elif body is not None:
        kwargs["content"] = body
    async with httpx.AsyncClient(proxy=proxy_url, cookies=jar, timeout=timeout / 1000,
                                 follow_redirects=True) as client:
        resp = await client.request(method.upper(), url, headers=headers or None, **kwargs)
    text = resp.text
    out = {"status": resp.status_code, "ok": resp.is_success, "url": str(resp.url),
           "headers": dict(resp.headers), "body": text[:200000], "truncated": len(text) > 200000}
    ct = resp.headers.get("content-type", "")
    s = text.strip()
    if "json" in ct.lower() or (s[:1] in "{[" and s[-1:] in "}]"):
        try:
            out["json"] = resp.json()
        except Exception:
            pass
    return out


async def export_session(context, path=None):
    """Export the browser session (cookies + per-origin localStorage) as Playwright's storage_state
    dict. Optionally write it to `path` as JSON. Lets you snapshot a logged-in session and seed it
    into another profile via import_session — no repeat hand-login."""
    import json as _json
    state = await context.storage_state()
    if path:
        with open(path, "w") as f:
            _json.dump(state, f)
    return state


_COOKIE_EDITOR_SAME_SITE = {
    "no_restriction": "None",
    "lax": "Lax",
    "strict": "Strict",
    "unspecified": "Lax",   # Chrome's own default when the attribute is unset
}


def _looks_like_cookie_editor_export(data):
    """True if `data` is a bare LIST of cookie-editor-extension-shaped objects rather than a
    Playwright storage_state dict ({"cookies":[...], "origins":[...]}) — the raw export a user
    hands you directly from the cookie-editor browser extension, as opposed to one this MCP
    itself produced via export_session. (2026-07-13, peer-agent audit: this used to force a
    hand-rolled conversion script every time a user handed off a session this way.)"""
    return isinstance(data, list) and (not data or ("name" in data[0] and "value" in data[0]))


def _cookie_editor_to_playwright(raw_cookies):
    """Convert a raw cookie-editor export into Playwright's storage_state cookie shape.
    cookie-editor uses Chrome's own internal field names/values (expirationDate as a float unix
    timestamp, sameSite as lowercase no_restriction/lax/strict/unspecified) which don't match
    what context.add_cookies() expects (expires as -1|unix-seconds, sameSite as Strict/Lax/None)."""
    out = []
    for c in raw_cookies:
        cookie = {
            "name": c["name"],
            "value": c["value"],
            "domain": c.get("domain", ""),
            "path": c.get("path", "/"),
            "httpOnly": bool(c.get("httpOnly", False)),
            "secure": bool(c.get("secure", False)),
            "sameSite": _COOKIE_EDITOR_SAME_SITE.get((c.get("sameSite") or "").lower(), "Lax"),
        }
        if c.get("session"):
            cookie["expires"] = -1
        elif "expirationDate" in c:
            cookie["expires"] = c["expirationDate"]
        out.append(cookie)
    return out


async def import_session(context, state_or_path, page=None):
    """Seed cookies (and, if `page` is given, localStorage for the page's CURRENT origin) from a
    storage_state dict/file produced by export_session, OR a raw cookie-editor extension export
    (a bare JSON array — auto-detected and converted). add_cookies covers the common cookie-based
    login; localStorage for other origins is returned under `origins` for the caller to apply
    after navigating there. Returns {cookies, origins}."""
    import json as _json
    state = state_or_path
    if isinstance(state_or_path, str):
        with open(state_or_path) as f:
            state = _json.load(f)
    if _looks_like_cookie_editor_export(state):
        state = {"cookies": _cookie_editor_to_playwright(state), "origins": []}
    cookies = state.get("cookies", []) or []
    if cookies:
        await context.add_cookies(cookies)
    origins = state.get("origins", []) or []
    if page is not None and origins:
        cur = await page.evaluate("() => location.origin")
        for o in origins:
            if o.get("origin") == cur:
                await apply_local_storage(page, o.get("localStorage", []))
    return {"cookies": len(cookies), "origins": [o.get("origin") for o in origins]}


async def apply_local_storage(page, items):
    """Set localStorage key/value pairs (list of {name, value}) on the page's current origin."""
    await page.evaluate("(items) => { for (const it of items) localStorage.setItem(it.name, it.value); }",
                        items)


def attach_console(page, buffer, cap=300):
    """Wire console / uncaught-error / failed-request listeners on `page` into `buffer` (a plain
    list, bounded to `cap` newest entries). Idempotent per page — a marker attribute stops double
    registration if called again for the same page. Essential for debugging our own web apps:
    surfaces JS errors and dead subresource requests instead of guessing from a blank screen."""
    if getattr(page, "_ba_console_attached", False):
        return
    def push(entry):
        buffer.append(entry)
        if len(buffer) > cap:
            del buffer[:len(buffer) - cap]
    page.on("console", lambda m: push({"type": m.type, "text": m.text}))
    page.on("pageerror", lambda e: push({"type": "pageerror", "text": str(e)}))
    page.on("requestfailed", lambda r: push(
        {"type": "requestfailed", "text": f"{r.method} {r.url} — {(r.failure or 'failed')}"}))
    try:
        page._ba_console_attached = True
    except Exception:
        pass


_NETWORK_PENDING_CAP = 500   # safety bound on in-flight requests never seeing finish/fail


def _safe_post_data(req, cap=200000):
    """req.post_data (Playwright's OWN property) does base64.b64decode(...).decode() with NO
    errors= handling — a STRICT utf-8 decode with no way to override it from the caller side. A
    binary POST body (file upload, protobuf, any non-text payload — common on real sites) makes it
    raise UnicodeDecodeError SYNCHRONOUSLY from inside Playwright's own event-dispatch code, which
    is far worse than an ordinary exception: Playwright's rewrite_error() then does
    type(error)(message) to rewrap it, and UnicodeDecodeError's constructor needs exactly 5
    positional args (encoding, object, start, end, reason), not 1 — so the rewrap itself raises a
    SECOND, unrelated-looking TypeError ('function takes exactly 5 arguments (1 given)') that masks
    the real error and — because this happens inside the shared CDP connection's message-dispatch,
    not inside any tool's own coroutine — was observed corrupting whatever UNRELATED tool call
    happened to be in flight at that moment (browser_click_text/browser_screenshot/browser_elements
    in the reported case), not just callers of browser_network. (2026-07-13 CRITICAL regression,
    caught live on login.sendpulse.com.) Fixed by using post_data_buffer (raw bytes, no decode) and
    doing our OWN decode with errors='replace', same as the response-body path already did."""
    try:
        buf = req.post_data_buffer
    except Exception:
        return None
    if buf is None:
        return None
    return buf.decode("utf-8", errors="replace")[:cap]


_DOCUMENT_BODY_CAP = 2000   # full-page HTML is never the point of a "what did this page call" tool


def attach_network(page, buffer, cap=200, body_cap=200000):
    """Wire NATIVE CDP-level page.on('request'/'requestfinished'/'requestfailed') listeners on
    `page` into `buffer` (bounded to `cap` newest paired request+response entries). Unlike patching
    window.fetch/XMLHttpRequest via browser_eval, this can't be raced (capture starts the instant
    the tab exists, so nothing before an eval-patch lands is missed) or evaded (there's no page-JS
    surface for bundled/minified code to have cached a reference to before the patch runs — this
    observes the browser process itself). (2026-07-13, peer-agent audit follow-up to browser_request
    — 'how do I discover what to call' was the missing piece after 'how do I call it directly'.)

    Each entry: {method, url, resource_type, request_headers, request_body, ok, status,
    response_headers, response_body(<=body_cap), response_truncated, failure?}. request/response
    headers are captured via all_headers() (INCLUDES Cookie/Authorization/Set-Cookie — the plain
    .headers property deliberately excludes those) so a caller can still get at them when needed;
    redaction is a DUMP-time concern (browser_network's reveal_auth flag), not a capture-time one,
    so nothing is lost by capturing conservatively. Idempotent per page.

    `resource_type == 'document'` (page navigations) gets a MUCH smaller body cap
    (_DOCUMENT_BODY_CAP, 2000 chars) than everything else — caught live dogfooding this tool
    (2026-07-13): 'document' is in browser_network's own default resource_type filter (xhr, fetch,
    document), and capturing the FULL rendered page HTML (up to body_cap=200000) for every
    navigation meant two ordinary Wikipedia page loads alone produced >499,000 characters and blew
    the tool's own MCP response token budget on the SECOND real call ever made with it. Status/
    headers/redirect-chain visibility for document requests (the actually useful part — seeing an
    auth redirect, a 302 chain) is unaffected; only the raw HTML body is capped tighter, since it's
    already readable via browser_read_text/browser_snapshot and was never the point of this tool.

    EVERY handler body is wrapped in a blanket try/except that logs and drops the entry rather than
    re-raising: these run inside Playwright's own shared CDP message-dispatch loop, NOT inside any
    particular tool call's coroutine, so an uncaught exception here doesn't fail 'the network
    capture' — it can corrupt whatever UNRELATED tool call happens to be in flight at that instant.
    A capture-layer bug must never take out a random other call; this is that containment boundary,
    independent of whatever the current set of risky property accesses turns out to be."""
    if getattr(page, "_ba_network_attached", False):
        return
    pending = {}   # Request object identity -> partial entry dict, populated synchronously on
                    # "request" (guaranteed to fire, and to run to completion, before that SAME
                    # request's "requestfinished"/"requestfailed" can fire) then enriched async.

    def push(entry):
        buffer.append(entry)
        if len(buffer) > cap:
            del buffer[:len(buffer) - cap]

    def _sync_base_entry(req):
        return {
            "method": req.method, "url": req.url, "resource_type": req.resource_type,
            "request_headers": dict(req.headers), "request_body": _safe_post_data(req),
        }

    def on_request(req):
        try:
            if len(pending) > _NETWORK_PENDING_CAP:
                pending.pop(next(iter(pending)), None)   # drop oldest never-finished entry
            pending[req] = _sync_base_entry(req)
        except Exception:
            log.warning("attach_network: on_request capture failed", exc_info=True)

    def _base_entry(req):
        try:
            return pending.pop(req, None) or _sync_base_entry(req)
        except Exception:
            log.warning("attach_network: _base_entry fallback failed", exc_info=True)
            return {"method": None, "url": getattr(req, "url", None), "resource_type": None,
                    "request_headers": {}, "request_body": None}

    async def on_requestfinished(req):
        try:
            entry = _base_entry(req)
            try:
                entry["request_headers"] = await req.all_headers()
            except Exception:
                pass
            try:
                resp = await req.response()
            except Exception:
                resp = None
            if resp is None:
                entry["ok"], entry["status"] = False, None
                push(entry)
                return
            entry["ok"], entry["status"] = resp.ok, resp.status
            try:
                entry["response_headers"] = await resp.all_headers()
            except Exception:
                entry["response_headers"] = dict(resp.headers)
            try:
                body = await resp.body()
                text = body.decode("utf-8", errors="replace")
                this_cap = _DOCUMENT_BODY_CAP if entry.get("resource_type") == "document" else body_cap
                entry["response_body"] = text[:this_cap]
                entry["response_truncated"] = len(text) > this_cap
            except Exception:
                entry["response_body"], entry["response_truncated"] = None, False
            push(entry)
        except Exception:
            log.warning("attach_network: on_requestfinished capture failed (entry dropped)", exc_info=True)

    async def on_requestfailed(req):
        try:
            entry = _base_entry(req)
            try:
                entry["request_headers"] = await req.all_headers()
            except Exception:
                pass
            entry["ok"], entry["status"] = False, None
            entry["response_headers"], entry["response_body"] = None, None
            try:
                entry["failure"] = req.failure
            except Exception:
                entry["failure"] = "unknown"
            push(entry)
        except Exception:
            log.warning("attach_network: on_requestfailed capture failed (entry dropped)", exc_info=True)

    page.on("request", on_request)
    page.on("requestfinished", on_requestfinished)
    page.on("requestfailed", on_requestfailed)
    try:
        page._ba_network_attached = True
    except Exception:
        pass


async def screenshot(page, path, full_page=False, selector=None, ref=None):
    """Capture a PNG to `path`. With `ref` (from scan/snapshot) or a CSS `selector`, captures just
    that element — far cheaper than a full frame when you only need to SEE one control (a captcha
    tile, a chart, an error toast). Otherwise captures the viewport (or full_page). Returns path."""
    if ref is not None:
        selector = f'[data-ba-ref="{ref}"]'
    if selector:
        loc = page.locator(selector).first
        if await loc.count() == 0:
            raise RuntimeError(f"no element for screenshot selector {selector!r}")
        try:
            await loc.scroll_into_view_if_needed(timeout=3000)
        except Exception:
            pass
        await loc.screenshot(path=path)
    else:
        await page.screenshot(path=path, full_page=full_page)
    return path


async def aria_snapshot(page, max_chars=6000, strip_urls=False):
    """Playwright's native ARIA snapshot of the whole page (YAML role tree, `- button "Save"`), from
    the accessibility tree — high fidelity but VERBOSE (10k+ chars on table/link-heavy pages). Prefer
    browser_snapshot first. `strip_urls` drops the per-link `- /url:` lines; result is truncated to
    `max_chars` (0 = uncapped) with a marker. Iframes appear as a node but aren't descended."""
    aria = await page.locator("body").aria_snapshot()
    if strip_urls:
        aria = "\n".join(l for l in aria.split("\n") if not l.lstrip().startswith("- /url:"))
    if max_chars and len(aria) > max_chars:
        aria = aria[:max_chars] + f"\n… [truncated at {max_chars} chars; call with a larger max_chars, " \
                                  "strip_urls=true, or prefer browser_snapshot]"
    return aria


# ---------- cross-profile process control (no live Session/Playwright connection needed) ----------
# Used by server.py's idle-sweep and admin_cli.py to act on a profile OTHER than whichever one
# this process is currently "on" — must never go through profiles.activate()/config.set_active(),
# which would repoint THIS process's own active-profile pointer. Session.stop_vnc() calls the
# same _pkill_vnc() helper with config.*-derived values for "close whatever I'm currently on".

def profile_is_running(ports):
    """True if a profile's Chrome (CDP) is reachable. `ports` = a profiles.derived_ports() dict."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{ports['cdp_port']}/json/version", timeout=2) as r:
            return r.status == 200
    except Exception:
        return False


# A profile is "in use by a bot" if any of its open tabs sits on one of these services — the
# qwen/chatgpt/gemini image+text bots and the GSC/YouTube automation all drive a real logged-in
# tab. Reading tabs is a PASSIVE CDP GET (/json), never a switch/activate, so it doesn't consume
# or disturb the profile. Keyed by substring match against each tab's URL.
_BOT_TAB_MARKERS = {
    "qwen":    ("chat.qwen.ai", "qwen.ai"),
    "chatgpt": ("chatgpt.com", "chat.openai.com"),
    "gemini":  ("gemini.google.com",),
    "gsc":     ("search.google.com/search-console",),
    "youtube": ("youtube.com", "studio.youtube.com"),
}


def profile_tab_urls(ports):
    """Passive, read-only list of a running profile's open tab URLs via CDP /json — does NOT
    activate/switch/consume the profile (safe to call for any profile from any process). Returns
    [] if Chrome isn't up or the query fails."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{ports['cdp_port']}/json", timeout=2) as r:
            tabs = json.loads(r.read().decode("utf-8", "replace"))
        return [t.get("url", "") for t in tabs if isinstance(t, dict) and t.get("type") == "page"]
    except Exception:
        return []


def profile_busy_reason(ports):
    """If a running profile has a tab on a bot service (qwen/chatgpt/gemini/GSC/YouTube), return the
    bot label (e.g. 'qwen') so callers know it's actively consumed. None = free (no bot tab open).
    Purely tab-based detection — a profile can be 'running' but free if it's only sitting on
    about:blank or a neutral page."""
    for url in profile_tab_urls(ports):
        low = url.lower()
        for label, markers in _BOT_TAB_MARKERS.items():
            if any(m in low for m in markers):
                return label
    return None


def vnc_is_healthy(ports):
    """True only if VNC is ACTUALLY usable for this profile — a real RFB handshake from x11vnc,
    not just "websockify's port accepts a TCP connect" (which also succeeds when the x11vnc
    behind it is dead/orphaned — see gotcha_vnc_duplicate_websockify memory / #38 2026-07-13
    duplicated on the dashboard side as #41 2026-07-14: 18 orphaned websockify pairs with zero
    real x11vnc processes anywhere, View permanently stuck on "Connecting..." because the
    dashboard's on-demand ensureVnc() trusted a bare TCP connect). Stateless and parameterized so
    admin_cli.py's `list` can report real per-profile health without activating each profile's
    config first — mirrors profile_is_running()'s pattern. `ports` = a profiles.derived_ports()
    dict."""
    if not (Session._port_listening(ports["ws_port"]) and Session._port_listening(ports["ws_public_port"])):
        return False
    if not Session._interactive_x11vnc_running(ports["vnc_port"]):
        return False
    # 0.75s, not the default 2s: this runs once per profile on EVERY `admin_cli.py list` (which
    # the dashboard polls and viewProxy resolves against — see #43), so a single wedged x11vnc
    # eating a full 2s timeout inflates every list call box-wide. A healthy localhost x11vnc
    # answers the RFB greeting in <50ms; anything slower than 0.75s is wedged for our purposes.
    return Session._x11vnc_handshake_ok(ports["vnc_port"], timeout=0.75)


def _cap_nofile():
    """preexec_fn for VNC child processes: cap RLIMIT_NOFILE to something sane. #46 — THE real
    wedge root cause (gdb+strace proven): x11vnc runs a close-all-fds loop (sequential
    fcntl(F_GETFD) from 0 to RLIMIT_NOFILE) on every new client connection; spawned from the
    pm2-managed dashboard it inherits nofile=1,073,741,816 (1 BILLION — systemd/node chain), so
    that loop burns ~95% CPU for minutes and x11vnc never answers the RFB handshake. Spawned from
    an interactive shell it inherits 65535 and the same loop takes <0.1s — which is exactly why
    CLI tests always passed while dashboard Wake+View always wedged. Capping at exec time makes
    the launch path irrelevant."""
    resource.setrlimit(resource.RLIMIT_NOFILE, (4096, 4096))


def _cleanup_orphaned_shm():
    """Remove SysV shared-memory segments with zero attachments (nattch=0) — unconditionally safe,
    since nattch=0 means no process has the segment mapped. x11vnc allocates a shm segment for its
    framebuffer that is NEVER released when it's killed (SIGTERM or SIGKILL) rather than exiting
    cleanly; over many wake/kill cycles across ~20 concurrently-managed profiles, these accumulate
    until the kernel's shmmni hard limit (default 4096) is hit, at which point EVERY x11vnc launch
    box-wide starts failing outright with 'shmget: No space left on device' — which looks
    IDENTICAL to the historical X DAMAGE busy-loop from the handshake check's point of view (both
    just mean 'x11vnc never answers the RFB handshake'), and sent an earlier investigation down
    the wrong path chasing VPS resource limits before this was root-caused (2026-07-14). Confirmed
    live: this box was at exactly 4096/4096 segments, 4029 of them orphaned; removing them took
    every failing profile from 23s+/2-attempt failures to ~0.4-2s successes immediately. Only
    touches root-owned segments (never another process's, e.g. postgres) and only ones with
    nattch==0 — segments still attached, including ones already marked 'dest' pending their last
    detach, are left alone."""
    try:
        out = subprocess.run(["ipcs", "-m"], capture_output=True, text=True, timeout=5).stdout
    except Exception:
        return 0
    removed = 0
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 6 or not parts[1].isdigit():
            continue
        shmid, owner, nattch = parts[1], parts[2], parts[5]
        if owner == "root" and nattch == "0":
            subprocess.run(["ipcrm", "-m", shmid], check=False,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            removed += 1
    return removed


def _pkill_vnc(vnc_port, ws_port, ws_public_port):
    subprocess.run(["pkill", "-f", f"rfbport {vnc_port}"], check=False)
    subprocess.run(["pkill", "-f", f"127.0.0.1:{ws_port}"], check=False)
    subprocess.run(["pkill", "-f", f"0.0.0.0:{ws_public_port}"], check=False)
    _cleanup_orphaned_shm()


def kill_profile(profile_dir, ports, keep_display=True):
    """Tear down ONE profile's Chrome + VNC by pattern-match only. `ports` = a
    profiles.derived_ports() dict. Safe to call for a profile this process never activated —
    does not touch config.*, does not require a live connection."""
    subprocess.run(["pkill", "-f", f"remote-debugging-port={ports['cdp_port']}"], check=False)
    subprocess.run(["pkill", "-f", f"user-data-dir={profile_dir}"], check=False)
    _pkill_vnc(ports["vnc_port"], ports["ws_port"], ports["ws_public_port"])
    if not keep_display:
        subprocess.run(["pkill", "-f", f"Xvfb {ports['display']}"], check=False)


# ---------- tab ownership (profiles are shared with bots via the Phase 3 broker AND with other
# CONCURRENT browser-agent sessions on the same profile) ----------
# A profile like "malikahsaan634" may have its Chrome shared by this MCP AND other independent
# consumers (qwen-bot, chatgpt-api, ...) connecting to the SAME cdp_port. Session must never grab
# "whatever tab happens to be open" (that could be a bot's in-flight page) and must never close
# any tab it didn't itself open. Ownership is marked with a page-scoped init script (persists
# across THIS page's own future navigations, invisible to/never applied to any other page) —
# never a context-wide init script, which would tag every tab in the shared context including
# bots' own.
#
# #49 (2026-07-18): the marker used to be the plain boolean `true` — "owned by *some*
# browser-agent process," not "owned by *this one*". Confirmed live that two separate server.py
# processes (two concurrent Claude Code sessions both on the safe-default profile) collide on
# this: the SECOND session's ensure() calls _find_owned_page(), which returned the FIRST
# session's already-marked tab — both sessions then silently drove the SAME page, interleaving
# actions on it, rather than each getting its own tab. Fix: mark with a per-PROCESS random id
# (Session.session_id, generated once at __init__) instead of `true`, and match that exact id
# when reclaiming — so a session only ever reattaches to a tab IT PERSONALLY created, and always
# opens a fresh one otherwise. Callers that need "is this owned by ANY browser-agent session at
# all" (the idle sweep closing everything this MCP ever made; the abandoned-blank-tab sweep never
# touching a live session's tab) use a truthy check instead — see close_own_tabs_or_profile and
# close_abandoned_blank_tabs — since a non-empty session id is always truthy.
def _owned_marker_script(session_id):
    return f"window.__ba_owner = {json.dumps(session_id)};"


async def _mark_owned(page, session_id):
    """Tag `page` as one THIS session (by session_id) opened, so a later reconnect/sweep can find
    it again without ever touching another session's or another consumer's tab. Best-effort; a
    failure here just means the next call falls through to opening a fresh page instead of
    reusing this one."""
    script = _owned_marker_script(session_id)
    try:
        await page.add_init_script(script)   # survives this page's own future navigations
        await page.evaluate(script)          # also mark the already-loaded document now
    except Exception:
        pass


async def _find_owned_page(context, session_id):
    """Return a live page THIS session (by session_id) previously marked via _mark_owned(), or
    None. Never returns a page marked by a DIFFERENT session or consumer — that's the whole point
    when the context may be shared with other bots AND other concurrent browser-agent sessions."""
    for p in list(context.pages):
        if p.is_closed():
            continue
        try:
            owned = await p.evaluate("(sid) => window.__ba_owner === sid", session_id)
        except Exception:
            owned = False
        if owned:
            return p
    return None


async def list_other_consumer_tabs(context, session_id):
    """#49: what a restart()/stop() is ABOUT TO KILL that isn't this session's own doing —
    another concurrent browser-agent session's owned tab, or an external consumer's (qwen-bot,
    chatgpt-api, a human on VNC) unmarked tab. restart()/stop() kill the WHOLE Chrome process
    unconditionally (unlike the idle sweep's close_own_tabs_or_profile, which never kills a
    profile while another tab remains) — that's still the right default for "proxy just came
    back, I need it NOW," but the caller should be told who else just got disrupted instead of it
    happening silently. Call this BEFORE restart()/stop() tear the context down. Best-effort;
    never raises. Returns [] if `context` is None (nothing connected yet — nothing to disrupt)."""
    if context is None:
        return []
    out = []
    for p in list(context.pages):
        if p.is_closed():
            continue
        try:
            owner = await p.evaluate("() => window.__ba_owner || null")
        except Exception:
            owner = None
        if owner == session_id:
            continue   # our own tab — expected to die, not a "disruption"
        out.append({"url": p.url,
                     "owner": "another browser-agent session" if owner else "external (bot or manual use)"})
    return out


async def close_own_session_tabs(context, session_id):
    """#49 follow-up: close every tab THIS session (by session_id) owns, WITHOUT touching Chrome
    itself or any other consumer's/session's tab — the safe, surgical alternative to
    restart()/stop() (which kill the whole shared Chrome process, disrupting everyone on it) for
    'I'm done, clean up after myself' on a profile other sessions/bots may still be using. Matches
    ONLY the exact session_id (never a truthy-any-owner check like list_other_consumer_tabs/
    close_own_tabs_or_profile use) — this must never close a tab a DIFFERENT session owns.
    Best-effort; never raises. Returns the list of closed tabs' urls. [] if `context` is None."""
    if context is None:
        return []
    closed = []
    for p in list(context.pages):
        if p.is_closed():
            continue
        try:
            owned = await p.evaluate("(sid) => window.__ba_owner === sid", session_id)
        except Exception:
            owned = False
        if not owned:
            continue
        try:
            closed.append(p.url)
            await p.close()
        except Exception:
            pass
    return closed


# Chrome's own placeholder tab on a cold start (config.py no longer forces a startup URL, so a
# genuinely fresh Chrome shows this instead of a jarring about:blank — see config.py's
# build_chrome_flags()). Different Chrome builds/versions have reported this under either literal
# URL, so match both.
_DEFAULT_NEWTAB_URLS = ("chrome://newtab/", "chrome://new-tab-page/")


async def _close_stray_default_tabs(context, keep):
    """Close Chrome's own cold-start placeholder tab(s), except `keep` (the tab a consumer just
    created for its own real use). Only ever targets tabs still sitting at the literal default
    New Tab URL — never a tab any consumer (bot or human) has navigated anywhere, so a human who
    manually woke a profile via the dashboard and is looking at New Tab is never disturbed by a
    DIFFERENT consumer's cold start elsewhere on a shared profile. 2026-07-13: wake (admin_cli.py,
    used by the dashboard's Wake button) never creates a tab at all — Chrome's own default tab is
    all a manual wake ever shows, and this function is never called for that path. It only runs
    once an actual consumer (this MCP's ensure(), or a bot via its own new-tab-creation) creates
    ITS OWN tab — that's the signal 'someone is really using this now,' so the placeholder goes
    away. If nothing ever creates its own tab, the placeholder simply stays, as intended."""
    for p in list(context.pages):
        if p is keep or p.is_closed():
            continue
        try:
            if p.url in _DEFAULT_NEWTAB_URLS:
                await p.close()
        except Exception:
            pass


# ---------- abandoned popup/blank-tab sweep (#48) ----------
# Root cause: a real click can make Chrome open a genuine NEW tab as a side effect —
# target="_blank" links, window.open() from ads/share widgets/OAuth buttons — completely outside
# ensure()'s one "owned" page. Confirmed live 2026-07-18: a single click on a target=_blank link
# left a second, totally untracked tab; _close_stray_default_tabs() never catches it because it
# only matches Chrome's OWN cold-start URL (chrome://newtab/), never about:blank, and it only
# runs once, at the moment ensure() creates its own page — never again afterward. Confirmed
# separately that the SAME profile can have multiple independent server.py processes (this MCP
# started by different Claude Code sessions) connected via CDP at once, each racing its own
# ensure()/_mark_owned() — a second, process-agnostic cause of extra about:blank tabs.
#
# Fix: track when each page was first observed (via context.on('page', ...), so it also sees
# tabs OTHER processes/bots open on the shared context) and periodically close any tab that is
# STILL literally about:blank after a grace period AND was never marked owned. A real navigation
# (including a slow/failing one — even an error page has a real URL) moves off about:blank well
# inside the grace window; a tab still blank after it is, with high confidence, an abandoned
# popup nobody is using. Never touches an owned tab (the caller may be about to navigate it) or
# any page mid-load with a real URL.
_BLANK_TAB_GRACE_SECONDS = 25
_page_first_seen = {}          # id(page) -> float ts; entries drop off naturally (module lives per-process)
_page_listener_contexts = set()  # id(context) already has our context.on('page', ...) listener


def _track_new_page(page):
    """context.on('page', ...) handler — timestamp every page as soon as Playwright sees it exist,
    regardless of which process/consumer opened it. Best-effort; never raises into caller."""
    try:
        _page_first_seen.setdefault(id(page), time.time())
    except Exception:
        pass


def _attach_page_tracking(context):
    """Idempotent: register _track_new_page on `context` at most once per context OBJECT (a fresh
    reconnect hands back a new local wrapper even for the same remote context, so re-registering
    across reconnects is fine — just skip it within the SAME object's lifetime)."""
    if id(context) in _page_listener_contexts:
        return
    try:
        context.on("page", _track_new_page)
        _page_listener_contexts.add(id(context))
    except Exception:
        pass


async def close_abandoned_blank_tabs(context, keep=None, grace_seconds=_BLANK_TAB_GRACE_SECONDS):
    """Close any tab in `context` that is still literally 'about:blank' after `grace_seconds`,
    was never marked owned, and isn't `keep`. Pages this process never saw get created (e.g.
    already open before _attach_page_tracking ran, or opened by a sibling process before this
    process even started) get their grace timer started NOW on first sight, rather than being
    closed immediately — conservative by design: a tab is only ever closed after we've personally
    observed it sit blank for the full window. Returns the list of closed pages' identities
    (best-effort; just for logging/tests). Safe to call repeatedly; never raises."""
    now = time.time()
    closed = []
    for p in list(context.pages):
        if p is keep or p.is_closed():
            continue
        try:
            if p.url != "about:blank":
                _page_first_seen.pop(id(p), None)   # navigated away — stop tracking it
                continue
        except Exception:
            continue
        first_seen = _page_first_seen.setdefault(id(p), now)
        if now - first_seen < grace_seconds:
            continue
        try:
            owned = await p.evaluate("() => !!window.__ba_owner")   # owned by ANY session/consumer, not just this one
        except Exception:
            owned = False
        if owned:
            continue
        try:
            await p.close()
            closed.append(id(p))
            _page_first_seen.pop(id(p), None)
        except Exception:
            pass
    return closed


async def close_own_tabs_or_profile(profile_name):
    """Idle-sweep step for ONE registered profile: close ONLY tabs this MCP itself opened there
    (matched via the _mark_owned() marker), leaving any other consumer's tabs (e.g. qwen-bot,
    chatgpt-api on a shared profile) completely untouched. If nothing else is left open
    afterward, the whole Chrome process is killed too (nothing else depends on it) — this is
    what lets truly-idle profiles still free their memory, while a profile another bot is
    actively using never gets killed out from under it. Safe to call for any registered profile,
    whether or not this process has ever connected to it (opens its own throwaway CDP
    connection). Returns True if the Chrome process was fully killed, False if it's still
    running (either nothing owned was found, or other tabs remain and are being left alone)."""
    import profiles as _profiles   # local import: avoids a module-level circular import with profiles.py
    info = _profiles.list_profiles().get(profile_name)
    if not info:
        return False
    ports = {k: info[k] for k in ("cdp_port", "display", "vnc_port", "ws_port", "ws_public_port")}
    if not profile_is_running(ports):
        return False

    pw = await async_playwright().start()
    try:
        try:
            browser = await pw.chromium.connect_over_cdp(f"http://127.0.0.1:{ports['cdp_port']}")
        except Exception:
            return False   # went down between the running-check and here; nothing to do
        try:
            for ctx in browser.contexts:
                for p in list(ctx.pages):
                    if p.is_closed():
                        continue
                    try:
                        owned = await p.evaluate("() => !!window.__ba_owner")   # owned by ANY session/consumer, not just this one
                    except Exception:
                        owned = False
                    if owned:
                        try:
                            await p.close()
                        except Exception:
                            pass
            remaining = sum(1 for ctx in browser.contexts for p in ctx.pages if not p.is_closed())
        finally:
            await browser.close()   # disconnects the CDP client only; Chrome stays alive either way
    finally:
        await pw.stop()

    if remaining == 0:
        kill_profile(_profiles.profile_dir(profile_name), ports, keep_display=False)
        return True
    return False


class Session:
    def __init__(self):
        self._pw = None
        self.browser = None
        self.context = None
        self.page = None
        self.session_id = uuid.uuid4().hex  # #49: unique per PROCESS — distinguishes "our tab" from
                                             # a different concurrent session's tab on a shared profile
        self.lock = asyncio.Lock()          # serialize actions on the single page
        self._vnc_procs = []                # [x11vnc, websockify] Popen handles
        self.console_log = []               # bounded ring of console/pageerror/requestfailed entries
        self.network_log = []               # bounded ring of paired request+response entries

    # ---------- process / port probes ----------
    @staticmethod
    def _port_listening(port, host="127.0.0.1"):
        try:
            with socket.create_connection((host, port), 1):
                return True
        except OSError:
            return False

    @staticmethod
    def _x11vnc_handshake_ok(vnc_port, timeout=2):
        """Real RFB handshake test against x11vnc's OWN port — never trust vnc_up()/
        public_vnc_up() alone to mean 'View will actually work'. Those only TCP-connect to
        websockify; a stuck, spinning x11vnc (the documented -noxdamage busy-loop, or any other
        cause) still accepts that connect and answers nothing, so the old checks would call it
        healthy. Recurred repeatedly on 2026-07-13 despite the earlier port-cleanup fix — proven
        NOT caused by the tab-cleanup change that shipped the same day (that code path isn't even
        reachable from admin_cli.py wake). This is the actual, durable fix: verify x11vnc answers
        `RFB 003.008\\n` before ever declaring VNC ready."""
        try:
            with socket.create_connection(("127.0.0.1", vnc_port), timeout=timeout) as s:
                s.settimeout(timeout)
                return s.recv(20).startswith(b"RFB")
        except Exception:
            return False

    def cdp_up(self):
        try:
            with urllib.request.urlopen(config.CDP_URL + "/json/version", timeout=2) as r:
                return r.status == 200
        except Exception:
            return False

    def xvfb_up(self):
        return os.path.exists(f"/tmp/.X{config.DISPLAY.lstrip(':')}-lock")

    def _start_xvfb(self):
        if self.xvfb_up():
            log.info("Xvfb already up on %s", config.DISPLAY)
            return
        log.info("starting Xvfb on %s (%s)", config.DISPLAY, config.SCREEN)
        out = open(os.path.join(config.LOG_DIR, "xvfb.log"), "ab")
        subprocess.Popen(["Xvfb", config.DISPLAY, "-screen", "0", config.SCREEN, "-ac"],
                         stdout=out, stderr=out, start_new_session=True)
        for _ in range(20):                  # up to 10s (mirrors _start_chrome's cdp_up() poll)
            if self.xvfb_up():
                return
            time.sleep(0.5)
        raise RuntimeError(f"Xvfb failed to start on {config.DISPLAY} within 10s — see logs/xvfb.log")

    def _start_chrome(self):
        log.info("launching Chrome | cdp=%s display=%s proxy=%s profile=%s",
                 config.CDP_PORT, config.DISPLAY, config.PROXY, config.PROFILE_DIR)
        env = dict(os.environ, DISPLAY=config.DISPLAY)
        out = open(os.path.join(config.LOG_DIR, "chrome.log"), "ab")
        subprocess.Popen([config.CHROME_BIN] + config.CHROME_FLAGS,
                         stdout=out, stderr=out, env=env, start_new_session=True)
        for i in range(40):                  # up to 20s
            if self.cdp_up():
                log.info("CDP reachable after %.1fs", i * 0.5)
                return
            time.sleep(0.5)
        raise RuntimeError("Chrome CDP did not come up in 20s — see logs/chrome.log")

    def _launch_infra_locked(self):
        """#49: cross-process lock around the check-and-maybe-launch sequence for Xvfb+Chrome —
        mirrors start_vnc()'s flock (same class of bug, same fix shape: 2026-07-13's duplicate-
        websockify incident). Without it, two server.py processes racing ensure_infra() on the
        SAME profile at cold start (e.g. two concurrent Claude Code sessions both landing on a
        fresh or just-idle-closed profile) can both observe cdp_up() == False and BOTH launch
        their own Xvfb+Chrome pointed at the identical --user-data-dir and
        --remote-debugging-port — undefined, profile-corrupting behavior Chrome's single-instance
        machinery was never exercised against here (it assumes one real user launching a real
        desktop browser, not two headless siblings racing a subprocess.Popen). An flock on a
        per-profile lockfile (keyed by CDP_PORT, stable per profile) serializes the whole
        check-and-maybe-launch: a second caller blocks until the first finishes, then re-checks
        cdp_up() fresh under the lock and correctly no-ops instead of layering another Chrome
        launch on top."""
        lock_path = os.path.join("/tmp", f".ba-chrome-lock-{config.CDP_PORT}")
        with open(lock_path, "w") as lock_fd:
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            try:
                if not self.cdp_up():
                    self._start_xvfb()
                    self._start_chrome()
            finally:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)

    # ---------- lifecycle ----------
    async def ensure_infra(self):
        """Make sure Chrome+VNC are up and Playwright is connected to this profile's browser/
        context — WITHOUT creating or reserving any page. Split out of ensure() 2026-07-13:
        admin_cli.py's `wake` (used by the broker for every non-interactive bot consumer —
        qwen-bot, chatgpt-api, gsc_runner.py — see broker.js's /ensure route) only needs the
        browser reachable; those bots create and close their OWN tabs directly and never see
        ensure()'s return value. But `wake` called the FULL ensure() anyway, which — since no
        'owned' page existed yet — always created one via context.new_page() and _mark_owned()
        as a side effect. Nothing ever closed it: admin_cli.py is a one-shot process with no
        idle-sweep watchdog, so every broker ensure() silently orphaned a permanent about:blank
        tab. Found by inspecting a stray tab's window.__ba_owner flag and tracing it back to this
        call path. Real interactive callers (MCP tool handlers, via the full ensure() below)
        still get their own page — this only removes the WASTED tab for callers that don't."""
        if not proxy.is_alive():
            raise RuntimeError(
                f"Residential proxy {config.PROXY_HOST}:{config.PROXY_PORT} is DOWN — refusing to launch "
                "(would leak the VPS IP). Bring the proxy up first.")

        self._launch_infra_locked()

        if not self._pw:
            self._pw = await async_playwright().start()

        log.info("connecting Playwright over CDP %s", config.CDP_URL)
        try:
            self.browser = await self._pw.chromium.connect_over_cdp(config.CDP_URL)
        except Exception as e:
            # Stale/dead driver ("Connection closed while reading from the driver") — recreate it once.
            log.warning("connect_over_cdp failed (%s); restarting Playwright driver and retrying", e)
            try:
                await self._pw.stop()
            except Exception:
                pass
            self._pw = await async_playwright().start()
            self.browser = await self._pw.chromium.connect_over_cdp(config.CDP_URL)
        self.context = self.browser.contexts[0] if self.browser.contexts \
            else await self.browser.new_context()
        _attach_page_tracking(self.context)

        with open(os.path.join(config.BASE, "stealth.js")) as f:
            await self.context.add_init_script(f.read())
        # window.__ba page helper on every future navigation (ensure_helpers covers already-open pages)
        await self.context.add_init_script(BA_HELPERS_SRC)

    async def ensure(self):
        if self.page and not self.page.is_closed():
            return self.page

        # current page gone (e.g. an OAuth popup we switched to just closed) — reuse a live tab
        # from the same context instead of a full cold reconnect. The profile's Chrome may be
        # shared with other bots (Phase 3 broker), so this must find a tab WE opened
        # (_find_owned_page), never just "whatever's open" — grabbing another consumer's tab
        # would steal/redirect its in-flight page.
        try:
            if self.context and self.browser and self.browser.is_connected():
                owned = await _find_owned_page(self.context, self.session_id)
                if owned:
                    self.page = owned
                    attach_console(self.page, self.console_log)
                    attach_network(self.page, self.network_log)
                    log.info("ensure: reattached to our own existing live page %s", self.page.url)
                    return self.page
        except Exception as e:
            log.warning("ensure: live-page reuse failed (%s); cold reconnect", e)

        await self.ensure_infra()

        # Same reasoning as the reconnect path above: never take an existing tab we don't
        # already know is ours — the context may be shared with other bots.
        self.page = await _find_owned_page(self.context, self.session_id)
        if not self.page:
            self.page = await self.context.new_page()
            await _mark_owned(self.page, self.session_id)
            await _close_stray_default_tabs(self.context, self.page)
        attach_console(self.page, self.console_log)
        attach_network(self.page, self.network_log)

        # route ALL downloads to our folder so plain clicks (e.g. "Download CSV") save a file
        try:
            os.makedirs(config.DOWNLOAD_DIR, exist_ok=True)
            cdp = await self.context.new_cdp_session(self.page)
            await cdp.send("Browser.setDownloadBehavior",
                           {"behavior": "allow", "downloadPath": config.DOWNLOAD_DIR})
            log.info("downloads -> %s", config.DOWNLOAD_DIR)
        except Exception as e:
            log.warning("could not set download behavior: %s", e)

        log.info("session ready | url=%s", self.page.url)
        return self.page

    async def detach(self):
        """WARM teardown for profile switching: drop the Playwright page/context/browser refs so
        the next ensure() connects to whatever profile config now points at — WITHOUT killing any
        Chrome. The current profile's Chrome (and every other warm profile's) keeps running, so
        switching back is a fast reconnect, not a multi-second cold-start. Best-effort disconnect
        of the current CDP client; never pkills Chrome (contrast restart(), which does)."""
        try:
            if self.browser and self.browser.is_connected():
                await self.browser.close()          # disconnects the CDP client; Chrome stays alive
        except Exception as e:
            log.warning("detach: browser.close failed (%s)", e)
        self.page = self.context = self.browser = None
        log.info("detached (warm) — Chrome left running for fast reconnect")

    async def restart(self):
        """Kill the detached Chrome so the NEXT ensure() cold-starts it fresh. Needed to pick
        up a proxy that just came back — Chrome reads --proxy-server only at launch. The
        on-disk profile persists, so all logins survive the restart."""
        try:
            if self.browser and self.browser.is_connected():
                await self.browser.close()
        except Exception as e:
            log.warning("restart: browser.close failed (%s)", e)
        # Also tear down the Playwright DRIVER. Killing only Chrome but reusing a driver that has
        # since died yields "connect_over_cdp: Connection closed while reading from the driver" on
        # the next ensure() — fatal to profile switches. A fresh driver is cheap. (2026-06-28)
        try:
            if self._pw:
                await self._pw.stop()
        except Exception as e:
            log.warning("restart: pw.stop failed (%s)", e)
        self._pw = None
        self.page = self.context = self.browser = None
        # kill the detached Chrome bound to our CDP port (started with start_new_session)
        subprocess.run(["pkill", "-f", f"remote-debugging-port={config.CDP_PORT}"], check=False)
        for _ in range(20):                  # wait up to 10s for CDP to actually go down
            if not self.cdp_up():
                break
            time.sleep(0.5)
        log.info("restart: Chrome killed (cdp_up=%s)", self.cdp_up())

    async def stop(self, all_profiles=True, keep_display=False):
        """FULL on-demand teardown to free memory: close the browser + kill Chrome(s) + stop the
        live view. Nothing relaunches until the next ensure() (which cold-starts a fresh,
        still-logged-in Chrome — on-disk profiles keep every login). Xvfb is left up by default
        (tiny; makes the next start faster). Returns a before/after summary."""
        prof_dir = os.path.join(config.BASE, "profiles")

        def _chrome_pids():
            try:
                out = subprocess.run(["pgrep", "-f", f"user-data-dir={prof_dir}"],
                                     capture_output=True, text=True).stdout
                return [p for p in out.split() if p]
            except Exception:
                return []

        before = len(_chrome_pids())
        await self.restart()                                  # active profile: close + kill + reset driver
        if all_profiles:                                      # kill any OTHER warm-profile Chrome too
            subprocess.run(["pkill", "-f", f"user-data-dir={prof_dir}"], check=False)
            for _ in range(20):
                if not _chrome_pids():
                    break
                time.sleep(0.3)
        try:
            self.stop_vnc()
        except Exception as e:
            log.warning("stop: stop_vnc failed (%s)", e)
        if not keep_display:
            subprocess.run(["pkill", "-f", f"Xvfb {config.DISPLAY}"], check=False)
        after = len(_chrome_pids())
        log.info("stop: chrome procs %d -> %d, view stopped, display=%s",
                 before, after, "kept" if keep_display else "killed")
        return {"chrome_procs_before": before, "chrome_procs_after": after,
                "view_stopped": True, "display_kept": keep_display}

    # ---------- error diagnostics ----------
    async def capture_error(self, tag, err=None):
        """Capture context for a failed tool call. For EXPECTED/retryable failures (a poll timing
        out, has_text/click finding no element) we skip the expensive screenshot+HTML dump — those
        aren't bugs, and under a flaky retry loop they used to write hundreds of MB of near-identical
        dumps to logs/errors (a real disk-blowup risk on this shared box). Still returns url/title so
        the caller has context; only the two disk files are gated."""
        info = {"tag": tag}
        try:
            if self.page and not self.page.is_closed():
                info["url"] = self.page.url
                try: info["title"] = await self.page.title()
                except Exception: pass
                if not _is_quiet_error(err):
                    ts = time.strftime("%Y%m%d_%H%M%S")
                    base = os.path.join(config.ERR_DIR, f"{ts}_{tag}")
                    await self.page.screenshot(path=base + ".png")
                    with open(base + ".html", "w") as f:
                        f.write(await self.page.content())
                    info["screenshot"] = base + ".png"
                    info["html"] = base + ".html"
        except Exception as e:
            info["capture_error"] = repr(e)
        try:
            prune_error_dumps(config.ERR_DIR, keep=ERROR_DUMP_KEEP)   # cap the folder (was unbounded)
        except Exception:
            pass
        return info

    # ---------- live view (noVNC) for manual login ----------
    def vnc_up(self):
        return self._port_listening(config.WS_PORT)

    def public_vnc_up(self):
        return self._port_listening(config.WS_PUBLIC_PORT)

    @staticmethod
    def _interactive_x11vnc_running(vnc_port=None):
        """True only if an x11vnc serving `vnc_port` (default: the currently active profile's
        config.VNC_PORT) is running WITHOUT -viewonly. Accepts an explicit port so callers
        without an activated Session (e.g. admin_cli.py's `list`, checking ALL profiles) can get
        a real per-profile answer instead of only ever checking the active profile (#41
        2026-07-14 — see vnc_is_healthy())."""
        if vnc_port is None:
            vnc_port = config.VNC_PORT
        try:
            out = subprocess.run(["pgrep", "-af", "x11vnc"], capture_output=True, text=True).stdout
        except Exception:
            return False
        for line in out.splitlines():
            if f"-rfbport {vnc_port}" in line and "-viewonly" not in line:
                return True
        return False

    def start_vnc(self):
        """Attach x11vnc to our Xvfb display and serve noVNC over TWO websockify instances: one on
        127.0.0.1 (SSH-tunnel-only, the original safe path) and one on 0.0.0.0 (reachable directly
        at http://{HOST_IP}:{WS_PUBLIC_PORT}/vnc.html — no tunnel, no password; see config.py for
        why). x11vnc itself keeps binding 127.0.0.1 either way; only the second websockify is
        actually public-facing.

        Cross-process locked (2026-07-13): each `admin_cli.py wake <profile>` call is a SEPARATE
        OS process, so an in-process guard alone can't stop two of them racing for the SAME
        profile — exactly what happened under qwen-bot's live traffic (its broker ensure() call
        on every chat turn spawns a fresh `wake`), which produced THREE websockify instances all
        bound to ahsaanfarooq634's ws_port via SO_REUSEPORT and broke the dashboard's View. An
        flock on a per-profile lockfile (keyed by VNC_PORT, stable per profile) serializes the
        whole check-and-maybe-relaunch sequence across processes: a second caller blocks until
        the first finishes, then re-checks health fresh and correctly no-ops instead of layering
        another relaunch on top."""
        lock_path = os.path.join("/tmp", f".ba-vnc-lock-{config.VNC_PORT}")
        with open(lock_path, "w") as lock_fd:
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            try:
                self._start_vnc_locked()
            finally:
                fcntl.flock(lock_fd, fcntl.LOCK_UN)

    def _start_vnc_locked(self):
        # SAFEGUARD: a stray x11vnc launched with -viewonly (manually or by old tooling) on our
        # rfbport makes the whole live view un-clickable AND, since websockify is then 'up', our
        # vnc_up() check would skip relaunching. Nuke any view-only squatter first so the served
        # x11vnc is ALWAYS the interactive one. (Cost a long debug on 2026-06-28.)
        try:
            killed = subprocess.run(["pkill", "-f", "x11vnc.*-viewonly"], check=False)
            if killed.returncode == 0:
                log.warning("start_vnc: killed a stray -viewonly x11vnc; relaunching interactive")
                subprocess.run(["pkill", "-f", f"127.0.0.1:{config.WS_PORT}"], check=False)
                subprocess.run(["pkill", "-f", f"0.0.0.0:{config.WS_PUBLIC_PORT}"], check=False)
                time.sleep(0.5)
        except Exception as e:
            log.warning("start_vnc: viewonly-squatter check failed (%s)", e)

        if (self.vnc_up() and self.public_vnc_up() and self._interactive_x11vnc_running()
                and self._x11vnc_handshake_ok(config.VNC_PORT)):
            log.info("VNC already up (interactive, handshake OK) on ws %s / public %s",
                      config.WS_PORT, config.WS_PUBLIC_PORT)
            return
        if not self.xvfb_up():
            raise RuntimeError("Xvfb not running — call ensure() before start_vnc()")

        # Two attempts: x11vnc under this box's Xvfb + Chrome --use-angle=swiftshader-webgl
        # sometimes comes up already spinning (busy-looping, never completing the RFB handshake)
        # even WITH -noxdamage — recurred repeatedly on 2026-07-13 despite -noxdamage being
        # present. vnc_up()/public_vnc_up() only TCP-connect to websockify, which still accepts
        # connections fine even when the x11vnc behind it is stuck — so without an actual
        # handshake check this silently declared success and left the dashboard's View stuck on
        # "Connecting..." until someone noticed and manually killed+relaunched it. One retry
        # (kill everything, relaunch fresh) is what manual intervention did every time this came
        # up, so do that automatically before giving up.
        last_err = None
        for attempt in range(2):
            if attempt:
                # #44 (2026-07-14): the busy-loop has a reproducible trigger — x11vnc wedges into
                # a ~98%-CPU spin (never answers the RFB greeting, even 80s later) when it attaches
                # to a display where Chrome is mid-cold-start paint storm (swiftshader software GL
                # repainting flat-out for the first ~10-20s after wake). Confirmed by A/B on the
                # same profile: start-vnc seconds after wake → wedged twice in a row; the identical
                # command minutes later → healthy in 4.6s at 0% CPU. Relaunching instantly just
                # lands the retry back in the same storm — give the display time to settle first.
                time.sleep(5.0)
            # SAFEGUARD: we're about to (re)launch x11vnc/websockify. vnc_up()/public_vnc_up() only
            # do a raw TCP connect — a stuck downstream x11vnc (spinning, not servicing new
            # clients) can make that connect briefly fail even though the port is still bound,
            # which would otherwise cause us to layer a SECOND websockify onto the same port via
            # SO_REUSEPORT rather than actually replacing the broken one. Two listeners racing for
            # the same port then makes the dashboard's View hang on "Connecting..."
            # unpredictably depending on which one accepts a given client (discovered 2026-07-12:
            # malikahsaan634 had a 37-minute-stuck x11vnc at 25% CPU plus a duplicate websockify
            # pair on ws_port 7000 from an earlier wake). Always clear our own three ports first
            # so a relaunch is a clean slate, never an overlay.
            for port in (config.VNC_PORT, config.WS_PORT, config.WS_PUBLIC_PORT):
                subprocess.run(["fuser", "-k", f"{port}/tcp"], check=False,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            # #42 (2026-07-14): the x11vnc we just killed leaked a shm segment (see
            # _cleanup_orphaned_shm's docstring) — sweep it immediately so a relaunch never has to
            # compete for a dwindling shmmni budget with garbage from the instance we just tore down.
            _cleanup_orphaned_shm()
            time.sleep(0.5)

            xlog = open(os.path.join(config.LOG_DIR, "x11vnc.log"), "ab")
            log.info("starting x11vnc on %s -> 127.0.0.1:%s (attempt %d)",
                      config.DISPLAY, config.VNC_PORT, attempt + 1)
            self._vnc_procs.append(subprocess.Popen(
                # interactive (NO -viewonly); -cursor most shows the pointer; -nomodtweak/-repeat
                # make keyboard input reliable.
                # -noxdamage IS REQUIRED (re-added 2026-07-12, corrects the note that used to be
                # here). The prior note claimed removing -noxdamage was a fix and blamed a
                # busy-loop on it — backwards. Confirmed by direct A/B on this box (2026-07-12):
                # two freshly-woken profiles (qwen-1, chatgpt-1) launched WITHOUT -noxdamage each
                # pegged x11vnc at 15-30% CPU in a spin loop that never completed the RFB
                # handshake — while the one long-running profile that happened to still be using
                # an OLDER process launched WITH -noxdamage answered instantly at <2% CPU. Root
                # cause: under this box's Xvfb + Chrome --use-angle=swiftshader-webgl (software
                # GL), Chrome repaints continuously enough that the X DAMAGE extension's
                # event-driven path can't keep up and x11vnc spins instead of blocking. -noxdamage
                # helps but does NOT fully eliminate the failure mode (still recurs sometimes even
                # with it present, 2026-07-13) — hence the handshake-verified retry below rather
                # than trusting the flag alone.
                # #44: -noscr/-nowf/-noxrecord — scroll detection + wireframing use the X RECORD
                # extension and window-grab tricks that are a known x11vnc wedge trigger when
                # attaching to a display whose client is busy (exactly our just-woken Chrome:
                # reproduced 90-98% CPU spins, never answering RFB, for 50s+ post-wake windows).
                # Cosmetic-only loss (slightly less efficient scroll/drag updates).
                ["x11vnc", "-display", config.DISPLAY, "-rfbport", str(config.VNC_PORT),
                 "-listen", "127.0.0.1", "-nopw", "-forever", "-shared", "-quiet",
                 "-cursor", "most", "-repeat", "-nomodtweak", "-noxdamage",
                 "-noscr", "-nowf", "-noxrecord",
                 # #45: x11vnc's IPv6 listener IGNORES -rfbport and defaults to [::]:5900 — with
                 # many concurrent profiles, every instance after the first collides on it and
                 # wedges libvncserver's accept loop (rfbProcessNewConnection fcntl busy-spin at
                 # ~97% CPU, never answers RFB — confirmed via gdb backtrace on a live wedge).
                 # THIS was the real recurring wedge; the paint-storm timing was coincidence
                 # (first-woken profile grabbed :5900 fine, later ones collided). We only serve
                 # 127.0.0.1 to local websockify, so IPv6 is pure liability.
                 "-noipv6"],
                stdout=xlog, stderr=xlog, start_new_session=True, preexec_fn=_cap_nofile))
            time.sleep(1.0)

            wlog = open(os.path.join(config.LOG_DIR, "websockify.log"), "ab")
            log.info("starting websockify (noVNC web) on 127.0.0.1:%s -> 127.0.0.1:%s",
                      config.WS_PORT, config.VNC_PORT)
            self._vnc_procs.append(subprocess.Popen(
                ["websockify", "--web=/usr/share/novnc",
                 f"127.0.0.1:{config.WS_PORT}", f"127.0.0.1:{config.VNC_PORT}"],
                stdout=wlog, stderr=wlog, start_new_session=True, preexec_fn=_cap_nofile))

            wlog_pub = open(os.path.join(config.LOG_DIR, "websockify_public.log"), "ab")
            log.info("starting PUBLIC websockify (noVNC web) on 0.0.0.0:%s -> 127.0.0.1:%s",
                      config.WS_PUBLIC_PORT, config.VNC_PORT)
            self._vnc_procs.append(subprocess.Popen(
                ["websockify", "--web=/usr/share/novnc",
                 f"0.0.0.0:{config.WS_PUBLIC_PORT}", f"127.0.0.1:{config.VNC_PORT}"],
                stdout=wlog_pub, stderr=wlog_pub, start_new_session=True, preexec_fn=_cap_nofile))

            ports_up = False
            for _ in range(60):              # up to 15s (websockify python cold-start ~6s)
                if self.vnc_up() and self.public_vnc_up():
                    ports_up = True
                    break
                time.sleep(0.25)
            if not ports_up:
                last_err = "websockify did not come up — see logs/websockify.log / websockify_public.log"
                log.warning("start_vnc attempt %d failed: %s", attempt + 1, last_err)
                continue

            # Ports listening is necessary but NOT sufficient (see the big comment above) — verify
            # x11vnc actually answers the protocol before trusting this attempt.
            for _ in range(20):              # up to 5s for x11vnc to settle post-launch
                if self._x11vnc_handshake_ok(config.VNC_PORT):
                    log.info("VNC live (handshake OK) on ws %s (tunnel) and %s (public)",
                              config.WS_PORT, config.WS_PUBLIC_PORT)
                    return
                time.sleep(0.25)
            last_err = "x11vnc accepted the port but never answered the RFB handshake (busy-loop)"
            log.warning("start_vnc attempt %d failed: %s", attempt + 1, last_err)

        # #44: never leave the final attempt's wedged x11vnc spinning at 90%+ CPU — clean our
        # ports before raising so failure costs nothing beyond the failed attempt itself.
        for port in (config.VNC_PORT, config.WS_PORT, config.WS_PUBLIC_PORT):
            subprocess.run(["fuser", "-k", f"{port}/tcp"], check=False,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        _cleanup_orphaned_shm()
        raise RuntimeError(f"start_vnc failed after 2 attempts: {last_err}")

    def stop_vnc(self):
        for p in self._vnc_procs:
            try:
                os.killpg(os.getpgid(p.pid), signal.SIGTERM)
            except Exception as e:
                log.warning("stop_vnc: %s", e)
        self._vnc_procs = []
        _pkill_vnc(config.VNC_PORT, config.WS_PORT, config.WS_PUBLIC_PORT)
        log.info("VNC torn down")

    # ---------- humanized primitives ----------
    async def human_point(self, locator):
        """Center an element via JS getBoundingClientRect (works on SPA controls that
        Playwright's actionability check wrongly flags 'not visible'), then move the
        mouse along a path to it. Returns viewport coords, or None if unrenderable."""
        handle = await locator.element_handle(timeout=6000)
        if not handle:
            return None
        rect = await self.page.evaluate(
            """(el) => {
                el.scrollIntoView({block: 'center', inline: 'center'});
                const b = el.getBoundingClientRect();
                return {x: b.left + b.width / 2, y: b.top + b.height / 2, w: b.width, h: b.height};
            }""", handle)
        if not rect or rect["w"] < 1 or rect["h"] < 1:
            return None
        tx = rect["x"] + random.uniform(-3, 3)
        ty = rect["y"] + random.uniform(-3, 3)
        await self.page.mouse.move(tx, ty, steps=random.randint(8, 20))
        await asyncio.sleep(random.uniform(0.05, 0.18))
        return tx, ty

    async def human_click(self, locator):
        # 1) humanized mouse path (best for anti-detection)
        try:
            pt = await self.human_point(locator)
            if pt:
                await self.page.mouse.click(*pt)
                return
        except Exception as e:
            log.warning("human_point failed (%s); falling back to native click", e)
        # 2) Playwright actionable click
        try:
            await locator.click(timeout=4000)
            return
        except Exception as e:
            log.warning("native click failed (%s); trying DOM dispatch", e)
        # 3) DOM-dispatched click (works on SPA buttons regardless of visibility heuristics)
        try:
            await locator.evaluate("el => el.click()")
            return
        except Exception as e:
            log.warning("DOM click failed (%s); forcing", e)
        # 4) forced click (last resort)
        await locator.click(force=True, timeout=4000)

    async def click_text(self, text, exact=True, nth=None):
        """Real CDP mouse-click on the VISIBLE element whose text matches `text` (locates its
        nearest button/menuitem, returns center coords from JS, then fires a genuine mouse click —
        what Angular Material menus actually require).

        Returns {"clicked": bool, "matches": int, "candidates": [...]}. `candidates` (tag/role/
        text/coords, up to 8) is populated whenever matches != 1 — i.e. NOTHING matched, or MORE
        THAN ONE visible element shares the label — so the caller gets enough information to
        disambiguate (narrow `text`, or pass `nth`, the 0-indexed position into `candidates` from
        a first call, to click a SPECIFIC one deterministically) instead of either silently acting
        on the wrong element or falling back to click_xy's fragile raw pixel coordinates.
        (2026-07-13 — this used to silently .find() the first match and click it; a peer-agent
        audit session hit exactly this on two identically-labeled sidebar links and two "Save"
        buttons in one view, and it's this MCP's #2 friction category by raw error count.)

        Exact match also tolerates a trailing run of decorative/whitespace glyphs (arrows,
        chevrons, '>') on the matched element's FLATTENED text only — flatten all descendant text
        nodes first (recursive textContent), THEN trim whitespace, THEN strip the trailing
        decorative run, in that order — so both a plain "Continue →" leaf button AND a composite
        button/link whose arrow lives in its OWN nested decorative span (e.g.
        `<a>Edit the flow<span>→</span></a>`, real-world shape from a live audit session) are
        matchable via text="Continue" / text="Edit the flow" respectively. The search text itself
        is never stripped, and non-exact/fuzzy matching is untouched. Candidates come from two
        pools — plain leaf elements (no child elements) and clickable-role elements (button/
        [role=button]/[role=menuitem]/[role=menuitemradio]/a) even when they DO have children —
        then any matched element that CONTAINS another matched element is dropped, keeping only
        the most specific match (so a `<button><span>Label</span></button>` still yields exactly
        one candidate, not two, even though both the span and its button ancestor would otherwise
        match on the same inherited text)."""
        result = await self.page.evaluate(
            """({text, exact}) => {
                const DECORATIVE = /[\\s\\u2190-\\u21FF\\u2794\\u27A0\\u25B6\\u25B8\\u276F\\u203A>]+$/;
                const stripDecor = s => s.replace(DECORATIVE, '');
                const CLICKABLE_SEL = '[role=button],button,[role=menuitem],[role=menuitemradio],a';
                const matchesText = e => {
                    const own = (e.textContent || '').trim();      // flatten descendants, THEN trim
                    if (!own) return false;
                    return exact ? (own === text || stripDecor(own).trim() === text)
                                 : own.toLowerCase().includes(text.toLowerCase());
                };
                const seen = new Set();
                const raw = [];
                const consider = e => {
                    if (seen.has(e)) return;
                    seen.add(e);
                    if (matchesText(e)) raw.push(e);
                };
                document.querySelectorAll('*').forEach(e => { if (e.childElementCount === 0) consider(e); });
                document.querySelectorAll(CLICKABLE_SEL).forEach(consider);
                // keep only the most specific match: drop any element that contains another match
                const deduped = raw.filter(e => !raw.some(o => o !== e && e.contains(o)));
                const visible = deduped.filter(e => {
                    const r = e.getBoundingClientRect();
                    return r.width > 0 && r.height > 0;
                });
                const describe = e => {
                    const btn = e.closest(CLICKABLE_SEL) || e;
                    const r = btn.getBoundingClientRect();
                    return {tag: btn.tagName.toLowerCase(), role: btn.getAttribute('role'),
                            text: (btn.textContent || '').trim().slice(0, 60),
                            x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2)};
                };
                return {matches: visible.length, candidates: visible.slice(0, 8).map(describe)};
            }""", {"text": text, "exact": exact})
        matches = result.get("matches", 0)
        candidates = result.get("candidates", [])
        if matches != 1 and nth is None:
            return {"clicked": False, "matches": matches, "candidates": candidates}
        if nth is not None:
            if nth < 0 or nth >= matches:
                return {"clicked": False, "matches": matches, "candidates": candidates,
                        "error": f"nth={nth} out of range (0..{max(matches - 1, 0)})"}
            chosen = candidates[nth]
        else:
            chosen = candidates[0]
        await self.page.mouse.move(chosen["x"], chosen["y"], steps=random.randint(6, 14))
        await asyncio.sleep(random.uniform(0.03, 0.10))
        await self.page.mouse.click(chosen["x"], chosen["y"])
        return {"clicked": True, "matches": matches}

    async def human_click_xy(self, x, y):
        """Genuine humanized mouse click at viewport coords (x,y). Works where ref/text clicks
        cannot reach — inside cross-origin iframes (reCAPTCHA checkbox & tiles), canvas, maps.
        A real trusted CDP mouse event routes to whatever element is at those screen coords,
        iframe boundaries included."""
        await self.page.mouse.move(x + random.uniform(-2, 2), y + random.uniform(-2, 2),
                                   steps=random.randint(12, 24))
        await asyncio.sleep(random.uniform(0.06, 0.20))
        await self.page.mouse.click(x, y, delay=random.randint(40, 110))

    async def human_type(self, locator, text):
        await self.human_click(locator)
        for ch in text:
            await self.page.keyboard.type(ch)
            await asyncio.sleep(random.uniform(0.04, 0.16))


# JS that stamps every visible actionable element with data-ba-ref and returns a list.
SCAN_JS = r"""
() => {
  const sel = 'a,button,input,textarea,select,[role=button],[role=link],[role=tab],[onclick],[contenteditable=true]';
  const out = [];
  let i = 0;
  for (const el of document.querySelectorAll(sel)) {
    const r = el.getBoundingClientRect();
    const style = getComputedStyle(el);
    if (r.width < 2 || r.height < 2) continue;
    if (style.visibility === 'hidden' || style.display === 'none' || style.opacity === '0') continue;
    el.setAttribute('data-ba-ref', String(i));
    const label = (el.getAttribute('aria-label') || el.placeholder || el.value ||
                   (el.innerText || '').trim() || el.getAttribute('title') || '').slice(0, 80);
    out.push({
      ref: i,
      tag: el.tagName.toLowerCase(),
      type: el.getAttribute('type') || el.getAttribute('role') || '',
      name: el.getAttribute('name') || el.id || '',
      text: label.replace(/\s+/g, ' '),
    });
    i++;
  }
  return out;
}
"""

# JS that produces a compact role+name outline of the visible page (replaces the removed
# Playwright page.accessibility.snapshot). One indented line per meaningful, visible element.
SNAPSHOT_JS = r"""
(maxLines) => {
  const roleFor = (el) => el.getAttribute('role') ||
    ({A:'link', BUTTON:'button', INPUT:'textbox', TEXTAREA:'textbox', SELECT:'combobox',
      H1:'heading', H2:'heading', H3:'heading', H4:'heading', IMG:'img'}[el.tagName] || '');
  const nameFor = (el) => (el.getAttribute('aria-label') || el.placeholder ||
    (el.tagName === 'INPUT' ? el.value : '') ||
    (el.childElementCount === 0 ? (el.innerText || '') : '') ||
    el.getAttribute('title') || '').replace(/\s+/g, ' ').trim().slice(0, 100);
  const out = [];
  const walk = (el, depth) => {
    if (out.length >= maxLines) return;
    const r = el.getBoundingClientRect();
    const s = getComputedStyle(el);
    const visible = r.width > 1 && r.height > 1 && s.visibility !== 'hidden' && s.display !== 'none';
    let childDepth = depth;
    if (visible) {
      const role = roleFor(el), name = nameFor(el);
      if (role || (name && el.childElementCount === 0)) {
        out.push('  '.repeat(Math.min(depth, 12)) + (role || el.tagName.toLowerCase()) +
                 (name ? ` "${name}"` : ''));
        childDepth = depth + 1;
      }
    }
    for (const ch of el.children) walk(ch, childDepth);
  };
  walk(document.body, 0);
  return out;
}
"""

# Resolve a form field by {by, target} (no ref needed) and stamp data-ba-target="1" so Playwright
# can locate it. by: css | name | placeholder | aria | label | auto. Scrolls it into view.
FIND_FIELD_JS = r"""
({by, target}) => {
  const lc = String(target).toLowerCase();
  const fields = [...document.querySelectorAll(
    'input:not([type=hidden]),textarea,select,[contenteditable=true],[role=textbox],[role=combobox]')]
    .filter(e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; });
  const txt = e => (e.getAttribute('aria-label') || e.placeholder || e.name || e.id || '').toLowerCase();
  let el = null;
  if (by === 'css') el = document.querySelector(target);
  else if (by === 'name') el = fields.find(e => (e.name || '').toLowerCase() === lc) || document.querySelector(`[name="${target}"]`);
  else if (by === 'placeholder') el = fields.find(e => (e.placeholder || '').toLowerCase().includes(lc));
  else if (by === 'aria') el = fields.find(e => (e.getAttribute('aria-label') || '').toLowerCase().includes(lc));
  else if (by === 'label') {
    const lbl = [...document.querySelectorAll('label')].find(l => (l.innerText || '').toLowerCase().includes(lc));
    if (lbl) { const id = lbl.getAttribute('for'); el = id ? document.getElementById(id) : lbl.querySelector('input,textarea,select,[contenteditable=true]'); }
    if (!el) el = fields.find(e => txt(e).includes(lc));
  } else { // auto
    el = fields.find(e => txt(e) === lc) || fields.find(e => txt(e).includes(lc));
  }
  if (!el) return null;
  el.scrollIntoView({block: 'center', inline: 'center'});
  document.querySelectorAll('[data-ba-target]').forEach(n => n.removeAttribute('data-ba-target'));
  el.setAttribute('data-ba-target', '1');
  return {tag: el.tagName.toLowerCase(), type: el.type || el.getAttribute('role') || '',
          value: el.value !== undefined ? el.value : (el.innerText || '')};
}
"""

# Select an option by visible label: handles native <select> and radios in JS (returns done!=null).
# Custom dropdowns are handled in Python (open trigger -> CLICK_OPTION_JS).
SELECT_JS = r"""
({option, native_name}) => {
  const lc = String(option).toLowerCase().trim();
  const selects = native_name ? [document.querySelector(`select[name="${native_name}"]`)].filter(Boolean)
                              : [...document.querySelectorAll('select')];
  for (const s of selects) {
    const opt = [...s.options].find(o => o.text.trim().toLowerCase() === lc || (o.value || '').toLowerCase() === lc)
             || [...s.options].find(o => o.text.trim().toLowerCase().includes(lc));
    if (opt) { s.value = opt.value;
      s.dispatchEvent(new Event('input', {bubbles: true}));
      s.dispatchEvent(new Event('change', {bubbles: true}));
      return {done: 'native', value: opt.text.trim()}; }
  }
  for (const r of [...document.querySelectorAll('input[type=radio],[role=radio]')]) {
    const lbl = (r.getAttribute('aria-label') || r.closest('label')?.innerText || r.parentElement?.innerText || '').toLowerCase();
    if (lbl.includes(lc)) { r.click(); return {done: 'radio', value: option}; }
  }
  return {done: null};
}
"""

# Find a visible dropdown option (role=option/li/menuitem) by label and return its center coords.
CLICK_OPTION_JS = r"""
(option) => {
  const lc = String(option).toLowerCase().trim();
  const cands = [...document.querySelectorAll('[role=option],li,[role=menuitem],[role=menuitemradio],[class*=option],[class*=Option]')]
    .filter(e => { const r = e.getBoundingClientRect(); return r.width > 0 && r.height > 0; });
  const el = cands.find(e => (e.innerText || '').trim().toLowerCase() === lc)
          || cands.find(e => (e.innerText || '').trim().toLowerCase().includes(lc));
  if (!el) return null;
  el.scrollIntoView({block: 'center'});
  const r = el.getBoundingClientRect();
  return {x: Math.round(r.left + r.width / 2), y: Math.round(r.top + r.height / 2)};
}
"""

# Detect a Cloudflare interstitial / Turnstile widget and return the checkbox coords to click.
CLOUDFLARE_JS = r"""
() => {
  const title = document.title || '';
  const body = (document.body && document.body.innerText) || '';
  const challenge = /just a moment|verify you are human|checking your browser|needs to review the security/i.test(title + ' ' + body)
                 || /cloudflare ray id/i.test(body);
  // Turnstile renders in an iframe; when queryable, click ~30px from its left edge, vertical center.
  const ifr = [...document.querySelectorAll('iframe')].find(f =>
    /challenges\.cloudflare|turnstile/i.test(f.src || '') || /cloudflare|turnstile|security challenge/i.test(f.title || ''));
  let cx = null, cy = null, source = null;
  if (ifr) { const r = ifr.getBoundingClientRect();
    if (r.width > 0 && r.height > 0) { cx = Math.round(r.left + 30); cy = Math.round(r.top + r.height / 2); source = 'iframe'; } }
  if (cx === null && challenge) {
    // full-page interstitial: the widget centers in the viewport; checkbox sits left-of-center.
    cx = Math.round(window.innerWidth / 2 - 130);
    cy = Math.round(window.innerHeight * 0.31);
    source = 'heuristic';
  }
  return {challenge, cleared: !challenge, x: cx, y: cy, source};
}
"""
