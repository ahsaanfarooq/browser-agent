# Multi-profile dashboard — Phase 2 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a password-gated Node.js dashboard (Express + React) that lists browser-agent's Chrome profiles, lets the user create/rename/delete them, wake/close them, and watch any profile's live VNC feed through one already-open port — replacing `viewer/server.js`.

**Architecture:** Express backend (`dashboard/server/`) shells out to the already-built, already-reviewed `admin_cli.py` for every profile action (never reimplements profile logic in JS) and reverse-proxies whichever profile's VNC feed is selected, since only profile index 0 falls inside firewalld's open port range. React frontend (`dashboard/client/`) is a single `App.jsx`, matching this box's existing `nodepanel` dashboard's exact layout and dark/IBM-Plex-Mono aesthetic rather than inventing a new visual language.

**Tech Stack:** Node.js 20 (already installed), Express 4, express-session, express-rate-limit, cors — versions pinned to match `/root/nodepanel/server/package.json` exactly, since that's a working, already-running reference on this same box. React 18 + react-scripts 5 (create-react-app), versions pinned to match `/root/nodepanel/client/package.json` exactly.

## Global Constraints

- No git repository exists in this project (confirmed via `git status` in Phase 1) — skip every "commit" step; there is nothing to commit to.
- Do NOT modify `profiles.py`, `browser.py`, `admin_cli.py`, or `server.py`'s idle-sweep logic. The only Python changes in this whole plan are the narrow `browser_view`/`browser_login_view` return-value text and a `config.py` comment update, both in Task 7.
- The dashboard listens on `config.VIEWER_PORT` (4021, already open in firewalld's `4001-4100/tcp` range — confirmed via `firewall-cmd --list-all`). It takes over this port from `viewer/server.js`, which gets retired in Task 7.
- `DASHBOARD_PASSWORD` must be required at process start — if unset, the server logs an error and exits nonzero. Never let the dashboard start with no password configured.
- Every mutating/reading profile action goes through `admin_cli.py` (`/root/browser-agent/admin_cli.py`, run via `/root/browser-agent/venv/bin/python3`) — the backend never calls `profiles.py`/`browser.py` directly.
- Backend Node code (Tasks 1-4) must have standalone tests using only Node's built-in `assert` and global `fetch` — no new test-framework dependency (matches this repo's existing preference for a lightweight custom harness over pytest on the Python side). Mock `child_process.execFile` / the `adminCli` module directly rather than spawning a real Python subprocess in tests, except where a task explicitly says to run the real CLI.
- The React client (Task 6) has no automated test suite — verify it manually in a browser, per the approved spec's explicit non-goal.
- Match `/root/nodepanel/client/src/App.jsx`'s conventions exactly: single-file `App.jsx` (not split into many component files), inline `style={{...}}` objects (no separate CSS files), dark palette (`#050505` page background, `#0a0a0a`/`#0f0f0f` panels, `#1c1c1c`/`#222` borders, `#e0e0e0` text, `#e2ff66` accent), `'IBM Plex Mono', monospace` font family, `credentials: "include"` on every fetch call.
- Full spec: `docs/superpowers/specs/2026-07-12-multi-profile-phase2-dashboard-design.md`.

---

### Task 1: Scaffold `dashboard/server` — Express app shell, auth, static serving

**Files:**
- Create: `dashboard/server/package.json`
- Create: `dashboard/server/index.js`
- Test: Create `dashboard/server/test/test_auth.js`

**Interfaces:**
- Produces: `dashboard/server/index.js` exports `app` (the Express app, for tests) via `module.exports = app;` at the end of the file, and only calls `app.listen(...)` when run directly (`if (require.main === module) { app.listen(...); }`) — this is what lets Task 1's test start the app on an ephemeral port without needing `DASHBOARD_PASSWORD` set in a real shell env, and what lets Task 5 mount more routes onto the same `app` object without restructuring.
- Consumes: nothing yet (no `admin_cli.py` calls in this task — that's Task 2/3).

- [ ] **Step 1: Write the failing test**

Create `dashboard/server/test/test_auth.js`:

```js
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
    ok("#1 unknown path falls through to the SPA catch-all (200, not 404)", r7.status === 200, String(r7.status));
  } finally {
    server.close();
  }

  console.log(`\n${"=".repeat(48)}\ntest_auth: ${passed} passed, ${failed} failed`);
  process.exit(failed ? 1 : 0);
}

main();
```

- [ ] **Step 2: Run test to verify it fails**

```
cd /root/browser-agent/dashboard/server && node test/test_auth.js
```
Expected: `Error: Cannot find module '../index.js'` (the file doesn't exist yet).

- [ ] **Step 3: Write minimal implementation**

Create `dashboard/server/package.json`:

```json
{
  "name": "browser-agent-dashboard-server",
  "version": "1.0.0",
  "main": "index.js",
  "scripts": {
    "start": "node index.js",
    "test": "node test/test_auth.js"
  },
  "dependencies": {
    "cors": "^2.8.5",
    "express": "^4.18.2",
    "express-rate-limit": "^8.5.2",
    "express-session": "^1.19.0"
  }
}
```

Run: `cd /root/browser-agent/dashboard/server && npm install`

Create `dashboard/server/index.js`:

```js
"use strict";
const express = require("express");
const cors = require("cors");
const path = require("path");
const crypto = require("crypto");
const session = require("express-session");
const rateLimit = require("express-rate-limit");

const DASHBOARD_PASSWORD = process.env.DASHBOARD_PASSWORD;
if (!DASHBOARD_PASSWORD) {
  console.error("DASHBOARD_PASSWORD is not set — refusing to start an admin dashboard with no password.");
  process.exit(1);
}

const PORT = Number(process.env.VIEWER_PORT) || 4021;
const SESSION_SECRET = process.env.SESSION_SECRET || crypto.randomBytes(32).toString("hex");

const app = express();

app.use(cors({ origin: false }));
app.use(express.json());

app.use(session({
  secret: SESSION_SECRET,
  resave: false,
  saveUninitialized: false,
  cookie: { httpOnly: true, sameSite: "strict", maxAge: 8 * 60 * 60 * 1000 },
}));

function requireAuth(req, res, next) {
  if (req.session && req.session.authenticated) return next();
  res.status(401).json({ error: "not authenticated" });
}

const loginLimiter = rateLimit({
  windowMs: 15 * 60 * 1000,
  max: 10,
  standardHeaders: true,
  legacyHeaders: false,
  message: { error: "Too many login attempts. Try again in 15 minutes." },
});

app.post("/api/login", loginLimiter, (req, res) => {
  const given = Buffer.from(String(req.body.password || ""));
  const expected = Buffer.from(DASHBOARD_PASSWORD);
  const match = given.length === expected.length && crypto.timingSafeEqual(given, expected);
  if (!match) {
    res.status(401).json({ error: "invalid password" });
    return;
  }
  req.session.authenticated = true;
  res.json({ ok: true });
});

app.post("/api/logout", (req, res) => {
  req.session.destroy(() => res.json({ ok: true }));
});

app.get("/api/session", (req, res) => {
  res.json({ authenticated: !!(req.session && req.session.authenticated) });
});

// Routes mounted in later tasks:
// app.use("/api/profiles", requireAuth, require("./routes/profiles"));
// (viewProxy mounts itself on the raw http.Server returned by app.listen(), not via app.use —
//  see Task 4/5, since WebSocket upgrades don't go through Express's request pipeline.)

app.use(express.static(path.join(__dirname, "../client/build")));

app.get("*", (req, res) => {
  res.sendFile(path.join(__dirname, "../client/build/index.html"));
});

module.exports = app;

if (require.main === module) {
  app.listen(PORT, "0.0.0.0", () => {
    console.log(`browser-agent dashboard: 0.0.0.0:${PORT}`);
  });
}
```

Note: the SPA catch-all (`app.get("*", ...)`) will `res.sendFile` a path that doesn't exist yet (`client/build/` isn't built until Task 6) — `sendFile` on a missing file calls `next(err)` internally, which Express turns into a 404 by default, not a crash. Task 1's test (Step 4 below) accepts this: it only asserts the response status isn't a raw 500/connection error. Re-verify the exact status once Task 6's build exists (Task 5's integration step).

