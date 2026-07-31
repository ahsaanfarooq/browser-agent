"use strict";
const express = require("express");
const adminCli = require("../adminCli.js");
const leases = require("../leases.js");
const profilesCache = require("../profilesCache.js");

const router = express.Router();

function handleError(res, err) {
  res.status(409).json({ error: err.message });
}

router.get("/", async (req, res) => {
  try {
    // #43: cached (2.5s TTL, coalesced) — the frontend polls this every 5s and viewProxy hits
    // the same list per View request; each uncached call costs a full per-profile health sweep.
    const out = await profilesCache.getProfiles();
    for (const name of Object.keys(out)) {
      out[name].lease = leases.get(name);
    }
    res.json(out);
  } catch (err) { handleError(res, err); }
});

router.post("/", async (req, res) => {
  const { name, proxy, tags } = req.body;
  const args = ["create", name];
  if (proxy) args.push("--proxy", proxy);
  if (tags) {
    const tagStr = Array.isArray(tags) ? tags.join(",") : String(tags);
    if (tagStr.trim()) args.push("--tags", tagStr);
  }
  try {
    const out = await adminCli.runAdminCli(args);
    profilesCache.invalidate();
    res.json(out);
  } catch (err) { handleError(res, err); }
});

router.patch("/:name", async (req, res) => {
  try {
    const out = await adminCli.runAdminCli(["rename", req.params.name, req.body.newName]);
    profilesCache.invalidate();
    res.json(out);
  } catch (err) { handleError(res, err); }
});

router.delete("/:name", async (req, res) => {
  try {
    const out = await adminCli.runAdminCli(["delete", req.params.name, "--yes"]);
    profilesCache.invalidate();
    res.json(out);
  } catch (err) { handleError(res, err); }
});

router.post("/:name/wake", async (req, res) => {
  try {
    const out = await adminCli.runAdminCli(["wake", req.params.name]);
    profilesCache.invalidate();
    res.json(out);
  } catch (err) { handleError(res, err); }
});

router.post("/:name/close", async (req, res) => {
  try {
    const out = await adminCli.runAdminCli(["close", req.params.name]);
    profilesCache.invalidate();
    res.json(out);
  } catch (err) { handleError(res, err); }
});

module.exports = router;
