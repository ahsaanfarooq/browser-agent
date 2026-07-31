"use strict";
// Per-profile reverse proxy for the live VNC view. Direct parameterization of
// viewer/server.js's already-working proxy technique (2026-07-11) — same http.request /
// net.connect approach, just resolving the target port per-profile via admin_cli.py's list
// output instead of one hardcoded port.
const http = require("http");
const net = require("net");
const adminCli = require("./adminCli.js");
const profilesCache = require("./profilesCache.js");

const TARGET_HOST = "127.0.0.1";

function stripPrefix(url) {
  // Strip "/view/<name>" by POSITION (skip the first two path segments), not by
  // reconstructing a marker from a `name` string and comparing it against `url`.
  // Reconstruction requires name's encoding to exactly match how it appears in url — which
  // silently breaks for any profile name containing a character encodeURIComponent escapes
  // (e.g. the '@' in "ahsaanfarooqalam@" becomes "%40" in an href-derived req.originalUrl,
  // while Express's req.params.name is already decoded back to a literal '@'; those two
  // forms don't string-match even though they denote the same path). This coincidentally
  // worked for profile names with no such characters (e.g. "main", "google2") — confirmed
  // as a real production incident 2026-07-12 where only "main" among three profiles could
  // load its viewer (every static asset for the others 404'd upstream because the prefix
  // was never actually stripped). Position-based stripping is encoding-agnostic.
  const slash1 = url.indexOf("/", 1);             // "/" right after "view"
  const slash2 = url.indexOf("/", slash1 + 1);    // "/" right after "<name>"
  if (slash1 === -1 || slash2 === -1) return "/";
  return url.slice(slash2) || "/";
}

async function resolveProfile(name) {
  // #43: served from a short-TTL cache with in-flight coalescing — noVNC fires ~40 asset
  // requests per View click, and each used to spawn its own full `admin_cli.py list` sweep
  // (~2-4s of per-profile RFB handshakes since #41), saturating the box. See profilesCache.js.
  const profiles = await profilesCache.getProfiles();
  return profiles[name] || null;
}

// Check if a TCP port is accepting connections.
function portListening(port) {
  return new Promise((resolve) => {
    const s = net.connect(port, TARGET_HOST);
    s.once("connect", () => { s.destroy(); resolve(true); });
    s.once("error", () => resolve(false));
    s.setTimeout(500, () => { s.destroy(); resolve(false); });
  });
}

// Start VNC for a profile on demand (idempotent). `profile.vnc_healthy` comes from a real
// RFB-handshake check on the Python side (admin_cli.py list -> browser.vnc_is_healthy) — a bare
// TCP connect to the websockify port is NOT sufficient proof VNC works, because an orphaned
// websockify process keeps accepting connections even after its x11vnc backend has died (#41
// 2026-07-14: reproduced live — 18 orphaned websockify pairs, zero real x11vnc processes
// anywhere, View permanently stuck on "Connecting..." because this function's old
// portListening(wsPort)-only check short-circuited before ever calling start-vnc; see
// gotcha_vnc_duplicate_websockify memory). Waits up to 15s for ws_port to come up after
// triggering a (re)start.
// #44: per-profile coalescing + cooldown for start-vnc. A single View click fires ~40 asset
// requests; when the profile's VNC is unhealthy AND start-vnc is slow or failing (x11vnc wedges
// into a 98%-CPU spin if launched during Chrome's cold-start paint storm — its 2
// handshake-verified attempts then burn ~25s before raising), each request used to trigger its
// OWN full start-vnc cycle: measured live as 25s for vnc.html + another 26s for the next asset,
// repeating forever because vnc_healthy stayed false. Concurrent requests now share ONE in-flight
// attempt, and after an attempt settles no re-attempt fires for COOLDOWN_MS — worst case is one
// bounded recovery cycle per profile per cooldown window, not one per asset.
const START_VNC_COOLDOWN_MS = 15000;
const vncAttempts = new Map(); // name -> { promise: Promise|null, settledAt: epoch-ms }

async function ensureVnc(name, profile) {
  if (profile.vnc_healthy) return; // already up and verified via a real handshake, not a guess
  const entry = vncAttempts.get(name);
  if (entry) {
    if (entry.promise) return entry.promise; // coalesce onto the in-flight attempt
    if (Date.now() - entry.settledAt < START_VNC_COOLDOWN_MS) return; // recently tried — back off
  }
  const attempt = (async () => {
    try {
      await adminCli.runAdminCli(["start-vnc", name]);
    } finally {
      // We just changed VNC state — drop the cached list so the next resolveProfile sees the
      // fresh vnc_healthy instead of re-triggering start-vnc off a stale false.
      profilesCache.invalidate();
    }
    for (let i = 0; i < 30; i++) {
      await new Promise(r => setTimeout(r, 500));
      if (await portListening(profile.ws_port)) return;
    }
  })().finally(() => {
    vncAttempts.set(name, { promise: null, settledAt: Date.now() });
  });
  vncAttempts.set(name, { promise: attempt, settledAt: Date.now() });
  return attempt;
}

// Test seam: clear coalescing/cooldown state between scenarios.
function _resetVncAttempts() {
  vncAttempts.clear();
}

async function handleRequest(req, res) {
  const name = req.params.name;
  const profile = await resolveProfile(name);
  if (!profile) {
    res.status(404).json({ error: `unknown profile ${name}` });
    return;
  }
  if (!profile.running) {
    res.status(409).json({ error: "profile not running — wake it first" });
    return;
  }

  // Start x11vnc on demand — only runs while the View tab is open.
  try { await ensureVnc(name, profile); } catch (_) {}

  const upstreamPath = stripPrefix(req.originalUrl);
  const proxyReq = http.request(
    { host: TARGET_HOST, port: profile.ws_port, path: upstreamPath, method: req.method, headers: req.headers },
    (proxyRes) => {
      res.writeHead(proxyRes.statusCode, proxyRes.headers);
      proxyRes.pipe(res);
    }
  );
  proxyReq.on("error", () => {
    if (!res.headersSent) res.status(502).json({ error: "view upstream unavailable" });
  });
  req.pipe(proxyReq);
}

async function handleUpgrade(req, socket, head) {
  const match = req.url.match(/^\/view\/([^/]+)/);
  // decodeURIComponent here regardless of whether this particular request happened to arrive
  // with the name already percent-encoded or already literal — resolveProfile's lookup must
  // match the registry key (which is never percent-encoded), and stripPrefix (below) no
  // longer depends on this value's encoding at all, so decoding it is purely for the lookup.
  const name = match && decodeURIComponent(match[1]);
  const profile = name && await resolveProfile(name);
  if (!profile || !profile.running) {
    socket.destroy();
    return;
  }

  // Start x11vnc on demand before handing off the WebSocket.
  try { await ensureVnc(name, profile); } catch (_) {}

  const upstreamPath = stripPrefix(req.url);
  const upstream = net.connect(profile.ws_port, TARGET_HOST, () => {
    const headerLines = Object.entries(req.headers).map(([k, v]) => `${k}: ${v}`).join("\r\n");
    upstream.write(`${req.method} ${upstreamPath} HTTP/1.1\r\n${headerLines}\r\n\r\n`);
    if (head && head.length) upstream.write(head);
    socket.pipe(upstream);
    upstream.pipe(socket);
  });
  upstream.on("error", () => socket.destroy());
  socket.on("error", () => upstream.destroy());
}

module.exports = { handleRequest, handleUpgrade, _resetVncAttempts };