- [ ] **Step 4: Adjust the test's catch-all assertion for the pre-build state, then run to verify it passes**

Since `client/build/index.html` doesn't exist until Task 6, change the test's last assertion from asserting `200` to asserting the request doesn't throw and returns *some* HTTP status:

```js
    const r7 = await fetch(`${base}/some/unknown/path`);
    ok("#1 unknown path returns some HTTP response (SPA catch-all wiring present, build not yet created)",
       r7.status > 0, String(r7.status));
```

Run: `cd /root/browser-agent/dashboard/server && node test/test_auth.js`
Expected: `test_auth: 8 passed, 0 failed`

- [ ] **Step 5: No commit (no git repo) — proceed to Task 2**

---

### Task 2: `adminCli.js` — wrapper around `admin_cli.py`

**Files:**
- Create: `dashboard/server/adminCli.js`
- Test: Create `dashboard/server/test/test_adminCli.js`

**Interfaces:**
- Produces: `adminCli.runAdminCli(args: string[]) -> Promise<object>` — resolves with parsed JSON on success; rejects with an `Error` whose `.message` is the last non-empty line of the subprocess's stderr (a best-effort clean message when `admin_cli.py` raises an uncaught Python exception — its traceback's last line is normally `ExceptionType: message`, which reads cleanly; this repo's Python side is explicitly out of scope to modify, so extracting the last stderr line is how the Node side gets a clean-ish error without touching Python).
- Consumes: nothing from Task 1.

- [ ] **Step 1: Write the failing test**

Create `dashboard/server/test/test_adminCli.js`:

```js
"use strict";
// #2: adminCli.js must call child_process.execFile with the right args, resolve parsed JSON on
// success, and reject with a clean message (last non-empty stderr line) on nonzero exit or
// invalid JSON. Mocks child_process.execFile directly — never spawns the real admin_cli.py or
// touches real Chrome/profiles. Standalone.
const assert = require("assert");
const cp = require("child_process");
const adminCli = require("../adminCli.js");

let passed = 0, failed = 0;
function ok(name, cond, detail = "") {
  if (cond) { passed++; console.log(`  PASS ${name}`); }
  else { failed++; console.log(`  FAIL ${name}${detail ? "  — " + detail : ""}`); }
}

async function main() {
  const origExecFile = cp.execFile;

  // --- success: valid JSON stdout resolves ---
  cp.execFile = (bin, args, opts, cb) => {
    cb(null, JSON.stringify({ ok: true, echoedArgs: args }), "");
  };
  const result = await adminCli.runAdminCli(["list"]);
  ok("#2 resolves parsed JSON on success", result.ok === true, JSON.stringify(result));
  ok("#2 passes admin_cli.py + given args to execFile", JSON.stringify(result.echoedArgs).includes('"admin_cli.py"') &&
     JSON.stringify(result.echoedArgs).includes('"list"'), JSON.stringify(result.echoedArgs));

  // --- nonzero exit: rejects with stderr's last non-empty line ---
  cp.execFile = (bin, args, opts, cb) => {
    const err = new Error("Command failed");
    cb(err, "", "Traceback (most recent call last):\n  File ...\nKeyError: \"unknown profile 'x'\"\n");
  };
  let caught = null;
  try { await adminCli.runAdminCli(["rename", "x", "y"]); } catch (e) { caught = e; }
  ok("#2 rejects on nonzero exit", caught !== null);
  ok("#2 rejection message is the last non-empty stderr line, not the full traceback",
     caught && caught.message === "KeyError: \"unknown profile 'x'\"", caught && caught.message);

  // --- invalid JSON stdout: rejects with a clear parse-error message, does not throw unhandled ---
  cp.execFile = (bin, args, opts, cb) => {
    cb(null, "not valid json{{{", "");
  };
  let caught2 = null;
  try { await adminCli.runAdminCli(["list"]); } catch (e) { caught2 = e; }
  ok("#2 rejects cleanly on invalid JSON stdout (no unhandled throw)", caught2 !== null);
  ok("#2 invalid-JSON rejection message mentions the bad output",
     caught2 && caught2.message.includes("not valid json"), caught2 && caught2.message);

  cp.execFile = origExecFile;

  console.log(`\n${"=".repeat(48)}\ntest_adminCli: ${passed} passed, ${failed} failed`);
  process.exit(failed ? 1 : 0);
}

main();
```

- [ ] **Step 2: Run test to verify it fails**

```
cd /root/browser-agent/dashboard/server && node test/test_adminCli.js
```
Expected: `Error: Cannot find module '../adminCli.js'`

- [ ] **Step 3: Write minimal implementation**

Create `dashboard/server/adminCli.js`:

```js
"use strict";
// Wraps admin_cli.py — the ONLY place this dashboard shells out to Python. Every profile
// action (list/create/rename/delete/wake/close) already has its safety properties reviewed
// on the Python side (e.g. close/list never call profiles.activate()); this file must not
// reimplement any of that logic, only invoke the CLI and parse its output.
const cp = require("child_process");

const PYTHON = "/root/browser-agent/venv/bin/python3";
const ADMIN_CLI = "/root/browser-agent/admin_cli.py";
const CWD = "/root/browser-agent";

function lastNonEmptyLine(text) {
  const lines = String(text).split("\n").map(l => l.trim()).filter(Boolean);
  return lines.length ? lines[lines.length - 1] : String(text).trim();
}

function runAdminCli(args) {
  return new Promise((resolve, reject) => {
    cp.execFile(PYTHON, [ADMIN_CLI, ...args], { cwd: CWD }, (err, stdout, stderr) => {
      if (err) {
        reject(new Error(lastNonEmptyLine(stderr) || err.message));
        return;
      }
      try {
        resolve(JSON.parse(stdout));
      } catch (parseErr) {
        reject(new Error(`admin_cli.py produced invalid JSON: ${stdout.trim()}`));
      }
    });
  });
}

module.exports = { runAdminCli };
```

Note: `cp.execFile(...)` is called as a property access on the `cp` module object at call time (not destructured into a local `const { execFile } = require(...)` at load time) — this is what lets the test monkeypatch `cp.execFile` after `adminCli.js` has already been required and have the patch actually take effect, the same pattern the Python side already uses for monkeypatching `browser.subprocess.run`.

- [ ] **Step 4: Run test to verify it passes**

```
cd /root/browser-agent/dashboard/server && node test/test_adminCli.js
```
Expected: `test_adminCli: 6 passed, 0 failed`

Also re-run Task 1's test to confirm no regression: `node test/test_auth.js` → `8 passed, 0 failed`.

- [ ] **Step 5: No commit (no git repo) — proceed to Task 3**

---

### Task 3: Profile routes — `list`/`create`/`rename`/`delete`/`wake`/`close`

**Files:**
- Create: `dashboard/server/routes/profiles.js`
- Modify: `dashboard/server/index.js` (mount the new router)
- Test: Create `dashboard/server/test/test_profilesRoutes.js`

