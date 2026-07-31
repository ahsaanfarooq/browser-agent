#!/usr/bin/env python3
"""Admin CLI for browser-agent profiles — the seam the Phase 2 Node dashboard calls into.
Each invocation is a fresh, short-lived process, so (unlike server.py's idle sweep) it's always
safe for `wake` to call profiles.activate(). `close`/`list` deliberately do NOT activate — see
profiles.py's rename()/delete() and browser.kill_profile() for why."""
import argparse, asyncio, json, sys, time
import config
import profiles
import browser


def cmd_list(args):
    out = profiles.list_profiles()
    for name, info in out.items():
        ports = {k: info[k] for k in ("cdp_port", "display", "vnc_port", "ws_port", "ws_public_port")}
        info["running"] = browser.profile_is_running(ports)
        info["vnc_healthy"] = browser.vnc_is_healthy(ports)
        info["busy_reason"] = browser.profile_busy_reason(ports) if info["running"] else None
        info["in_use"] = info["busy_reason"] is not None
        try:
            with open(f"{config.ACTIVITY_FILE}.{name}") as f:
                info["idleSec"] = time.time() - float(f.read())
        except Exception:
            info["idleSec"] = None
    print(json.dumps(out, indent=2))


def cmd_create(args):
    tags = [t.strip() for t in args.tags.split(",") if t.strip()] if args.tags else None
    print(json.dumps(profiles.add(args.name, proxy_url=args.proxy, tags=tags), indent=2))


def cmd_rename(args):
    print(json.dumps(profiles.rename(args.old, args.new), indent=2))


def cmd_delete(args):
    if not args.yes:
        print("refusing to delete without --yes", file=sys.stderr)
        sys.exit(1)
    profiles.delete(args.name)
    print(json.dumps({"ok": True, "deleted": args.name}))


def cmd_wake(args):
    """Bring up Chrome+VNC for a profile without creating/reserving a page — the broker's
    /ensure route (bots: qwen-bot, chatgpt-api, gsc_runner.py) and the dashboard's Wake button
    both just need the browser reachable; they never see a returned page. Using the full
    ensure() here used to always create-and-orphan an 'owned' about:blank tab as a side effect,
    since admin_cli.py is a one-shot process with no idle-sweep watchdog to ever close it
    (2026-07-13)."""
    profiles.activate(args.name)
    asyncio.run(browser.Session().ensure_infra())
    with open(f"{config.ACTIVITY_FILE}.{args.name}", "w") as f:
        f.write(repr(time.time()))
    print(json.dumps({"ok": True, "woke": args.name}))


def cmd_start_vnc(args):
    """Start x11vnc + websockify for a profile on demand (idempotent — no-ops if already healthy).
    Called by the dashboard View button so x11vnc only runs while someone is actively viewing."""
    profiles.activate(args.name)
    browser.Session().start_vnc()
    print(json.dumps({"ok": True, "vnc_started": args.name}))


def cmd_close(args):
    info = profiles.list_profiles().get(args.name)
    if info is None:
        print(f"unknown profile {args.name!r}", file=sys.stderr)
        sys.exit(1)
    ports = {k: info[k] for k in ("cdp_port", "display", "vnc_port", "ws_port", "ws_public_port")}
    browser.kill_profile(profiles.profile_dir(args.name), ports, keep_display=False)
    print(json.dumps({"ok": True, "closed": args.name}))


def cmd_close_if_free(args):
    """Close a profile's Chrome ONLY if no bot is still driving it — the broker calls this when a
    bot signals it's idle-done (release), so a shared profile (e.g. malikahsaan634 used by both
    qwen-bot and chatgpt-api) is never torn down while another bot still has a live service tab
    open. 'Busy' = a tab open on qwen/chatgpt/gemini/GSC/YouTube (browser.profile_busy_reason,
    a passive read-only CDP check). This is what actually makes bot Chrome exit after work: the
    releasing bot has already closed its own tab, so if it was the last user the profile is now
    free and gets reaped; if another bot's tab remains, we leave it and that bot's own later
    release closes it."""
    info = profiles.list_profiles().get(args.name)
    if info is None:
        print(f"unknown profile {args.name!r}", file=sys.stderr)
        sys.exit(1)
    ports = {k: info[k] for k in ("cdp_port", "display", "vnc_port", "ws_port", "ws_public_port")}
    if not browser.profile_is_running(ports):
        print(json.dumps({"ok": True, "closed": False, "reason": "not running"}))
        return
    busy = browser.profile_busy_reason(ports)
    if busy:
        print(json.dumps({"ok": True, "closed": False, "reason": f"still in use ({busy})"}))
        return
    browser.kill_profile(profiles.profile_dir(args.name), ports, keep_display=False)
    print(json.dumps({"ok": True, "closed": True, "profile": args.name}))


