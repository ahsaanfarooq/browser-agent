"use strict";
// #3: profile routes map cleanly onto admin_cli.py subcommands and turn its rejections into
// clean HTTP error responses (never a raw stack trace to the client). Mocks adminCli.runAdminCli
// directly — never spawns the real admin_cli.py, never touches real Chrome/profiles. Standalone.
const assert = require("assert");
const adminCli = require("../adminCli.js");

process.env.DASHBOARD_PASSWORD = "test-password-123";
const app = require("../index.js");

let passed = 0, failed = 0;
function ok(name, cond, detail = "") {
  if (cond) { passed++; console.log(`  PASS ${name}`); }
  else { failed++; console.log(`  FAIL ${name}${detail ? "  — " + detail : ""}`); }
}

async function loginAndGetCookie(base) {
  const r = await fetch(`${base}/api/login`, {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ password: "test-password-123" }),
  });
  return r.headers.get("set-cookie");
}

async function main() {
  const server = app.listen(0);
  const port = server.address().port;
  const base = `http://127.0.0.1:${port}`;
  const origRun = adminCli.runAdminCli;

  try {
    const cookie = await loginAndGetCookie(base);

    // --- unauthenticated request to a profile route is rejected ---
    const rUnauth = await fetch(`${base}/api/profiles`);
    ok("#3 unauthenticated GET /api/profiles rejected with 401", rUnauth.status === 401, String(rUnauth.status));

    // --- GET /api/profiles calls admin_cli.py list, returns its JSON ---
    let capturedArgs = null;
    adminCli.runAdminCli = async (args) => { capturedArgs = args; return { main: { running: true } }; };
    const rList = await fetch(`${base}/api/profiles`, { headers: { Cookie: cookie } });
    const dList = await rList.json();
    ok("#3 GET /api/profiles calls admin_cli.py list", JSON.stringify(capturedArgs) === '["list"]', JSON.stringify(capturedArgs));
    ok("#3 GET /api/profiles returns list's JSON verbatim", dList.main && dList.main.running === true, JSON.stringify(dList));

    // --- POST /api/profiles create ---
    adminCli.runAdminCli = async (args) => { capturedArgs = args; return { ok: true }; };
    await fetch(`${base}/api/profiles`, {
      method: "POST", headers: { "Content-Type": "application/json", Cookie: cookie },
      body: JSON.stringify({ name: "new-profile", proxy: "socks5://x" }),
    });
    ok("#3 POST /api/profiles calls admin_cli.py create with name and --proxy",
       JSON.stringify(capturedArgs) === '["create","new-profile","--proxy","socks5://x"]', JSON.stringify(capturedArgs));

    // --- POST /api/profiles create without proxy omits --proxy ---
    await fetch(`${base}/api/profiles`, {
      method: "POST", headers: { "Content-Type": "application/json", Cookie: cookie },
      body: JSON.stringify({ name: "new-profile-2" }),
    });
    ok("#3 POST /api/profiles create without proxy omits --proxy flag",
       JSON.stringify(capturedArgs) === '["create","new-profile-2"]', JSON.stringify(capturedArgs));

    // --- PATCH /api/profiles/:name rename ---
    await fetch(`${base}/api/profiles/old-name`, {
      method: "PATCH", headers: { "Content-Type": "application/json", Cookie: cookie },
      body: JSON.stringify({ newName: "new-name" }),
    });
    ok("#3 PATCH /api/profiles/:name calls admin_cli.py rename OLD NEW",
       JSON.stringify(capturedArgs) === '["rename","old-name","new-name"]', JSON.stringify(capturedArgs));

    // --- DELETE /api/profiles/:name always passes --yes ---
    await fetch(`${base}/api/profiles/gone`, { method: "DELETE", headers: { Cookie: cookie } });
    ok("#3 DELETE /api/profiles/:name calls admin_cli.py delete NAME --yes",
       JSON.stringify(capturedArgs) === '["delete","gone","--yes"]', JSON.stringify(capturedArgs));

    // --- POST /api/profiles/:name/wake ---
    await fetch(`${base}/api/profiles/main/wake`, { method: "POST", headers: { Cookie: cookie } });
    ok("#3 POST /api/profiles/:name/wake calls admin_cli.py wake NAME",
       JSON.stringify(capturedArgs) === '["wake","main"]', JSON.stringify(capturedArgs));

    // --- POST /api/profiles/:name/close ---
    await fetch(`${base}/api/profiles/main/close`, { method: "POST", headers: { Cookie: cookie } });
    ok("#3 POST /api/profiles/:name/close calls admin_cli.py close NAME",
       JSON.stringify(capturedArgs) === '["close","main"]', JSON.stringify(capturedArgs));

    // --- admin_cli.py rejection becomes a clean 409, not a 500/stack trace ---
    adminCli.runAdminCli = async () => { throw new Error("profile 'main' is currently running — close it first"); };
    const rDeleteRunning = await fetch(`${base}/api/profiles/main`, { method: "DELETE", headers: { Cookie: cookie } });
    const dDeleteRunning = await rDeleteRunning.json();
    ok("#3 admin_cli.py refusal surfaces as 409", rDeleteRunning.status === 409, String(rDeleteRunning.status));
    ok("#3 409 body carries the clean error message, not a stack trace",
       dDeleteRunning.error === "profile 'main' is currently running — close it first", JSON.stringify(dDeleteRunning));

    // --- #34: GET /api/profiles merges in lease info ---
    const leases = require("../leases.js");
    leases.record("main", "some-bot");
    adminCli.runAdminCli = async (args) => {
      capturedArgs = args;
      return { main: { running: true, tags: [] } };
    };
    const rListLeased = await fetch(`${base}/api/profiles`, { headers: { Cookie: cookie } });
    const dListLeased = await rListLeased.json();
    ok("#34 GET /api/profiles merges lease info onto each profile",
       dListLeased.main && dListLeased.main.lease && dListLeased.main.lease.requestedBy === "some-bot",
       JSON.stringify(dListLeased));
    leases.clear("main", "some-bot");

    // --- #34: POST /api/profiles passes through --tags ---
    adminCli.runAdminCli = async (args) => { capturedArgs = args; return { ok: true }; };
    await fetch(`${base}/api/profiles`, {
      method: "POST", headers: { "Content-Type": "application/json", Cookie: cookie },
      body: JSON.stringify({ name: "tagged", tags: ["qwen", "quota-pool"] }),
    });
    ok("#34 POST /api/profiles with tags array passes --tags as comma-separated",
       JSON.stringify(capturedArgs) === '["create","tagged","--tags","qwen,quota-pool"]',
       JSON.stringify(capturedArgs));
  } finally {
    adminCli.runAdminCli = origRun;
    server.close();
  }

  console.log(`\n${"=".repeat(48)}\ntest_profilesRoutes: ${passed} passed, ${failed} failed`);
  process.exit(failed ? 1 : 0);
}

main();