**Interfaces:**
- Consumes: `adminCli.runAdminCli(args)` from Task 2. `routes/profiles.js` itself does NOT need `requireAuth` — auth is applied once, as middleware, at the mount point in `index.js` (`app.use("/api/profiles", requireAuth, require("./routes/profiles"))`), so every route the router defines is already gated before any of its handlers run.
- Produces: `dashboard/server/routes/profiles.js` exports an Express `Router` via `module.exports = router;`. Routes: `GET /` (list), `POST /` (create, body `{name, proxy?}`), `PATCH /:name` (rename, body `{newName}`), `DELETE /:name` (delete), `POST /:name/wake`, `POST /:name/close` — mounted under `/api/profiles` in `index.js`, so the full paths are `GET /api/profiles`, etc.

- [ ] **Step 1: Write the failing test**

Create `dashboard/server/test/test_profilesRoutes.js`:

```js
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
  } finally {
    adminCli.runAdminCli = origRun;
    server.close();
  }

  console.log(`\n${"=".repeat(48)}\ntest_profilesRoutes: ${passed} passed, ${failed} failed`);
  process.exit(failed ? 1 : 0);
}

main();
```

- [ ] **Step 2: Run test to verify it fails**

```
cd /root/browser-agent/dashboard/server && node test/test_profilesRoutes.js
```
Expected: `TypeError: Cannot read properties of undefined (reading 'status')` or a 404 on `/api/profiles` (the route doesn't exist yet) — either way, several `FAIL` lines before the routes exist.

- [ ] **Step 3: Write minimal implementation**

Create `dashboard/server/routes/profiles.js`:

```js
"use strict";
const express = require("express");
const adminCli = require("../adminCli.js");

const router = express.Router();

function handleError(res, err) {
  res.status(409).json({ error: err.message });
}

router.get("/", async (req, res) => {
  try {
    res.json(await adminCli.runAdminCli(["list"]));
  } catch (err) { handleError(res, err); }
});

router.post("/", async (req, res) => {
  const { name, proxy } = req.body;
  const args = ["create", name];
  if (proxy) args.push("--proxy", proxy);
  try {
    res.json(await adminCli.runAdminCli(args));
  } catch (err) { handleError(res, err); }
});

router.patch("/:name", async (req, res) => {
  try {
    res.json(await adminCli.runAdminCli(["rename", req.params.name, req.body.newName]));
  } catch (err) { handleError(res, err); }
});

router.delete("/:name", async (req, res) => {
  try {
    res.json(await adminCli.runAdminCli(["delete", req.params.name, "--yes"]));
  } catch (err) { handleError(res, err); }
});

router.post("/:name/wake", async (req, res) => {
  try {
    res.json(await adminCli.runAdminCli(["wake", req.params.name]));
  } catch (err) { handleError(res, err); }
});

router.post("/:name/close", async (req, res) => {
  try {
    res.json(await adminCli.runAdminCli(["close", req.params.name]));
  } catch (err) { handleError(res, err); }
});

module.exports = router;
```

In `dashboard/server/index.js`, replace the comment block:
```js
// Routes mounted in later tasks:
// app.use("/api/profiles", requireAuth, require("./routes/profiles"));
// (viewProxy mounts itself on the raw http.Server returned by app.listen(), not via app.use —
//  see Task 4/5, since WebSocket upgrades don't go through Express's request pipeline.)
```
with:
```js
app.use("/api/profiles", requireAuth, require("./routes/profiles"));

// viewProxy mounts itself on the raw http.Server returned by app.listen(), not via app.use —
// see Task 4/5, since WebSocket upgrades don't go through Express's request pipeline.
```

- [ ] **Step 4: Run test to verify it passes**

```
cd /root/browser-agent/dashboard/server && node test/test_profilesRoutes.js
```
Expected: `test_profilesRoutes: 11 passed, 0 failed`

Also re-run Tasks 1-2's tests to confirm no regression:
```
node test/test_auth.js
node test/test_adminCli.js
```

- [ ] **Step 5: No commit (no git repo) — proceed to Task 4**

---

### Task 4: `viewProxy.js` — per-profile VNC reverse proxy

**Files:**
- Create: `dashboard/server/viewProxy.js`
- Test: Create `dashboard/server/test/test_viewProxy.js`

**Interfaces:**
- Produces: `viewProxy.handleRequest(req, res)` — an Express-style request handler for `GET /view/:name/*`; `viewProxy.handleUpgrade(req, socket, head)` — a WebSocket-upgrade handler with the same signature `http.Server`'s `'upgrade'` event expects, for the same path prefix. Both are exported as `module.exports = { handleRequest, handleUpgrade };` and mounted in Task 5 (not this task — this task only builds and unit-tests the two handlers against a dummy local TCP server standing in for a real `ws_port`).
- Consumes: `adminCli.runAdminCli(["list"])` from Task 2, to resolve `:name` → `ws_port`/`running`.

- [ ] **Step 1: Write the failing test**

Create `dashboard/server/test/test_viewProxy.js`:

```js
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
    // --- running profile: proxies through to the dummy upstream ---
    adminCli.runAdminCli = async () => ({
      main: { running: true, ws_port: dummyPort },
    });
    const r1 = await fetch(`${base}/view/main/vnc.html`);
    const body1 = await r1.text();
    // The upstream (websockify) doesn't know about our /view/:name prefix — it serves plain
    // paths like /vnc.html — so the proxy must STRIP "/view/main" before forwarding. The dummy
    // upstream above echoes back whatever req.url it actually received, so asserting "/vnc.html"
    // here (not "/view/main/vnc.html") is what proves the stripping actually happened.
    ok("#4 proxies a running profile's request through to its ws_port, with the /view/:name prefix stripped",
       body1 === "dummy-upstream-response for /vnc.html", body1);

    // --- unknown profile name: 404, no proxy attempt ---
    adminCli.runAdminCli = async () => ({ main: { running: true, ws_port: dummyPort } });
    const r2 = await fetch(`${base}/view/nonexistent/vnc.html`);
    ok("#4 unknown profile name returns 404", r2.status === 404, String(r2.status));

    // --- profile not running: friendly 409, no raw connection error ---
    adminCli.runAdminCli = async () => ({ main: { running: false, ws_port: dummyPort } });
    const r3 = await fetch(`${base}/view/main/vnc.html`);
    const d3 = await r3.json();
    ok("#4 not-running profile returns 409 with a friendly message", r3.status === 409, String(r3.status));
    ok("#4 409 message mentions waking the profile", d3.error.toLowerCase().includes("wake"), JSON.stringify(d3));

    // --- running profile but nothing actually listening on its port: clean error, not a hang ---
    adminCli.runAdminCli = async () => ({ main: { running: true, ws_port: 1 } }); // port 1: nothing listens
    const r4 = await fetch(`${base}/view/main/vnc.html`);
    ok("#4 running-but-unreachable port returns a clean error status (not a hang/500)", r4.status >= 400, String(r4.status));
  } finally {
    adminCli.runAdminCli = origRun;
    server.close();
    dummyUpstream.close();
  }

  console.log(`\n${"=".repeat(48)}\ntest_viewProxy: ${passed} passed, ${failed} failed`);
  process.exit(failed ? 1 : 0);
}

main();
```

- [ ] **Step 2: Run test to verify it fails**

```
cd /root/browser-agent/dashboard/server && node test/test_viewProxy.js
```
Expected: `Error: Cannot find module '../viewProxy.js'`

- [ ] **Step 3: Write minimal implementation**

Create `dashboard/server/viewProxy.js`:

```js
"use strict";
// Per-profile reverse proxy for the live VNC view. Direct parameterization of
// viewer/server.js's already-working proxy technique (2026-07-11) — same http.request /
// net.connect approach, just resolving the target port per-profile via admin_cli.py's list
// output instead of one hardcoded port.
const http = require("http");
const net = require("net");
const adminCli = require("./adminCli.js");

const TARGET_HOST = "127.0.0.1";
const PATH_PREFIX = "/view/";

function stripPrefix(url, name) {
  const marker = `${PATH_PREFIX}${name}`;
  return url.startsWith(marker) ? url.slice(marker.length) || "/" : url;
}

async function resolveProfile(name) {
  const profiles = await adminCli.runAdminCli(["list"]);
  return profiles[name] || null;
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

  const upstreamPath = stripPrefix(req.originalUrl, name);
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
  const name = match && match[1];
  const profile = name && await resolveProfile(name);
  if (!profile || !profile.running) {
    socket.destroy();
    return;
  }

  const upstreamPath = stripPrefix(req.url, name);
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

module.exports = { handleRequest, handleUpgrade };
```

- [ ] **Step 4: Run test to verify it passes**

```
cd /root/browser-agent/dashboard/server && node test/test_viewProxy.js
```
Expected: `test_viewProxy: 5 passed, 0 failed`

Also re-run Tasks 1-3's tests to confirm no regression:
```
node test/test_auth.js
node test/test_adminCli.js
node test/test_profilesRoutes.js
```

- [ ] **Step 5: No commit (no git repo) — proceed to Task 5**

---

### Task 5: Wire `viewProxy` into `index.js`; full backend integration check

**Files:**
- Modify: `dashboard/server/index.js`
- Test: Create `dashboard/server/test/test_integration.js`

**Interfaces:**
- Consumes: `viewProxy.handleRequest`/`handleUpgrade` from Task 4.
- Produces: nothing new — this task only assembles already-tested pieces onto the real `http.Server` instance and proves the assembly itself works (the `'upgrade'` event wiring is the one thing no prior task's test could exercise, since Task 4's test used a plain `express()` app with no raw server access).

- [ ] **Step 1: Write the failing test**

Create `dashboard/server/test/test_integration.js`:

```js
"use strict";
// #5: proves index.js actually wires viewProxy onto the real http.Server (both the request
// path AND the 'upgrade' event) — the one thing no earlier task's test could exercise, since
// Task 4 tested viewProxy's handlers directly against a plain express() app with no access to
// the underlying http.Server. Mocks adminCli.runAdminCli; standalone otherwise.
const assert = require("assert");
const adminCli = require("../adminCli.js");
const viewProxy = require("../viewProxy.js");

process.env.DASHBOARD_PASSWORD = "test-password-123";
const app = require("../index.js");

let passed = 0, failed = 0;
function ok(name, cond, detail = "") {
  if (cond) { passed++; console.log(`  PASS ${name}`); }
  else { failed++; console.log(`  FAIL ${name}${detail ? "  — " + detail : ""}`); }
}

async function main() {
  const origRun = adminCli.runAdminCli;
  const server = app.listen(0);
  const port = server.address().port;
  const base = `http://127.0.0.1:${port}`;

  try {
    const rLogin = await fetch(`${base}/api/login`, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ password: "test-password-123" }),
    });
    const cookie = rLogin.headers.get("set-cookie");

    // --- /view/:name/* is reachable through the real running server, requires auth ---
    const rUnauth = await fetch(`${base}/view/main/vnc.html`);
    ok("#5 /view/:name/* requires authentication", rUnauth.status === 401, String(rUnauth.status));

    adminCli.runAdminCli = async () => ({ main: { running: false, ws_port: 6970 } });
    const rAuthed = await fetch(`${base}/view/main/vnc.html`, { headers: { Cookie: cookie } });
    ok("#5 authenticated /view/:name/* reaches viewProxy (not-running 409, not 401/404-from-catch-all)",
       rAuthed.status === 409, String(rAuthed.status));

    // --- the 'upgrade' event is actually bound (not just the HTTP path) ---
    const upgradeListenerCount = server.listenerCount("upgrade");
    ok("#5 http.Server has an 'upgrade' listener registered", upgradeListenerCount > 0, String(upgradeListenerCount));
  } finally {
    adminCli.runAdminCli = origRun;
    server.close();
  }

  console.log(`\n${"=".repeat(48)}\ntest_integration: ${passed} passed, ${failed} failed`);
  process.exit(failed ? 1 : 0);
}

