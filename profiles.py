"""Multi-profile registry for the browser-agent MCP.

Each profile = its own Chrome user-data-dir (isolated cookies / Google login), its own CDP port,
its own virtual display, and its own VNC port pair — all derived from a stable per-profile index
(derived_ports()) so nothing ever collides. Exactly ONE profile is 'active' *in this process* at
a time; activate(name) rewrites the live config.* values so every browser op in THIS process
transparently drives that profile. Because each Claude Code session gets its own server.py
process with its own in-memory config.*, different sessions can each activate a DIFFERENT
profile concurrently without racing — see browser.py's kill_profile()/profile_is_running() for
how the idle-autoclose sweep and admin_cli.py act on a profile without going through activate()
(which would disturb whichever profile the CALLING process is on). The active selection is
persisted to disk (the `active` file) so it survives MCP reconnects — you set it once, it sticks.
"""
import os, re, json, logging, shutil
import config
import browser

log = logging.getLogger("ba.profiles")

PROFILES_DIR = os.path.join(config.BASE, "profiles")
REGISTRY     = os.path.join(PROFILES_DIR, "profiles.json")
ACTIVE_FILE  = os.path.join(PROFILES_DIR, "active")
BASE_CDP     = 9322                      # profile index 0 -> 9322 (the original 'main')
DISPLAY_BASE = 60                        # index 0 -> :60 (today's hardcoded default)
VNC_PORT_BASE = 5970
WS_PORT_BASE  = 6970
WS_PUBLIC_PORT_BASE = 6971
PORT_STRIDE   = 10                       # spacing between profiles' vnc/ws ports
MAX_PROFILES  = 40                       # displays :60-:99 - room for ~24 known profiles (3
                                          # existing + qwen quota pool + chatgpt-api + 19 GSC
                                          # site/ext accounts) plus headroom. Raise deliberately;
                                          # confirm the new range is still clear of anything else
                                          # on the box before raising further.

# Disaster-recovery seed ONLY — used if profiles.json itself is missing/corrupt (_load()'s own
# fallback below). Normal operation always reads the real, on-disk registry; this never runs
# otherwise. 'malikahsaan634' (2026-07-12, was 'main' — deleted) is the MCP's default identity;
# see config.py's ACTIVE_PROFILE comment.
_SEED = {"malikahsaan634": {"index": 3, "dir": "malikahsaan634", "tags": ["chatgpt", "quota-pool", "qwen"]}}


def _safe_dir(name):
    """Filesystem-safe directory name (the registry key keeps the literal name, '@' and all)."""
    return re.sub(r"[^A-Za-z0-9._-]", "_", name) or "profile"


def profile_dir(name):
    reg = _load()
    sub = reg.get(name, {}).get("dir") or _safe_dir(name)
    return os.path.join(PROFILES_DIR, sub)


def _load():
    try:
        with open(REGISTRY) as f:
            reg = json.load(f)
            if reg:
                return reg
    except Exception:
        pass
    return dict(_SEED)


def _save(reg):
    os.makedirs(PROFILES_DIR, exist_ok=True)
    tmp = REGISTRY + ".tmp"
    with open(tmp, "w") as f:
        json.dump(reg, f, indent=2)
    os.replace(tmp, REGISTRY)


def _next_index(reg):
    used = {p.get("index", 0) for p in reg.values()}
    i = 0
    while i in used:
        i += 1
    return i


def cdp_port_for(name):
    return BASE_CDP + _load().get(name, {}).get("index", 0)


def derived_ports(index):
    """All per-profile network/display identity, derived the same deterministic way cdp_port
    already was. One profile = one index = one full set of non-colliding ports/display."""
    if index >= MAX_PROFILES:
        raise ValueError(f"profile index {index} >= MAX_PROFILES={MAX_PROFILES} — display/port "
                          "ranges are pre-reserved; raise MAX_PROFILES deliberately (profiles.py) "
                          "and confirm the new range doesn't collide with anything else on the box.")
    ws_port = WS_PORT_BASE + index * PORT_STRIDE
    if ws_port == 7080:
        # Collides with LiteSpeed WebAdmin's fixed default port on this box (discovered
        # 2026-07-13 — trustautomations634/index 11 landed exactly on it: the dashboard's View
        # silently proxied to litespeed instead of websockify, since a raw TCP connect to 7080
        # still "succeeds" so vnc_up()'s health check never caught it). Pushed past the entire
        # normal ws_port range (index 0..MAX_PROFILES-1 tops out at WS_PORT_BASE + 390) so it can
        # never collide with any other index's own derived ws_port either.
        ws_port = 7080 + PORT_STRIDE * MAX_PROFILES
    return {
        "cdp_port":       BASE_CDP + index,
        "display":        f":{DISPLAY_BASE + index}",
        "vnc_port":       VNC_PORT_BASE + index * PORT_STRIDE,
        "ws_port":        ws_port,
        "ws_public_port": WS_PUBLIC_PORT_BASE + index * PORT_STRIDE,
    }


