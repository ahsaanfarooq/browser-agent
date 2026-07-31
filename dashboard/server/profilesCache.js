"use strict";
// #43 (2026-07-14): short-TTL cache + in-flight coalescing around `admin_cli.py list`.
//
// Why this exists: viewProxy resolves :name -> ws_port via a FULL `list` call, and noVNC loads
// ~40 static assets per View click — so a single click used to spawn ~40 concurrent Python
// processes, each doing the full per-profile health sweep (`vnc_is_healthy` RFB handshakes,
// added #41). After #41 made `list` cost ~2-4s (9 running profiles x ~0.25s handshake, plus up
// to a full timeout for any wedged x11vnc), that per-asset spawn pattern saturated all 4 cores:
// /api/profiles took 30-50s wall and the View iframe's assets timed out entirely — the fix for
// "View doesn't connect" had turned into "the whole dashboard is unusably slow". Confirmed by
// profiling: list itself 4.1-4.3s, x40 concurrent = the observed collapse.
//
// Freshness tradeoff is safe here: profile topology (ports/dirs) never changes at runtime, and
// `vnc_healthy`/`running` only need to be fresh at the moment a View is OPENED — ensureVnc
// invalidates after triggering a start-vnc, so the very next resolve re-reads real state.
const adminCli = require("./adminCli.js");

const TTL_MS = 2500;

let cached = null;      // last successful list result
let cachedAt = 0;       // Date.now() of last successful fill
let inflight = null;    // Promise for a fill currently running — all concurrent misses share it

async function getProfiles() {
  const now = Date.now();
  if (cached && now - cachedAt < TTL_MS) return cached;
  if (!inflight) {
    inflight = adminCli.runAdminCli(["list"])
      .then((out) => { cached = out; cachedAt = Date.now(); return out; })
      .finally(() => { inflight = null; });
  }
  return inflight;
}

// Drop the cache so the next getProfiles() re-reads real state — call after any action that
// changes what list reports (start-vnc, wake, close, create, rename, delete).
function invalidate() {
  cached = null;
  cachedAt = 0;
}

module.exports = { getProfiles, invalidate, TTL_MS };
