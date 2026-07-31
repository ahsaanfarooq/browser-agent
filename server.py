"""browser-agent MCP server (stdio). Tools let Claude Code drive a real, logged-in Chrome.

Every tool runs inside guard(): logs enter/exit + timing, and on ANY failure dumps a
screenshot + HTML + url/title so the error explains itself. Returns {"ok": False, ...}
instead of throwing, so Claude always gets actionable context back.
"""
import time, logging, traceback, asyncio, os, re, json, random, urllib.parse
from contextlib import asynccontextmanager
from mcp.server.fastmcp import FastMCP

# Load .env in the browser-agent dir (OPENAI_API_KEY lives here)
_ba_env = os.path.join(os.path.dirname(__file__), ".env")
if os.path.isfile(_ba_env):
    for _line in open(_ba_env):
        _line = _line.strip()
        if _line and not _line.startswith("#") and "=" in _line:
            _k, _, _v = _line.partition("=")
            os.environ.setdefault(_k.strip(), _v.strip())

import logging_setup
logging_setup.setup()

import config, proxy
import browser as browsermod
import profiles

log  = logging.getLogger("ba.server")
sess = browsermod.Session()

# ---------- idle auto-close (toggleable via browser_idle_autoclose tool) ----------
# Every MCP tool call funnels through FastMCP.call_tool (registered once, in the SDK's
# _setup_handlers(), as the low-level server's call-tool handler) — patching it at the CLASS
# level, before the FastMCP instance below is constructed, gives one choke point that sees ALL
# tools, including the handful that bypass guard() (e.g. browser_status). Hooking guard() instead
# would miss those. (2026-07-10)
#
# Activity is tracked PER PROFILE (one file per profile name), not as a single global timestamp:
# one server.py process spawns per open Claude Code / MCP client session, and different sessions
# can each be active on a DIFFERENT profile at once (2026-07-12, multi-profile phase 1). The
# watchdog sweeps every REGISTERED profile each tick and closes only the ones that are actually
# idle, using each profile's own activity file — it never calls profiles.activate(), so sweeping
# never disturbs whichever profile THIS process's own Claude session is on.
#
# 2026-07-18: default flipped to OFF. MCP tasks can legitimately run far longer than 30 minutes
# (a long browser_do batch, a slow proxy, a human stepping away mid-flow on VNC) and getting
# Chrome killed out from under an in-progress task is worse than the memory it saves — the user
# asked for auto-close removed outright rather than just raised. Idle profiles no longer reclaim
# memory on their own; use browser_stop() manually, or opt back into the watchdog per-session via
# browser_idle_autoclose(enabled=True) if you specifically want it for one session.
#
# Known limitation (inherited from the 2026-07-10 design, not fixed here): _idle_autoclose_enabled
# is per-process. Now that the DEFAULT is off, this mostly just means "if you turn it back on for
# one session, only that session's own sweep tick enforces it" — a sibling process still defaults
# to off unless it too opts in, so it can no longer close a profile out from under you unasked.
_last_activity_ts = time.time()
_idle_autoclose_enabled = False

_orig_fastmcp_call_tool = FastMCP.call_tool


def _activity_file_for(profile_name):
    return f"{config.ACTIVITY_FILE}.{profile_name}"


def _touch_activity(ts=None):
    """Record activity for THIS process's own active profile (config.ACTIVE_PROFILE) — both
    in-process and in that profile's shared activity file, so sibling processes on the SAME
    profile see it too."""
    global _last_activity_ts
    _last_activity_ts = ts if ts is not None else time.time()
    try:
        with open(_activity_file_for(config.ACTIVE_PROFILE), "w") as f:
            f.write(repr(_last_activity_ts))
    except OSError:
        pass


def _read_activity(profile_name):
    """Last known activity timestamp for `profile_name`, or None if it has none on record."""
    try:
        return float(open(_activity_file_for(profile_name)).read().strip())
    except (OSError, ValueError):
        return None


def _last_activity():
    """Most recent activity on THIS process's own active profile, across every process that has
    also been on it: this process's own timestamp, or the shared file's if more recent."""
    shared = _read_activity(config.ACTIVE_PROFILE)
    if shared is None:
        return _last_activity_ts
    return max(shared, _last_activity_ts)


async def _call_tool_tracked(self, name, arguments):
    _touch_activity()
    return await _orig_fastmcp_call_tool(self, name, arguments)


FastMCP.call_tool = _call_tool_tracked


async def _idle_check_once():
    """One sweep tick, for every REGISTERED profile that is running AND idle past
    IDLE_TIMEOUT_SECONDS (per that profile's own activity file): close ONLY the tab(s) THIS MCP
    itself opened there (browsermod.close_own_tabs_or_profile — never another consumer's tab,
    e.g. qwen-bot/chatgpt-api sharing the same profile via the Phase 3 broker). The whole Chrome
    process is only killed if nothing else is left open afterward — a profile another bot is
    actively using is never torn down just because THIS MCP went idle. Never calls
    profiles.activate() — must not disturb config.ACTIVE_PROFILE (whichever profile THIS
    process's own Claude session is actually on). Returns the list of profile names whose Chrome
    process was fully killed (not just a tab closed)."""
    if not _idle_autoclose_enabled:
        return []
    closed = []
    for name, info in profiles.list_profiles().items():
        ports = {k: info[k] for k in ("cdp_port", "display", "vnc_port", "ws_port", "ws_public_port")}
        if not browsermod.profile_is_running(ports):
            continue
        last = _read_activity(name)
        idle_for = (time.time() - last) if last is not None else float("inf")
        if idle_for < config.IDLE_TIMEOUT_SECONDS:
            continue
        log.info("idle_watchdog: %.0fs since last tool call on profile %r (>= %ds) — closing our own tab(s)",
                  idle_for, name, config.IDLE_TIMEOUT_SECONDS)
        try:
            if name == config.ACTIVE_PROFILE:
                async with sess.lock:
                    fully_closed = await browsermod.close_own_tabs_or_profile(name)
            else:
                fully_closed = await browsermod.close_own_tabs_or_profile(name)
        except Exception:
            log.exception("idle_watchdog: closing profile %r failed", name)
            continue
        if fully_closed:
            closed.append(name)
    return closed


async def _sweep_abandoned_blank_tabs_once():
    """#48: on top of the whole-profile idle sweep above, also prune abandoned about:blank
    tabs (target=_blank/window.open() popups nobody ever used, or a duplicate 'owned' tab from a
    sibling process racing ensure() on the same shared profile) on THIS process's own live
    session, if it has one. Independent of _idle_autoclose_enabled — this is a correctness
    cleanup, not the optional whole-profile shutdown feature, so it must not be disabled by the
    same toggle a caller uses to protect a long task from getting its ACTIVE profile closed."""
    if not (sess.context and sess.browser):
        return []
    try:
        if not sess.browser.is_connected():
            return []
    except Exception:
        return []
    async with sess.lock:
        try:
            return await browsermod.close_abandoned_blank_tabs(sess.context, keep=sess.page)
        except Exception:
            log.exception("blank_tab_sweep: failed")
            return []


async def _idle_watchdog():
    """Background loop (started via the lifespan= below): sweeps every registered profile every
    IDLE_CHECK_INTERVAL_SECONDS and closes any that have gone idle — same effect as calling
    browser_stop() on just that profile. This is what lets a profile's public, unauthenticated VNC
    view stay closed by default instead of sitting open indefinitely. Also runs the abandoned-
    blank-tab sweep (#48) every tick, regardless of idle state."""
    while True:
        await asyncio.sleep(config.IDLE_CHECK_INTERVAL_SECONDS)
        await _idle_check_once()
        await _sweep_abandoned_blank_tabs_once()


@asynccontextmanager
async def _lifespan(_app):
    task = asyncio.create_task(_idle_watchdog())
    try:
        yield {}
    finally:
        task.cancel()


# Server-level onboarding, delivered to EVERY client at the initialize handshake — BEFORE its first
# tool call — so a new session drives this MCP expertly and token-efficiently from the start instead
# of rediscovering the rules by fumbling. Kept lean (it lands in the client's prompt). The deep
# manual is browser_guide(); per-site recipes are browser_knowledge('<domain>').
_INSTRUCTIONS = (
    "A real, persistent, logged-in headful Chrome on a residential proxy, shared across sessions. "
    "Drive it SMART and TOKEN-LEAN — read these rules before your first call:\n"
    "1. KNOWLEDGE FIRST: before ANY site, call browser_knowledge('<bare-domain>') to inherit proven "
    "recipes/gotchas; call browser_guide() once for the full operating manual.\n"
    "2. SEE with browser_snapshot (role+name, clickable refs INLINE — read once, act from it), NOT "
    "screenshots: a screenshot costs ~1600 fixed image tokens and has no refs to click — reserve it "
    "for visual checks (captcha, chart, layout bug). Use browser_diff for multi-stage flows (only the "
    "delta) and browser_read_text mode='readable' for articles.\n"
    "3. BATCH a whole flow into ONE browser_do([...]) with wait_for{text|selector}, not one op per "
    "turn — one round-trip, not ten. Save proven flows via browser_save_recipe.\n"
    "4. Replay a site's own API out-of-band with browser_request/browser_fetch once browser_network "
    "shows the endpoint — cheaper than clicking, same auth.\n"
    "5. CONFIRM BY CONVERGENCE: check several signals (url + text + dialog gone) before claiming done.\n"
    "6. IMPROVE THIS MCP: on friction/limitations, browser_learn(...) it (domain='global' for MCP-wide); "
    "browser_maintenance() shows the backlog + how to fix it TEST-FIRST. Use the right tool per job; "
    "don't tunnel on a few."
)

mcp = FastMCP("browser-agent", lifespan=_lifespan, instructions=_INSTRUCTIONS)

# Restore the last-used profile into config before any browser op (survives MCP reconnects).
profiles.bootstrap()


# One-time session orientation: nothing FORCES a new Claude to read browser_guide(), so the first
# tool result of the process carries a pointer to it + the tool hierarchy + the self-improvement
# contract. Fires exactly once per server process (per session), then gets out of the way.
_oriented = False
_status_knowledge_sent = False   # browser_status emits its knowledge block once per process, then stays lean
_ORIENTATION = (
    "👋 First browser-agent call this session. Call browser_guide() once for the full manual. "
    "Tool hierarchy: browser_snapshot (role+name with refs INLINE — read once, act from it) or "
    "browser_aria (native structure) to SEE a page; browser_diff for multi-stage flows (only what "
    "changed); browser_elements/eval when you need more. Before a site: browser_knowledge('<domain>'). "
    "THIS MCP IMPROVES OVER TIME BY ITS USERS: hit friction or a limitation? browser_learn(...) it, "
    "and browser_maintenance() shows the current backlog + how to fix it safely (tests/ TDD harness)."
)


def _orient(d):
    """Attach the one-time orientation pointer to the first dict tool-result of the process."""
    global _oriented
    if not _oriented and isinstance(d, dict):
        _oriented = True
        d.setdefault("orientation", _ORIENTATION)
    return d


async def guard(tag, coro):
    t0 = time.time()
    log.info("▶ %s", tag)
    try:
        res = await coro
        log.info("✓ %s (%dms)", tag, (time.time() - t0) * 1000)
        return _orient(res)
    except Exception as e:
        info = await sess.capture_error(tag, e)
        _friction_bump(tag, e)                       # auto-record recurring pain (no reliance on browser_learn)
        log.error("✗ %s FAILED (%dms): %s | ctx=%s\n%s",
                  tag, (time.time() - t0) * 1000, e, info, traceback.format_exc())
        return _orient({"ok": False, "error": f"{type(e).__name__}: {e}", "context": info,
                "learn_hint": "A failure is a learning moment: once you work around this, call "
                              "browser_learn(domain, title, content, kind='gotcha'|'improvement') so "
                              "future sessions skip it. First check browser_knowledge(domain)."})


def _ref_sel(ref):
    return f'[data-ba-ref="{ref}"]'


# ---------- cross-session shared knowledge (the "recipe store") ----------
# File-backed under /root/browser-agent/knowledge/<domain>.json. Lives WITH the MCP, so every
# Claude that connects inherits it — site recipes, gotchas, and MCP-improvement ideas accumulate
# over time. Domain "global" holds MCP-wide tips + improvement backlog.
KNOWLEDGE_KINDS = ("recipe", "gotcha", "improvement")


def _know_dir():
    d = os.path.join(config.BASE, "knowledge")
    os.makedirs(d, exist_ok=True)
    return d


def _know_norm(domain):
    return re.sub(r"[^a-z0-9._-]", "_", (domain or "").lower().strip()) or "global"


def _know_load(domain):
    f = os.path.join(_know_dir(), _know_norm(domain) + ".json")
    if os.path.exists(f):
        try:
            return json.load(open(f))
        except Exception:
            pass
    return {"domain": _know_norm(domain), "entries": []}


def _know_save(data):
    f = os.path.join(_know_dir(), _know_norm(data["domain"]) + ".json")
    json.dump(data, open(f, "w"), indent=2, ensure_ascii=False)


_NON_DOMAIN_JSON = {"friction.json", "resolved.json"}   # bookkeeping files, not knowledge domains


def _know_domains():
    return sorted(os.path.splitext(f)[0] for f in os.listdir(_know_dir())
                  if f.endswith(".json") and f not in _NON_DOMAIN_JSON)


# ---------- auto-surfaced domain knowledge on first navigate ----------
# 2026-07-13, peer-agent audit finding: browser_knowledge(domain) existed and had the answer to a
# real mistake (fill vs type) the whole session, but nothing surfaces it — it's a separate,
# opt-in tool call a busy agent under time pressure can simply forget, and did. Fix: the FIRST
# navigate to a given bare domain THIS session auto-attaches that domain's saved recipes/gotchas
# to the navigate response itself — no extra round-trip, no separate call to remember. Module-
# global set (not sess-scoped) because it must reset exactly once per MCP server process, which
# IS "per session" here (server.py.py is a fresh process per Claude Code / MCP client connection).
_SURFACED_DOMAINS_THIS_SESSION = set()


def _bare_domain(url):
    try:
        return (urllib.parse.urlparse(url).hostname or "").lower()
    except Exception:
        return ""


def _knowledge_pointer_for(url):
    """First navigate to `url`'s domain this session -> saved recipe/gotcha entries for it (or
    None if there's nothing saved, or we've already surfaced this domain). Only 'recipe' and
    'gotcha' kinds are inlined (not 'improvement' — that's MCP backlog, not site-driving
    guidance), capped at 8 entries so a domain with a long history doesn't bloat every navigate."""
    domain = _bare_domain(url)
    if not domain or domain in _SURFACED_DOMAINS_THIS_SESSION:
        return None
    _SURFACED_DOMAINS_THIS_SESSION.add(domain)
    usable = [e for e in _know_load(domain).get("entries", []) if e.get("kind") in ("recipe", "gotcha")]
    if not usable:
        return None
    return {"domain": _know_norm(domain), "count": len(usable),
            "note": "saved knowledge for this domain from past sessions — read before acting on this site",
            "entries": [{"kind": e.get("kind"), "title": e.get("title"), "content": e.get("content")}
                        for e in usable[:8]]}


# ---------- automatic friction capture ----------
# Recording pain must NOT depend on a busy Claude remembering browser_learn. Every guarded failure
# bumps a persistent counter keyed by op + error-class, so recurring frictions surface themselves
# in browser_maintenance(). Path is a module global so tests can point it at a throwaway file.
FRICTION_FILE = os.path.join(config.BASE, "knowledge", "friction.json")


def _friction_load():
    try:
        return json.load(open(FRICTION_FILE))
    except Exception:
        return {}


# Titles of improvement entries the user/Claude has marked RESOLVED (via browser_learn(resolves=)).
# browser_maintenance filters these out so the backlog shows only OPEN work, not a changelog.
RESOLVED_FILE = os.path.join(config.BASE, "knowledge", "resolved.json")


def _resolved_load():
    try:
        return json.load(open(RESOLVED_FILE))
    except Exception:
        return []


def _resolved_add(title_substr):
    try:
        data = _resolved_load()
        if title_substr and title_substr not in data:
            data.append(title_substr)
            os.makedirs(_know_dir(), exist_ok=True)
            tmp = RESOLVED_FILE + ".tmp"
            json.dump(data, open(tmp, "w"), indent=2, ensure_ascii=False)
            os.replace(tmp, RESOLVED_FILE)
    except Exception as ex:
        log.warning("resolved add failed: %s", ex)


