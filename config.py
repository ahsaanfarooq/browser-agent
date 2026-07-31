"""Standalone config for the browser-agent MCP. No dependency on gsc-auto-indexer."""
import os

BASE        = "/root/browser-agent"


def _load_proxy():
    """Read /root/infra/proxy.env and return (host, port, user, pass, proxy_url)."""
    env = {}
    try:
        for line in open("/root/infra/proxy.env").read().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            env[k.strip()] = v.strip()
    except OSError:
        pass
    src = env.get("PROXY_SOURCE", "pc")
    if src == "uk":
        host = env.get("IPROYAL_HOST", "51.194.49.154")
        port = int(env.get("IPROYAL_PORT", "12324"))
        user = env.get("IPROYAL_USER", "")
        pwd  = env.get("IPROYAL_PASS", "")
        url  = f"socks5://{user}:{pwd}@{host}:{port}"
        return host, port, user, pwd, url
    # pc: SSH tunnel (no auth)
    return "127.0.0.1", 20000, "", "", "socks5://127.0.0.1:20000"


def _parse_proxy_url(url):
    """socks5://[user:pass@]host:port -> (host, port, user, pass). Used by set_active() to keep
    PROXY_HOST/PORT/USER/PASS in sync with whichever profile is active — see set_active()'s
    docstring for why this matters (those four used to only ever reflect the box-wide default)."""
    import re
    m = re.match(r"socks5://(?:([^:@]*):([^@]*)@)?([^:]+):(\d+)$", url or "")
    if not m:
        return "127.0.0.1", 20000, "", ""
    user, pwd, host, port = m.groups()
    return host, int(port), user or "", pwd or ""


def chrome_proxy_flag():
    """Return the --proxy-server value safe for Chrome's subprocess flag.
    Chrome cannot handle credentials in socks5:// URLs — for authenticated
    proxies we route through the local socks5-relay (127.0.0.1:20001)."""
    if PROXY_USER:
        return "socks5://127.0.0.1:20001"
    return PROXY

_proxy_host, _proxy_port, _proxy_user, _proxy_pass, _proxy_url = _load_proxy()
PROFILE_DIR = os.path.join(BASE, "profiles", "malikahsaan634")
LOG_DIR     = os.path.join(BASE, "logs")
ERR_DIR     = os.path.join(LOG_DIR, "errors")
SHOT_DIR    = os.path.join(LOG_DIR, "shots")
# Shared across every server.py process (one spawns per open Claude Code / MCP client session) so
# idle-autoclose reflects activity from ANY of them, not just the process doing the check — a
# sibling session that's merely idle from its own point of view must not be able to auto-close a
# browser another session is actively driving. See server.py's _touch_activity()/_last_activity().
ACTIVITY_FILE = os.path.join(LOG_DIR, ".last_activity")
RECIPE_DIR  = os.path.join(BASE, "recipes")
DOWNLOAD_DIR = os.path.join(BASE, "downloads")
# Also scanned by browser_list_downloads: Chrome's own default folder, where a file downloaded BY
# HAND in the live noVNC view lands (not the Playwright-routed DOWNLOAD_DIR). Env-overridable.
EXTRA_DOWNLOAD_DIRS = [d for d in os.environ.get("BA_EXTRA_DOWNLOAD_DIRS", "/root/Downloads").split(os.pathsep) if d]

# --- display / chrome ---
DISPLAY   = ":63"               # malikahsaan634's derived display (gsc uses :50/:51+)
SCREEN    = "1920x1080x24"
CHROME_BIN = "/usr/bin/google-chrome"
WINDOW    = "1920,1080"

# --- CDP (gsc uses 9222+, we use 9322 + profile index — malikahsaan634 is index 3) ---
CDP_PORT = 9325
CDP_URL  = f"http://127.0.0.1:{CDP_PORT}"

# --- network: residential proxy, fail-closed (never the bare VPS IP) ---
# Controlled by /root/infra/proxy.env  (PROXY_SOURCE=pc|uk)
PROXY_HOST = _proxy_host
PROXY_PORT = _proxy_port
PROXY_USER = _proxy_user
PROXY_PASS = _proxy_pass
PROXY      = _proxy_url
DEFAULT_PROXY = PROXY            # canonical shared proxy; profiles fall back to this

# --- active profile (mutated at runtime by profiles.activate); 'malikahsaan634' is the default
# (2026-07-12 — was 'main', deleted; malikahsaan634 also backs qwen-bot/chatgpt-api via the
# Phase 3 broker, see browser.py's tab-ownership guard for why sharing it here is safe) ---
ACTIVE_PROFILE = "malikahsaan634"

# --- live view (manual login via noVNC). ---
HOST_IP  = "72.61.119.84"
SSH_USER = "root"
VNC_PORT = 6000          # malikahsaan634's derived vnc_port (was 5970 for 'main', index 0)
WS_PORT  = 7000          # localhost-only websockify; reach via SSH tunnel (the safe path)
WS_PUBLIC_PORT = 7001    # SECOND websockify, bound to 0.0.0.0 — but firewalld on this box only
                         # opens 6961-6970/tcp, so non-index-0 profiles (this one included) are
                         # NOT actually reachable directly from outside (confirmed 2026-07-11:
                         # `firewall-cmd --list-all`). Left running for local diagnostics only —
                         # don't hand this port out as a working URL. VIEWER_PORT below (the
                         # dashboard) is the real externally-reachable way to view ANY profile,
                         # including this one now that it isn't index 0.
                         # x11vnc itself still only binds 127.0.0.1:VNC_PORT either way.
