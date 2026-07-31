"use strict";
// #33: broker API — bearer-token auth (separate from the human dashboard's session-cookie auth,
// since bots are non-interactive processes), profile ensure/release/list. Mocks
// adminCli.runAdminCli directly, same pattern as test_profilesRoutes.js. Standalone.
const assert = require("assert");
const adminCli = require("../adminCli.js");
const leases = require("../leases.js");

process.env.DASHBOARD_PASSWORD = "test-password-123";
process.env.BROKER_TOKEN = "test-broker-token-xyz";
const app = require("../index.js");

let passed = 0, failed = 0;
function ok(name, cond, detail = "") {
  if (cond) { passed++; console.log(`  PASS ${name}`); }
  else { failed++; console.log(`  FAIL ${name}${detail ? "  — " + detail : ""}`); }
}

async function main() {
  const server = app.listen(0);
  const port = server.address().port;
  const base = `http://127.0.0.1:${port}`;
  const origRun = adminCli.runAdminCli;
  const AUTH = { Authorization: "Bearer test-broker-token-xyz" };

  try {
    const rNoAuth = await fetch(`${base}/broker/profiles?tag=qwen`);
    ok("#33 no Authorization header rejected with 401", rNoAuth.status === 401, String(rNoAuth.status));

    const rWrongAuth = await fetch(`${base}/broker/profiles?tag=qwen`, {
      headers: { Authorization: "Bearer wrong-token" },
    });
    ok("#33 wrong token rejected with 401", rWrongAuth.status === 401, String(rWrongAuth.status));

    adminCli.runAdminCli = async (args) => {
      if (args[0] === "wake") return { ok: true, woke: args[1] };
      if (args[0] === "list") {
        return {
          "qwen-1": { cdp_port: 9325, display: ":63", vnc_port: 6000, ws_port: 7000,
                      ws_public_port: 7001, tags: ["qwen"], running: true },
        };
      }
      throw new Error("unexpected admin_cli invocation: " + JSON.stringify(args));
    };
    const rEnsure = await fetch(`${base}/broker/profiles/qwen-1/ensure`, {
      method: "POST", headers: { "Content-Type": "application/json", ...AUTH },
      body: JSON.stringify({ requestedBy: "qwen-bot" }),
    });
    const dEnsure = await rEnsure.json();
    ok("#33 ensure returns 200", rEnsure.status === 200, String(rEnsure.status));
    ok("#33 ensure returns cdp_port from list", dEnsure.cdp_port === 9325, JSON.stringify(dEnsure));
    ok("#33 ensure returns host 127.0.0.1", dEnsure.host === "127.0.0.1", JSON.stringify(dEnsure));
    ok("#33 ensure returns vnc_port from list", dEnsure.vnc_port === 6000, JSON.stringify(dEnsure));
    ok("#33 ensure returns ws_port from list", dEnsure.ws_port === 7000, JSON.stringify(dEnsure));
    ok("#33 ensure returns ws_public_port from list", dEnsure.ws_public_port === 7001, JSON.stringify(dEnsure));
    ok("#33 ensure records a lease", leases.get("qwen-1")?.requestedBy === "qwen-bot",
       JSON.stringify(leases.get("qwen-1")));

    const rEnsureNoBy = await fetch(`${base}/broker/profiles/qwen-1/ensure`, {
      method: "POST", headers: { "Content-Type": "application/json", ...AUTH },
      body: JSON.stringify({}),
    });
    ok("#33 ensure without requestedBy rejected with 400", rEnsureNoBy.status === 400, String(rEnsureNoBy.status));

    const rRelease = await fetch(`${base}/broker/profiles/qwen-1/release`, {
      method: "POST", headers: { "Content-Type": "application/json", ...AUTH },
      body: JSON.stringify({ requestedBy: "qwen-bot" }),
    });
    ok("#33 release returns 200", rRelease.status === 200, String(rRelease.status));
    ok("#33 release clears the lease", leases.get("qwen-1") === null, JSON.stringify(leases.get("qwen-1")));

    adminCli.runAdminCli = async (args) => {
      assert.strictEqual(args[0], "list");
      return {
        "qwen-1": { tags: ["qwen"], running: true },
        "chatgpt-1": { tags: ["chatgpt"], running: false },
      };
    };
    const rList = await fetch(`${base}/broker/profiles?tag=qwen`, { headers: AUTH });
    const dList = await rList.json();
    ok("#33 list?tag=qwen filters out non-matching profiles",
       Object.keys(dList).length === 1 && dList["qwen-1"], JSON.stringify(dList));
    ok("#33 list omits chatgpt-1 when filtering by tag=qwen",
       !dList["chatgpt-1"], JSON.stringify(dList));
  } finally {
    adminCli.runAdminCli = origRun;
    server.close();
  }

  console.log(`\n${"=".repeat(48)}\ntest_broker: ${passed} passed, ${failed} failed`);
  process.exit(failed ? 1 : 0);
}

main();