def _friction_is_fresh(entry, stale_days):
    """True if the entry's `last` timestamp is within stale_days (always True if stale_days<=0)."""
    if stale_days <= 0:
        return True
    last = entry.get("last") or ""
    try:
        t = time.mktime(time.strptime(last[:19], "%Y-%m-%d %H:%M:%S"))
        return (time.time() - t) <= stale_days * 86400
    except Exception:
        return True   # unparseable -> keep (don't silently drop)


def _friction_bump(tag, err):
    """Increment the counter for (op, error-class). Best-effort — never raises into the caller."""
    try:
        op = re.split(r"[\s\[]", str(tag or "?"), 1)[0] or "?"
        key = f"{op}|{type(err).__name__}"
        data = _friction_load()
        e = data.get(key) or {"op": op, "error_type": type(err).__name__, "count": 0}
        e["count"] += 1
        e["last"] = time.strftime("%Y-%m-%d %H:%M:%S")
        e["sample"] = str(err)[:200]
        data[key] = e
        os.makedirs(_know_dir(), exist_ok=True)
        tmp = FRICTION_FILE + ".tmp"
        json.dump(data, open(tmp, "w"), indent=2, ensure_ascii=False)
        os.replace(tmp, FRICTION_FILE)
    except Exception as ex:
        log.warning("friction bump failed: %s", ex)


# ---------- captcha solving via 2captcha token API ----------
# We DON'T pixel-click image puzzles. We send 2captcha the sitekey + page URL; their workers
# return a valid response TOKEN, which we inject into the page's response field(s) and trigger.
# Generic across hCaptcha and reCAPTCHA v2. Needs config.twocaptcha_key().
import urllib.parse, urllib.request


def _http_get(url, params, timeout=30):
    q = urllib.parse.urlencode(params)
    with urllib.request.urlopen(f"{url}?{q}", timeout=timeout) as r:
        return json.loads(r.read().decode())


async def _twocaptcha_solve(method, sitekey, pageurl, extra=None, poll_secs=120):
    """Blocking 2captcha flow run off-thread: submit -> poll res.php until token or timeout."""
    key = config.twocaptcha_key()
    if not key:
        raise RuntimeError("no 2captcha API key — set env TWOCAPTCHA_API_KEY or write "
                           f"{config.TWOCAPTCHA_KEY_FILE}")

    def submit():
        p = {"key": key, "method": method, "sitekey": sitekey, "pageurl": pageurl, "json": 1}
        if extra:
            p.update(extra)
        return _http_get(config.TWOCAPTCHA_IN, p)

    res = await asyncio.to_thread(submit)
    if str(res.get("status")) != "1":
        raise RuntimeError(f"2captcha submit refused: {res.get('request')}")
    cap_id = res["request"]

    async def poll():
        waited = 0
        while waited < poll_secs:
            await asyncio.sleep(5)
            waited += 5
            r = await asyncio.to_thread(
                _http_get, config.TWOCAPTCHA_RES,
                {"key": key, "action": "get", "id": cap_id, "json": 1})
            if str(r.get("status")) == "1":
                return r["request"]
            if r.get("request") not in ("CAPCHA_NOT_READY", "CAPTCHA_NOT_READY"):
                raise RuntimeError(f"2captcha error: {r.get('request')}")
        raise RuntimeError(f"2captcha timed out after {poll_secs}s")

    return await poll()


_FILL_JS = """(el, text) => {
    el.focus();
    const tag = el.tagName.toLowerCase();
    if (tag === 'input' || tag === 'textarea') {
        const proto = tag === 'input' ? HTMLInputElement.prototype : HTMLTextAreaElement.prototype;
        Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, text);
        el.dispatchEvent(new Event('input', {bubbles: true}));
        el.dispatchEvent(new Event('change', {bubbles: true}));
        return el.value;
    }
    el.textContent = text;
    el.dispatchEvent(new InputEvent('input', {bubbles: true}));
    return el.textContent;
}"""


# ---------- field targeting + framework-agnostic fill ----------
async def _resolve_target(page, step):
    """Locator for a step that targets {ref} OR {selector} OR {by, target} (no elements()
    round-trip for the latter two). by: css | name | placeholder | aria | label | auto. Survives
    re-renders (resolves live). `selector` support added 2026-07-13 so fill/type share the exact
    same targeting surface as click/hover instead of being the odd ones out in the SAME batched
    steps array — this asymmetry caused a hard validation error mid-task for a peer-agent audit
    session that (reasonably) tried {op:'fill', selector:'...'}."""
    if step.get("ref") is not None:
        loc = page.locator(_ref_sel(step["ref"])).first
        if await loc.count() == 0:
            raise RuntimeError(f"no element with ref={step['ref']} (re-scan elements)")
        return loc
    if step.get("selector"):
        loc = page.locator(step["selector"]).first
        if await loc.count() == 0:
            raise RuntimeError(f"no element for selector {step['selector']!r}")
        return loc
    target = step.get("target")
    if not target:
        raise RuntimeError("field step needs 'ref', 'selector', or 'by'+'target'")
    found = await page.evaluate(browsermod.FIND_FIELD_JS, {"by": step.get("by", "auto"), "target": target})
    if not found:
        raise RuntimeError(f"no field matched by={step.get('by','auto')} target={target!r}")
    return page.locator('[data-ba-target="1"]').first


def _click_text_error(text, hit):
    """Build a clear, actionable error for a click_text/click{text} miss — 0 matches, or an
    AMBIGUOUS match (2+ visible elements share the label). For the ambiguous case, list enough
    about each candidate (tag/role/text/coords) that the caller can either narrow `text` or pass
    `nth` (0-indexed into this same candidate order) to resolve deterministically, instead of
    falling back to click_xy's fragile raw pixel coordinates."""
    matches = hit.get("matches", 0)
    if matches == 0:
        return RuntimeError(f'no visible element with text "{text}"')
    cands = hit.get("candidates", [])
    listing = "; ".join(f"[{i}] {c['tag']}{'[role='+c['role']+']' if c.get('role') else ''} "
                        f"\"{c['text']}\" @({c['x']},{c['y']})" for i, c in enumerate(cands))
    return RuntimeError(f'ambiguous text "{text}" matched {matches} visible elements — '
                        f'narrow the text or pass nth (0-indexed): {listing}')


_SENSITIVE_HEADER_NAMES = {"cookie", "authorization", "set-cookie", "proxy-authorization"}


def _redact_network_entry(entry, reveal_auth):
    """Redact Cookie/Authorization/Set-Cookie header VALUES to just a length marker unless
    reveal_auth=True — the buffer itself (browser.attach_network) always captures them in full via
    all_headers(), so redaction is purely a dump-time transcript-safety concern, never a capture
    gap. Leaves everything else (method, url, status, bodies, other headers) untouched."""
    if reveal_auth:
        return entry
    out = dict(entry)
    for key in ("request_headers", "response_headers"):
        headers = out.get(key)
        if not headers:
            continue
        out[key] = {hk: (f"<redacted, {len(hv)} chars>" if hk.lower() in _SENSITIVE_HEADER_NAMES else hv)
                    for hk, hv in headers.items()}
    return out


def _dump_network(resource_types=None, url_contains="", limit=100, reveal_auth=False):
    """Filter+redact sess.network_log for browser_network / the browser_do 'network' op. Defaults
    to resource_type in {xhr, fetch, document} — pass resource_types=['all'] to see everything
    (images/scripts/fonts/analytics beacons included). Newest-first."""
    types = {t.lower() for t in resource_types} if resource_types else {"xhr", "fetch", "document"}
    wide = "all" in types
    entries = list(reversed(sess.network_log))
    if not wide:
        entries = [e for e in entries if e.get("resource_type") in types]
    if url_contains:
        uc = url_contains.lower()
        entries = [e for e in entries if uc in (e.get("url") or "").lower()]
    entries = entries[:max(1, min(limit, 300))]
    return [_redact_network_entry(e, reveal_auth) for e in entries]


async def _robust_fill(page, loc, text):
    """Framework-agnostic fill (React + Angular + contenteditable). Focus, select-all, delete, then
    keyboard.insert_text — a REAL input event both React and Angular form models register — fast
    (single op, not char-by-char). Falls back to the native value-setter if keystrokes don't take."""
    try:
        await loc.scroll_into_view_if_needed(timeout=2500)
    except Exception:
        pass
    try:
        await loc.click(timeout=3000)
    except Exception:
        await loc.focus()
    await page.keyboard.press("Control+a")
    await page.keyboard.press("Delete")
    if text:
        await page.keyboard.insert_text(text)
    val = await loc.evaluate("el => el.value !== undefined ? el.value : (el.innerText || '')")
    if (not val) and text:                                  # keystrokes didn't take — native fallback
        val = await loc.evaluate(_FILL_JS, text)
    return val


# ---------- executable recipes (parameterized browser_do macros, stored on the box) ----------
def _recipe_dir():
    d = os.path.join(config.BASE, "knowledge", "recipes")
    os.makedirs(d, exist_ok=True)
    return d


def _recipe_path(name):
    safe = re.sub(r"[^a-z0-9._:-]", "_", (name or "").lower().strip())
    return os.path.join(_recipe_dir(), safe + ".json")


def _json_path_get(obj, path):
    """Extract a value from `obj` via a minimal dotted-path (JSONPath-lite): optional leading '$.',
    dotted keys, and array indices like foo[0].bar. Returns (found: bool, value) — never raises, so
    the caller decides how to report a miss (2026-07-13, recipe-chaining audit: a capture path that
    doesn't resolve must be a loud error, not a silently-empty value)."""
    path = (path or "").strip()
    if path in ("$", ""):
        return True, obj
    if path.startswith("$."):
        path = path[2:]
    cur = obj
    for part in path.split("."):
        if not part:
            continue
        m = re.match(r"^([^\[\]]*)((?:\[\d+\])*)$", part)
        if not m:
            return False, None
        key, idxs = m.group(1), m.group(2)
        if key:
            if isinstance(cur, dict) and key in cur:
                cur = cur[key]
            else:
                return False, None
        for idx in re.findall(r"\[(\d+)\]", idxs):
            i = int(idx)
            if isinstance(cur, list) and -len(cur) <= i < len(cur):
                cur = cur[i]
            else:
                return False, None
    return True, cur


_PLACEHOLDER_RE = re.compile(r"\{\{([^}]+)\}\}")


def _resolve_step(step, args, captured):
    """Substitute {{key}} (from `args`, call-time params) and {{captured.name}} (from a PRIOR
    step's `capture`, this run only) placeholders in one step, recursively through nested
    dicts/lists. Namespaced captured.* rather than letting captured values silently shadow same-
    named args (or vice versa) — explicit beats ambiguous when reading a recipe back later.

    Raises RuntimeError if ANY placeholder can't be resolved, rather than leaving the literal
    '{{...}}' text in place. (2026-07-13, recipe-chaining audit, confirmed live: a 2-step recipe
    with an unresolved {{chain_id}} in step 2's URL didn't error — it silently left the literal
    string, which then got URL-encoded into '%7B%7Bchain_id%7D%7D' in the real outgoing request.
    That's a worse failure mode than a loud one: a recipe author could easily not notice their
    chaining assumption never actually worked.)"""
    def sub_str(s):
        def repl(m):
            expr = m.group(1).strip()
            if expr.startswith("captured."):
                name = expr[len("captured."):]
                if name in captured:
                    return str(captured[name])
                raise RuntimeError(
                    f"unresolved placeholder {{{{{expr}}}}} — no captured value '{name}' yet "
                    f"(captured so far this run: {list(captured)}; capture happens AFTER the "
                    f"step that produces it runs, so a later step must reference it)")
            if expr in args:
                return str(args[expr])
            raise RuntimeError(
                f"unresolved placeholder {{{{{expr}}}}} — no arg '{expr}' was passed "
                f"(args given: {list(args)}); did you mean {{{{captured.{expr}}}}}?")
        return _PLACEHOLDER_RE.sub(repl, s)

    def walk(o):
        if isinstance(o, str):
            return sub_str(o)
        if isinstance(o, list):
            return [walk(x) for x in o]
        if isinstance(o, dict):
            return {k: walk(v) for k, v in o.items()}
        return o

    return walk(step)


async def _neutralize_overlays(page, loc, cx, cy):
    """If a higher-stacked element overlays the target at (cx,cy) — a common SPA pattern
    (e.g. LinkedIn's full-width z-index:500 modal-outlet div with pointer-events:auto) — a
    trusted click lands on the OVERLAY, not the target, so the button 'does nothing'. Walk
    document.elementFromPoint and set pointer-events:none on each interceptor until the target
    (or a descendant/ancestor) is on top. Best-effort; never raises."""
    try:
        handle = await loc.element_handle(timeout=1500)
        if not handle:
            return
        await page.evaluate(
            """(args) => { const el = args[0], cx = args[1], cy = args[2];
                for (let i = 0; i < 6; i++) {
                    const top = document.elementFromPoint(cx, cy);
                    if (!top || top === el || el.contains(top) || top.contains(el)) break;
                    top.style.pointerEvents = 'none';
                } }""",
            [handle, cx, cy])
    except Exception:
        pass


async def _hit_report(page, loc, cx, cy):
    """After overlay-neutralization, check whether a click at (cx,cy) will actually land on the
    TARGET. Returns a descriptor of the intercepting element if the point is still covered by a
    FOREIGN element we couldn't clear (a cross-origin consent/ad overlay, a modal backdrop) —
    a trusted CDP click then silently hits that instead of the target and the tool would otherwise
    report a false-positive ok:true (audited 2026-07-15: Guardian CMP overlay ate a nav click,
    tool said success, page never moved). None when the target is genuinely on top. Never raises."""
    try:
        handle = await loc.element_handle(timeout=1000)
        if not handle:
            return None
        return await page.evaluate(
            """(args) => { const el = args[0], cx = args[1], cy = args[2];
                const top = document.elementFromPoint(cx, cy);
                if (!top || top === el || el.contains(top) || top.contains(el)) return null;
                const cls = (top.className && typeof top.className === 'string')
                    ? '.' + top.className.trim().split(/\\s+/).slice(0, 2).join('.') : '';
                return { intercepted_by: top.tagName.toLowerCase() + (top.id ? '#' + top.id : '') + cls,
                         cross_origin_iframe: top.tagName === 'IFRAME' }; }""",
            [handle, cx, cy])
    except Exception:
        return None


