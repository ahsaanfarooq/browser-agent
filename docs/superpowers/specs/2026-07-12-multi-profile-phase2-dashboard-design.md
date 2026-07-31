# Multi-profile isolation — Phase 2 (Node.js dashboard)

Status: approved for planning
Depends on: Phase 1 (`docs/superpowers/specs/2026-07-12-multi-profile-phase1-design.md`) — `profiles.derived_ports()`/`list_profiles()`/`rename()`/`delete()`, `browser.profile_is_running()`/`kill_profile()`, `admin_cli.py`'s `list`/`create`/`rename`/`delete`/`wake`/`close` subcommands. All of these are implemented, tested, and reviewed.
Supersedes: `viewer/server.js` (2026-07-11) — the single-profile, unauthenticated reverse-proxy this dashboard replaces entirely.

## Motivation

Phase 1 made Chrome profiles fully isolated (own display, own VNC ports, own idle lifecycle) so multiple Claude Code sessions can each drive a different profile at once, and gave Phase 1's `admin_cli.py` a lifecycle seam (list/create/rename/delete/wake/close) for something else to call into. The user wants that "something else" to be a single, professional-looking web dashboard they run themselves — no separate terminal, no manually invoking `admin_cli.py` by hand — where they can see every profile's status, switch which one they're watching, and create/rename/delete profiles. Because rename/delete/wake/close are real destructive actions on real logged-in accounts, and the live view grants full mouse/keyboard control of whatever's logged in, the dashboard requires a login.

**Why a proxying server, not a static links page:** Phase 1's port formula (`profiles.py`: `VNC_PORT_BASE=5970`/`WS_PORT_BASE=6970`, `PORT_STRIDE=10`, one increment per profile index) means only profile index 0 (`main`, `ws_port` 6970) falls inside firewalld's currently-open `6961-6970/tcp` range (confirmed via `firewall-cmd --list-all`, 2026-07-11). Profile index 1 (`ahsaanfarooqalam@`, `ws_port` 6980) and index 2 (`google2`, `ws_port` 6990) are **not** independently reachable from outside this box, and neither will any future profile be. The dashboard, listening on the one already-open port this project already claimed (4021 — see `config.VIEWER_PORT`), is therefore the *only* way to view a non-`main` profile externally. This is the load-bearing reason Phase 2 exists as a proxying server, not an optional nicety.

## 1. Stack and layout

New top-level directory `dashboard/`, mirroring the existing `/root/nodepanel/` layout on this box (an already-running admin panel using the same pattern):

```
dashboard/
  server/
    package.json       (express, express-session)
    index.js            - app setup, session, static serving, mounts routes
    adminCli.js         - execFile wrapper around admin_cli.py
    viewProxy.js        - per-profile reverse proxy (HTTP + WebSocket upgrade)
    routes/
      auth.js            - POST /api/login, POST /api/logout, GET /api/session
      profiles.js         - GET/POST /api/profiles, PATCH/DELETE /api/profiles/:name,
                            POST /api/profiles/:name/wake, POST /api/profiles/:name/close
  client/
    package.json       (react, react-dom, react-scripts — create-react-app, matches
                        /root/nodepanel/client's dependency set exactly)
    src/
      App.jsx            - top-level: fetch /api/session, render Login or Dashboard
      Login.jsx
      ProfileList.jsx     - table: name, running/idle status, index, actions
      CreateProfileForm.jsx
      ViewerPane.jsx       - iframe pointed at /view/:name/vnc.html
    build/              - `npm run build` output, served as static files by server/index.js
```

`dashboard/server/index.js` listens on `config.VIEWER_PORT` (4021) — the same port `viewer/server.js` uses today. The pm2 process `browser-agent-viewer` is stopped and deleted; a new pm2 process `browser-agent-dashboard` (cwd `dashboard/server`, `node index.js`) takes over the port. `viewer/server.js` itself is deleted (fully superseded — nothing else references it; confirmed via `grep -rn "viewer/server" /root/browser-agent` only matching itself and stale doc comments in `config.py`/`server.py`, which get updated per section 5 below).