VIEWER_PORT = 4021       # dashboard/server (pm2: browser-agent-dashboard) listens here — this
                         # already-open port (firewalld's open 4001-4100/tcp range) is the ONLY
                         # externally-reachable way to view a non-'main' profile, since only
                         # profile index 0's ws_port (6970) falls inside firewalld's open
                         # 6961-6970/tcp range; every other profile's ws_port does not. The
                         # dashboard is password-gated (DASHBOARD_PASSWORD env var) and internally
                         # reverse-proxies to whichever profile's ws_port is selected. Superseded
                         # viewer/server.js, which only proxied the single 'main' profile with no
                         # auth. (2026-07-12)

# --- idle auto-close, toggleable via the browser_idle_autoclose MCP tool ---
IDLE_TIMEOUT_SECONDS = 30 * 60      # close Chrome + both VNC endpoints after this long with no tool call
IDLE_CHECK_INTERVAL_SECONDS = 60    # how often the background watchdog checks in server.py

# --- captcha solving (2captcha / compatible) ---
TWOCAPTCHA_KEY_FILE = os.path.join(BASE, ".2captcha_key")
TWOCAPTCHA_IN  = "https://2captcha.com/in.php"
TWOCAPTCHA_RES = "https://2captcha.com/res.php"

def twocaptcha_key():
    """API key from env TWOCAPTCHA_API_KEY, else the .2captcha_key file. '' if unset."""
    k = os.environ.get("TWOCAPTCHA_API_KEY", "").strip()
    if k:
        return k
    try:
        return open(TWOCAPTCHA_KEY_FILE).read().strip()
    except Exception:
        return ""


def build_chrome_flags():
    """Build Chrome launch flags from the CURRENT active-profile globals (PROFILE_DIR,
    CDP_PORT, PROXY). Rebuilt by set_active() on every profile switch."""
    return [
        f"--remote-debugging-port={CDP_PORT}",
        "--remote-debugging-address=127.0.0.1",
        "--remote-allow-origins=*",                              # Chrome 132+ CDP ws origin gate
        "--no-sandbox",
        "--disable-dev-shm-usage",
        "--use-angle=swiftshader-webgl",                         # NOT --disable-gpu (that's a tell)
        "--ignore-gpu-blocklist",
        "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",  # stop WebRTC IP leak
        "--disable-blink-features=AutomationControlled",
        "--disable-features=OptimizationGuideModelDownloading,OptimizationHintsFetching,OptimizationTargetPrediction,OptimizationHints",
        "--password-store=basic",
        f"--user-data-dir={PROFILE_DIR}",
        f"--window-size={WINDOW}",
        "--no-first-run",
        "--no-default-browser-check",
        f"--proxy-server={chrome_proxy_flag()}",
        # Every profile proxies through the residential SOCKS5 relay, which can't loop back to
        # this VPS's own address — a navigate to localhost/127.0.0.1/this box's public IP just
        # hangs forever. Bypass the proxy for this VPS specifically (2026-07-25).
        "--proxy-bypass-list=127.0.0.1;localhost;72.61.119.84",
        # No explicit startup URL: let Chrome open its normal New Tab Page when nothing else
        # has navigated yet, instead of a jarring blank about:blank (2026-07-13 — the live
        # view used to always show about:blank on a genuinely fresh profile).
    ] + _profile_extension_flags()


def _profile_extension_flags():
    """Per-profile unpacked-extension opt-in (2026-07-17): if <PROFILE_DIR>/load_extensions.txt
    exists, each non-empty line is a path to an unpacked extension dir, loaded via
    --load-extension. Used for pg-flow-bulk on the Flow profile; no effect on other profiles."""
    try:
        f = os.path.join(PROFILE_DIR, "load_extensions.txt")
        if os.path.isfile(f):
            paths = [l.strip() for l in open(f) if l.strip() and os.path.isdir(l.strip())]
            if paths:
                return [f"--load-extension={','.join(paths)}"]
    except Exception:
        pass
    return []


CHROME_FLAGS = build_chrome_flags()


def set_active(name, profile_dir, cdp_port, proxy_url, display, vnc_port, ws_port, ws_public_port):
    """Repoint the live config.* at one profile so the rest of the MCP (browser.py) drives it.
    Called by profiles.activate(); see profiles.py for the registry and derived_ports().

    Also re-derives PROXY_HOST/PORT/USER/PASS from proxy_url (2026-07-25) — these used to stay
    frozen at whatever the box-wide default was at import time, so a per-profile proxy override
    (profiles.json's "proxy" field) silently had NO effect on chrome_proxy_flag()'s relay-vs-direct
    decision, browser_request's out-of-band httpx proxy, or proxy.is_alive()'s pre-launch liveness
    check — all three keyed off the stale globals instead of the actually-active profile's proxy.
    Found while building the pc/uk proxy-switch tool for the Fiverr profiles."""
    global ACTIVE_PROFILE, PROFILE_DIR, CDP_PORT, CDP_URL, PROXY, CHROME_FLAGS
    global DISPLAY, VNC_PORT, WS_PORT, WS_PUBLIC_PORT
    global PROXY_HOST, PROXY_PORT, PROXY_USER, PROXY_PASS
    ACTIVE_PROFILE = name
    PROFILE_DIR = profile_dir
    CDP_PORT = cdp_port
    CDP_URL = f"http://127.0.0.1:{cdp_port}"
    PROXY = proxy_url
    PROXY_HOST, PROXY_PORT, PROXY_USER, PROXY_PASS = _parse_proxy_url(proxy_url)
    DISPLAY = display
    VNC_PORT = vnc_port
    WS_PORT = ws_port
    WS_PUBLIC_PORT = ws_public_port
    CHROME_FLAGS = build_chrome_flags()