async def _do_step(page, step):
    """Execute ONE step of a browser_do batch and return its result dict. Generic, site-agnostic."""
    op = step.get("op")
    if op == "navigate":
        r = await browsermod.goto_with_retry(page, step["url"],
                                             wait_until=step.get("wait_until", "domcontentloaded"))
        out = {"op": op, "ok": True, "url": r["url"], "attempts": r["attempts"],
                **({"timed_out": True} if r.get("timed_out") else {}),
                **({"download_started": True, "note": r["note"]} if r.get("download_started") else {})}
        know = _knowledge_pointer_for(r["url"])
        if know:
            out["knowledge"] = know
        return out
    if op == "fill":
        loc = await _resolve_target(page, step)          # {ref} or {selector} or {by,target}
        val = await _robust_fill(page, loc, step.get("text", ""))   # React + Angular safe
        if step.get("submit"):
            await page.keyboard.press("Enter"); await page.wait_for_timeout(500)
        return {"op": op, "ok": True, "value": val}
    if op == "type":
        loc = await _resolve_target(page, step)
        await sess.human_type(loc, step["text"])
        if step.get("submit"):
            await page.keyboard.press("Enter"); await page.wait_for_timeout(500)
        return {"op": op, "ok": True}
    if op == "click":
        # click by {ref} | {selector} | {text} | {by,target}; ALWAYS scrolls into view first
        if step.get("text") is not None and step.get("ref") is None and not step.get("selector") and not step.get("target"):
            hit = await sess.click_text(step["text"], exact=step.get("exact", True), nth=step.get("nth"))
            if not hit["clicked"]:
                raise _click_text_error(step["text"], hit)
            await page.wait_for_timeout(300)
            return {"op": op, "ok": True, "text": step["text"], "matches": hit["matches"]}
        if step.get("selector"):
            loc = page.locator(step["selector"]).first
            if await loc.count() == 0:
                raise RuntimeError(f"no element for selector {step['selector']!r}")
        else:
            loc = await _resolve_target(page, step)
        disabled = await loc.evaluate(
            "el => el.disabled === true || el.getAttribute('aria-disabled') === 'true'")
        if disabled:
            return {"op": op, "ok": False, "disabled": True,
                    "note": "target is disabled — a prerequisite (checkbox/required field) is unmet"}
        try:
            await loc.scroll_into_view_if_needed(timeout=2500)
        except Exception:
            pass
        box = await loc.bounding_box()
        resp = {"op": op, "ok": True, "ref": step.get("ref"), "selector": step.get("selector")}
        if box:
            cx, cy = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
            await _neutralize_overlays(page, loc, cx, cy)   # clear any z-index interceptor over the target
            hit = await _hit_report(page, loc, cx, cy)      # then confirm the click will actually reach it
            await sess.human_click_xy(cx, cy)
            if hit:
                # Don't lie: the click landed on a foreign overlay, not the target. Flag it loudly so
                # the agent dismisses the overlay and re-verifies instead of drifting off-task.
                resp["occluded"] = True
                resp["intercepted_by"] = hit["intercepted_by"]
                resp["warning"] = (
                    f"click likely did NOT reach the target — a foreign overlay ({hit['intercepted_by']}) "
                    "is covering it" + (" (cross-origin iframe — can't auto-clear)" if hit.get("cross_origin_iframe") else "")
                    + ". Dismiss it first (screenshot to find its close/accept button, then browser_click_xy), "
                    "then retry. Verify the result with a screenshot — do NOT assume this click worked.")
        else:
            # No bounding box = the element isn't rendered (display:none / collapsed / zero-size).
            # human_click's DOM-dispatch fallback may fire el.click() and return, but on a hidden
            # control that often does nothing — warn rather than claim a clean success.
            await sess.human_click(loc)
            resp["hidden"] = True
            resp["warning"] = ("target had no on-screen box (hidden/collapsed/zero-size) — the click was "
                               "dispatched but may not have taken effect. Verify with a screenshot; the "
                               "element may need a parent expanded or a scroll first.")
        await page.wait_for_timeout(300)
        return resp
    if op == "hover":
        # Real mouse MOVE to an element's center (no click) — reveals hover-gated controls such as
        # a chip's remove "X" (CSS :hover). Follow with an eval to read the revealed control's coords,
        # then click_xy it. Targets by {ref|selector|text|by,target}.
        if step.get("selector"):
            loc = page.locator(step["selector"]).first
            if await loc.count() == 0:
                raise RuntimeError(f"no element for selector {step['selector']!r}")
        elif step.get("text") is not None and step.get("ref") is None and not step.get("target"):
            found = await page.evaluate(
                """(t) => { const el = [...document.querySelectorAll('*')].find(e =>
                    e.childElementCount === 0 && (e.innerText || '').trim() === t &&
                    e.getBoundingClientRect().width > 0);
                  if (!el) return false;
                  el.scrollIntoView({block: 'center'});
                  document.querySelectorAll('[data-ba-hover]').forEach(n => n.removeAttribute('data-ba-hover'));
                  el.setAttribute('data-ba-hover', '1'); return true; }""", step["text"])
            if not found:
                raise RuntimeError(f'no visible element with text "{step["text"]}"')
            loc = page.locator('[data-ba-hover="1"]').first
        else:
            loc = await _resolve_target(page, step)
        try:
            await loc.scroll_into_view_if_needed(timeout=2500)
        except Exception:
            pass
        box = await loc.bounding_box()
        if not box:
            raise RuntimeError("hover target has no bounding box")
        await page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2,
                              steps=random.randint(6, 12))
        await page.wait_for_timeout(step.get("settle", 450))
        return {"op": op, "ok": True}
    if op == "select":
        # {option, open?, native_name?} — native <select> / radio (JS) or custom dropdown (open+pick)
        res = await page.evaluate(browsermod.SELECT_JS,
                                  {"option": step["option"], "native_name": step.get("native_name")})
        if res.get("done"):
            await page.wait_for_timeout(300)
            return {"op": op, "ok": True, "mode": res["done"], "value": res.get("value")}
        if step.get("open"):                                 # custom dropdown: open trigger first
            await sess.click_text(step["open"], exact=step.get("open_exact", False))
            await page.wait_for_timeout(700)
        coords = await page.evaluate(browsermod.CLICK_OPTION_JS, step["option"])
        if not coords:
            raise RuntimeError(f"could not find option {step['option']!r} (try adding 'open': '<trigger text>')")
        await sess.human_click_xy(coords["x"], coords["y"]); await page.wait_for_timeout(300)
        return {"op": op, "ok": True, "mode": "dropdown", "value": step["option"]}
    if op == "fill_form":
        # batch: fields:[{by,target,text} | {select:{option,open?,native_name?}} | {ref,text}]
        out = []
        for f in step.get("fields", []):
            if "select" in f:
                out.append(await _do_step(page, {"op": "select", **f["select"]}))
            else:
                out.append(await _do_step(page, {"op": "fill", **f}))
        return {"op": op, "ok": True, "filled": out}
    if op == "extract":
        # queries: {name: regex} -> {name: firstMatch|null}; reads body innerText
        text = await page.evaluate("() => document.body.innerText.replace(/\\s+/g,' ')")
        out = {}
        for name, pat in (step.get("queries") or {}).items():
            try:
                m = re.search(pat, text, re.I)
                out[name] = (m.group(1) if (m and m.groups()) else (m.group(0) if m else None))
            except re.error as e:
                out[name] = f"<bad regex: {e}>"
        return {"op": op, "ok": True, "data": out}
    if op == "cloudflare":
        info = await page.evaluate(browsermod.CLOUDFLARE_JS)
        if info.get("cleared"):
            return {"op": op, "ok": True, "cleared": True, "note": "no challenge present"}
        if info.get("x") is not None:
            await sess.human_click_xy(info["x"], info["y"])
        # wait up to ~22s for it to clear
        from playwright.async_api import TimeoutError as PWTimeout
        try:
            await page.wait_for_function(
                "() => !/just a moment|verify you are human|checking your browser/i.test(document.title)"
                " && !/cloudflare ray id/i.test((document.body && document.body.innerText) || '')",
                timeout=22000)
            cleared = True
        except PWTimeout:
            cleared = False
        return {"op": op, "ok": cleared, "cleared": cleared, "clicked": [info.get("x"), info.get("y")],
                "source": info.get("source"),
                "note": None if cleared else "still challenged — may need a screenshot to locate the checkbox"}
    if op == "wait_for":
        # Proceed the instant a condition holds, instead of guessing wait{ms}. Poll for text or a
        # CSS selector to APPEAR (default) or disappear (gone=true). Returns matched=false on timeout
        # (does NOT raise — so a batch keeps going and you can branch on the result).
        from playwright.async_api import TimeoutError as PWTimeout
        timeout = min(max(step.get("timeout", 8000), 100), 30000)
        gone = step.get("gone", False)
        try:
            if step.get("selector"):
                state = "detached" if gone else "visible"
                await page.wait_for_selector(step["selector"], state=state, timeout=timeout)
            elif step.get("text"):
                has = ("!" if gone else "") + (
                    "[...document.querySelectorAll('*')].some(e => e.childElementCount===0 && e.innerText && "
                    "e.getBoundingClientRect().width>0 && e.innerText.includes(t))")
                await page.wait_for_function(f"(t) => {has}", arg=step["text"], timeout=timeout)
            else:
                raise RuntimeError("wait_for needs 'text' or 'selector'")
            return {"op": op, "ok": True, "matched": True}
        except PWTimeout:
            return {"op": op, "ok": True, "matched": False, "timed_out": True}
    if op == "click_text":
        hit = await sess.click_text(step["text"], exact=step.get("exact", True), nth=step.get("nth"))
        if not hit["clicked"]:
            raise _click_text_error(step["text"], hit)
        await page.wait_for_timeout(300)
        return {"op": op, "ok": True, "text": step["text"], "matches": hit["matches"]}
    if op == "click_xy":
        await sess.human_click_xy(step["x"], step["y"]); await page.wait_for_timeout(300)
        return {"op": op, "ok": True, "xy": [step["x"], step["y"]]}
    if op == "press":
        await page.keyboard.press(step["key"]); await page.wait_for_timeout(200)
        return {"op": op, "ok": True, "key": step["key"]}
    if op == "scroll":
        await page.mouse.wheel(step.get("dx", 0), step.get("dy", 600)); await page.wait_for_timeout(300)
        return {"op": op, "ok": True}
    if op == "wait":
        await page.wait_for_timeout(min(max(step.get("ms", 1000), 0), 30000))
        return {"op": op, "ok": True}
    if op == "eval":
        expr = step["js"].strip()
        wrapped = expr if (expr.startswith("(") or "return" not in expr) else f"() => {{ {expr} }}"
        try:
            return {"op": op, "ok": True, "result": await page.evaluate(wrapped)}
        except Exception:
            return {"op": op, "ok": True, "result": await page.evaluate(f"() => ({expr})")}
    if op == "read":
        if step.get("mode") == "readable":
            await browsermod.ensure_helpers(page)
            res = await page.evaluate("(n) => window.__ba.readable(n)", step.get("max_chars", 8000))
            return {"op": op, "ok": True, "mode": "readable", "chars": res["chars"], "text": res["text"]}
        sel = step.get("selector", "")
        txt = (await page.locator(sel).first.inner_text(timeout=8000)) if sel \
            else (await page.evaluate("() => document.body.innerText"))
        return {"op": op, "ok": True, "chars": len(txt), "text": txt[:8000]}
    if op == "fetch":
        # GET a URL bypassing the PAGE's CSP (opens a throwaway tab), using the logged-in session.
        # Use for reading an API / gviz endpoint / JSON that in-page fetch() can't (CSP "Failed to fetch").
        res = await browsermod.ctx_fetch(page, step["url"], timeout=step.get("timeout", 30000))
        return {"op": op, **res}
    if op == "download":
        # Save a URL to disk via the browser's download capture (works where navigate throws
        # "Download is starting"), session cookies included. Returns the local path.
        res = await browsermod.download_url(page, step["url"], config.DOWNLOAD_DIR,
                                            filename=step.get("filename"), timeout=step.get("timeout", 60000))
        return {"op": op, "ok": True, **res}
    if op == "request":
        # Out-of-band HTTP request (any method+body), same cookies+proxy as the browser, no CSP.
        res = await browsermod.http_request(page.context, step["method"], step["url"],
                                            body=step.get("body"), json_body=step.get("json_body"),
                                            headers=step.get("headers"), timeout=step.get("timeout", 30000))
        return {"op": op, **res}
    if op == "network":
        entries = _dump_network(resource_types=step.get("resource_types"),
                                url_contains=step.get("url_contains", ""),
                                limit=step.get("limit", 100),
                                reveal_auth=step.get("reveal_auth", False))
        return {"op": op, "ok": True, "count": len(entries),
                "total_buffered": len(sess.network_log), "entries": entries}
    if op == "has_text":
        found = await page.evaluate(
            """({text, exact}) => [...document.querySelectorAll('*')].some(e =>
                e.childElementCount===0 && e.innerText && e.getBoundingClientRect().width>0 &&
                (exact ? e.innerText.trim()===text : e.innerText.toLowerCase().includes(text.toLowerCase())))""",
            {"text": step["text"], "exact": step.get("exact", False)})
        return {"op": op, "ok": True, "found": found, "text": step["text"]}
    if op == "elements":
        await browsermod.ensure_helpers(page)
        res = await page.evaluate("(c) => window.__ba.scan(c)", step.get("contains") or "")
        return {"op": op, "ok": True, "gen": res["gen"], "count": res["count"], "elements": res["elements"]}
    if op == "snapshot":
        await browsermod.ensure_helpers(page)
        res = await page.evaluate("(n) => window.__ba.snapshot(n)", step.get("max_lines", 400))
        return {"op": op, "ok": True, "gen": res["gen"], "lines": res["lines"], "snapshot": res["text"]}
    if op == "snapshot_diff":
        await browsermod.ensure_helpers(page)
        res = await page.evaluate("(n) => window.__ba.snapshotDiff(n)", step.get("max_lines", 400))
        return {"op": op, "ok": True, "gen": res["gen"], "added_count": res["added_count"],
                "removed_count": res["removed_count"], "added": res["added"], "removed": res["removed"]}
    if op == "screenshot":
        if step.get("ref") is not None or step.get("selector"):
            await browsermod.ensure_helpers(page)
        path = os.path.join(config.SHOT_DIR, time.strftime("%Y%m%d_%H%M%S") + ".png")
        await browsermod.screenshot(page, path, full_page=step.get("full_page", False),
                                    selector=step.get("selector"), ref=step.get("ref"))
        return {"op": op, "ok": True, "path": path}
    if op == "upload":
        # Set a local file on a file input directly (no native picker needed). selector defaults to
        # the first input[type=file]; pass a more specific one (e.g. 'input[type=file][accept*=image]')
        # when a form has several. Playwright sets files on the hidden input, so no need to click the
        # visible 'Upload' button first.
        sel = step.get("selector") or 'input[type="file"]'
        loc = page.locator(sel).first
        if await loc.count() == 0:
            raise RuntimeError(f"no file input for selector {sel!r}")
        paths = step.get("path") or step.get("paths")
        await loc.set_input_files(paths)
        await page.wait_for_timeout(step.get("settle", 1800))
        return {"op": op, "ok": True, "uploaded": paths, "selector": sel}
    if op == "rich_text":
        # Insert text into a ProseMirror/Slate/contenteditable RICH editor that scrambles browser_type
        # (chars interleave / words truncate). {lines:[...] | text, bulleted?, selector?, clear?, pace?}.
        # Method: click to focus -> optionally enable the editor's bullet list -> per line:
        # execCommand('insertText') (atomic, never scrambles) then a REAL CDP Enter (creates the next
        # <li>/paragraph; a synthetic Enter is ignored by ProseMirror). Paced so lines don't merge.
        sel = step.get("selector") or '[role="textbox"][contenteditable="true"]'
        loc = page.locator(sel).first
        if await loc.count() == 0:
            raise RuntimeError(f"no rich-text editor for selector {sel!r}")
        try:
            await loc.scroll_into_view_if_needed(timeout=2500)
        except Exception:
            pass
        box = await loc.bounding_box()
        if box:
            await sess.human_click_xy(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        await page.wait_for_timeout(200)
        if step.get("clear"):
            await page.evaluate(
                "(s)=>{const b=document.querySelector(s); if(b){b.focus();"
                "document.execCommand('selectAll',false,null);document.execCommand('delete',false,null);}}", sel)
            await page.wait_for_timeout(150)
        if step.get("bulleted"):
            await page.evaluate(
                "()=>{const b=[...document.querySelectorAll('button')].find(b=>"
                "/bullet(ed)? list|^bullets?$/i.test(b.getAttribute('aria-label')||'')); if(b) b.click();}")
            await page.wait_for_timeout(250)
        lines = step.get("lines")
        if lines is None:
            t = step.get("text", "")
            lines = t.split("\n") if isinstance(t, str) else []
        pace = min(max(step.get("pace", 550), 0), 3000)
        await page.evaluate("(s)=>{const b=document.querySelector(s); if(b) b.focus();}", sel)
        for i, line in enumerate(lines):
            if i > 0:
                await page.keyboard.press("Enter")
                await page.wait_for_timeout(pace)
            await page.evaluate("(txt)=>{document.execCommand('insertText', false, txt);}", line)
            await page.wait_for_timeout(pace)
        info = await page.evaluate(
            "(s)=>{const b=document.querySelector(s); return b?{li:b.querySelectorAll('li').length,"
            "text:(b.innerText||'').slice(0,200)}:null;}", sel)
        return {"op": op, "ok": True, "lines": len(lines),
                "li": (info or {}).get("li"), "preview": (info or {}).get("text")}
    if op == "click_smart":
        # Robust click-by-accessible-name + TRUSTED gesture + auto-retry-after-reload. For controls that
        # ignore synthetic clicks (SPA anchor-triggered flows like LinkedIn's openSDUIApplyFlow Apply link).
        # {name|text, expect?(selector or substring meaning success), settle?, retry_reload?}.
        name = step.get("name") or step.get("text")
        if not name:
            raise RuntimeError("click_smart needs 'name' (accessible name / visible label)")
        expect = step.get("expect")
        settle = min(max(step.get("settle", 1500), 200), 15000)
        find_js = (
            "(name)=>{const norm=s=>(s||'').replace(/\\s+/g,' ').trim().toLowerCase();"
            "const want=norm(name); let best=null,bs=-1;"
            "for(const el of document.querySelectorAll('button,[role=button],a')){"
            "const r=el.getBoundingClientRect(); if(r.width<=0||r.height<=0) continue;"
            "const al=norm(el.getAttribute('aria-label')),tx=norm(el.innerText); let s=-1;"
            "if(al===want||tx===want) s=4; else if(al&&(al.includes(want)||want.includes(al))) s=3;"
            "else if(tx&&tx.includes(want)) s=2; if(s>bs){bs=s; best=el;}}"
            "if(!best) return null; best.scrollIntoView({block:'center'});"
            "const r=best.getBoundingClientRect();"
            "const cx=Math.round(r.x+r.width/2),cy=Math.round(r.y+r.height/2);"
            "for(let i=0;i<6;i++){const top=document.elementFromPoint(cx,cy);"
            "if(!top||top===best||best.contains(top)||top.contains(best))break; top.style.pointerEvents='none';}"
            "return {x:cx,y:cy,tag:best.tagName,aria:best.getAttribute('aria-label')||'',"
            "txt:(best.innerText||'').trim().slice(0,40)};}")
        dialog_js = "() => !!document.querySelector('[role=dialog],[role=alertdialog]')"
        async def _success():
            if expect:
                return await page.evaluate(
                    "(e)=>{ if(document.querySelector(e)) return true; return "
                    "[...document.querySelectorAll('*')].some(n=>n.childElementCount===0 &&"
                    "(n.innerText||'').includes(e) && n.getBoundingClientRect().width>0); }", expect)
            return await page.evaluate(dialog_js)
        url0 = page.url
        dialog0 = await page.evaluate(dialog_js)
        attempts = []
        for attempt in range(2):
            coords = await page.evaluate(find_js, name)
            if not coords:
                attempts.append({"attempt": attempt, "found": False})
                break
            await sess.human_click_xy(coords["x"], coords["y"])
            await page.wait_for_timeout(settle)
            changed = await _success() or page.url != url0 or \
                ((not dialog0) and await page.evaluate(dialog_js))
            attempts.append({"attempt": attempt, "clicked": coords, "changed": bool(changed)})
            if changed:
                return {"op": op, "ok": True, "clicked": coords, "attempts": attempts}
            if not step.get("retry_reload", True):
                break
            try:                                    # reload once: SPA anchors often re-render as a real button
                await page.reload(wait_until="domcontentloaded", timeout=45000)
            except Exception:
                pass
            await page.wait_for_timeout(2500)
        return {"op": op, "ok": False, "attempts": attempts,
                "note": "clicked but no dialog / URL change / expected element appeared"}
    if op == "click_shadow":
        # Click a control that lives inside a SHADOW DOM (LinkedIn's connect/invite modal, many
        # web-component widgets) where querySelector / click_text / has_text CANNOT see it
        # (document.body.innerText won't even contain its text). Recursively pierce every shadow
        # root to find a clickable whose innerText or aria-label matches, then click_xy its center
        # (a pixel click routes INTO shadow DOM). {text|aria, exact?(default true), settle?}.
        target = step.get("text") or step.get("aria")
        if not target:
            raise RuntimeError("click_shadow needs 'text' or 'aria'")
        coords = await page.evaluate(
            """(args) => { const tl = args.t.toLowerCase(), exact = args.exact; const hits = [];
                const walk = (root) => {
                    for (const el of root.querySelectorAll('button,[role=button],a,[role=menuitem],[role=tab],input[type=submit],input[type=button]')) {
                        const lab = (el.innerText || el.getAttribute('aria-label') || el.value || '').trim();
                        if (!lab) continue;
                        const m = exact ? lab.toLowerCase() === tl : lab.toLowerCase().includes(tl);
                        const r = el.getBoundingClientRect();
                        if (m && r.width > 0 && r.height > 0 && !el.disabled)
                            hits.push({x: Math.round(r.x + r.width / 2), y: Math.round(r.y + r.height / 2), area: r.width * r.height});
                    }
                    for (const el of root.querySelectorAll('*')) if (el.shadowRoot) walk(el.shadowRoot);
                };
                walk(document);
                hits.sort((a, b) => a.area - b.area);   // tightest match = the actual button, not a wrapper
                return hits[0] || null;
            }""",
            {"t": target, "exact": step.get("exact", True)})
        if not coords:
            raise RuntimeError(f"click_shadow: no shadow-DOM clickable matching {target!r}")
        await sess.human_click_xy(coords["x"], coords["y"])
        await page.wait_for_timeout(step.get("settle", 400))
        return {"op": op, "ok": True, "clicked": [coords["x"], coords["y"]]}
    raise RuntimeError(f"unknown op '{op}'")


# ------------------------------------------------------------------ tools

async def _run_steps(page, steps, tag_prefix="do", extra=None, args=None):
    """Execute an ordered list of browser_do steps, returning results[] (same index). Shared by
    browser_do and browser_run_recipe. A step with `optional: True` that RAISES is recorded as a
    failed result and the batch continues; any other raising step STOPS the batch (returns the
    partial results + failed_at/error). `extra` is merged into whichever dict is returned.

    `args` (call-time params, e.g. from browser_run_recipe) and a per-run `captured` scope are
    resolved into EACH step just before it executes — never upfront — so step N can reference a
    value step N-1 just produced. A step may declare `capture: {name: "$.path.in.response"}` to
    pull a value out of its own result (evaluated against the result's parsed `json` when present,
    e.g. from a `request`/`fetch` op — else the raw result dict) into `captured[name]`; later steps
    reference it as `{{captured.name}}` (namespaced, so it never collides with a same-named arg).
    (2026-07-13, recipe-chaining audit: the missing piece for 'create a resource, then use the ID
    the server just assigned it' — SendPulse's create-trigger -> fetch-chain -> save-chain flow.)"""
    extra = extra or {}
    args = args or {}
    captured = {}
    results = []
    for i, step in enumerate(steps):
        try:
            resolved = _resolve_step(step, args, captured)
            result = await _do_step(page, resolved)
            results.append(result)
            cap_spec = resolved.get("capture")
            if cap_spec:
                body = result.get("json", result) if isinstance(result, dict) else result
                for name, path in cap_spec.items():
                    found, value = _json_path_get(body, path)
                    if not found:
                        raise RuntimeError(
                            f"capture '{name}' failed — path {path!r} not found in step {i} "
                            f"({resolved.get('op')})'s result "
                            f"({'parsed json body' if isinstance(result, dict) and 'json' in result else 'result dict'})")
                    captured[name] = value
        except Exception as e:
            if step.get("optional"):
                results.append({"op": step.get("op"), "ok": False, "optional": True,
                                "error": f"{type(e).__name__}: {e}"})
                continue
            info = await sess.capture_error(f"{tag_prefix}[{i}]:{step.get('op')}")
            return {"ok": False, "failed_at": i, "op": step.get("op"),
                    "error": f"{type(e).__name__}: {e}", "context": info, "results": results,
                    **({"captured": captured} if captured else {}), **extra}
    return {"ok": True, "count": len(results), "url": page.url, "results": results,
           **({"captured": captured} if captured else {}), **extra}


@mcp.tool()
async def browser_do(steps: list) -> dict:
    """Run a SEQUENCE of actions in ONE call (one round-trip) — the fast, human-like way to act.
    `steps` is an ordered list of {op, ...args}. Ops (call browser_guide for per-op detail/examples):
      navigate{url,wait_until?}  fill{ref|selector|by,target,text,submit?}  type{ref|selector|by,target,text,submit?}
      select{option,open?,open_exact?,native_name?}  fill_form{fields:[...]}
      click{ref|selector|text|by,target,exact?,nth?}  hover{ref|selector|text|by,target}
      click_text{text,exact?,nth?}  click_xy{x,y}  press{key}
      scroll{dx?,dy?}  wait{ms}  wait_for{text|selector,gone?,timeout?}  eval{js}
      read{selector?|mode:'readable'}  has_text{text,exact?}  elements{contains?}  snapshot{max_lines?}
      snapshot_diff{max_lines?}  screenshot{full_page?|ref|selector}  extract{queries:{name:regex}}
      upload{path,selector?}  fetch{url}  download{url,filename?}  cloudflare{}
      rich_text{lines|text,bulleted?,selector?,clear?,pace?}  click_smart{name,expect?,retry_reload?}
      click_shadow{text|aria,exact?}

    GOLDEN RULES (read this, not just browser_guide, before your first call — these are the
    mistakes that actually cost time):
    - fill vs type: use `fill` for PLAIN inputs — it clears + sets atomically via a real input
      event (React AND Angular register it), is a single fast op, and its return value ECHOES
      what it actually set (that IS your confirmation, no extra read needed). Use `type` ONLY for
      widgets that require real keystrokes to work at all — typeaheads/autocomplete, tag-commit-
      on-Enter fields, anything that filters-as-you-type. Reaching for `type` on a plain textarea
      is the single most common wrong-tool mistake here; it's slower AND risks stale/leftover
      content `fill` would have cleared atomically.
    - select ALREADY handles custom (non-native) dropdowns — pass `open:'<trigger text>'` to click
      the dropdown's opener first, then it picks the option. Don't hand-roll a click-then-click_xy
      sequence for a custom listbox; select{option, open} is the one primitive for both native
      <select>/radios AND custom dropdowns.
      by/target OVER ref: {by,target} (by: css|name|placeholder|aria|label|auto) resolves LIVE
      against the current DOM — no elements() round-trip, and survives re-renders that make a
      captured `ref` stale. Reach for `ref` only right after a snapshot/elements() call in the
      SAME turn.
    - click_text/click{text}: if the label isn't unique on the page, this ERRORS with every
      candidate's tag/role/text/coords instead of guessing — pass `nth` (0-indexed into that same
      candidate list) to resolve deterministically. Do NOT fall back to click_xy for this; nth is
      the robust primitive, raw pixel coordinates are the most brittle op in the box and break on
      any layout shift.
    Steps run in order; each result is in results[] (same index). Execution STOPS at the first failing
    step (returns failed_at/error) UNLESS that step has `optional:true` (failure recorded, batch
    continues — good for maybe-present cookie banners). PREFER wait_for over wait{ms}, and
    by/target/selector over ref+elements(). A click/fill on a disabled control returns ok=false
    disabled=true. Notable ops (see browser_guide): fetch bypasses the page's CSP (Sheets/gviz/JSON);
    download handles the "Download is starting" case; rich_text for ProseMirror/Slate editors that
    browser_type scrambles; click_smart for SPA-anchor flows; click_shadow for shadow-DOM controls.

    CHAINING within one call: a step can add `capture: {name: "$.path.in.response"}` to pull a
    value out of its OWN result (its parsed JSON body for request/fetch ops; a dotted-path, e.g.
    `$.data.chain_id`) — a LATER step in the SAME steps list then references it as
    `{{captured.name}}` (e.g. a create-resource POST's response ID feeding a follow-up GET/PUT URL,
    all in one round-trip). See browser_save_recipe's docstring for a full worked example. Any
    `{{captured.name}}` that doesn't resolve yet, or {{arg}}-style placeholders left over from
    copy-pasting a recipe, ERROR that step immediately rather than being sent as literal text."""
    async with sess.lock:
        async def body():
            page = await sess.ensure()
            return await _run_steps(page, steps, tag_prefix="do")
        return await guard(f"do[{len(steps)} steps]", body())


@mcp.tool()
async def browser_restart() -> dict:
    """Restart the headful Chrome (kill + cold cold-start) so it RE-READS the proxy — Chrome
    binds --proxy-server only at launch, so when the residential proxy was down at launch (or
    just came back) every navigation hangs until you restart. The on-disk profile persists, so
    all logins survive. REFUSES if the proxy still isn't passing real traffic (a now-genuine
    SOCKS5 CONNECT check, not just a port probe) — otherwise it would relaunch into a black hole."""
    if not proxy.is_alive():
        return {"ok": False,
                "error": f"residential proxy {config.PROXY_HOST}:{config.PROXY_PORT} still not passing traffic "
                         "(port may be open but the upstream tunnel is dead) — bring it up first, "
                         f"then retry. Verify: curl -x {config.PROXY} https://api.ipify.org"}
    async with sess.lock:
        async def body():
            disrupted = await browsermod.list_other_consumer_tabs(sess.context, sess.session_id)
            await sess.restart()
            page = await sess.ensure()       # cold-start with the now-working proxy
            resp = {"ok": True, "url": page.url, "note": "Chrome restarted; proxy re-read at launch"}
            if disrupted:
                resp["warning"] = (
                    f"this restart also killed {len(disrupted)} other tab(s) on this SHARED profile "
                    "that weren't this session's own — restart()/stop() have no way to avoid it, they "
                    "kill the whole Chrome process. See disrupted_tabs.")
                resp["disrupted_tabs"] = disrupted
            return resp
        return await guard("restart", body())


@mcp.tool()
async def browser_stop(all_profiles: bool = True, keep_display: bool = False) -> dict:
    """STOP browser-agent's Chrome on demand and FREE its memory (often 1–2 GB) — the manual
    'off switch' for when you're done. Chrome is launched detached and keeps running even after you
    close the terminal/session; a 30-minute idle auto-close does this same teardown automatically
    (see browser_idle_autoclose to toggle it), but call this directly for an immediate reclaim.
    Closes the browser, kills every profile's Chrome, stops the noVNC live view, and kills the
    virtual display (Xvfb). NOTHING is lost — logins persist on disk, and your NEXT browser_ call
    cold-starts a fresh, still-logged-in Chrome automatically. Set all_profiles=false to stop only
    the active profile's Chrome."""
    async with sess.lock:
        async def body():
            disrupted = await browsermod.list_other_consumer_tabs(sess.context, sess.session_id)
            res = await sess.stop(all_profiles=all_profiles, keep_display=keep_display)
            resp = {"ok": True, **res,
                    "note": "Chrome + live view stopped. Your next browser_ call relaunches it "
                            "(logins intact). Run this whenever you're done to free memory."}
            if disrupted:
                resp["warning"] = (
                    f"this stop also killed {len(disrupted)} other tab(s) on this SHARED profile "
                    "that weren't this session's own"
                    + (" (plus every OTHER registered profile's Chrome too, since all_profiles=True)"
                       if all_profiles else "") + ". See disrupted_tabs.")
                resp["disrupted_tabs"] = disrupted
            return resp
        return await guard("stop", body())


@mcp.tool()
async def browser_close_own_tabs() -> dict:
    """Close every tab THIS Claude Code session opened, WITHOUT touching Chrome itself or any
    other consumer's tab — the safe 'I'm done, clean up after myself' tool for a profile other
    sessions/bots may still be using (contrast browser_restart/browser_stop, which kill the WHOLE
    shared Chrome process and disrupt everyone on it — use those only when you actually need
    Chrome itself to come back down or re-read the proxy). Matches tabs by this session's own
    internal id, so it can never close a DIFFERENT session's or bot's tab even on a shared
    profile. Your next browser_ call opens a fresh tab automatically — nothing is lost, this just
    frees the tab(s) sitting open. No-op (closed=[]) if this session never opened a tab."""
    async with sess.lock:
        async def body():
            closed = await browsermod.close_own_session_tabs(sess.context, sess.session_id)
            sess.page = None   # our tab (if any) is gone; next ensure() opens a fresh one
            return {"ok": True, "closed": closed,
                    "note": (f"closed {len(closed)} tab(s) this session owned; Chrome itself was left "
                             "running for other consumers. Your next browser_ call opens a fresh tab."
                             if closed else "nothing to close — this session had no open tab")}
        return await guard("close_own_tabs", body())


_VIEW_URL = "http://{host}:{ws}/"
# The dashboard (dashboard/server, pm2 "browser-agent-dashboard", config.VIEWER_PORT) is now the
# only correct URL to hand out — it's login-gated and lists/proxies EVERY profile, not just
# whichever one this MCP session happens to be on. Direct vnc.html deep links no longer work
# standalone once the dashboard owns this port. (2026-07-12)


@mcp.tool()
async def browser_profiles() -> dict:
    """List the Chrome profiles (each = an isolated user-data-dir + its own Google login) and
    show which one is ACTIVE. You set the active profile once with browser_profile(name); every
    other tool then drives that profile until you switch. 'exists=false' means it has no login
    yet — use browser_add_profile to create + log into one."""
    plist = profiles.list_profiles()
    # Hoist the proxy to the root when every profile shares one (the common case — all profiles
    # route through the same residential proxy). Repeating the identical socks5 URL on all ~20
    # profile rows wastes ~500-700 tokens per call for zero information. Rows keep their own proxy
    # only when they genuinely differ from the shared default.
    proxies = {p.get("proxy") for p in plist.values() if isinstance(p, dict)}
    out = {"ok": True, "active": config.ACTIVE_PROFILE, "profiles": plist}
    if len(proxies) == 1 and None not in proxies:
        shared = next(iter(proxies))
        out["proxy"] = shared
        for p in plist.values():
            p.pop("proxy", None)
    return _orient(out)


# The MCP's own always-safe identity — freely usable without asking. Every OTHER profile is
# potentially a bot's live workspace and requires explicit user permission before you drive it.
_SAFE_DEFAULT_PROFILE = "malikahsaan634"


@mcp.tool()
async def browser_free_profiles() -> dict:
    """Find a profile SAFE to use for a fresh browsing task WITHOUT stepping on a bot. For each
    registered profile it reports (passively, via a read-only CDP tab check — no switching, nothing
    consumed):
      running       — Chrome is up
      in_use        — a bot is actively driving it (a tab is open on qwen/chatgpt/gemini/GSC/YouTube)
      busy_reason   — which bot ('qwen'|'chatgpt'|'gemini'|'gsc'|'youtube'), or null
      safe_to_use   — free right now (running & not in_use), OR the safe default
      needs_permission — true for every profile EXCEPT the safe default

    RULE (hard): you may use 'malikahsaan634' (the safe default) freely. For ANY other profile you
    MUST ask the user for permission BEFORE switching to / driving it with browser_profile — even
    if it shows safe_to_use, because a bot could grab it moments later. This tool tells you WHICH
    are free; it does not grant permission. `recommended` names the safe default (always) plus the
    free non-default profiles you could request permission to use."""
    plist = profiles.list_profiles()
    rows, free_non_default = {}, []
    for name, info in plist.items():
        ports = {k: info[k] for k in ("cdp_port", "display", "vnc_port", "ws_port", "ws_public_port")}
        running = browsermod.profile_is_running(ports)
        busy = browsermod.profile_busy_reason(ports) if running else None
        is_default = (name == _SAFE_DEFAULT_PROFILE)
        safe = is_default or (running and busy is None)
        rows[name] = {"running": running, "in_use": busy is not None, "busy_reason": busy,
                      "safe_to_use": safe, "needs_permission": not is_default}
        if safe and not is_default:
            free_non_default.append(name)
    return _orient({
        "ok": True,
        "safe_default": _SAFE_DEFAULT_PROFILE,
        "profiles": rows,
        "recommended": [_SAFE_DEFAULT_PROFILE] + free_non_default,
        "permission_rule": (f"Use '{_SAFE_DEFAULT_PROFILE}' freely. For any other profile, ASK THE "
                            "USER before browser_profile()-switching to it — this is mandatory even "
                            "when safe_to_use is true."),
    })


async def _switch_to(name, goto=None, warm=True):
    """Repoint config at `name` and connect. WARM (default): leave every other profile's Chrome
    running and just reconnect to the target's already-running Chrome (fast — no multi-second
    cold-start) or cold-start it if it isn't up yet. warm=False forces kill+cold-start of the
    current Chrome (use when Chrome must re-read the proxy)."""
    if not proxy.is_alive():
        return {"ok": False,
                "error": f"residential proxy {config.PROXY_HOST}:{config.PROXY_PORT} not passing traffic — bring it "
                         "up before switching profiles (Chrome would launch into a black hole)."}
    target_port = profiles.list_profiles().get(name, {}).get("cdp_port")
    target_up = bool(target_port and sess._port_listening(target_port))
    plan = browsermod._plan_switch(target_up, warm)
    async with sess.lock:
        async def body():
            disrupted = []
            if plan == "kill_coldstart":
                disrupted = await browsermod.list_other_consumer_tabs(sess.context, sess.session_id)
                await sess.restart()             # kill current Chrome (proxy re-read) + reset driver
            else:
                await sess.detach()              # WARM: drop refs, leave all Chromes running
            info = profiles.activate(name)       # repoint config.* at the NEW profile
            page = await sess.ensure()           # reconnect (warm) or cold-start (target down) + live view
            if goto:
                await page.goto(goto, wait_until="load", timeout=45000)
            resp = {"ok": True, "active": name, "warm": plan != "kill_coldstart", "plan": plan,
                    **info, "url": page.url,
                    "view_url": _VIEW_URL.format(host=config.HOST_IP, ws=config.VIEWER_PORT)}
            if disrupted:
                resp["warning"] = (
                    f"switching profiles required killing the PREVIOUS profile's Chrome, which also "
                    f"killed {len(disrupted)} other tab(s) on it that weren't this session's own. "
                    "See disrupted_tabs.")
                resp["disrupted_tabs"] = disrupted
            return resp
        return await guard(f"switch:{name}", body())


@mcp.tool()
async def browser_profile(name: str, warm: bool = True) -> dict:
    """SWITCH the active Chrome profile. WARM by default: other profiles' Chrome stay running, so
    switching to a profile whose Chrome is already up is a fast RECONNECT (no multi-second
    cold-start); a not-yet-running profile is cold-started. Each profile has its own CDP port +
    user-data-dir (logins persist on disk). The shared live view then shows this profile. This is
    the ONLY place you pick an account — every other tool silently uses whatever's active. Pass
    warm=false to force a kill+cold-start (e.g. to make Chrome re-read the proxy). Response
    includes `plan` (reconnect|coldstart|kill_coldstart). Errors if `name` isn't registered."""
    if name not in profiles.list_profiles():
        return {"ok": False, "error": f"unknown profile {name!r}. Known: "
                f"{list(profiles.list_profiles())}. Create it with browser_add_profile(name)."}
    return await _switch_to(name, warm=warm)


@mcp.tool()
async def browser_add_profile(name: str, proxy: str = "") -> dict:
    """Create a NEW Chrome profile, switch to it, and open Google sign-in so you can log in by
    hand in the live view (the login then persists forever for that profile). `proxy` optionally
    overrides the shared residential proxy for this profile only. After this returns, open the
    view_url, complete the Google login + 2FA, then the profile is ready to drive."""
    profiles.add(name, proxy_url=proxy or None)
    res = await _switch_to(name, goto="https://accounts.google.com/")
    if res.get("ok"):
        res["instructions"] = [
            f"1. Open in your browser:  {res['view_url']}  (log in to the dashboard, then click "
            f"'View' on '{name}' — no SSH tunnel needed)",
            "2. The Google sign-in page is loaded — log in by hand (email/password/2FA).",
            "3. Tell me when done; this profile stays the active one until you switch.",
        ]
    return res


@mcp.tool()
async def browser_guide() -> dict:
    """READ THIS FIRST when you start using this browser MCP. Returns the operating manual:
    the meta-strategy + hard-won techniques that make you fast and reliable here. It is the
    single 'how to drive me smartly' guide for any Claude session. Pair it with
    browser_knowledge('<domain>') for site-specific recipes."""
    return {
        "what_this_is": "A real, persistent, logged-in headful Chrome (Xvfb+CDP) on a residential "
            "proxy. It survives MCP reconnects. You act through browser_do (batched ops) + a few "
            "standalone tools. The same Chrome profile keeps every site logged in.",
        "golden_rules": [
            "1. KNOWLEDGE FIRST: before driving any site, call browser_knowledge('<bare-domain>') "
            "(e.g. 'linkedin.com'). Past sessions saved working recipes + traps there — you inherit them.",
            "2. DOM, NOT SCREENSHOTS: SEE a page with browser_snapshot FIRST (role+name with the ref INLINE — "
            "read once, act from it; name-hoisted so it's compact). browser_aria is high-fidelity but VERBOSE "
            "(10k+ tokens on link/table-heavy pages — capped at max_chars, pass strip_urls=true) — use it only "
            "when you need exact native roles, NOT as your default read. Locate/verify "
            "with eval / elements(contains=) / has_text. On multi-stage flows use browser_diff (only what "
            "changed since the last snapshot) instead of re-reading. Reading an article? browser_read_text "
            "mode='readable'. fill & type ECHO what they set (that IS your confirmation). Screenshots are "
            "token-heavy — use ONLY for genuine image content, and prefer a selector/ref-scoped shot. "
            "Debugging our own web app? browser_console shows JS errors + failed requests.",
            "3. BATCH: collapse a whole flow into ONE browser_do([...]) call. Prefer wait_for{text|selector} "
            "over wait{ms} so you proceed the instant an element appears. One round-trip, not ten turns.",
            "4. CONFIRM BY CONVERGENCE: read several independent signals in one eval (URL changed + expected "
            "text present + dialog gone + no error) before claiming success. A rendered element alone is NOT proof.",
            "5. TARGET by {by,target} (css|name|placeholder|aria|label|auto) — no elements() round-trip, "
            "survives re-renders. fill is framework-agnostic (React+Angular). Use type only when a site needs "
            "real keystrokes (Vue/Angular typeaheads); pick autocomplete options by JS .click() on exact text.",
            "6. SELF-IMPROVE: the moment you discover a quirk, a working flow, or hit a limitation, call "
            "browser_learn(domain, title, content, kind). domain='global' for MCP/strategy ideas. This MCP "
            "is supposed to get smarter every session.",
        ],
        "cracking_walls": {
            "intercepted button (click does nothing)": "A higher-z overlay (e.g. a full-width pointer-events:auto "
                "div) sits over the target, so a trusted click lands on the overlay. The 'click' and 'click_smart' "
                "ops now AUTO-neutralize interceptors (pointer-events:none) before clicking. Manual fallback: loop "
                "document.elementFromPoint(cx,cy), set pointerEvents='none' on each non-target, then click_xy.",
            "shadow-DOM modal (querySelector finds nothing, body.innerText lacks the text)": "Use the 'click_shadow' "
                "op {text|aria} — it pierces all shadow roots and click_xy's the match. For fields inside it, pierce "
                "shadow roots in eval to get the textarea and set .value via the native setter + input event.",
            "SPA anchor that won't open (e.g. LinkedIn Apply <a ...openSDUIApplyFlow>)": "A trusted click won't mount "
                "it. NAVIGATE directly to the anchor's apply URL (strip tracking params); the URL bounces back but the "
                "dialog renders — check for [role=dialog] after ~3-4s, not the URL.",
            "OAuth / 'Continue with Google'": "May open a POPUP tab (browser_pages + switch_page) OR run in the SAME "
                "tab (accountchooser -> click account -> consent Continue -> redirects back). Handle both.",
            "captcha": "reCAPTCHA checkbox: click_xy into the iframe. hCaptcha image/drag: not free-solvable — escalate "
                "to a human via the noVNC live view, or browser_solve_captcha (2captcha) if a key is set.",
        },
        "infra": {
            "proxy": f"Residential SOCKS5 at {config.PROXY_HOST}:{config.PROXY_PORT} (controlled by /root/infra/proxy.env), "
                "FAIL-CLOSED (never the bare VPS IP — that gets accounts flagged).",
            "if navigations time out (net::ERR_TIMED_OUT)": f"The residential proxy upstream is likely down. "
                f"Verify: curl -x {config.PROXY} https://api.ipify.org . When it returns a "
                "residential IP again, call browser_restart() (Chrome reads --proxy-server only at launch).",
            "manual login / 2FA / a click only a human can do": "browser_login_view() opens a noVNC view for the user; "
                "browser_login_done() when finished. The profile persists the login.",
        },
        "key_ops": "browser_do ops: navigate, fill, type, select, fill_form, click, click_smart, click_shadow, hover, "
            "click_text, click_xy, press, scroll, wait, wait_for, eval, read (mode:'readable'?), has_text, elements, "
            "snapshot, snapshot_diff, extract, upload, rich_text, cloudflare, screenshot (selector/ref?), and any step "
            "may set optional:true to not abort the batch on failure. Tools: browser_snapshot (refs inline), "
            "browser_aria (native tree), browser_diff (what changed), browser_elements, browser_console (JS errors + "
            "failed requests), browser_read_text (mode='readable'), browser_screenshot (selector/ref), "
            "browser_export_session/import_session (seed a login across profiles), browser_profile (WARM switch by "
            "default — fast reconnect), browser_navigate/status/restart, browser_stop (manual off-switch: "
            "kill Chrome + view to free memory; logins persist, next call relaunches), browser_fetch "
            "(GET bypassing page CSP), browser_download (URL->disk), browser_knowledge/learn, "
            "browser_pages/switch_page, browser_login_view/done, browser_upload, browser_guide.",
        "improving_me": {
            "principle": "This MCP is meant to get better every session it's used. Treat friction as a "
                "bug report, not just an annoyance.",
            "when you hit a limitation or quirk": "browser_learn(domain, title, content, "
                "kind='improvement'|'gotcha', severity='low|normal|high|critical', how_to_fix='...'). "
                "domain='global' for MCP-wide ideas. Recurring FAILURES are also captured automatically "
                "(you don't have to remember) and surface in browser_maintenance().",
            "to actually fix something": "Call browser_maintenance() for the prioritized backlog + "
                "auto-detected friction + error dumps. Then fix TEST-FIRST: the repo has a real test "
                "harness in tests/ (connects over CDP to this same Chrome). Add a FAILING test for the "
                "behavior, implement in browser.py/ba_helpers.js/server.py, then run "
                "`for f in tests/test_*.py; do venv/bin/python $f; done` until all green. NEVER hand-edit "
                "the live MCP without a green test — people depend on it daily.",
            "where things live": "page helpers (snapshot/scan/diff/readable) = ba_helpers.js; session/"
                "humanization/nav-retry = browser.py; tools + orchestration = server.py; tests = tests/.",
        },
        "more": "Call browser_knowledge() with no arg to list every domain with saved recipes, "
            "browser_knowledge('global') for the strategy backlog, and browser_maintenance() for what to "
            "improve next.",
    }


_CAPTCHA_DETECT_JS = r"""
() => {
  const out = {hcaptcha: null, recaptcha: null, page: location.href};
  // hCaptcha: sitekey from a .h-captcha[data-sitekey] or any hcaptcha iframe src ?sitekey=
  let hk = document.querySelector('[data-hcaptcha-sitekey]')?.getAttribute('data-hcaptcha-sitekey')
        || document.querySelector('.h-captcha[data-sitekey]')?.getAttribute('data-sitekey');
  let rq = null;
  for (const f of document.querySelectorAll('iframe[src*="hcaptcha"]')) {
    try { const u = new URL(f.src);
      hk = hk || u.searchParams.get('sitekey');
      rq = rq || u.searchParams.get('rqdata') || u.searchParams.get('data');
    } catch(e){}
  }
  if (hk) out.hcaptcha = {sitekey: hk, rqdata: rq};
  // reCAPTCHA v2: data-sitekey or iframe k= param
  let gk = document.querySelector('.g-recaptcha[data-sitekey]')?.getAttribute('data-sitekey');
  for (const f of document.querySelectorAll('iframe[src*="recaptcha"]')) {
    try { gk = gk || new URL(f.src).searchParams.get('k'); } catch(e){}
  }
  if (gk) out.recaptcha = {sitekey: gk};
  return out;
}
"""

_CAPTCHA_INJECT_JS = r"""
(token) => {
  let n = 0;
  for (const name of ['h-captcha-response', 'g-recaptcha-response']) {
    document.querySelectorAll(`textarea[name="${name}"]`).forEach(t => {
      t.value = token;
      t.dispatchEvent(new Event('input', {bubbles: true}));
      t.dispatchEvent(new Event('change', {bubbles: true}));
      n++;
    });
    // some widgets store the response in a hidden input/iframe-sibling by id too
    document.querySelectorAll(`[id="${name}"]`).forEach(t => { try { t.value = token; n++; } catch(e){} });
  }
  // best-effort: fire common JS callbacks so the host app accepts the token
  try { if (window.hcaptchaOnLoad) window.hcaptchaOnLoad(); } catch(e){}
  try {
    if (window.___grecaptcha_cfg && window.___grecaptcha_cfg.clients) {
      Object.values(window.___grecaptcha_cfg.clients).forEach(c =>
        Object.values(c).forEach(o => { try { if (o && o.callback) o.callback(token); } catch(e){} }));
    }
  } catch(e){}
  return n;
}
"""


@mcp.tool()
async def browser_solve_captcha(provider: str = "auto", poll_secs: int = 120) -> dict:
    """Solve an hCaptcha or reCAPTCHA-v2 on the current page via the 2captcha TOKEN API (NOT by
    pixel-clicking the image puzzle — their workers return a valid response token we inject). Generic
    on any site. Auto-detects the captcha + sitekey from the page; provider can be 'auto'|'hcaptcha'|
    'recaptcha'. Needs a 2captcha key (env TWOCAPTCHA_API_KEY or the .2captcha_key file). Returns the
    token, how many response fields were injected, and whether a token field now holds it. NOTE: token
    DELIVERY is the only site-specific bit — some apps (e.g. Discord) read the result via postMessage
    rather than a DOM textarea, so after this you may still need to trigger the host's submit/callback;
    capture any per-site trick with browser_learn."""
    async with sess.lock:
        async def body():
            page = await sess.ensure()
            det = await page.evaluate(_CAPTCHA_DETECT_JS)
            pick = provider
            if pick == "auto":
                pick = "hcaptcha" if det.get("hcaptcha") else ("recaptcha" if det.get("recaptcha") else None)
            if not pick or not det.get(pick):
                return {"ok": False, "error": "no captcha/sitekey detected on page", "detected": det}
            sitekey = det[pick]["sitekey"]
            method = "hcaptcha" if pick == "hcaptcha" else "userrecaptcha"
            extra = {}
            if pick == "hcaptcha" and det["hcaptcha"].get("rqdata"):
                extra["data"] = det["hcaptcha"]["rqdata"]   # enterprise hCaptcha rqdata
            log.info("solving %s sitekey=%s via 2captcha", pick, sitekey)
            token = await _twocaptcha_solve(method, sitekey, page.url, extra=extra, poll_secs=poll_secs)
            injected = await page.evaluate(_CAPTCHA_INJECT_JS, token)
            holds = await page.evaluate(
                "() => !!document.querySelector('textarea[name=\"h-captcha-response\"],"
                "textarea[name=\"g-recaptcha-response\"]') && "
                "(document.querySelector('textarea[name=\"h-captcha-response\"]')?.value.length>0 || "
                "document.querySelector('textarea[name=\"g-recaptcha-response\"]')?.value.length>0)")
            return {"ok": True, "provider": pick, "sitekey": sitekey, "token_len": len(token),
                    "fields_injected": injected, "token_in_dom": holds, "token": token[:40] + "..."}
        return await guard(f"solve_captcha {provider}", body())


@mcp.tool()
async def browser_save_recipe(name: str, steps: list, params: list = None, description: str = "") -> dict:
    """Save an EXECUTABLE recipe — a parameterized browser_do macro — so a proven site flow becomes a
    one-call button instead of notes you re-implement. `steps` is a browser_do steps list where any
    string value may contain {{placeholders}}; `params` lists the placeholder names. Example:
      name='upwork:submit_proposal', params=['jobUrl','bid','cover'], steps=[
        {op:'navigate', url:'{{jobUrl}}'}, {op:'click', text:'Apply now'},
        {op:'wait_for', selector:'textarea'}, {op:'fill', by:'placeholder', target:'bid', text:'{{bid}}'},
        {op:'fill', selector:'textarea', text:'{{cover}}'}, ... ].
    Run later with browser_run_recipe(name, {jobUrl:..., bid:..., cover:...}).

    CHAINING (create-a-resource -> use-its-ID flows, e.g. POST creates a trigger whose response
    carries the chain_id a later GET/PUT needs): add `capture: {name: "$.path.in.response"}` to a
    step to pull a value out of ITS OWN result — evaluated against the step's parsed JSON response
    body when there is one (request/fetch ops), a plain dotted-path with an optional leading '$.'
    and array indices (`$.data.items[0].id`). A LATER step references it as `{{captured.name}}`
    (namespaced — never `{{name}}` bare, so it can never collide with or be confused for a
    same-named call-time arg). Example — SendPulse's create-trigger/fetch-chain/save-chain flow:
      steps=[
        {op:'request', method:'POST', url:'.../bots/{{botId}}/triggers', json_body:{...},
         capture:{chain_id:'$.data.chain_id'}},
        {op:'request', method:'GET', url:'.../bots/{{botId}}/chains/{{captured.chain_id}}',
         capture:{chain:'$.data'}},
        {op:'request', method:'PUT', url:'.../bots/{{botId}}/chains/{{captured.chain_id}}',
         json_body:{...patched chain...}},
      ]
    ANY placeholder — {{arg}} or {{captured.name}} — that can't be resolved when its step runs
    ERRORS that step immediately (with the arg/capture names available for comparison) rather than
    silently leaving the literal '{{...}}' text in place to be sent as-is."""
    rec = {"name": name, "description": description, "params": params or [], "steps": steps}
    json.dump(rec, open(_recipe_path(name), "w"), indent=2, ensure_ascii=False)
    return {"ok": True, "saved": name, "params": rec["params"], "step_count": len(steps)}


@mcp.tool()
async def browser_run_recipe(name: str, args: dict = None) -> dict:
    """Run a saved recipe (from browser_save_recipe), resolving {{arg}} placeholders from `args` and
    {{captured.name}} placeholders from any prior step's `capture` (see browser_save_recipe's
    docstring for the chaining feature), then executing its steps like browser_do (same
    results[]/failed_at semantics, plus a top-level `captured` dict when any step captured a
    value). The fast path for flows you've already proven — e.g.
    browser_run_recipe('upwork:submit_proposal', {jobUrl, bid, cover}). An unresolved placeholder
    (unknown arg name, or a captured.* reference to a value no step has produced yet) errors that
    step immediately rather than silently sending the literal '{{...}}' text."""
    p = _recipe_path(name)
    if not os.path.exists(p):
        avail = [os.path.splitext(f)[0] for f in os.listdir(_recipe_dir()) if f.endswith(".json")]
        return {"ok": False, "error": f"no recipe '{name}'", "available": avail}
    rec = json.load(open(p))
    async with sess.lock:
        async def body():
            page = await sess.ensure()
            return await _run_steps(page, rec["steps"], tag_prefix="recipe",
                                    extra={"recipe": name}, args=args or {})
        return await guard(f"run_recipe {name}", body())


@mcp.tool()
async def browser_list_recipes() -> dict:
    """List saved executable recipes (name, params, description)."""
    out = []
    for f in sorted(os.listdir(_recipe_dir())):
        if f.endswith(".json"):
            try:
                r = json.load(open(os.path.join(_recipe_dir(), f)))
                out.append({"name": r.get("name"), "params": r.get("params", []),
                            "description": r.get("description", ""), "steps": len(r.get("steps", []))})
            except Exception:
                pass
    return {"ok": True, "count": len(out), "recipes": out}


@mcp.tool()
async def browser_compile_task(name: str, do_body: str, classify_body: str,
                               profile: str = "", captcha: str = "",
                               captcha_timeout: int = 70, extra: str = "",
                               out_path: str = "") -> dict:
    """Compile a SELF-CONTAINED, single-file browser task (zero browser-agent imports) from the
    canonical template. Call this on demand AFTER analyzing a site live through the MCP — you pass
    the per-site delta and get one portable .py file that starts its own Chrome (stealth + proxy +
    the chosen logged-in profile), runs the task, reads the site's own status, and tears down.

    The generated file exposes: class Task (start()/do(item)/close()), one-shot run(item), and a
    --item JSON CLI — so it drops straight into any program on the user's own loop/conditions.

    Inside `do_body` and `classify_body` you have these self.* helpers: goto(url), move_click(sel)
    (Bézier move + real click + overlay-aware), type_human(sel,text,clear,submit) (bimodal typing),
    click_text(text), wait_until(js_expr) (poll, don't trust stale DOM), dismiss_overlays([sel]),
    has_text(text), eval(js), pause(), and the gate wait_for_captcha() (auto-applied around do()
    by you when you choose). do_body MUST `return` a status dict (e.g. {"outcome": "...", ...}).

    Args:
      name           label + default filename (tasks/<slug>.py)
      do_body        Python source for `async def do(self, item)` — the choreography
      classify_body  Python source for `def classify(self, signals)` — site status reader
      profile        which registered profile to drive (default: current active)
      captcha        JS expr TRUE while a captcha blocks us, or "" for none (no gate)
      captcha_timeout seconds to wait for a human to clear a captcha (default 70)
      extra          optional module-level constants/helpers block
      out_path       explicit output path (default tasks/<slug>.py)
    """
    import taskgen, profiles as _profiles
    pname = profile or config.ACTIVE_PROFILE
    reg = _profiles.list_profiles()
    if pname not in reg:
        return {"ok": False, "error": f"unknown profile {pname!r}. Known: {list(reg)}"}
    pdir = reg[pname]["dir"]
    pxy = reg[pname]["proxy"]
    res = taskgen.compile_task(
        name=name, do_body=do_body, classify_body=classify_body,
        profile_dir=pdir, proxy=pxy, captcha=(captcha or None),
        captcha_timeout=captcha_timeout, extra=extra, out_path=(out_path or None))
    if res.get("ok"):
        res["profile"] = pname
        res["usage"] = [
            f"python {res['path']} --item '{{\"...\": \"...\"}}'",
            f"from {os.path.splitext(os.path.basename(res['path']))[0]} import Task, run",
        ]
    return res


@mcp.tool()
async def browser_upload(path: str, selector: str = "") -> dict:
    """Set a local file on a file <input> (no native OS picker needed) — Playwright sets it on the
    hidden input directly, so you don't click the visible 'Upload' button first. `selector` defaults
    to the first input[type=file]; pass a specific one when a form has several (e.g.
    'input[type=file][accept*=\"image\"]'). Great for portfolio/profile images: take a browser_screenshot
    of a live site, then upload that PNG path here."""
    async with sess.lock:
        async def body():
            page = await sess.ensure()
            return await _do_step(page, {"op": "upload", "path": path, "selector": selector})
        return await guard("upload", body())


@mcp.tool()
async def browser_fetch(url: str, timeout: int = 30000) -> dict:
    """GET a URL using the logged-in browser session but BYPASSING the current page's CSP — the fix
    for when browser_eval/page fetch() dies with "Failed to fetch" (Google Sheets, banking, strict
    SPAs block in-page fetch/XHR). Opens a throwaway tab, navigates to the URL, returns its response
    {status, ok, url, content_type, chars, body(<=200k), json?}. Ideal for reading an API / a Google
    Sheets gviz endpoint / JSON the page won't let you fetch. GET only; if the URL only streams as a
    file, use browser_download. (Also available as the browser_do 'fetch' op.)"""
    async with sess.lock:
        async def body():
            page = await sess.ensure()
            res = await browsermod.ctx_fetch(page, url, timeout=timeout)
            return {"ok": res.get("ok", True), **res}
        return await guard(f"fetch {url[:60]}", body())


@mcp.tool()
async def browser_request(method: str, url: str, body: str = "", json_body: dict = None,
                          headers: dict = None, timeout: int = 30000) -> dict:
    """Fire a raw authenticated HTTP request — carries the SAME cookies as the logged-in browser
    session and routes through the SAME residential proxy, but goes OUT-OF-BAND (no page JS, no
    CSP, no throwaway tab), so it supports any method (POST/PUT/PATCH/DELETE) with a body, not just
    GET. Use once you've identified a site's real REST/API endpoint (Network tab / browser_console)
    and want to call it directly instead of clicking through the UI — this fires the EXACT SAME
    authenticated request the browser itself would send, just without the UI round-trip; it is a
    transport shortcut, not a bot-detection bypass. Do NOT reach for this on sites that actively
    fingerprint requests (Cloudflare Turnstile/reCAPTCHA/DataDome-style JS challenges, canvas/WebGL
    fingerprinting, strict sec-fetch-*/CSRF dances designed to reject non-browser callers) — those
    need the real rendered browser (browser_navigate/browser_do). Pass EITHER `body` (raw string)
    OR `json_body` (dict, sent as JSON with Content-Type set automatically) — not both. Returns
    {status, ok, url, headers, body(<=200k), truncated, json?}. GET-only convenience already
    exists as browser_fetch (bypasses page CSP via a throwaway tab); this is the general read/write
    primitive when a body or a non-GET verb is needed. (Also the browser_do 'request' op.)"""
    async with sess.lock:
        async def body_fn():
            page = await sess.ensure()
            return await browsermod.http_request(page.context, method, url, body=(body or None),
                                                 json_body=json_body, headers=headers, timeout=timeout)
        return await guard(f"request {method} {url[:60]}", body_fn())


@mcp.tool()
async def browser_download(url: str, filename: str = "", timeout: int = 60000) -> dict:
    """Download a URL to disk and return its local PATH — the reliable "download this file and hand
    me the path" primitive. Works where navigating to an export/download URL just throws
    "Download is starting" (Google Sheets export, CSV/PDF/zip exports, attachment links): uses the
    browser's download capture with the logged-in session. Saves to the agent's downloads folder;
    pass `filename` to override. Returns {path, bytes, filename}. (Also the browser_do 'download' op.)"""
    async with sess.lock:
        async def body():
            page = await sess.ensure()
            return await browsermod.download_url(page, url, config.DOWNLOAD_DIR,
                                                 filename=filename or None, timeout=timeout)
        return await guard(f"download {url[:60]}", body())


@mcp.tool()
async def browser_solve_cloudflare() -> dict:
    """Detect a Cloudflare 'Verify you are human' / Turnstile challenge and auto-click the checkbox,
    then wait (~22s) for it to clear. Legit for accessing a page on your own logged-in account.
    Returns cleared=true on success; if it can't locate the checkbox, take ONE screenshot and use
    browser_click_xy on the visible box. (Same logic is also available as the browser_do 'cloudflare' op.)"""
    async with sess.lock:
        async def body():
            page = await sess.ensure()
            return await _do_step(page, {"op": "cloudflare"})
        return await guard("solve_cloudflare", body())


@mcp.tool()
async def browser_knowledge(domain: str = "") -> dict:
    """RECALL cross-session knowledge this MCP has accumulated about sites — proven step recipes,
    quirks/gotchas, and MCP-improvement ideas. SHARED: every Claude that connects sees the same
    store, so you inherit what past sessions learned. Call this FIRST when you start work on a site
    (pass its bare domain, e.g. 'upwork.com', 'mail.google.com') to skip rediscovering its traps.
    With no domain: lists all known domains + the 'global' tips. Pair with browser_learn to add to it."""
    async def body():
        if domain:
            data = _know_load(domain)
            return {"ok": True, "domain": _know_norm(domain), "count": len(data["entries"]),
                    "entries": data["entries"]}
        glob = _know_load("global")
        index = {d: len(_know_load(d)["entries"]) for d in _know_domains()}
        return {"ok": True, "domains": index, "global_tips": glob["entries"],
                "how": "Call browser_knowledge('<domain>') for a site's recipes/gotchas before acting."}
    return await guard(f"knowledge {domain or '<index>'}", body())


@mcp.tool()
async def browser_learn(domain: str, title: str, content: str, kind: str = "recipe",
                        severity: str = "", how_to_fix: str = "", resolves: str = "") -> dict:
    """SAVE a durable lesson for THIS and all FUTURE Claude sessions (persists on the box, shared
    across everyone who uses this MCP). Use whenever you discover something worth not relearning:
      kind='recipe'      — a working step sequence for a task on a site (the happy path)
      kind='gotcha'      — a trap/quirk and how to handle it (hidden gate, popup, anti-bot, selector)
      kind='improvement' — an MCP limitation or a tool/feature idea (save under domain='global')
    For improvement/gotcha entries you can add severity='low|normal|high|critical' and how_to_fix='...'
    so browser_maintenance() can prioritize them. Keep `content` concrete and actionable (exact
    selectors, op order, success signal). Append-only. THINK OF THIS EVERY SESSION: if you hit friction
    or a missing capability, capture it here so the MCP and its knowledge get better over time.
    (Recurring failures are ALSO auto-captured — see browser_maintenance.)"""
    async def body():
        k = kind if kind in KNOWLEDGE_KINDS else "recipe"
        entry = {"ts": time.strftime("%Y-%m-%d"), "kind": k, "title": title, "content": content}
        sev = (severity or "").lower().strip()
        if sev in ("low", "normal", "high", "critical"):   # only for improvement/gotcha triage
            entry["severity"] = sev
        if how_to_fix:
            entry["how_to_fix"] = how_to_fix
        data = _know_load(domain)
        data["entries"].append(entry)
        _know_save(data)
        # marking a prior improvement resolved removes it from the OPEN backlog in browser_maintenance
        if resolves:
            _resolved_add(resolves)
        return {"ok": True, "saved_to": _know_norm(domain), "kind": k, "title": title,
                "severity": entry.get("severity"), "resolved": resolves or None,
                "total_entries": len(data["entries"])}
    return await guard(f"learn {domain}/{title}", body())


_SEV_RANK = {"critical": 0, "high": 1, "normal": 2, "low": 3, None: 2}


@mcp.tool()
async def browser_maintenance(top: int = 10, stale_days: int = 14, clear_stale: bool = False) -> dict:
    """The self-improvement dashboard — the closed loop for making this MCP better over time. Reads
    (1) auto-captured FRICTION (recurring failures), (2) the OPEN improvement backlog (browser_learn
    kind='improvement', minus anything marked done via browser_learn(resolves=)), and (3) error-dump
    count. Only friction seen within `stale_days` (default 14) is shown, so already-fixed issues stop
    dominating the list; pass clear_stale=true to prune stale friction from disk. THE CONTRACT: pick a
    top item, reproduce it, fix it TEST-FIRST with the tests/ harness (add a failing test, implement,
    run `for f in tests/test_*.py; do venv/bin/python $f; done`), then browser_learn(resolves='<title>')
    to close it. Never hand-edit the live MCP without a green test."""
    # friction: drop stale (already-fixed) entries; optionally prune them from disk
    all_friction = _friction_load()
    fresh = {k: v for k, v in all_friction.items() if _friction_is_fresh(v, stale_days)}
    if clear_stale and len(fresh) != len(all_friction):
        try:
            os.makedirs(_know_dir(), exist_ok=True)
            tmp = FRICTION_FILE + ".tmp"
            json.dump(fresh, open(tmp, "w"), indent=2, ensure_ascii=False)
            os.replace(tmp, FRICTION_FILE)
        except Exception as ex:
            log.warning("clear_stale failed: %s", ex)
    friction = sorted(fresh.values(), key=lambda e: -e.get("count", 0))[:max(1, top)]
    # open improvements across every domain, minus resolved titles, severity-ranked then most-recent
    resolved = _resolved_load()
    def _is_resolved(title):
        return any(r and r.lower() in (title or "").lower() for r in resolved)
    improvements = []
    for dom in _know_domains():
        for e in _know_load(dom).get("entries", []):
            if e.get("kind") == "improvement" and not _is_resolved(e.get("title")):
                improvements.append({"domain": dom, "title": e.get("title"),
                                     "severity": e.get("severity"), "ts": e.get("ts"),
                                     "how_to_fix": e.get("how_to_fix"), "content": e.get("content")})
    improvements.sort(key=lambda i: (_SEV_RANK.get(i.get("severity"), 2), i.get("ts") or ""), reverse=False)
    # error dumps waiting to be triaged
    try:
        dumps = len([f for f in os.listdir(config.ERR_DIR) if f.endswith(".html")])
    except Exception:
        dumps = 0
    return {"ok": True,
            "top_friction": friction,
            "friction_stale_hidden": len(all_friction) - len(fresh),
            "open_improvements": improvements[:max(1, top)],
            "improvement_total": len(improvements),
            "resolved_count": len(resolved),
            "error_dumps": dumps,
            "how": ("Fix top items TEST-FIRST with the tests/ harness: add a failing test, implement, "
                    "run `for f in tests/test_*.py; do venv/bin/python $f; done`. Log new limitations "
                    "with browser_learn(kind='improvement', severity=...). Error dumps are in "
                    f"{config.ERR_DIR} — mine them for repro."),
            "next_step": (friction[0] if friction else (improvements[0] if improvements else
                          "No open friction or improvements — the MCP is clean. 🎉"))}


@mcp.tool()
async def browser_pages() -> dict:
    """List ALL open pages/tabs in the browser — including OAuth popups (Google/Apple login),
    target=_blank tabs, and windows the main tab spawned. Returns each page's index, url, title,
    and whether it's the active one the tools currently drive. Pair with browser_switch_page to
    operate inside a popup (e.g. pick a Google account during 'Continue with Google')."""
    async with sess.lock:
        async def body():
            await sess.ensure()
            out = []
            for i, p in enumerate(sess.context.pages):
                try:
                    out.append({"index": i, "url": p.url, "title": await p.title(),
                                "active": p is sess.page, "closed": p.is_closed()})
                except Exception as e:
                    out.append({"index": i, "error": repr(e)})
            return {"ok": True, "count": len(out), "pages": out}
        return await guard("pages", body())


@mcp.tool()
async def browser_switch_page(index: int) -> dict:
    """Switch which page/tab the tools drive (from browser_pages). Use to step into an OAuth popup
    (then click the account / consent), and to switch back to the main tab (usually index 0) after
    the popup closes. Subsequent tools act on the chosen page until you switch again."""
    async with sess.lock:
        async def body():
            await sess.ensure()
            pages = sess.context.pages
            if index < 0 or index >= len(pages):
                raise RuntimeError(f"no page index {index}; have {len(pages)} (run browser_pages)")
            sess.page = pages[index]
            browsermod.attach_console(sess.page, sess.console_log)
            try:
                await sess.page.bring_to_front()
            except Exception:
                pass
            return {"ok": True, "index": index, "url": sess.page.url, "title": await sess.page.title()}
        return await guard(f"switch_page {index}", body())


@mcp.tool()
async def browser_status() -> dict:
    """Diagnostics only (never launches): proxy/CDP/Xvfb state + current page url/title."""
    st = {
        "proxy_alive": proxy.is_alive(),
        "cdp_up":      sess.cdp_up(),
        "xvfb_up":     sess.xvfb_up(),
        "display":     config.DISPLAY,
        "cdp_port":    config.CDP_PORT,
        "proxy":       config.PROXY,
        "profile":     config.PROFILE_DIR,
        "page_open":   bool(sess.page and not sess.page.is_closed()),
        "idle_autoclose_enabled": _idle_autoclose_enabled,
        "idle_seconds": round(time.time() - _last_activity()),
        "idle_timeout_seconds": config.IDLE_TIMEOUT_SECONDS,
    }
    try:
        if sess.page and not sess.page.is_closed():
            st["url"] = sess.page.url
            st["title"] = await sess.page.title()
    except Exception as e:
        st["page_error"] = repr(e)
    # Surface the shared knowledge base + standing improvement habit ONCE per process — not on
    # every browser_status call. This block is static/near-static; repeating its ~150 tokens on
    # each poll is pure waste for a diagnostics tool that's called often. First call carries it;
    # later calls stay lean. (Mirrors _orient's one-shot pattern.)
    global _status_knowledge_sent
    if not _status_knowledge_sent:
        _status_knowledge_sent = True
        try:
            st["knowledge_domains"] = {d: len(_know_load(d)["entries"]) for d in _know_domains()}
        except Exception:
            st["knowledge_domains"] = {}
        st["knowledge_hint"] = ("NEW SESSION? call browser_guide() once for the operating manual. Before "
                                "driving a site, call browser_knowledge('<domain>') to reuse proven "
                                "recipes/gotchas. EVERY session: if you discover a quirk or hit an MCP "
                                "limitation, call browser_learn(...) so the MCP keeps getting faster — "
                                "improvement ideas go under domain='global'. See browser_maintenance() "
                                "for the current improvement backlog + auto-detected friction.")
    return _orient(st)


@mcp.tool()
async def browser_navigate(url: str, wait_until: str = "domcontentloaded") -> dict:
    """Navigate to a URL. wait_until: domcontentloaded (default) | load | networkidle | commit.
    NOTE: single-page apps (Gmail, GSC, most React/Angular sites) long-poll forever, so the
    'load' event never fires — use the default 'domcontentloaded'. If the wait times out but
    the page actually navigated, this returns ok=True with a 'timed_out' note rather than failing.
    If the URL is actually a direct-download link (e.g. a Google Drive export=download link), this
    returns ok=True with download_started=True instead of raising — check browser_list_downloads.
    The FIRST navigate to a given domain each session auto-attaches a `knowledge` field with any
    saved recipes/gotchas for it (same data as browser_knowledge(domain)) — no separate call
    needed; only present when there's something saved and this is the first visit this session."""
    async with sess.lock:
        async def body():
            page = await sess.ensure()
            r = await browsermod.goto_with_retry(page, url, wait_until=wait_until)
            out = {"ok": True, "url": page.url, "title": await page.title(), "attempts": r["attempts"]}
            if r.get("timed_out"):
                out["timed_out"] = True
                out["note"] = f"'{wait_until}' wait timed out; page may still be usable"
            if r.get("download_started"):
                out["download_started"] = True
                out["note"] = r["note"]
            know = _knowledge_pointer_for(page.url)
            if know:
                out["knowledge"] = know
            return out
        return await guard(f"navigate {url}", body())


@mcp.tool()
async def browser_snapshot(max_lines: int = 300) -> dict:
    """Compact role+name outline of the visible page with the actionable `ref` INLINE (e.g.
    `button "Save" [ref=42]`) — read the page once and act from the SAME output, no separate
    browser_elements round-trip. Pierces open shadow DOM (those refs are clickable too) and
    shows same-origin iframe content (marked {frame:...}; use browser_aria or click_xy to act
    inside frames). Returns `gen` (the snapshot generation): re-snapshotting/scanning clears old
    refs, so a ref from a stale gen stops resolving — that's your guard against acting on a
    re-rendered element. PREFER this over browser_elements for most work."""
    async with sess.lock:
        async def body():
            page = await sess.ensure()
            await browsermod.ensure_helpers(page)
            res = await page.evaluate("(n) => window.__ba.snapshot(n)", max_lines)
            return {"ok": True, "url": page.url, "gen": res["gen"],
                    "lines": res["lines"], "snapshot": res["text"]}
        return await guard("snapshot", body())


@mcp.tool()
async def browser_export_session(path: str = "") -> dict:
    """Export the ACTIVE profile's session — cookies + per-origin localStorage — as a
    Playwright storage_state dict (also written to `path` as JSON if given). Snapshot a
    logged-in session so you can seed it into another profile with browser_import_session
    instead of hand-logging-in again. Returns cookie/origin counts (not the raw values)."""
    async with sess.lock:
        async def body():
            await sess.ensure()
            state = await browsermod.export_session(sess.context, path=path or None)
            return {"ok": True, "path": path or None, "cookies": len(state.get("cookies", [])),
                    "origins": [o.get("origin") for o in state.get("origins", [])]}
        return await guard("export_session", body())


@mcp.tool()
async def browser_import_session(path: str) -> dict:
    """Seed the ACTIVE profile with cookies (and localStorage for the current page's origin) from
    EITHER a JSON storage_state file made by browser_export_session OR a raw cookie-editor
    browser-extension export (a bare JSON array of cookie objects, auto-detected — no manual
    conversion needed when a user hands you a session that way). add_cookies covers cookie-based
    logins immediately; for localStorage on OTHER origins, navigate there first then re-import.
    Reload the page afterwards for the session to take effect."""
    async with sess.lock:
        async def body():
            page = await sess.ensure()
            res = await browsermod.import_session(sess.context, path, page=page)
            return {"ok": True, **res, "note": "reload the page for the seeded session to apply"}
        return await guard("import_session", body())


@mcp.tool()
async def browser_console(clear: bool = False, limit: int = 100) -> dict:
    """Return recent browser console messages, uncaught JS page errors, and FAILED network
    requests captured since the browser came up (newest last, capped). The way to debug our own
    web apps: see the actual JS error / dead subresource instead of guessing from a blank render.
    Pass clear=true to empty the buffer after reading. Entries are {type, text}; type is a console
    level (log/warning/error), 'pageerror', or 'requestfailed'."""
    async with sess.lock:
        async def body():
            await sess.ensure()                      # guarantees listeners are attached
            entries = sess.console_log[-max(1, min(limit, 300)):]
            out = {"ok": True, "count": len(entries), "total_buffered": len(sess.console_log),
                   "entries": entries}
            if clear:
                sess.console_log.clear()
            return out
        return await guard("console", body())


@mcp.tool()
async def browser_network(clear: bool = False, limit: int = 100, resource_types: list = None,
                          url_contains: str = "", reveal_auth: bool = False) -> dict:
    """Return recently captured network exchanges — request+response PAIRED into one entry each,
    via Playwright's native page.on('request'/'response') listeners (CDP-level, not page-JS), so
    unlike hand-patching window.fetch/XMLHttpRequest via browser_eval this can't be raced (capture
    starts the instant the tab exists — nothing before a patch would land is missed) or evaded
    (there's no page-JS surface for bundled/minified code to have cached a native fetch/XHR
    reference before). THE way to discover a site's real endpoint shape before switching to
    browser_request: do the action once through the normal UI, then call this instead of
    eyeballing a manual eval-patch buffer. Always recording — no separate 'start' call needed.

    Defaults to resource_type in {xhr, fetch, document} so static assets/images/fonts/analytics
    beacons don't drown the output — pass resource_types=["all"] to see everything, or your own
    list (e.g. ["script"]) to widen selectively. url_contains filters by a case-insensitive URL
    substring (e.g. your target domain) — you'll usually want this while mid-task on one site.
    Cookie/Authorization/Set-Cookie header VALUES are redacted to a length marker by default so
    they don't land in a transcript; pass reveal_auth=true when you actually need them (e.g. to
    hand-build a browser_request call from what you just observed).

    Entries are newest-first: {method, url, resource_type, ok, status, request_headers,
    request_body, response_headers, response_body(<=200k, but <=2k for resource_type='document' —
    full-page HTML isn't the point of this tool and blows the response budget fast; status/headers/
    redirect-chain visibility is unaffected, read page content via browser_read_text/snapshot
    instead), response_truncated, failure?}. Pass clear=true to empty the buffer after reading.
    (Also the browser_do 'network' op — same resource_types/url_contains/limit/reveal_auth fields
    on the step.)"""
    async with sess.lock:
        async def body():
            await sess.ensure()                      # guarantees listeners are attached
            entries = _dump_network(resource_types=resource_types, url_contains=url_contains,
                                    limit=limit, reveal_auth=reveal_auth)
            out = {"ok": True, "count": len(entries), "total_buffered": len(sess.network_log),
                   "entries": entries}
            if clear:
                sess.network_log.clear()
            return out
        return await guard("network", body())


@mcp.tool()
async def browser_diff(max_lines: int = 400) -> dict:
    """What CHANGED on the page since the last snapshot/diff — returns only the added and removed
    role+name lines (ref-agnostic, so ref churn isn't reported as change). The low-token way to
    drive multi-stage SPA flows: act, then browser_diff to see just the delta instead of
    re-reading the whole page. First call after a navigation reports the page as all-added; state
    resets on navigation. Also available as the browser_do 'snapshot_diff' op."""
    async with sess.lock:
        async def body():
            page = await sess.ensure()
            await browsermod.ensure_helpers(page)
            res = await page.evaluate("(n) => window.__ba.snapshotDiff(n)", max_lines)
            return {"ok": True, "url": page.url, "gen": res["gen"],
                    "added_count": res["added_count"], "removed_count": res["removed_count"],
                    "added": res["added"], "removed": res["removed"]}
        return await guard("diff", body())


@mcp.tool()
async def browser_aria(max_chars: int = 6000, strip_urls: bool = False) -> dict:
    """Playwright's NATIVE ARIA snapshot (canonical YAML role tree) from the accessibility tree.
    HIGH-FIDELITY but VERBOSE — can be 10k+ tokens on table/link-heavy pages. PREFER browser_snapshot
    first (role+name with refs inline, ~25x fewer tokens on link-heavy pages); reach for aria only
    when you need exact native roles/structure. Output is truncated to `max_chars` (default 6000;
    0 = uncapped) and `strip_urls=true` drops the per-link `- /url:` lines (big saving). Pierces open
    shadow DOM; iframes show as a node (use browser_pages/switch_page for frame internals). No refs."""
    async with sess.lock:
        async def body():
            page = await sess.ensure()
            aria = await browsermod.aria_snapshot(page, max_chars=max_chars, strip_urls=strip_urls)
            return {"ok": True, "url": page.url, "chars": len(aria),
                    "truncated": aria.endswith("prefer browser_snapshot]"), "aria": aria}
        return await guard("aria", body())


@mcp.tool()
async def browser_elements(contains: str = "") -> dict:
    """List visible actionable elements with a stable `ref`. Use the ref with browser_click /
    browser_type / browser_fill. Every element is ALWAYS stamped with its ref in the DOM, so a
    `contains` filter only narrows what's RETURNED (not what's stamped) — refs stay valid.
    Pass `contains` (case-insensitive substring of tag/type/name/text) to cut huge pages like
    Gmail down to just the controls you care about (e.g. contains='send' or 'subject'). ALL
    actionable elements are stamped regardless of the filter, so filtered-out refs stay valid.
    Refs are shadow-DOM-pierced (clickable) and monotonic per `gen`; browser_snapshot gives the
    same refs inline with role+name and is usually the better first call."""
    async with sess.lock:
        async def body():
            page = await sess.ensure()
            await browsermod.ensure_helpers(page)
            res = await page.evaluate("(c) => window.__ba.scan(c)", contains or "")
            return {"ok": True, "url": page.url, "gen": res["gen"], "count": res["count"],
                    "filter": contains, "elements": res["elements"]}
        return await guard(f"elements{' ~'+contains if contains else ''}", body())


@mcp.tool()
async def browser_read_text(selector: str = "", mode: str = "raw") -> dict:
    """Read page text. mode='raw' (default) → innerText of the page, or of a CSS `selector` if
    given. mode='readable' → a readability pass that strips nav/header/footer/aside/script/form
    chrome and returns the main <main>/<article> content — far fewer tokens for article-style
    pages (ignores `selector`). Use 'readable' when you just want the content, 'raw' when you need
    exact/all on-page text."""
    async with sess.lock:
        async def body():
            page = await sess.ensure()
            if mode == "readable":
                await browsermod.ensure_helpers(page)
                res = await page.evaluate("(n) => window.__ba.readable(n)", 20000)
                return {"ok": True, "url": page.url, "mode": "readable",
                        "chars": res["chars"], "text": res["text"]}
            if selector:
                txt = await page.locator(selector).first.inner_text(timeout=8000)
            else:
                txt = await page.evaluate("() => document.body.innerText")
            return {"ok": True, "url": page.url, "mode": "raw", "chars": len(txt), "text": txt[:20000]}
        return await guard(f"read_text {selector or '<body>'} [{mode}]", body())


@mcp.tool()
async def browser_click(ref: int) -> dict:
    """Humanized click on the element with this `ref` (from browser_elements)."""
    async with sess.lock:
        async def body():
            page = await sess.ensure()
            loc = page.locator(_ref_sel(ref)).first
            if await loc.count() == 0:
                raise RuntimeError(f"no element with ref={ref}; re-run browser_elements")
            await sess.human_click(loc)
            await page.wait_for_timeout(200)
            return {"ok": True, "clicked": ref, "url": page.url}
        return await guard(f"click ref={ref}", body())


@mcp.tool()
async def browser_click_xy(x: float, y: float) -> dict:
    """Real humanized trusted CDP mouse click at VIEWPORT coords (x,y) — routes to whatever is
    there, INCLUDING inside cross-origin iframes (reCAPTCHA), canvas, maps, or anything with no
    ref/text. Get coords from browser_eval getBoundingClientRect(); scroll into view first. Also
    the browser_do 'click_xy' op."""
    async with sess.lock:
        async def body():
            page = await sess.ensure()
            await sess.human_click_xy(x, y)
            await page.wait_for_timeout(150)
            return {"ok": True, "clicked_xy": [x, y], "url": page.url}
        return await guard(f"click_xy {x},{y}", body())


@mcp.tool()
async def browser_type(ref: int, text: str, submit: bool = False) -> dict:
    """Humanized typing into the element with this `ref`. submit=True presses Enter after."""
    async with sess.lock:
        async def body():
            page = await sess.ensure()
            loc = page.locator(_ref_sel(ref)).first
            if await loc.count() == 0:
                raise RuntimeError(f"no element with ref={ref}; re-run browser_elements")
            await sess.human_type(loc, text)
            if submit:
                await page.keyboard.press("Enter")
                await page.wait_for_timeout(300)
            return {"ok": True, "typed_into": ref, "submitted": submit, "url": page.url}
        return await guard(f"type ref={ref}", body())


@mcp.tool()
async def browser_fill(ref: int, text: str, submit: bool = False) -> dict:
    """Set a field's value directly (native setter + input/change events) — instant, no per-char
    drift; prefer over browser_type for forms. Works on input/textarea/contenteditable. submit=True
    presses Enter after (commits chips, closes autocomplete). Also the browser_do 'fill' op."""
    async with sess.lock:
        async def body():
            page = await sess.ensure()
            loc = page.locator(_ref_sel(ref)).first
            if await loc.count() == 0:
                raise RuntimeError(f"no element with ref={ref}; re-run browser_elements")
            applied = await loc.evaluate(
                """(el, text) => {
                    el.focus();
                    const tag = el.tagName.toLowerCase();
                    if (tag === 'input' || tag === 'textarea') {
                        const proto = tag === 'input' ? HTMLInputElement.prototype : HTMLTextAreaElement.prototype;
                        const setter = Object.getOwnPropertyDescriptor(proto, 'value').set;
                        setter.call(el, text);
                        el.dispatchEvent(new Event('input', {bubbles: true}));
                        el.dispatchEvent(new Event('change', {bubbles: true}));
                        return el.value;
                    }
                    // contenteditable / role=textbox
                    el.textContent = text;
                    el.dispatchEvent(new InputEvent('input', {bubbles: true}));
                    return el.textContent;
                }""", text)
            if submit:
                await page.keyboard.press("Enter")
                await page.wait_for_timeout(600)
            return {"ok": True, "filled": ref, "value": applied, "submitted": submit, "url": page.url}
        return await guard(f"fill ref={ref}", body())


@mcp.tool()
async def browser_eval(js: str) -> dict:
    """Run arbitrary JavaScript in the page and return its (JSON-serializable) result. The
    universal escape hatch — read an input's .value, inspect/modify the DOM, call site APIs,
    detect state that has no visible text. `js` may be an expression ("document.title") or a
    function body that returns a value. Keep results small/serializable."""
    async with sess.lock:
        async def body():
            page = await sess.ensure()
            expr = js.strip()
            # allow either a bare expression or multi-statement body with a return
            wrapped = expr if (expr.startswith("(") or "return" not in expr) else f"() => {{ {expr} }}"
            try:
                result = await page.evaluate(wrapped)
            except Exception:
                result = await page.evaluate(f"() => ({expr})")
            return {"ok": True, "result": result, "url": page.url}
        return await guard("eval", body())


@mcp.tool()
async def browser_login_view(url: str = "") -> dict:
    """Open a live noVNC view so a HUMAN can log into a site by hand (for sites needing
    a manual/2FA login). Optionally navigates to `url` first. The persistent profile keeps
    the login for all future automated runs. Call browser_login_done() when finished."""
    async with sess.lock:
        async def body():
            page = await sess.ensure()
            if url:
                await page.goto(url, wait_until="load", timeout=45000)
            sess.start_vnc()
            dashboard_url = _VIEW_URL.format(host=config.HOST_IP, ws=config.VIEWER_PORT)
            return {
                "ok": True,
                "instructions": [
                    f"Open the dashboard: {dashboard_url}  (log in, then click 'View' on "
                    f"'{config.ACTIVE_PROFILE}' — the profile this session is currently on).",
                    "The dashboard is INTERACTIVE — click/type directly in the embedded view "
                    "(resize=scale maps clicks correctly).",
                    "Log into the site by hand (email/password/2FA). The view stays up for the session.",
                    f"Auto-closes after {config.IDLE_TIMEOUT_SECONDS // 60} idle minutes unless "
                    "browser_idle_autoclose(enabled=False) was called.",
                ],
                "view_url": dashboard_url,
                "active_profile": config.ACTIVE_PROFILE,
                "url": page.url,
                "title": await page.title(),
            }
        return await guard("login_view", body())


@mcp.tool()
async def browser_login_done() -> dict:
    """Confirm a manual login stuck (reports the current page). Does NOT tear the live view down —
    it stays up and interactive for the rest of the session (call browser_view_stop to close it)."""
    async with sess.lock:
        async def body():
            page = await sess.ensure()
            return {"ok": True, "url": page.url, "title": await page.title(),
                    "note": "view left running (always-on). Use browser_view_stop to close it."}
        return await guard("login_done", body())


@mcp.tool()
async def browser_view() -> dict:
    """Open / get the ALWAYS-ON interactive live view of the real browser. The view is auto-started
    whenever the browser is up, so you can click and type in it any time (not just for logins).
    Returns the URL of the password-gated dashboard (config.VIEWER_PORT) — log in there, then
    click 'View' on the active profile to watch/control it (resize=scale maps clicks correctly;
    view_only=false guarantees interaction). Auto-closes after 30 idle minutes unless
    browser_idle_autoclose(enabled=False) was called — see browser_status for the idle countdown."""
    async with sess.lock:
        async def body():
            page = await sess.ensure()       # ensure() auto-starts the VNC
            try:
                sess.start_vnc()             # idempotent safety net
            except Exception:
                pass
            dashboard_url = _VIEW_URL.format(host=config.HOST_IP, ws=config.VIEWER_PORT)
            return {
                "ok": True,
                "instructions": [
                    f"Open the dashboard: {dashboard_url}  (log in, then click 'View' on "
                    f"'{config.ACTIVE_PROFILE}' — the profile this session is currently on).",
                    "The dashboard is fully interactive — click and type directly in the embedded view.",
                    f"Auto-closes after {config.IDLE_TIMEOUT_SECONDS // 60} idle minutes unless "
                    "browser_idle_autoclose(enabled=False) was called.",
                ],
                "view_url": dashboard_url,
                "active_profile": config.ACTIVE_PROFILE,
                "vnc_up": sess.vnc_up() and sess.public_vnc_up(), "url": page.url,
            }
        return await guard("view", body())


@mcp.tool()
async def browser_view_stop() -> dict:
    """Stop the live view (frees x11vnc/websockify). It will auto-start again on the next browser action."""
    async with sess.lock:
        async def body():
            sess.stop_vnc()
            return {"ok": True, "note": "live view stopped (auto-restarts on next browser action)"}
        return await guard("view_stop", body())


@mcp.tool()
async def browser_idle_autoclose(enabled: bool) -> dict:
    """Turn the 30-minute idle auto-close on/off. When ON (the default), any REGISTERED profile
    that goes IDLE_TIMEOUT_SECONDS (30 min) without a tool call gets its Chrome + both VNC
    endpoints closed automatically — same effect as browser_stop() on just that profile. Turn
    this OFF before starting a long-running task that has quiet gaps between tool calls (e.g.
    waiting on an external process) so it doesn't get killed out from under you, then turn it
    back ON when done. Re-enabling resets the idle clock to now for THIS process's active
    profile, so you always get a fresh 30 minutes before it can fire — turning it on never
    instantly closes something that was merely idle while it was off."""
    global _idle_autoclose_enabled
    _idle_autoclose_enabled = enabled
    if enabled:
        _touch_activity()
    return {
        "ok": True,
        "idle_autoclose_enabled": _idle_autoclose_enabled,
        "idle_timeout_seconds": config.IDLE_TIMEOUT_SECONDS,
    }


@mcp.tool()
async def browser_screenshot(full_page: bool = False, selector: str = "", ref: int = -1) -> dict:
    """Save a PNG screenshot (fallback for reading visual content). Returns the file path. Pass a
    `selector` or a `ref` (from browser_snapshot/elements) to capture just THAT element — far
    fewer tokens than a full frame when you only need to see one control (a captcha tile, a chart,
    an error toast). No selector/ref → viewport (or full_page=True for the whole scroll height)."""
    async with sess.lock:
        async def body():
            page = await sess.ensure()
            if ref >= 0 or selector:
                await browsermod.ensure_helpers(page)
            path = os.path.join(config.SHOT_DIR, time.strftime("%Y%m%d_%H%M%S") + ".png")
            await browsermod.screenshot(page, path, full_page=full_page,
                                        selector=selector or None, ref=(ref if ref >= 0 else None))
            return {"ok": True, "path": path, "url": page.url}
        return await guard("screenshot", body())


@mcp.tool()
async def browser_click_text(text: str, exact: bool = True, nth: int = None) -> dict:
    """Click the VISIBLE element whose text matches `text`, with a real mouse click on its
    nearest button/menu-item. Use this for buttons, tabs, menu items, and links you can SEE
    by their label (e.g. "EXPORT", "Download CSV", "7 days") — more robust than ref-clicks
    for custom/SPA controls and pop-up menus. exact=False matches a substring. exact match also
    tolerates a purely decorative trailing glyph (an arrow/chevron) on the element's own text, so
    a uniquely-labeled "Continue →" button is matchable via text="Continue". If MORE THAN ONE
    visible element shares the label, this does NOT guess — it errors with every candidate's
    tag/role/text/coords; pass `nth` (0-indexed into that same candidate order) to click a
    SPECIFIC one deterministically without falling back to click_xy's fragile raw coordinates."""
    async with sess.lock:
        async def body():
            page = await sess.ensure()
            hit = await sess.click_text(text, exact=exact, nth=nth)
            if not hit["clicked"]:
                raise _click_text_error(text, hit)
            await page.wait_for_timeout(200)
            return {"ok": True, "clicked_text": text, "matches": hit["matches"], "url": page.url}
        return await guard(f'click_text "{text}"', body())


@mcp.tool()
async def browser_has_text(text: str, exact: bool = False) -> dict:
    """Check whether a VISIBLE element with this text currently exists (e.g. to confirm a
    menu opened, a page loaded, or a login succeeded). Read-only."""
    async with sess.lock:
        async def body():
            page = await sess.ensure()
            found = await page.evaluate(
                """({text, exact}) => [...document.querySelectorAll('*')].some(e =>
                    e.childElementCount===0 && e.innerText && e.getBoundingClientRect().width>0 &&
                    (exact ? e.innerText.trim()===text : e.innerText.toLowerCase().includes(text.toLowerCase())))""",
                {"text": text, "exact": exact})
            return {"ok": True, "found": found, "text": text}
        return await guard(f'has_text "{text}"', body())


@mcp.tool()
async def browser_scroll(dy: int = 600, dx: int = 0) -> dict:
    """Scroll the page by (dx, dy) pixels (positive dy = down). Use to reveal off-screen content."""
    async with sess.lock:
        async def body():
            page = await sess.ensure()
            await page.mouse.wheel(dx, dy)
            await page.wait_for_timeout(150)
            return {"ok": True, "dx": dx, "dy": dy, "url": page.url}
        return await guard(f"scroll {dy}", body())


@mcp.tool()
async def browser_press(key: str) -> dict:
    """Press a keyboard key on the page, e.g. 'Enter', 'Escape', 'Tab', 'PageDown', 'ArrowDown'."""
    async with sess.lock:
        async def body():
            page = await sess.ensure()
            await page.keyboard.press(key)
            await page.wait_for_timeout(150)
            return {"ok": True, "key": key, "url": page.url}
        return await guard(f"press {key}", body())


@mcp.tool()
async def browser_back() -> dict:
    """Navigate back in browser history."""
    async with sess.lock:
        async def body():
            page = await sess.ensure()
            await page.go_back(timeout=30000)
            return {"ok": True, "url": page.url, "title": await page.title()}
        return await guard("back", body())


@mcp.tool()
async def browser_list_downloads(limit: int = 10) -> dict:
    """List the most recently downloaded files (newest first). Scans BOTH the agent's routed folder
    (downloads triggered by a click / browser_download) AND Chrome's default dir (/root/Downloads),
    where a file you download BY HAND in the live noVNC view lands — so manual downloads show up too."""
    os.makedirs(config.DOWNLOAD_DIR, exist_ok=True)
    dirs = [config.DOWNLOAD_DIR] + list(getattr(config, "EXTRA_DOWNLOAD_DIRS", []))
    files = browsermod.collect_downloads(dirs, limit=limit)
    return {"ok": True, "dirs": dirs, "files": files}


@mcp.tool()
async def browser_wait(ms: int = 1000) -> dict:
    """Wait for a number of milliseconds (e.g. to let a page or animation settle)."""
    async with sess.lock:
        async def body():
            page = await sess.ensure()
            await page.wait_for_timeout(min(max(ms, 0), 30000))
            return {"ok": True, "waited_ms": ms, "url": page.url}
        return await guard(f"wait {ms}", body())


@mcp.tool()
async def browser_execute(instruction: str, max_steps: int = 20) -> dict:
    """Autonomous task execution. Give a plain-English instruction and the agent plans
    and executes it step-by-step using GPT-4o internally — no need to orchestrate each
    click yourself. Returns {"ok", "result", "data", "steps_taken"}.

    Examples:
      browser_execute("Search for 'best standing desks' on Amazon and return the title and price of the first result")
      browser_execute("Log into LinkedIn and send a connection request to the first suggested person")
      browser_execute("Fill in the contact form with name=John, email=john@test.com, message=Hello")
      browser_execute("Go to Gmail and return the subject lines of the last 5 unread emails")

    Tips:
      - Navigate to the right page FIRST with browser_navigate, then call this.
      - For tasks needing a specific logged-in session, ensure the profile is active.
      - max_steps default 20 is enough for most tasks; increase to 35 for complex multi-page flows.
    """
    from agent_execute import run_execute
    import browser as browsermod

    async with sess.lock:
        async def body():
            page = await sess.ensure()
            await browsermod.ensure_helpers(page)
            result = await run_execute(instruction, page, max_steps=max_steps)
            log.info("[execute] done: ok=%s steps=%s result=%.120s",
                     result.get("ok"), result.get("steps_taken"), result.get("result", ""))
            return result
        return await guard(f"execute: {instruction[:60]}", body())


if __name__ == "__main__":
    log.info("browser-agent MCP starting (stdio)")
    mcp.run()