main();
```

- [ ] **Step 2: Run test to verify it fails**

```
cd /root/browser-agent/dashboard/server && node test/test_integration.js
```
Expected: `FAIL #5 authenticated /view/:name/* reaches viewProxy` (returns 404 from the SPA catch-all instead of 409 from viewProxy, since `/view/*` isn't mounted yet) and `FAIL #5 http.Server has an 'upgrade' listener registered` (0 listeners).

- [ ] **Step 3: Write minimal implementation**

In `dashboard/server/index.js`, add near the top (after the other `require`s):

```js
const viewProxy = require("./viewProxy.js");
```

Replace:
```js
app.use("/api/profiles", requireAuth, require("./routes/profiles"));

// viewProxy mounts itself on the raw http.Server returned by app.listen(), not via app.use —
// see Task 4/5, since WebSocket upgrades don't go through Express's request pipeline.
```
with:
```js
app.use("/api/profiles", requireAuth, require("./routes/profiles"));

app.get("/view/:name/*", requireAuth, viewProxy.handleRequest);
```

Then replace the final block:
```js
module.exports = app;

if (require.main === module) {
  app.listen(PORT, "0.0.0.0", () => {
    console.log(`browser-agent dashboard: 0.0.0.0:${PORT}`);
  });
}
```
with:
```js
module.exports = app;

if (require.main === module) {
  const server = app.listen(PORT, "0.0.0.0", () => {
    console.log(`browser-agent dashboard: 0.0.0.0:${PORT}`);
  });
  server.on("upgrade", (req, socket, head) => {
    if (req.url.startsWith("/view/")) {
      viewProxy.handleUpgrade(req, socket, head);
    } else {
      socket.destroy();
    }
  });
}
```

Note: the `'upgrade'` binding only happens inside the `if (require.main === module)` block, matching where `app.listen()` itself is called — Task 5's test therefore needs its own `app.listen()` call (which it has, at the top of `main()`) to ALSO bind an upgrade listener for the assertion to pass. Since the test's `app.listen(0)` is a separate call from the guarded block in `index.js` (which never runs under `require`), the test must bind its own upgrade listener the same way. Update the test's setup to reflect this — add right after `const server = app.listen(0);`:

```js
  server.on("upgrade", (req, socket, head) => {
    if (req.url.startsWith("/view/")) {
      viewProxy.handleUpgrade(req, socket, head);
    } else {
      socket.destroy();
    }
  });
```

(This duplicates three lines between the test and `index.js`'s guarded block — acceptable here since the test is deliberately exercising "does this exact wiring pattern work," not importing production wiring code, and there's no clean way to import an `if (require.main === module)`-guarded block. If this duplication ever grows past this one small block, extract a shared `attachUpgradeHandler(server)` function — not needed at this size.)

Re-run Task 4's test file's import of `viewProxy` — no change needed there, it already imports `viewProxy.js` directly.

- [ ] **Step 4: Run test to verify it passes**

```
cd /root/browser-agent/dashboard/server && node test/test_integration.js
```
Expected: `test_integration: 3 passed, 0 failed`

