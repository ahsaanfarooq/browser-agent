# browser-agent

Standalone MCP server that lets Claude Code drive a real, logged-in Google Chrome.
Fully separate from the Content Hub / gsc-auto-indexer stack (own dir, venv, ports, profile).

## Stack
Claude Code (tmux) --stdio--> server.py (FastMCP, py3.11 venv) --CDP--> real Chrome on Xvfb
                                                                 \-- residential proxy (fail-closed)

## Ports / paths (chosen to NOT collide with gsc-auto-indexer)
Display :60 | CDP 9322 | vnc 5970 / ws 6970 (tunnel-only) / ws 6971 (public, no auth) | proxy socks5://127.0.0.1:20000
Profile: /root/browser-agent/profiles/main   (the login lives here)
Venv: /root/browser-agent/venv  (python3.11 — mcp SDK needs >=3.10; system py is 3.9)

## Tools
browser_status, browser_navigate, browser_snapshot, browser_elements,
browser_click(ref), browser_type(ref,text,submit), browser_read_text(selector?), browser_screenshot

elements() stamps data-ba-ref on each visible actionable element; click/type take that ref.

## Debugging (logs are first-class)
logs/mcp.log         every tool call: "> name", "OK name (ms)" or "x name FAILED + traceback"
logs/chrome.log      Chrome stdout/stderr
logs/xvfb.log        Xvfb
logs/errors/<ts>_<tool>.{png,html}   auto-dumped on ANY tool failure (page state at crash)
logs/shots/          browser_screenshot output
Run smoke test:  cd /root/browser-agent && . venv/bin/activate && python smoke.py

## Safety
Proxy is fail-closed: if 127.0.0.1:20000 is down, ensure() REFUSES to launch (never the VPS IP).
Verified egress IP = residential, not the VPS. WebRTC forced through proxy.

## Status
Rung 0 (plumbing) + Rung 1 (DDG search) PASS. Next: Rung 2 = manual login via noVNC (enable VNC), then a real site.

## Rung 2 — manual login via noVNC (DONE)
Tools: browser_login_view(url?) / browser_login_done() / browser_view() / browser_view_stop()
x11vnc binds 127.0.0.1:5970 only. TWO websockify instances serve noVNC off it:
  - 127.0.0.1:6970 — tunnel-only (the original, safer path)
  - 0.0.0.0:6971   — PUBLIC, no password. Reachable directly at http://{HOST_IP}:6971/vnc.html.
    Anyone with that URL can watch AND control the browser. Opted into explicitly (2026-07-10).
Flow (public, no tunnel):
  1. Claude calls browser_view() (or browser_login_view(url))
  2. Open the returned view_url directly: http://{HOST_IP}:6971/vnc.html?autoconnect=1&resize=scale&view_only=false&reconnect=true
  3. Log in / interact by hand. Persistent profile keeps logins.
  4. Claude calls browser_login_done() -> reports url+title to confirm.
Flow (safer, SSH tunnel — still available):
  1. ssh -L 6970:127.0.0.1:6970 root@{HOST_IP}
  2. Open: http://localhost:6970/vnc.html?autoconnect=1&resize=scale&view_only=false&reconnect=true
Logs: logs/x11vnc.log, logs/websockify.log (tunnel), logs/websockify_public.log (public)

## Idle auto-close
The MCP tracks the timestamp of the last tool call (any tool — patched at FastMCP.call_tool, the
one choke point every tool passes through). A background watchdog checks every 60s; once 30
minutes pass with zero tool calls, it runs the same teardown as browser_stop() — kills Chrome +
both VNC websockify instances (Xvfb is left up for a fast next start). This bounds how long the
public, unauthenticated VNC view (6971) stays reachable when nothing is happening.
Toggle: browser_idle_autoclose(enabled=False) before a long-running task with quiet gaps between
tool calls (e.g. waiting on an external process) so it isn't killed mid-task; call it again with
enabled=True when done (this also resets the idle clock to now). Check the countdown any time via
browser_status()'s idle_seconds / idle_timeout_seconds / idle_autoclose_enabled fields.