FIVERR_PROFILES = ["malikahsaan634", "ghayyas634", "hasanfarooq634", "hassanfarooqalam634"]
PC_PROXY = "socks5://127.0.0.1:20000"


# IProyal UK residential SOCKS5 — same source /root/infra/proxy.env reads for the box-wide
# default; hardcoded here (not derived from config.DEFAULT_PROXY) so this command's uk target
# stays UK regardless of whatever PROXY_SOURCE the box-wide default currently points at.
def _uk_proxy():
    import re
    env = {}
    for line in open("/root/infra/proxy.env").read().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        env[k.strip()] = v.strip()
    host = env.get("IPROYAL_HOST", "51.194.49.154")
    port = env.get("IPROYAL_PORT", "12324")
    user = env.get("IPROYAL_USER", "")
    pwd = env.get("IPROYAL_PASS", "")
    return f"socks5://{user}:{pwd}@{host}:{port}"


def cmd_fiverr_proxy(args):
    """Flip one or all of the 4 Fiverr profiles between the pc (laptop, already logged into
    Fiverr) and uk residential proxy. Refuses per-profile if a bot has an active tab open on it
    (profile_busy_reason) — this tool is for OUR (Claude's) use only, never forces a cold-start
    out from under a running bot. Does NOT check for a human on Fiverr in a live VNC view; that's
    on you to coordinate ("I'll tell you change the proxy as we work/leave")."""
    targets = FIVERR_PROFILES if args.name == "all" else [args.name]
    target_proxy = PC_PROXY if args.target == "pc" else _uk_proxy()
    reg_all = profiles.list_profiles()
    results = []
    for name in targets:
        info = reg_all.get(name)
        if info is None:
            results.append({"profile": name, "ok": False, "reason": "unknown profile"})
            continue
        ports = {k: info[k] for k in ("cdp_port", "display", "vnc_port", "ws_port", "ws_public_port")}
        running = browser.profile_is_running(ports)
        busy = browser.profile_busy_reason(ports) if running else None
        if busy:
            results.append({"profile": name, "ok": False, "reason": f"in use by bot ({busy}) — refused"})
            continue
        reg = profiles._load()
        reg[name]["proxy"] = target_proxy
        profiles._save(reg)
        if running:
            browser.kill_profile(profiles.profile_dir(name), ports, keep_display=False)
        results.append({"profile": name, "ok": True, "proxy_set": args.target,
                         "was_running": running, "cold_start_needed": running})
    print(json.dumps(results, indent=2))


def main():
    p = argparse.ArgumentParser(description="browser-agent profile admin CLI")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("list").set_defaults(func=cmd_list)

    p_create = sub.add_parser("create")
    p_create.add_argument("name")
    p_create.add_argument("--proxy", default=None)
    p_create.add_argument("--tags", default=None, help="comma-separated, e.g. qwen,quota-pool")
    p_create.set_defaults(func=cmd_create)

    p_rename = sub.add_parser("rename")
    p_rename.add_argument("old")
    p_rename.add_argument("new")
    p_rename.set_defaults(func=cmd_rename)

    p_delete = sub.add_parser("delete")
    p_delete.add_argument("name")
    p_delete.add_argument("--yes", action="store_true")
    p_delete.set_defaults(func=cmd_delete)

    p_wake = sub.add_parser("wake")
    p_wake.add_argument("name")
    p_wake.set_defaults(func=cmd_wake)

    p_start_vnc = sub.add_parser("start-vnc")
    p_start_vnc.add_argument("name")
    p_start_vnc.set_defaults(func=cmd_start_vnc)

    p_close = sub.add_parser("close")
    p_close.add_argument("name")
    p_close.set_defaults(func=cmd_close)

    p_close_if_free = sub.add_parser("close-if-free")
    p_close_if_free.add_argument("name")
    p_close_if_free.set_defaults(func=cmd_close_if_free)

    p_fiverr_proxy = sub.add_parser("fiverr-proxy")
    p_fiverr_proxy.add_argument("name", choices=FIVERR_PROFILES + ["all"])
    p_fiverr_proxy.add_argument("target", choices=["pc", "uk"])
    p_fiverr_proxy.set_defaults(func=cmd_fiverr_proxy)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