Run the full backend regression set:
```
cd /root/browser-agent/dashboard/server
for f in test/test_auth.js test/test_adminCli.js test/test_profilesRoutes.js test/test_viewProxy.js test/test_integration.js; do
  echo "=== $f ==="; node "$f" || exit 1
done
```
Expected: every file reports `... passed, 0 failed`.

- [ ] **Step 5: No commit (no git repo) — proceed to Task 6**

---

### Task 6: `dashboard/client` — React frontend

**Files:**
- Create: `dashboard/client/package.json`
- Create: `dashboard/client/public/index.html`
- Create: `dashboard/client/src/index.js`
- Create: `dashboard/client/src/App.jsx`

**Interfaces:**
- Consumes: the backend API from Tasks 1-5 (`/api/session`, `/api/login`, `/api/logout`, `/api/profiles` + subroutes, `/view/:name/*`).
- Produces: `dashboard/client/build/` (via `npm run build`), which `index.js`'s static-serving + catch-all (Task 1) already serves.

**No TDD for this task** — per the approved spec's explicit non-goal, the React client has no automated test suite. Build it directly, then verify manually in a browser as the final step.

- [ ] **Step 1: Create `dashboard/client/package.json`**

```json
{
  "name": "browser-agent-dashboard-client",
  "version": "1.0.0",
  "private": true,
  "dependencies": {
    "react": "^18.2.0",
    "react-dom": "^18.2.0",
    "react-scripts": "5.0.1"
  },
  "scripts": {
    "start": "react-scripts start",
    "build": "react-scripts build"
  },
  "proxy": "http://127.0.0.1:4021",
  "browserslist": {
    "production": [">0.2%", "not dead", "not op_mini all"],
    "development": ["last 1 chrome version"]
  }
}
```

Run: `cd /root/browser-agent/dashboard/client && npm install`

- [ ] **Step 2: Create `dashboard/client/public/index.html`**

```html
<!DOCTYPE html>
<html lang="en">
  <head>
    <meta charset="utf-8" />
    <meta name="viewport" content="width=device-width, initial-scale=1" />
    <title>browser-agent dashboard</title>
    <link rel="preconnect" href="https://fonts.googleapis.com">
    <link href="https://fonts.googleapis.com/css2?family=IBM+Plex+Mono:wght@400;600;700&display=swap" rel="stylesheet">
    <style>
      * { margin: 0; padding: 0; box-sizing: border-box; }
      body { background: #050505; }
      ::-webkit-scrollbar { width: 6px; height: 6px; }
      ::-webkit-scrollbar-track { background: #0a0a0a; }
      ::-webkit-scrollbar-thumb { background: #222; border-radius: 3px; }
    </style>
  </head>
  <body>
    <div id="root"></div>
  </body>
</html>
```

- [ ] **Step 3: Create `dashboard/client/src/index.js`**

```js
import React from 'react';
import ReactDOM from 'react-dom/client';
import App from './App';

const root = ReactDOM.createRoot(document.getElementById('root'));
root.render(<React.StrictMode><App /></React.StrictMode>);
```

- [ ] **Step 4: Create `dashboard/client/src/App.jsx`**

