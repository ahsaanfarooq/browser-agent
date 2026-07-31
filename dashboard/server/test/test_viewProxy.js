"use strict";
// #4: viewProxy resolves :name to a ws_port via admin_cli.py list, then proxies HTTP requests
// byte-for-byte to 127.0.0.1:{ws_port} — mirroring viewer/server.js's already-working technique,
// just parameterized per profile instead of hardcoded to one port. Uses a real local dummy TCP
// server in place of a real websockify/VNC target (safe, standalone) — never touches real Chrome
// or a real VNC port.
const assert = require("assert");
const http = require("http");
const express = require("express");
const adminCli = require("../adminCli.js");
const profilesCache = require("../profilesCache.js");
const viewProxy = require("../viewProxy.js");

let passed = 0, failed = 0;
function ok(name, cond, detail = "") {
  if (cond) { passed++; console.log(`  PASS ${name}`); }
  else { failed++; console.log(`  FAIL ${name}${detail ? "  — " + detail : ""}`); }
}

async function main() {
  const origRun = adminCli.runAdminCli;

  // A dummy upstream standing in for websockify — echoes back a fixed body so we can
  // confirm the proxy actually forwarded the request and relayed the response untouched.
  const dummyUpstream = http.createServer((req, res) => {
    res.writeHead(200, { "Content-Type": "text/plain" });
    res.end(`dummy-upstream-response for ${req.url}`);
  });
  await new Promise(resolve => dummyUpstream.listen(0, "127.0.0.1", resolve));
  const dummyPort = dummyUpstream.address().port;

  const app = express();
  app.get("/view/:name/*", viewProxy.handleRequest);
  const server = app.listen(0);
  const port = server.address().port;
  const base = `http://127.0.0.1:${port}`;

  try {
    // --- running profile, VNC already verified healthy: proxies through to the dummy upstream
    // without ever calling start-vnc (the fast path) ---
    let startVncCalls = 0;
    profilesCache.invalidate();
    adminCli.runAdminCli = async (args) => {
      if (args[0] === "start-vnc") startVncCalls++;
      return { main: { running: true, ws_port: dummyPort, vnc_healthy: true } };
    };
    const r1 = await fetch(`${base}/view/main/vnc.html`);
    ok("#41 does NOT call start-vnc when profile.vnc_healthy is already true",
       startVncCalls === 0, String(startVncCalls));
    const body1 = await r1.text();
    // The upstream (websockify) doesn't know about our /view/:name prefix — it serves plain
    // paths like /vnc.html — so the proxy must STRIP "/view/main" before forwarding. The dummy
    // upstream above echoes back whatever req.url it actually received, so asserting "/vnc.html"
    // here (not "/view/main/vnc.html") is what proves the stripping actually happened.
    ok("#4 proxies a running profile's request through to its ws_port, with the /view/:name prefix stripped",
       body1 === "dummy-upstream-response for /vnc.html", body1);

    // --- #41 (2026-07-14): the exact zombie-websockify bug — profile.vnc_healthy is false
    // (Python's real RFB-handshake check says x11vnc is dead) even though ws_port itself is
    // reachable (an orphaned websockify still accepts TCP connects with nothing valid behind
    // it). The OLD code trusted a bare portListening(wsPort) check here and would have skipped
    // start-vnc entirely, leaving View permanently stuck. Must call start-vnc despite the port
    // "working".
    startVncCalls = 0;
    profilesCache.invalidate();
    adminCli.runAdminCli = async (args) => {
      if (args[0] === "start-vnc") startVncCalls++;
      return { main: { running: true, ws_port: dummyPort, vnc_healthy: false } };
    };
    const rZombie = await fetch(`${base}/view/main/vnc.html`);
    ok("#41 calls start-vnc when profile.vnc_healthy is false, even though the port is reachable (zombie websockify)",
       startVncCalls === 1, String(startVncCalls));
    ok("#41 still successfully proxies once start-vnc has been triggered",
       rZombie.status === 200, String(rZombie.status));

    // --- unknown profile name: 404, no proxy attempt ---
    profilesCache.invalidate();
    adminCli.runAdminCli = async () => ({ main: { running: true, ws_port: dummyPort } });
    const r2 = await fetch(`${base}/view/nonexistent/vnc.html`);
    ok("#4 unknown profile name returns 404", r2.status === 404, String(r2.status));

    // --- profile not running: friendly 409, no raw connection error ---
    profilesCache.invalidate();
    adminCli.runAdminCli = async () => ({ main: { running: false, ws_port: dummyPort } });
    const r3 = await fetch(`${base}/view/main/vnc.html`);
    const d3 = await r3.json();
    ok("#4 not-running profile returns 409 with a friendly message", r3.status === 409, String(r3.status));
    ok("#4 409 message mentions waking the profile", d3.error.toLowerCase().includes("wake"), JSON.stringify(d3));

    // --- running profile but nothing actually listening on its port: clean error, not a hang ---
    profilesCache.invalidate();
    adminCli.runAdminCli = async () => ({ main: { running: true, ws_port: 1 } }); // port 1: nothing listens
    const r4 = await fetch(`${base}/view/main/vnc.html`);
    ok("#4 running-but-unreachable port returns a clean error status (not a hang/500)", r4.status >= 400, String(r4.status));

    // --- #30 (2026-07-12 production incident): a profile name containing a character
    // encodeURIComponent escapes (e.g. '@' -> '%40') must still strip correctly. The client
    // builds the iframe src via encodeURIComponent(name), so the browser's actual request for
    // a static asset arrives with the encoded form still in req.originalUrl (e.g.
    // "/view/ahsaanfarooqalam%40/app/ui.js"), while Express auto-decodes req.params.name back
    // to a literal '@'. Reconstructing a marker from the decoded name and string-matching it
    // against the still-encoded originalUrl silently fails to strip — this passed for "main"
    // only by coincidence (no character in "main" needs escaping).
    profilesCache.invalidate();
    adminCli.runAdminCli = async () => ({
      "ahsaanfarooqalam@": { running: true, ws_port: dummyPort },
    });
    const r5 = await fetch(`${base}/view/${encodeURIComponent("ahsaanfarooqalam@")}/app/ui.js`);
    const body5 = await r5.text();
    ok("#30 strips the /view/:name prefix correctly for a name containing an escaped character",
       body5 === "dummy-upstream-response for /app/ui.js", body5);

    // --- #43 (2026-07-14): an asset storm (noVNC loads ~40 static files per View click) must
    // NOT spawn one admin_cli.py list per request. After #41 made list cost ~2-4s of RFB
    // handshakes, per-asset spawning saturated the box: /api/profiles took 30-50s and the View
    // iframe never loaded. resolveProfile must serve concurrent + immediately-following requests
    // from one cached/coalesced list call.
    profilesCache.invalidate();
    let listCalls = 0;
    adminCli.runAdminCli = async (args) => {
      if (args[0] === "list") listCalls++;
      return { main: { running: true, ws_port: dummyPort, vnc_healthy: true } };
    };
    const burst = await Promise.all(
      Array.from({ length: 12 }, (_, i) => fetch(`${base}/view/main/asset${i}.js`))
    );
    ok("#43 a 12-request asset burst is served from ONE coalesced list call, not 12 spawns",
       listCalls === 1, `list spawned ${listCalls}x`);
    ok("#43 all burst requests still proxied successfully through the cache",
       burst.every(r => r.status === 200), burst.map(r => r.status).join(","));

    // --- #44 (2026-07-14): when a profile's VNC is unhealthy and start-vnc is SLOW or FAILING
    // (x11vnc wedges if launched during Chrome's cold-start paint storm — start-vnc then burns
    // ~25s across its 2 handshake-verified attempts before raising), every asset request used to
    // trigger its OWN full start-vnc cycle: measured live as 25s for vnc.html + another 26s for
    // the very next asset, forever, since vnc_healthy stayed false. Concurrent requests must
    // coalesce onto ONE in-flight start-vnc, and after an attempt completes there must be a
    // cooldown before any re-attempt — one bounded recovery cycle, not one per asset.
    profilesCache.invalidate();
    viewProxy._resetVncAttempts();
    startVncCalls = 0;
    adminCli.runAdminCli = async (args) => {
      if (args[0] === "start-vnc") {
        startVncCalls++;
        await new Promise(r => setTimeout(r, 150)); // slow enough that requests overlap
      }
      return { main: { running: true, ws_port: dummyPort, vnc_healthy: false } };
    };
    const unhealthyBurst = await Promise.all(
      Array.from({ length: 8 }, (_, i) => fetch(`${base}/view/main/burst${i}.js`))
    );
    ok("#44 8 concurrent requests on an unhealthy profile coalesce onto ONE start-vnc",
       startVncCalls === 1, `start-vnc spawned ${startVncCalls}x`);
    ok("#44 coalesced requests still get proxied once the shared attempt finishes",
       unhealthyBurst.every(r => r.status === 200), unhealthyBurst.map(r => r.status).join(","));
    // A request arriving AFTER the attempt finished, still within the cooldown window, must not
    // fire another start-vnc even though vnc_healthy is still false.
    profilesCache.invalidate();
    await fetch(`${base}/view/main/after-cooldown-check.js`);
    ok("#44 a follow-up request within the cooldown does NOT re-fire start-vnc",
       startVncCalls === 1, `start-vnc spawned ${startVncCalls}x`);
  } finally {
    adminCli.runAdminCli = origRun;
    server.close();
    dummyUpstream.close();
  }

  console.log(`\n${"=".repeat(48)}\ntest_viewProxy: ${passed} passed, ${failed} failed`);
  process.exit(failed ? 1 : 0);
}

main();
