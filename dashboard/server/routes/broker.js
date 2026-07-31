"use strict";
// Machine-facing profile API — bots call this (bearer-token auth) instead of the human
// session-cookie-gated /api/profiles routes. Reuses admin_cli.py's already-reviewed wake/list
// paths; never reimplements profile-launch logic (same discipline as routes/profiles.js).
const express = require("express");
const adminCli = require("../adminCli.js");
const leases = require("../leases.js");

const router = express.Router();

// Resolve a broker :name path param that may be EITHER a profile name (mutable — humans
// rename profiles from the dashboard, e.g. "systemsite2" -> "hassanfarooqalam634") OR a
// profile's stable numeric `index` (assigned once at creation, survives every future
// rename/dir-move — see profiles.py's rename(), which explicitly carries `index` over).
// Root-caused 2026-07-26: two Content Hub GSC accounts had their profile_dir hardcoded to
// profile NAMES ("systemsite2"/"systemsite3"); an admin later renamed those profiles from
// the dashboard, and every subsequent /ensure call 404'd because the old name no longer
// existed anywhere in the registry. Callers that store a stable index (Content Hub now
// does — see gsc_runner.py's attach_broker_chrome) are immune to this by construction:
// pass "21" instead of "ghayyas634" and a future rename of index 21 resolves transparently.
// A purely-numeric string is treated as an index; anything else is treated as a literal
// name (existing callers passing real names are unaffected).
async function resolveProfileName(param) {
  if (!/^\d+$/.test(param)) return param;
  const list = await adminCli.runAdminCli(["list"]);
  const idx = Number(param);
  for (const [name, info] of Object.entries(list)) {
    if (info.index === idx) return name;
  }
  throw new Error(`no profile registered with index ${idx}`);
}

router.post("/:name/ensure", async (req, res) => {
  const { requestedBy } = req.body || {};
  if (!requestedBy) {
    res.status(400).json({ error: "requestedBy is required" });
    return;
  }
  try {
    const name = await resolveProfileName(req.params.name);
    await adminCli.runAdminCli(["wake", name]);
    leases.record(name, requestedBy);
    const list = await adminCli.runAdminCli(["list"]);
    const info = list[name];
    if (!info) {
      res.status(404).json({ error: `unknown profile ${name}` });
      return;
    }
    res.json({
      ok: true,
      profile: name,
      cdp_port: info.cdp_port,
      vnc_port: info.vnc_port,
      ws_port: info.ws_port,
      ws_public_port: info.ws_public_port,
      host: "127.0.0.1",
    });
  } catch (err) {
    res.status(409).json({ error: err.message });
  }
});

router.post("/:name/release", async (req, res) => {
  const { requestedBy } = req.body || {};
  const name = await resolveProfileName(req.params.name).catch(() => req.params.name);
  leases.clear(name, requestedBy);
  // Actually free the resources: close the profile's Chrome IF no other bot is still driving it
  // (close-if-free checks for a live qwen/chatgpt/gemini/GSC/YouTube tab before killing — safe for
  // shared profiles). Without this, broker-woken Chrome was immortal: bots connectOverCDP and their
  // own context.close() never kills browser-agent's Chrome process, and the idle-sweep only reaps
  // profiles with zero MCP-owned tabs (broker tabs are never MCP-owned). Best-effort; a failure
  // here must never fail the release itself.
  let closed = null;
  try {
    const r = await adminCli.runAdminCli(["close-if-free", name]);
    closed = r && r.closed;
  } catch (_) { /* leave Chrome; idle-sweep is the backstop */ }
  res.json({ ok: true, closed });
});

router.get("/", async (req, res) => {
  try {
    const list = await adminCli.runAdminCli(["list"]);
    const tag = req.query.tag;
    const out = {};
    for (const [name, info] of Object.entries(list)) {
      if (tag && !(info.tags || []).includes(tag)) continue;
      out[name] = {
        tags: info.tags || [],
        running: info.running,
        lease: leases.get(name),
      };
    }
    res.json(out);
  } catch (err) {
    res.status(409).json({ error: err.message });
  }
});

module.exports = router;