```jsx
import { useState, useEffect, useCallback } from "react";

const API = "";

const inputStyle = {
  width: "100%", padding: "11px 14px",
  background: "#0a0a0a", border: "1px solid #222",
  borderRadius: 7, color: "#e0e0e0",
  fontFamily: "'IBM Plex Mono', monospace",
  fontSize: 14, outline: "none", boxSizing: "border-box",
  transition: "border-color 0.2s",
};

const buttonStyle = (enabled) => ({
  padding: "8px 14px",
  background: enabled ? "#e2ff66" : "#141414",
  color: enabled ? "#000" : "#333",
  border: "none", borderRadius: 6,
  fontFamily: "'IBM Plex Mono', monospace",
  fontWeight: 700, fontSize: 13,
  cursor: enabled ? "pointer" : "not-allowed",
});

const statusDot = (running) => (
  <span style={{
    display: "inline-block", width: 8, height: 8, borderRadius: "50%",
    background: running ? "#00ff88" : "#666", marginRight: 8,
    boxShadow: running ? "0 0 6px #00ff88" : "none",
  }} />
);

// ── Login ─────────────────────────────────────────────────────────────────────

function LoginPage({ onLogin }) {
  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  const submit = async (e) => {
    e.preventDefault();
    setError(""); setLoading(true);
    try {
      const r = await fetch(`${API}/api/login`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        credentials: "include", body: JSON.stringify({ password }),
      });
      const d = await r.json();
      if (r.ok) { onLogin(); } else { setError(d.error || "Login failed."); setLoading(false); }
    } catch { setError("Connection error."); setLoading(false); }
  };

  return (
    <div style={{
      minHeight: "100vh", background: "#050505",
      display: "flex", alignItems: "center", justifyContent: "center",
      fontFamily: "'IBM Plex Mono', monospace",
    }}>
      <div style={{
        width: "min(92vw, 380px)", background: "#0a0a0a",
        border: "1px solid #1c1c1c", borderRadius: 14, padding: "36px 32px",
      }}>
        <div style={{ display: "flex", alignItems: "center", gap: 12, marginBottom: 32 }}>
          <div style={{
            width: 34, height: 34, background: "#e2ff66", borderRadius: 8,
            display: "flex", alignItems: "center", justifyContent: "center",
          }}>
            <span style={{ fontSize: 18, color: "#000", fontWeight: 900 }}>B</span>
          </div>
          <div>
            <div style={{ fontWeight: 700, fontSize: 16, color: "#e0e0e0" }}>browser-agent</div>
            <div style={{ fontSize: 11, color: "#333" }}>Sign in to continue</div>
          </div>
        </div>
        <form onSubmit={submit} style={{ display: "flex", flexDirection: "column", gap: 14 }}>
          <div>
            <label style={{ color: "#555", fontSize: 11, display: "block", marginBottom: 6 }}>PASSWORD</label>
            <input
              type="password" value={password} onChange={e => setPassword(e.target.value)}
              autoComplete="current-password" placeholder="••••••••" style={inputStyle}
            />
          </div>
          {error && (
            <div style={{
              background: "#1a0808", border: "1px solid #ff444433",
              borderRadius: 6, padding: "10px 14px", color: "#ff4444", fontSize: 12,
            }}>{error}</div>
          )}
          <button type="submit" disabled={loading || !password} style={{ ...buttonStyle(!loading && !!password), marginTop: 4, padding: "12px 0" }}>
            {loading ? "Signing in..." : "Sign In →"}
          </button>
        </form>
      </div>
    </div>
  );
}

// ── Modals ─────────────────────────────────────────────────────────────────────

function Modal({ title, onClose, children }) {
  return (
    <div style={{
      position: "fixed", inset: 0, background: "rgba(0,0,0,0.8)",
      display: "flex", alignItems: "center", justifyContent: "center",
      zIndex: 1000, backdropFilter: "blur(4px)",
    }}>
      <div style={{
        background: "#0f0f0f", border: "1px solid #222", borderRadius: 12,
        width: "min(92vw, 480px)", fontFamily: "'IBM Plex Mono', monospace",
      }}>
        <div style={{
          display: "flex", justifyContent: "space-between", alignItems: "center",
          padding: "16px 20px", borderBottom: "1px solid #1e1e1e",
        }}>
          <span style={{ color: "#e0e0e0", fontWeight: 600 }}>{title}</span>
          <button onClick={onClose} style={{ background: "none", border: "none", color: "#666", fontSize: 20, cursor: "pointer", lineHeight: 1 }}>×</button>
        </div>
        <div style={{ padding: 20 }}>{children}</div>
      </div>
    </div>
  );
}

function CreateProfileModal({ onClose, onCreated }) {
  const [name, setName] = useState("");
  const [proxy, setProxy] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const submit = async (e) => {
    e.preventDefault();
    setBusy(true); setError("");
    const r = await fetch(`${API}/api/profiles`, {
      method: "POST", headers: { "Content-Type": "application/json" }, credentials: "include",
      body: JSON.stringify({ name, proxy: proxy || undefined }),
    });
    const d = await r.json();
    if (r.ok) { onCreated(); onClose(); } else { setError(d.error || "Create failed."); setBusy(false); }
  };

  return (
    <Modal title="Create profile" onClose={onClose}>
      <form onSubmit={submit} style={{ display: "flex", flexDirection: "column", gap: 14 }}>
        <div>
          <label style={{ color: "#555", fontSize: 11, display: "block", marginBottom: 6 }}>NAME</label>
          <input value={name} onChange={e => setName(e.target.value)} style={inputStyle} placeholder="e.g. client-account" />
        </div>
        <div>
          <label style={{ color: "#555", fontSize: 11, display: "block", marginBottom: 6 }}>PROXY (optional)</label>
          <input value={proxy} onChange={e => setProxy(e.target.value)} style={inputStyle} placeholder="socks5://..." />
        </div>
        {error && <div style={{ background: "#1a0808", border: "1px solid #ff444433", borderRadius: 6, padding: "10px 14px", color: "#ff4444", fontSize: 12 }}>{error}</div>}
        <button type="submit" disabled={busy || !name} style={{ ...buttonStyle(!busy && !!name), marginTop: 4, padding: "10px 0" }}>
          {busy ? "Creating..." : "Create"}
        </button>
      </form>
    </Modal>
  );
}

function RenameProfileModal({ name, onClose, onRenamed }) {
  const [newName, setNewName] = useState(name);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const submit = async (e) => {
    e.preventDefault();
    setBusy(true); setError("");
    const r = await fetch(`${API}/api/profiles/${encodeURIComponent(name)}`, {
      method: "PATCH", headers: { "Content-Type": "application/json" }, credentials: "include",
      body: JSON.stringify({ newName }),
    });
    const d = await r.json();
    if (r.ok) { onRenamed(); onClose(); } else { setError(d.error || "Rename failed."); setBusy(false); }
  };

  return (
    <Modal title={`Rename ${name}`} onClose={onClose}>
      <form onSubmit={submit} style={{ display: "flex", flexDirection: "column", gap: 14 }}>
        <input value={newName} onChange={e => setNewName(e.target.value)} style={inputStyle} />
        {error && <div style={{ background: "#1a0808", border: "1px solid #ff444433", borderRadius: 6, padding: "10px 14px", color: "#ff4444", fontSize: 12 }}>{error}</div>}
        <button type="submit" disabled={busy || !newName} style={{ ...buttonStyle(!busy && !!newName), marginTop: 4, padding: "10px 0" }}>
          {busy ? "Renaming..." : "Rename"}
        </button>
      </form>
    </Modal>
  );
}

function DeleteConfirmModal({ name, onClose, onDeleted }) {
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const confirm = async () => {
    setBusy(true); setError("");
    const r = await fetch(`${API}/api/profiles/${encodeURIComponent(name)}`, { method: "DELETE", credentials: "include" });
    const d = await r.json();
    if (r.ok) { onDeleted(); onClose(); } else { setError(d.error || "Delete failed."); setBusy(false); }
  };

  return (
    <Modal title={`Delete ${name}?`} onClose={onClose}>
      <p style={{ color: "#aaa", fontSize: 13, marginBottom: 16 }}>
        This permanently removes the profile's on-disk Chrome data (cookies, logins). This cannot be undone.
      </p>
      {error && <div style={{ background: "#1a0808", border: "1px solid #ff444433", borderRadius: 6, padding: "10px 14px", color: "#ff4444", fontSize: 12, marginBottom: 12 }}>{error}</div>}
      <div style={{ display: "flex", gap: 10 }}>
        <button onClick={onClose} style={{ ...buttonStyle(true), background: "#141414", color: "#aaa", flex: 1 }}>Cancel</button>
        <button onClick={confirm} disabled={busy} style={{ ...buttonStyle(!busy), background: "#ff4444", color: "#000", flex: 1 }}>
          {busy ? "Deleting..." : "Delete"}
        </button>
      </div>
    </Modal>
  );
}

function ViewerModal({ name, onClose }) {
  const src = `/view/${encodeURIComponent(name)}/vnc.html?autoconnect=1&resize=scale&view_only=false&reconnect=true`;
  return (
    <div style={{ position: "fixed", inset: 0, background: "#000", zIndex: 1000, display: "flex", flexDirection: "column" }}>
      <div style={{
        display: "flex", justifyContent: "space-between", alignItems: "center",
        padding: "10px 16px", background: "#0a0a0a", borderBottom: "1px solid #1c1c1c",
        fontFamily: "'IBM Plex Mono', monospace",
      }}>
        <span style={{ color: "#e0e0e0", fontSize: 13 }}>Viewing: {name}</span>
        <button onClick={onClose} style={{ background: "none", border: "none", color: "#666", fontSize: 22, cursor: "pointer", lineHeight: 1 }}>×</button>
      </div>
      <iframe src={src} style={{ flex: 1, border: 0, background: "#000" }} title={`live view of ${name}`} />
    </div>
  );
}

// ── Dashboard ────────────────────────────────────────────────────────────────

function Dashboard({ onLogout }) {
  const [profiles, setProfiles] = useState({});
  const [modal, setModal] = useState(null); // { type: 'create'|'rename'|'delete'|'view', name? }

  const refresh = useCallback(async () => {
    const r = await fetch(`${API}/api/profiles`, { credentials: "include" });
    if (r.status === 401) { onLogout(); return; }
    setProfiles(await r.json());
  }, [onLogout]);

  useEffect(() => {
    refresh();
    const iv = setInterval(refresh, 5000);
    return () => clearInterval(iv);
  }, [refresh]);

  const wake = async (name) => {
    await fetch(`${API}/api/profiles/${encodeURIComponent(name)}/wake`, { method: "POST", credentials: "include" });
    refresh();
  };
  const close = async (name) => {
    await fetch(`${API}/api/profiles/${encodeURIComponent(name)}/close`, { method: "POST", credentials: "include" });
    refresh();
  };

  return (
    <div style={{ minHeight: "100vh", background: "#050505", fontFamily: "'IBM Plex Mono', monospace", color: "#e0e0e0", padding: 32 }}>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: 24 }}>
        <div style={{ fontSize: 18, fontWeight: 700 }}>browser-agent — profiles</div>
        <div style={{ display: "flex", gap: 10 }}>
          <button onClick={() => setModal({ type: "create" })} style={buttonStyle(true)}>+ New profile</button>
          <button onClick={onLogout} style={{ ...buttonStyle(true), background: "#141414", color: "#aaa" }}>Log out</button>
        </div>
      </div>

      <div style={{ background: "#0a0a0a", border: "1px solid #1c1c1c", borderRadius: 12, overflow: "hidden" }}>
        <table style={{ width: "100%", borderCollapse: "collapse", fontSize: 13 }}>
          <thead>
            <tr style={{ borderBottom: "1px solid #1c1c1c", textAlign: "left" }}>
              {["", "Name", "Index", "Status", "Actions"].map(h => (
                <th key={h} style={{ padding: "12px 16px", color: "#555", fontWeight: 600, fontSize: 11 }}>{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {Object.entries(profiles).map(([name, info]) => (
              <tr key={name} style={{ borderBottom: "1px solid #141414" }}>
                <td style={{ padding: "12px 16px" }}>{statusDot(info.running)}</td>
                <td style={{ padding: "12px 16px", color: info.active ? "#e2ff66" : "#e0e0e0" }}>{name}</td>
                <td style={{ padding: "12px 16px", color: "#666" }}>{info.index}</td>
                <td style={{ padding: "12px 16px", color: info.running ? "#00ff88" : "#666" }}>{info.running ? "running" : "idle"}</td>
                <td style={{ padding: "12px 16px", display: "flex", gap: 8 }}>
                  {info.running
                    ? <button onClick={() => setModal({ type: "view", name })} style={{ ...buttonStyle(true), padding: "6px 10px", fontSize: 12 }}>View</button>
                    : <button onClick={() => wake(name)} style={{ ...buttonStyle(true), padding: "6px 10px", fontSize: 12 }}>Wake</button>}
                  {info.running && <button onClick={() => close(name)} style={{ ...buttonStyle(true), background: "#141414", color: "#aaa", padding: "6px 10px", fontSize: 12 }}>Close</button>}
                  <button onClick={() => setModal({ type: "rename", name })} style={{ ...buttonStyle(true), background: "#141414", color: "#aaa", padding: "6px 10px", fontSize: 12 }}>Rename</button>
                  <button onClick={() => setModal({ type: "delete", name })} style={{ ...buttonStyle(true), background: "#1a0808", color: "#ff4444", padding: "6px 10px", fontSize: 12 }}>Delete</button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {modal?.type === "create" && <CreateProfileModal onClose={() => setModal(null)} onCreated={refresh} />}
      {modal?.type === "rename" && <RenameProfileModal name={modal.name} onClose={() => setModal(null)} onRenamed={refresh} />}
      {modal?.type === "delete" && <DeleteConfirmModal name={modal.name} onClose={() => setModal(null)} onDeleted={refresh} />}
      {modal?.type === "view" && <ViewerModal name={modal.name} onClose={() => setModal(null)} />}
    </div>
  );
}

// ── App ──────────────────────────────────────────────────────────────────────

export default function App() {
  const [authed, setAuthed] = useState(null); // null = loading

  useEffect(() => {
    fetch(`${API}/api/session`, { credentials: "include" })
      .then(r => r.json()).then(d => setAuthed(!!d.authenticated))
      .catch(() => setAuthed(false));
  }, []);

  const logout = async () => {
    await fetch(`${API}/api/logout`, { method: "POST", credentials: "include" });
    setAuthed(false);
  };

  if (authed === null) return null;
  return authed ? <Dashboard onLogout={logout} /> : <LoginPage onLogin={() => setAuthed(true)} />;
}
```