def list_profiles():
    """Registry as {name: {index, dir, cdp_port, display, vnc_port, ws_port, ws_public_port,
    proxy, tags, exists, active}}."""
    reg = _load()
    active = get_active()
    out = {}
    for name, e in reg.items():
        d = profile_dir(name)
        idx = e.get("index", 0)
        out[name] = {
            "index":    idx,
            "dir":      d,
            **derived_ports(idx),
            "proxy":    e.get("proxy") or config.DEFAULT_PROXY,
            "tags":     e.get("tags", []),
            "exists":   os.path.isdir(d) and bool(os.listdir(d)) if os.path.isdir(d) else False,
            "active":   name == active,
        }
    return out


def add(name, proxy_url=None, tags=None):
    """Register a new profile (idempotent) and create its empty user-data-dir."""
    reg = _load()
    if name not in reg:
        entry = {"index": _next_index(reg), "dir": _safe_dir(name)}
        if proxy_url:
            entry["proxy"] = proxy_url
        if tags:
            entry["tags"] = list(tags)
        reg[name] = entry
        _save(reg)
    os.makedirs(profile_dir(name), exist_ok=True)
    log.info("profile ready: %s -> %s (cdp %s)", name, profile_dir(name), cdp_port_for(name))
    return reg[name]


def get_active():
    try:
        n = open(ACTIVE_FILE).read().strip()
        if n and n in _load():
            return n
    except Exception:
        pass
    return "malikahsaan634"   # default identity (2026-07-12, was "main" — deleted)


def _persist_active(name):
    os.makedirs(PROFILES_DIR, exist_ok=True)
    with open(ACTIVE_FILE, "w") as f:
        f.write(name)


def activate(name):
    """Point the live config.* at `name` (CDP port, display, VNC ports, proxy, on-disk dir).
    Does NOT (re)launch Chrome — the caller restarts the session so the next ensure() cold-starts
    this profile's Chrome on its own CDP port/display."""
    reg = _load()
    if name not in reg:
        raise KeyError(f"unknown profile {name!r} — add it first (browser_add_profile)")
    e = reg[name]
    ports = derived_ports(e.get("index", 0))
    px = e.get("proxy") or config.DEFAULT_PROXY
    os.makedirs(profile_dir(name), exist_ok=True)
    config.set_active(name, profile_dir(name), ports["cdp_port"], px, ports["display"],
                       ports["vnc_port"], ports["ws_port"], ports["ws_public_port"])
    _persist_active(name)
    log.info("activated profile %s | dir=%s cdp=%s display=%s vnc=%s ws=%s proxy=%s",
              name, profile_dir(name), ports["cdp_port"], ports["display"], ports["vnc_port"],
              ports["ws_port"], px)
    return {"name": name, "dir": profile_dir(name), "proxy": px, **ports}


def rename(old, new):
    """Rename a profile: move its on-disk dir, update the registry key, and carry over the
    persisted 'last active' pointer if `old` was it. Refuses if `old` is currently running (its
    Chrome must be closed first — see admin_cli.py's `close` command / browser.profile_is_running)."""
    reg = _load()
    if old not in reg:
        raise KeyError(f"unknown profile {old!r}")
    if new in reg:
        raise KeyError(f"a profile named {new!r} already exists")
    ports = derived_ports(reg[old].get("index", 0))
    if browser.profile_is_running(ports):
        raise RuntimeError(f"profile {old!r} is currently running — close it first")
    old_dir, new_dir = profile_dir(old), os.path.join(PROFILES_DIR, _safe_dir(new))
    if os.path.isdir(old_dir):
        os.rename(old_dir, new_dir)
    entry = reg.pop(old)
    entry["dir"] = _safe_dir(new)
    reg[new] = entry
    _save(reg)
    if get_active() == old:
        _persist_active(new)
    log.info("renamed profile %s -> %s", old, new)
    return {"name": new, "dir": new_dir, **derived_ports(entry.get("index", 0))}


def delete(name, force=False):
    """Remove a profile from the registry and delete its on-disk dir. Refuses if it's currently
    running unless force=True (admin_cli.py's `delete` command relies on this function's own
    guard — it does not independently check running state)."""
    reg = _load()
    if name not in reg:
        raise KeyError(f"unknown profile {name!r}")
    ports = derived_ports(reg[name].get("index", 0))
    if not force and browser.profile_is_running(ports):
        raise RuntimeError(f"profile {name!r} is currently running — close it first")
    shutil.rmtree(profile_dir(name), ignore_errors=True)
    del reg[name]
    _save(reg)
    if get_active() == name:
        _persist_active("malikahsaan634" if "malikahsaan634" in reg else next(iter(reg), "malikahsaan634"))
    log.info("deleted profile %s", name)


def bootstrap():
    """At MCP startup: seed the registry and restore the last-used active profile into config."""
    reg = _load()
    if not os.path.exists(REGISTRY):
        _save(reg)
    try:
        activate(get_active())
    except Exception as ex:
        log.warning("bootstrap: could not restore active profile (%s); staying on 'main'", ex)