Serving: production is a single process — `index.js` calls `express.static("../client/build")` and a catch-all `app.get("*", ...)` returning `client/build/index.html` for any non-`/api`/non-`/view` path, so the React router (client-side "Login vs Dashboard" state, not a multi-route router) always gets its entry point regardless of URL. Development only: `client/package.json` sets `"proxy": "http://127.0.0.1:4021"` (matching nodepanel/client's identical pattern) so `npm start`'s dev server forwards `/api`/`/view` calls to the real Express process instead of needing CORS handling — this proxy field has no effect on the production build.

## 2. Auth

`express-session`, in-memory `MemoryStore` (default — single admin user, no need for a persistent session store). Session secret: `process.env.SESSION_SECRET || crypto.randomBytes(32).toString("hex")` generated once at process start (restarting the dashboard logs everyone out — acceptable for a single-admin tool; nodepanel's own session secret is a hardcoded string, but a random one avoids replicating that weaker pattern).

`POST /api/login` — body `{password}`. Compare against `process.env.DASHBOARD_PASSWORD` using `crypto.timingSafeEqual` on fixed-length buffers (guard the length-mismatch case first, since `timingSafeEqual` throws on unequal-length buffers rather than returning false). On match, `req.session.authenticated = true`. `DASHBOARD_PASSWORD` is required at startup — if unset, the server logs an error and refuses to start (never run an admin dashboard with no password configured).

Middleware: every route under `/api/*` except `/api/login`, and every route under `/view/*`, requires `req.session.authenticated`; unauthenticated requests get `401 {"error": "not authenticated"}`. The React client's fetch wrapper treats any `401` as "show the login screen," matching the existing session-expiry UX pattern in `client/src/App.jsx`.

## 3. Backend never reimplements profile logic

`dashboard/server/adminCli.js` is the only place that shells out to Python:

```js
const { execFile } = require("child_process");
const PYTHON = "/root/browser-agent/venv/bin/python3";
const ADMIN_CLI = "/root/browser-agent/admin_cli.py";

function runAdminCli(args) {
  return new Promise((resolve, reject) => {
    execFile(PYTHON, [ADMIN_CLI, ...args], { cwd: "/root/browser-agent" }, (err, stdout, stderr) => {
      if (err) {
        reject(new Error(stderr.trim() || err.message));
        return;
      }
      try {
        resolve(JSON.parse(stdout));
      } catch (parseErr) {
        reject(new Error(`admin_cli.py produced invalid JSON: ${stdout}`));
      }
    });
  });
}

module.exports = { runAdminCli };
```

Every mutating/reading route calls `runAdminCli([...])` and maps the result straight to JSON (or the caught error to an HTTP error status — section 6). This reuses every safety property Phase 1's review already verified (e.g. `close`/`list` never call `profiles.activate()`, `delete` refuses on a running profile, `wake` now seeds the profile's activity file) instead of re-deriving and re-testing them in JavaScript. `dashboard/server/routes/profiles.js` is a thin mapping:

| Route | admin_cli.py invocation |
|---|---|
| `GET /api/profiles` | `list` |
| `POST /api/profiles` `{name, proxy?}` | `create NAME [--proxy PROXY]` |
| `PATCH /api/profiles/:name` `{newName}` | `rename NAME NEWNAME` |
| `DELETE /api/profiles/:name` | `delete NAME --yes` |
| `POST /api/profiles/:name/wake` | `wake NAME` |
| `POST /api/profiles/:name/close` | `close NAME` |

`DELETE` always passes `--yes` from the server side — the confirmation step lives in the React UI (a confirm dialog before the request fires), not as a second round-trip; `admin_cli.py`'s own running-profile refusal is the actual safety backstop regardless of `--yes`.

## 4. View proxy (the core mechanism)

`dashboard/server/viewProxy.js` handles `GET /view/:name/*` and the WebSocket upgrade for the same path prefix. On each request:

1. Call `runAdminCli(["list"])`, look up `:name`, read its `ws_port` (Phase 1's `derived_ports()` output — looked up fresh every request, not cached, since a profile could in principle be renamed/recreated between requests).
2. If the profile doesn't exist in the list: `404`.
3. If `browser.profile_is_running` (surfaced as `list`'s `running` field) is `false`: respond with a friendly JSON `409 {"error": "profile not running — wake it first"}` for the initial HTML/JS asset requests; for the WebSocket upgrade itself, refuse the upgrade rather than opening a socket that will immediately fail.
4. Otherwise, proxy exactly as `viewer/server.js` already does today — HTTP requests via `http.request` to `127.0.0.1:{ws_port}`, WebSocket upgrades via a raw `net.connect` to `127.0.0.1:{ws_port}` replaying the HTTP Upgrade handshake. This is a direct parameterization of the existing, working code — not a rewrite of the proxying technique, only of which port it targets.

`ViewerPane.jsx` renders `<iframe src={`/view/${name}/vnc.html?autoconnect=1&resize=scale&view_only=false&reconnect=true`} />` when "View" is clicked for a profile.

## 5. Touching existing MCP tool output (not a signature change)

`server.py`'s `browser_view` and `browser_login_view` currently build a raw `vnc.html` URL on `config.VIEWER_PORT` (added 2026-07-11, before this dashboard existed). Once port 4021 belongs to a login-gated dashboard instead of a bare noVNC proxy, that raw URL no longer works standalone — it 404s or serves the dashboard's login page instead of connecting to VNC directly.

Both tools' returned dict keeps the exact same keys (no signature change, no new parameters) — only the *values* change:
- `view_url` becomes the dashboard root, `http://{config.HOST_IP}:{config.VIEWER_PORT}/` (was previously a `vnc.html?...` deep link).
- `instructions` gains a line naming the active profile (`config.ACTIVE_PROFILE`) so the human knows which row to click "View" on after logging in, since the dashboard shows every profile, not just the one this MCP session happens to be driving.

`config.py`'s comment block above `VIEWER_PORT` (currently describing `viewer/server.js`) gets updated to describe the dashboard instead, and the module docstring / any stale reference to `viewer/server.js` elsewhere in `server.py`/`config.py` is corrected in the same pass (a `grep -rn "viewer/server" /root/browser-agent/*.py` sweep before considering this task done).

## 6. Error handling

| Failure | Response |
|---|---|
| `admin_cli.py` exits nonzero (e.g. delete-while-running, rename to an existing name, unknown profile) | `adminCli.js` rejects with the CLI's stderr text; the route handler returns `409 {"error": "<stderr message>"}`. React shows it as an inline error near the action that triggered it — never a raw stack trace. |
| `admin_cli.py wake` — slow (cold Chrome start, several seconds) | The route awaits it fully before responding (no fire-and-forget); the client shows a spinner/disabled button state while the request is in flight. No artificial timeout shorter than `admin_cli.py`'s own — if Chrome genuinely hangs, that's a real problem to surface, not paper over. |
| `viewProxy` — profile not running | `409` with a clear message (section 4.3), not a raw connection-refused or 502. |
| Any `/api/*` or `/view/*` request without a valid session | `401`; client redirects to the login screen. |
| `DASHBOARD_PASSWORD` unset at startup | Process refuses to start, logs a clear error. |

## 7. Testing

Server-side (Node, standalone — no live Chrome, no real `admin_cli.py` subprocess):
- `adminCli.js`: mock `child_process.execFile` to prove (a) valid JSON stdout resolves correctly, (b) nonzero exit + stderr rejects with that stderr text, (c) invalid JSON stdout rejects with a clear parse-error message rather than throwing unhandled.
- `viewProxy.js`: stand up a local dummy TCP server in the test in place of a real `ws_port`, prove HTTP bytes proxy through correctly; prove the "not running" 409 fires when nothing is listening on the target port; prove the "unknown profile" 404 fires for a name absent from a mocked `list` response.
- `routes/auth.js`: prove the login/logout/session-check cycle sets/clears `req.session.authenticated` correctly, and that `timingSafeEqual`'s length-mismatch case is handled (a password of a different length than `DASHBOARD_PASSWORD` must not throw, must just fail auth).

Client: no automated test suite for the React UI itself — this is an internal, single-admin tool, and the components are thin wrappers over the already-tested backend API (YAGNI). Verify manually in a browser once built (login flow, profile list rendering, create/rename/delete/wake/close round-trips against a real `admin_cli.py`, and viewing a real profile's live VNC feed end-to-end) before considering the phase done.

No changes to Phase 1's Python test suite are needed — Phase 2 only adds a consumer of `admin_cli.py`, it doesn't change that CLI's contract.

## Non-goals (explicitly out of scope for Phase 2)

- Multi-user accounts / per-user permissions — single shared password, single implicit admin.
- HTTPS/TLS termination at the dashboard — matches this box's existing pattern (litespeed/nginx terminate TLS for other services; if this dashboard ever needs it, that's a reverse-proxy config change at the OS level, not an application change).
- Real-time push updates (e.g. WebSocket-driven live profile-status updates) — `GET /api/profiles` polling every few seconds is sufficient for a handful of profiles and avoids a second WebSocket concern layered on top of the VNC one.
- Any change to `admin_cli.py`, `profiles.py`, `browser.py`, or `server.py`'s idle-sweep logic — Phase 1 is complete and untouched by this phase except the narrow `browser_view`/`browser_login_view` output-text change in section 5.
- Editing a profile's proxy URL after creation, or any other profile field beyond name — not requested; `admin_cli.py` doesn't expose it either.