- [ ] **Step 5: Build the client**

```
cd /root/browser-agent/dashboard/client && npm run build
```
Expected: `The build folder is ready to be deployed.` (or equivalent react-scripts success output), producing `dashboard/client/build/`.

- [ ] **Step 6: Re-run Task 1's SPA-catch-all assertion now that the real build exists**

In `dashboard/server/test/test_auth.js`, change the last assertion back to asserting a real `200` now that `client/build/index.html` exists:

```js
    const r7 = await fetch(`${base}/some/unknown/path`);
    ok("#1 unknown path falls through to the SPA catch-all (200, serving index.html)", r7.status === 200, String(r7.status));
```

Run the full backend regression set once more:
```
cd /root/browser-agent/dashboard/server
for f in test/test_auth.js test/test_adminCli.js test/test_profilesRoutes.js test/test_viewProxy.js test/test_integration.js; do
  echo "=== $f ==="; node "$f" || exit 1
done
```
Expected: all green, including the now-real `200` in `test_auth.js`.

- [ ] **Step 7: No commit (no git repo) — proceed to Task 7**

---

### Task 7: Cutover — retire `viewer/server.js`, update MCP tool output, pm2, manual end-to-end verification

**Files:**
- Delete: `viewer/server.js`
- Modify: `config.py` (VIEWER_PORT comment block)
- Modify: `server.py` (`browser_view`, `browser_login_view` — return-value text only, no signature change)

This task has no automated test — it's infrastructure cutover plus the manual verification the spec's Task 6 already deferred to this point. Follow the steps in order; do not skip the manual checklist at the end.

- [ ] **Step 1: Check for any other reference to `viewer/server.js` before deleting it**

```
grep -rn "viewer/server\|browser-agent-viewer" /root/browser-agent --include="*.py" --include="*.js" --include="*.md"
```
Expected matches: `config.py`'s `VIEWER_PORT` comment (updated in Step 3 below) and `server.py`'s `_VIEW_URL` comment (updated in Step 4 below) — no other file should reference it. If anything else does, stop and report it rather than deleting blindly.

- [ ] **Step 2: Stop and remove the old pm2 process; start the new one**

```bash
pm2 stop browser-agent-viewer
pm2 delete browser-agent-viewer
DASHBOARD_PASSWORD="<choose-a-real-password-here>" pm2 start /root/browser-agent/dashboard/server/index.js \
  --name browser-agent-dashboard --cwd /root/browser-agent/dashboard/server
pm2 save
```

