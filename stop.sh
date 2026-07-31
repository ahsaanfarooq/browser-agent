#!/usr/bin/env bash
# Manual off-switch for the browser-agent MCP: kill all its Chrome + the noVNC live view, freeing
# memory. Logins persist on disk (profiles/), so the next MCP use cold-starts a fresh logged-in
# Chrome. Safe to run anytime. Does NOT touch the MCP server process or Xvfb.
echo "Stopping browser-agent Chrome + live view..."
before=$(pgrep -f "user-data-dir=/root/browser-agent/profiles" | wc -l)
pkill -f "user-data-dir=/root/browser-agent/profiles" 2>/dev/null
pkill -f "x11vnc.*rfbport 5970" 2>/dev/null
pkill -f "127.0.0.1:6970" 2>/dev/null
pkill -f "0.0.0.0:6971" 2>/dev/null
sleep 1
after=$(pgrep -f "user-data-dir=/root/browser-agent/profiles" | wc -l)
echo "Chrome procs: $before -> $after. Live view stopped. (Next MCP use relaunches, logins intact.)"
