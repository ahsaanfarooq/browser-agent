"""browser-agent MCP configuration. Edit these values or set environment variables."""
import os

BASE = os.environ.get("BA_BASE", os.path.dirname(os.path.abspath(__file__)))


def _load_proxy():
    """Load proxy settings from proxy.env (next to this file) or environment variables."""
    env = {}
    proxy_env_path = os.path.join(BASE, "proxy.env")
    try:
        for line in open(proxy_env_path).read().splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            env[k.strip()] = v.strip()
    except OSError:
        pass
    # Environment variables override proxy.env
    for key in ("PROXY_SOURCE", "IPROYAL_HOST", "IPROYAL_PORT", "IPROYAL_USER", "IPROYAL_PASS"):
        if key in os.environ:
            env[key] = os.environ[key]

    src = env.get("PROXY_SOURCE", "pc")
    if src == "uk":
        host = env.get("IPROYAL_HOST", "geo.iproyal.com")
        port = int(env.get("IPROYAL_PORT", "12321"))
        user = env.get("IPROYAL_USER", "")
        pwd  = env.get("IPROYAL_PASS", "")
        url  = f"socks5://{user}:{pwd}@{host}:{port}"
        return host, port, user, pwd, url
    # pc: local SSH tunnel (no auth) — good for development
    return "127.0.0.1", 20000, "", "", "socks5://127.0.0.1:20000"


def chrome_proxy_flag():
    """Chrome cannot handle credentials in socks5:// URLs — route through local relay."""
    if PROXY_USER:
        return "socks5://127.0.0.1:20001"
    return PROXY


_proxy_host, _proxy_port, _proxy_user, _proxy_pass, _proxy_url = _load_proxy()

# ── Paths ──────────────────────────────────────────────────────────────────────
DEFAULT_PROFILE = os.environ.get("BA_PROFILE", "main")
PROFILE_DIR     = os.path.join(BASE, "profiles", DEFAULT_PROFILE)
LOG_DIR         = os.path.join(BASE, "logs")
ERR_DIR         = os.path.join(LOG_DIR, "errors")
SHOT_DIR        = os.path.join(LOG_DIR, "shots")
ACTIVITY_FILE   = os.path.join(LOG_DIR, ".last_activity")
RECIPE_DIR      = os.path.join(BASE, "recipes")
DOWNLOAD_DIR    = os.path.join(BASE, "downloads")
EXTRA_DOWNLOAD_DIRS = [
    d for d in os.environ.get("BA_EXTRA_DOWNLOAD_DIRS", "").split(os.pathsep) if d
]

# ── Display / Chrome ───────────────────────────────────────────────────────────
DISPLAY    = os.environ.get("BA_DISPLAY", ":1")
SCREEN     = os.environ.get("BA_SCREEN", "1920x1080x24")
CHROME_BIN = os.environ.get("BA_CHROME_BIN", "/usr/bin/google-chrome")
WINDOW     = "1920,1080"

# ── CDP ───────────────────────────────────────────────────────────────────────
CDP_PORT = int(os.environ.get("BA_CDP_PORT", "9222"))
CDP_URL  = f"http://127.0.0.1:{CDP_PORT}"

# ── Proxy ─────────────────────────────────────────────────────────────────────
PROXY_HOST    = _proxy_host
PROXY_PORT    = _proxy_port
PROXY_USER    = _proxy_user
PROXY_PASS    = _proxy_pass
PROXY         = _proxy_url
DEFAULT_PROXY = PROXY

# ── Live view ─────────────────────────────────────────────────────────────────
HOST_IP        = os.environ.get("BA_HOST_IP", "127.0.0.1")
SSH_USER       = os.environ.get("BA_SSH_USER", "root")
VNC_PORT       = int(os.environ.get("BA_VNC_PORT", "5900"))
WS_PORT        = int(os.environ.get("BA_WS_PORT", "6900"))
WS_PUBLIC_PORT = int(os.environ.get("BA_WS_PUBLIC_PORT", "6901"))
VIEWER_PORT    = int(os.environ.get("BA_VIEWER_PORT", "4000"))

# ── Active profile (mutated at runtime by profiles.activate) ──────────────────
ACTIVE_PROFILE = DEFAULT_PROFILE

# ── Idle auto-close ───────────────────────────────────────────────────────────
IDLE_TIMEOUT_SECONDS       = 30 * 60
IDLE_CHECK_INTERVAL_SECONDS = 60

# ── Captcha solving (2captcha / compatible) ───────────────────────────────────
TWOCAPTCHA_KEY_FILE = os.path.join(BASE, ".2captcha_key")
TWOCAPTCHA_IN  = "https://2captcha.com/in.php"
TWOCAPTCHA_RES = "https://2captcha.com/res.php"


def twocaptcha_key():
    k = os.environ.get("TWOCAPTCHA_API_KEY", "").strip()
    if k:
        return k
    try:
        return open(TWOCAPTCHA_KEY_FILE).read().strip()
    except Exception:
        return ""


def build_chrome_flags():
    return [
        f"--remote-debugging-port={CDP_PORT}",
        "--remote-debugging-address=127.0.0.1",
        "--remote-allow-origins=*",
        "--no-sandbox",
        "--disable-dev-shm-usage",
        "--use-angle=swiftshader-webgl",
        "--ignore-gpu-blocklist",
        "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
        "--disable-blink-features=AutomationControlled",
        "--disable-features=OptimizationGuideModelDownloading,OptimizationHintsFetching,OptimizationTargetPrediction,OptimizationHints",
        "--password-store=basic",
        f"--user-data-dir={PROFILE_DIR}",
        f"--window-size={WINDOW}",
        "--no-first-run",
        "--no-default-browser-check",
        f"--proxy-server={chrome_proxy_flag()}",
    ] + _profile_extension_flags()


def _profile_extension_flags():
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
    """Switch the live config to a different profile. Called by profiles.activate()."""
    global ACTIVE_PROFILE, PROFILE_DIR, CDP_PORT, CDP_URL, PROXY, CHROME_FLAGS
    global DISPLAY, VNC_PORT, WS_PORT, WS_PUBLIC_PORT
    ACTIVE_PROFILE  = name
    PROFILE_DIR     = profile_dir
    CDP_PORT        = cdp_port
    CDP_URL         = f"http://127.0.0.1:{cdp_port}"
    PROXY           = proxy_url
    DISPLAY         = display
    VNC_PORT        = vnc_port
    WS_PORT         = ws_port
    WS_PUBLIC_PORT  = ws_public_port
    CHROME_FLAGS    = build_chrome_flags()