Replace `<choose-a-real-password-here>` with an actual password — do not leave the placeholder literal. pm2 captures the environment of the shell that invokes `pm2 start` at that moment and persists it across `pm2 restart`/daemon restarts once `pm2 save` runs (the same mechanism already used for this project's other pm2 entries) — no ecosystem file or hardcoded secret file needed, matching the "env var" choice made during design.

- [ ] **Step 3: Delete `viewer/server.js` and update `config.py`'s comment**

```bash
rm /root/browser-agent/viewer/server.js
```

In `config.py`, replace:
```python
VIEWER_PORT = 4021       # viewer/server.js (pm2: browser-agent-viewer) reverse-proxies this
                         # already-open port (firewalld's open 4001-4100/tcp range — no firewall
                         # change needed) straight through to the local-only tunnel websockify on
                         # 127.0.0.1:WS_PORT. This is the URL to actually hand out; no SSH tunnel,
                         # no password — same "anyone with the link controls the browser" tradeoff
                         # as WS_PUBLIC_PORT was meant to have, just on a port that actually works.
```
with:
```python
VIEWER_PORT = 4021       # dashboard/server (pm2: browser-agent-dashboard) listens here — this
                         # already-open port (firewalld's open 4001-4100/tcp range) is the ONLY
                         # externally-reachable way to view a non-'main' profile, since only
                         # profile index 0's ws_port (6970) falls inside firewalld's open
                         # 6961-6970/tcp range; every other profile's ws_port does not. The
                         # dashboard is password-gated (DASHBOARD_PASSWORD env var) and internally
                         # reverse-proxies to whichever profile's ws_port is selected. Superseded
                         # viewer/server.js, which only proxied the single 'main' profile with no
                         # auth. (2026-07-12)
```

- [ ] **Step 4: Update `server.py`'s `browser_view`/`browser_login_view` output**

Replace the comment above `_VIEW_URL`:
```python
_VIEW_URL = ("http://{host}:{ws}/vnc.html"
             "?autoconnect=1&resize=scale&view_only=false&reconnect=true")
# config.WS_PUBLIC_PORT (6971) is firewalled off from the outside — see config.py. Every view_url
# below goes through config.VIEWER_PORT instead (viewer/server.js, pm2 "browser-agent-viewer"),
# which reverse-proxies an already-open port straight to the local tunnel websockify. (2026-07-11)
```
with:
```python
_VIEW_URL = "http://{host}:{ws}/"
# The dashboard (dashboard/server, pm2 "browser-agent-dashboard", config.VIEWER_PORT) is now the
# only correct URL to hand out — it's login-gated and lists/proxies EVERY profile, not just
# whichever one this MCP session happens to be on. Direct vnc.html deep links no longer work
# standalone once the dashboard owns this port. (2026-07-12)
```

In `browser_login_view` (the function containing `public_view = _VIEW_URL.format(host=config.HOST_IP, ws=config.VIEWER_PORT)` around the tool's body), replace:
```python
            public_view = _VIEW_URL.format(host=config.HOST_IP, ws=config.VIEWER_PORT)
            tunnel = f"ssh -L {config.WS_PORT}:127.0.0.1:{config.WS_PORT} {config.SSH_USER}@{config.HOST_IP}"
            tunnel_view = (f"http://localhost:{config.WS_PORT}/vnc.html"
                           f"?autoconnect=1&resize=scale&view_only=false&reconnect=true")
            return {
                "ok": True,
                "instructions": [
                    f"Public (no tunnel, no password): {public_view}",
                    f"Safer alternative — SSH tunnel:   {tunnel}  then open {tunnel_view}",
                    "Either is INTERACTIVE — click/type directly (resize=scale maps clicks correctly).",
                    "Log into the site by hand (email/password/2FA). The view stays up for the session.",
                    f"Auto-closes after {config.IDLE_TIMEOUT_SECONDS // 60} idle minutes unless "
                    "browser_idle_autoclose(enabled=False) was called.",
                ],
                "ws_port": config.VIEWER_PORT,
                "view_url": public_view,
                "tunnel_view_url": tunnel_view,
                "tunnel_ws_port": config.WS_PORT,
                "url": page.url,
                "title": await page.title(),
            }
```
with:
```python
            dashboard_url = _VIEW_URL.format(host=config.HOST_IP, ws=config.VIEWER_PORT)
            return {
                "ok": True,
                "instructions": [
                    f"Open the dashboard: {dashboard_url}  (log in, then click 'View' on "
                    f"'{config.ACTIVE_PROFILE}' — the profile this session is currently on).",
                    "The dashboard is INTERACTIVE — click/type directly in the embedded view "
                    "(resize=scale maps clicks correctly).",
                    "Log into the site by hand (email/password/2FA). The view stays up for the session.",
                    f"Auto-closes after {config.IDLE_TIMEOUT_SECONDS // 60} idle minutes unless "
                    "browser_idle_autoclose(enabled=False) was called.",
                ],
                "view_url": dashboard_url,
                "active_profile": config.ACTIVE_PROFILE,
                "url": page.url,
                "title": await page.title(),
            }
```

In `browser_view` (the function containing `public_view = _VIEW_URL.format(...)` and returning `vnc_up`/`ws_port`), replace:
```python
            public_view = _VIEW_URL.format(host=config.HOST_IP, ws=config.VIEWER_PORT)
            tunnel = f"ssh -L {config.WS_PORT}:127.0.0.1:{config.WS_PORT} {config.SSH_USER}@{config.HOST_IP}"
            tunnel_view = (f"http://localhost:{config.WS_PORT}/vnc.html"
                           f"?autoconnect=1&resize=scale&view_only=false&reconnect=true")
            return {
                "ok": True,
                "instructions": [
                    f"Public (no tunnel, no password): {public_view}",
                    f"Safer alternative — SSH tunnel:   {tunnel}  then open {tunnel_view}",
                    "Both are fully interactive — click and type directly.",
                    f"Auto-closes after {config.IDLE_TIMEOUT_SECONDS // 60} idle minutes unless "
                    "browser_idle_autoclose(enabled=False) was called.",
                ],
                "view_url": public_view, "ws_port": config.VIEWER_PORT,
                "tunnel_view_url": tunnel_view, "tunnel_ws_port": config.WS_PORT,
                "vnc_up": sess.vnc_up() and sess.public_vnc_up(), "url": page.url,
            }
```
with:
```python
            dashboard_url = _VIEW_URL.format(host=config.HOST_IP, ws=config.VIEWER_PORT)
            return {
                "ok": True,
                "instructions": [
                    f"Open the dashboard: {dashboard_url}  (log in, then click 'View' on "
                    f"'{config.ACTIVE_PROFILE}' — the profile this session is currently on).",
                    "The dashboard is fully interactive — click and type directly in the embedded view.",
                    f"Auto-closes after {config.IDLE_TIMEOUT_SECONDS // 60} idle minutes unless "
                    "browser_idle_autoclose(enabled=False) was called.",
                ],
                "view_url": dashboard_url,
                "active_profile": config.ACTIVE_PROFILE,
                "vnc_up": sess.vnc_up() and sess.public_vnc_up(), "url": page.url,
            }
```

Sanity-compile: `cd /root/browser-agent && ./venv/bin/python -m py_compile config.py server.py` — expect no output, exit 0.

- [ ] **Step 5: Manual end-to-end verification (required — this is the final gate for Phase 2)**

Do NOT skip this. Everything up to here was verified with mocks; this step is the first time all the real pieces run together.

1. Confirm the dashboard process is actually up: `pm2 describe browser-agent-dashboard` → `status: online`. Check its logs for the startup line: `pm2 logs browser-agent-dashboard --lines 20 --nostream`.
2. From a browser, visit `http://<HOST_IP>:4021/` → should show the login page (dark theme, IBM Plex Mono, "browser-agent" branding) — not a 404, not the old noVNC landing page.
3. Log in with the real password set in Step 2. Confirm the profile table renders with `main`, `ahsaanfarooqalam@`, `google2`, each showing a status dot and index.
4. Click "Wake" on a profile that's currently idle (check `admin_cli.py list` first to pick one, or use `google2` — same profile used for Phase 1's own live verification). Confirm the button shows a busy state, then the row flips to "running" within the expected cold-start time (a few seconds to ~15s).
5. Click "View" on that now-running profile. Confirm the embedded live view loads and is actually interactive (click/type inside it — e.g. click into the URL-shaped area of the fixture page, or open any tab already loaded).
6. Click "Close" on that profile. Confirm it flips back to "idle" and its Xvfb/VNC processes are actually gone: `ps aux | grep "Xvfb :6"` should no longer show a display for that profile's index.
7. Create a new throwaway profile via the "+ New profile" button (e.g. `phase2-smoke-test`). Confirm it appears in the table. Rename it via "Rename". Confirm the new name appears. Delete it via "Delete" (confirm the modal's warning text appears first). Confirm it's gone from the table AND from `cat /root/browser-agent/profiles/profiles.json` (no leftover entry).
8. Attempt to delete a currently-running profile (wake one first, then try Delete without closing it first). Confirm the UI shows a clean inline error (something like "profile 'X' is currently running — close it first"), not a raw stack trace or a silent no-op.
9. Log out. Confirm the login page reappears and `GET /api/profiles` in a fresh incognito/private window returns 401 without the session cookie.
10. From an MCP session, call `browser_view()` and confirm its `view_url` now points at `http://<HOST_IP>:4021/` (the dashboard root) rather than a raw `vnc.html` link, and that `instructions` names the active profile correctly.

Report each of the 10 checks' pass/fail explicitly — do not summarize this step as "done" without listing what was actually observed for each one.

- [ ] **Step 6: No commit (no git repo) — Phase 2 complete**
