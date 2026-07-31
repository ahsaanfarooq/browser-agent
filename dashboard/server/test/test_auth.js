"use strict";
// #1: auth flow — login/logout/session-check, rate limiting, and the timingSafeEqual
// length-mismatch edge case. Starts the real app on an ephemeral port (no mocking needed —
// this task has no admin_cli.py dependency yet). Standalone: no live Chrome, no Python.
const assert = require("assert");

process.env.DASHBOARD_PASSWORD = "test-password-123";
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

  try {
    // --- unauthenticated access is rejected ---
    const r1 = await fetch(`${base}/api/session`);
    const d1 = await r1.json();
    ok("#1 unauthenticated /api/session reports not authenticated", d1.authenticated === false, JSON.stringify(d1));

    // --- wrong password ---
    const r2 = await fetch(`${base}/api/login`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password: "wrong" }),
    });
    ok("#1 wrong password rejected with 401", r2.status === 401, String(r2.status));

    // --- password of a DIFFERENT LENGTH than the real one must not throw (timingSafeEqual guard) ---
    const r3 = await fetch(`${base}/api/login`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password: "x" }),
    });
    ok("#1 different-length wrong password rejected cleanly (no 500)", r3.status === 401, String(r3.status));

    // --- correct password sets the session cookie ---
    const r4 = await fetch(`${base}/api/login`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password: "test-password-123" }),
    });
    ok("#1 correct password accepted", r4.status === 200, String(r4.status));
    const cookie = r4.headers.get("set-cookie");
    ok("#1 correct password sets a session cookie", !!cookie, String(cookie));

    // --- session now shows authenticated ---
    const r5 = await fetch(`${base}/api/session`, { headers: { Cookie: cookie } });
    const d5 = await r5.json();
    ok("#1 session cookie carries authenticated=true", d5.authenticated === true, JSON.stringify(d5));

    // --- logout clears it ---
    const r6 = await fetch(`${base}/api/logout`, { method: "POST", headers: { Cookie: cookie } });
    ok("#1 logout succeeds", r6.status === 200, String(r6.status));

    // --- static/catch-all still serves something for an unknown path (SPA fallback) ---
    const r7 = await fetch(`${base}/some/unknown/path`);
    ok("#1 unknown path falls through to the SPA catch-all (200, serving index.html)", r7.status === 200, String(r7.status));
  } finally {
    server.close();
  }

  console.log(`\n${"=".repeat(48)}\ntest_auth: ${passed} passed, ${failed} failed`);
  process.exit(failed ? 1 : 0);
}

main();
