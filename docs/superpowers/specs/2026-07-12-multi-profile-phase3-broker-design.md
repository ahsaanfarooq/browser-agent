# Multi-profile isolation — Phase 3 (broker API + migration)

Status: approved (self-reviewed; user delegated approval authority for this design — see
conversation of 2026-07-12)
Depends on: Phase 1 (`2026-07-12-multi-profile-phase1-design.md`) and Phase 2
(`2026-07-12-multi-profile-phase2-dashboard-design.md`) — both implemented, tested, running.
Phase 3 adds to that code; it does not change Phase 1/2's existing contracts.

## Motivation

The original ask was narrow: qwen-bot hits Qwen's per-account quota/usage limits and needs to
rotate across several Qwen accounts instead of hammering one. That grew into a bigger, explicitly
approved scope during design: every bot on this box that drives a headful/headless Chrome profile
(qwen-bot, chatgpt-api, gsc-auto-indexer's `gsc_runner.py`, and the Content Hub WordPress plugin's
`gsc-login-manager` root script) has independently reimplemented "launch Xvfb, launch Chrome,
manage a profile dir, sometimes launch VNC" — four copies of the same plumbing, scattered profile
storage, and in content-hub's case a **root-privileged sudo script** just to let a human log into
a Google account through a browser.

Phase 1/2 already solved profile isolation and gave the box a single human-facing dashboard: one
place to create/view/wake/close/delete any Chrome profile, each with its own CDP port, display,
and VNC feed, gated behind a login. What's still missing, and what Phase 3 adds:

1. **A machine-facing way to borrow a profile.** Phase 2's `/api/*` routes are session-cookie
   auth'd for a human clicking buttons in a browser. A bot process (qwen-bot, chatgpt-api,
   gsc_runner.py) needs a non-interactive way to say "start Chrome for profile X if it isn't
   already running, give me its CDP port" — without logging in as a human.
2. **Visibility into who's using a profile right now.** The user's stated goal: view live, on the
   dashboard, which bot last claimed which profile — advisory, not a lock (nothing gets exclusive
   access; two consumers can drive the same profile's Chrome at once if that's ever useful).
3. **Tags, so bots can discover profiles by purpose** (e.g. "give me any profile tagged `qwen`")
   instead of every consumer hardcoding profile names.
4. **Room to grow.** `MAX_PROFILES` is capped at 10 today, deliberately reserved short of
   qwen-bot's hardcoded `:71` and GSC's `:50` displays — because at Phase 1 design time those bots
   still owned separate displays. Migrating them onto the shared registry frees that constraint,
   but the registry needs headroom for ~24 profiles now (3 existing + qwen accounts + chatgpt-api +
   19 GSC site/ext accounts) plus growth.
5. **One place profiles physically live**, instead of scattered across `qwen-bot/qwen-profile`
   (432MB), `chatgpt-api/chrome-profile` (133MB), and `/profiles/site_*`+`/profiles/ext_*` (5.5GB,
   19 dirs, already shared between gsc-auto-indexer and the content-hub plugin).

## Non-goals

- Re-deriving or changing any Phase 1/2 port/display math, idle-sweep logic, or dashboard auth —
  Phase 3 only adds a new route group and a new registry field.
- Hard locking / exclusive leases. Leases are informational only, matching the user's explicit
  "nothing should be limited" instruction from the original design conversation.
- Migrating instasdm. Explicitly scoped out by the user — its ~74-profile Instagram pool is
  DB-managed and programmatically rotated already; it stays on its own system.
- A generic remote-Playwright-action API. Every consumer keeps driving its own CDP connection with
  its own Playwright code (SSE capture, retries, humanize pacing, etc.) — the broker only starts
  Chrome and hands back a port, exactly like Phase 1/2's `wake` already does for the dashboard.
- Editing a profile's tags after creation via the API (set at creation only) — not requested,
  matches Phase 2's existing precedent of not exposing profile-field editing beyond name.

## 1. Registry: add `tags`

`profiles.py`:
- `add(name, proxy_url=None, tags=None)` — `tags` stored as a list of strings on the registry
  entry (`entry["tags"] = list(tags) if tags else []`). Existing profiles without the key read
  back as `[]` (dict `.get("tags", [])` wherever tags are read) — no migration needed for `main`/
  `ahsaanfarooqalam@`/`google2`.
- `list_profiles()` includes `"tags": e.get("tags", [])` in each profile's output dict, alongside
  the existing `index`/`dir`/ports/`proxy`/`exists`/`active` fields.

`admin_cli.py`:
- `create` gains `--tags` (comma-separated string, e.g. `--tags qwen,quota-pool`), split on `,`
  and stripped, passed through to `profiles.add()`.

`dashboard/server/routes/profiles.js`:
- `POST /api/profiles` reads `req.body.tags` (array or comma-separated string — accept both,
  normalize to comma-separated for the CLI arg) and passes `--tags` through if present.

`MAX_PROFILES`: raised from `10` to `40` in `profiles.py`. Comfortably fits the current known
count (3 existing + qwen accounts + chatgpt-api + 19 GSC + headroom) with room for the qwen quota
pool to grow. Displays become `:60`–`:99`, VNC ports `5970`–`6360`, ws ports `6970`–`7360`,
ws-public `6971`–`7361` — all of this is internal-only or proxied through the dashboard's already-
established port 4021 (Phase 2 §"Why a proxying server"), so raising the range needs no firewall
change. The only real collision risk is transient: qwen-bot (`:71`) and chatgpt-api (`:70`)
currently hardcode those exact displays for their own Xvfb. Sequencing avoids any actual conflict
— profiles are seeded into the registry (§4) before qwen-bot/chatgpt-api are migrated (§5/§6), and
migration deletes their hardcoded Xvfb-launch code in the same change that starts using the
registry, so there is never a moment where two processes both own display `:70` or `:71`.

## 2. Broker API (new)

New file `dashboard/server/routes/broker.js`, new file `dashboard/server/leases.js`. Mounted in
`index.js` as `app.use("/broker/profiles", requireBrokerAuth, require("./routes/broker.js"))` —
**separate middleware from `requireAuth`**, since bots are non-interactive processes with no
session cookie.

### 2.1 Auth

`BROKER_TOKEN` env var. Unlike `DASHBOARD_PASSWORD` (which halts startup if unset — Phase 2 §2),
an unset `BROKER_TOKEN` must **not** stop the dashboard from starting, since the human-facing UI
is useful on its own before any bot integration exists. Instead:

```js
function requireBrokerAuth(req, res, next) {
  if (!BROKER_TOKEN) {
    res.status(503).json({ error: "broker API disabled — BROKER_TOKEN not configured" });
    return;
  }
  const given = req.get("authorization") || "";
  const expected = `Bearer ${BROKER_TOKEN}`;
  const a = Buffer.from(given), b = Buffer.from(expected);
  if (a.length !== b.length || !crypto.timingSafeEqual(a, b)) {
    res.status(401).json({ error: "invalid broker token" });
    return;
  }
  next();
}
```

This mirrors the box's existing bearer-token pattern (qwen-bot's own WhatsApp-alert endpoint uses
`Authorization: Bearer <WA_TOKEN>`) rather than inventing a new auth style.

### 2.2 Lease tracking (`leases.js`)

Plain in-memory `Map<profileName, {requestedBy, at}>` — no persistence, resets on dashboard
restart. This is intentional: leases are advisory ("who last asked for this profile"), never
enforced, matching Phase 1's existing precedent for "last active" being advisory-only (Phase 1
§Non-goals: "Hard locking... Phase 2's dashboard will surface 'last active' info as an advisory
signal").

```js
const leases = new Map();
function record(name, requestedBy) { leases.set(name, { requestedBy, at: Date.now() }); }
function clear(name, requestedBy) {
  const l = leases.get(name);
  if (l && l.requestedBy === requestedBy) leases.delete(name);
}
function get(name) { return leases.get(name) || null; }
module.exports = { record, clear, get };
```

`clear()` only removes the lease if `requestedBy` matches who set it — a release call from the
wrong caller is a no-op, not an error (advisory, not authoritative; nothing should be limited).

### 2.3 Routes

| Route | Behavior |
|---|---|
| `POST /broker/profiles/:name/ensure` body `{requestedBy}` | Calls `adminCli.runAdminCli(["wake", name])` (the exact same reviewed path Phase 2's `POST /api/profiles/:name/wake` already uses — no new Python code). On success, `leases.record(name, requestedBy)`, then reads the profile's `cdp_port` from `adminCli.runAdminCli(["list"])` and responds `{ok: true, cdp_port, host: "127.0.0.1"}`. `requestedBy` is required (400 if missing) — it's the whole point of the call for visibility. |
| `POST /broker/profiles/:name/release` body `{requestedBy}` | `leases.clear(name, requestedBy)`; always responds `{ok: true}` (release is best-effort, never fails — a bot that crashes without releasing just leaves a stale lease, which is fine, it's informational). |
| `GET /broker/profiles?tag=X` | Calls `list`, filters by `tags.includes(X)` if `tag` is given, merges in `leases.get(name)` as a `lease` field per profile. Returns name/tags/running/lease — no proxy/dir/index (those are dashboard-internal details a bot doesn't need). |

`cdp_port` is only useful to a consumer running on the same box (all current and planned consumers
are — qwen-bot, chatgpt-api, gsc_runner.py, content-hub-mcp all run on this VPS). `host` is always
`"127.0.0.1"` today, matching `config.CDP_URL`'s existing binding (Phase 1/`browser.py` binds CDP
to loopback only); returned explicitly rather than hardcoded in each consumer so a future
non-loopback setup is a broker-side change, not an N-consumer change.

### 2.4 Dashboard UI (small addition, not a redesign)

`ProfileList.jsx` gains two columns: **Tags** (chips) and **Claimed by** (from the same `list`
response once the server merges lease info into `GET /api/profiles` the same way `/broker/profiles`
does — `routes/profiles.js`'s `GET /` handler adds `leases.get(name)` per entry). `CreateProfileForm.jsx`
gains an optional tags text input (comma-separated), passed through to `POST /api/profiles`.

## 3. Consumer integration pattern (shared by §5, §6, §7)

Every migrated consumer follows the same three-step swap, replacing however it previously launched
Chrome:

```js
const r = await fetch(`${BROKER_URL}/broker/profiles/${PROFILE_NAME}/ensure`, {
  method: "POST",
  headers: { "Content-Type": "application/json", "Authorization": `Bearer ${BROKER_TOKEN}` },
  body: JSON.stringify({ requestedBy: "qwen-bot" }),
});
const { cdp_port, host } = await r.json();
const browser = await chromium.connectOverCDP(`http://${host}:${cdp_port}`);
```

Everything downstream of `browser` (creating a page, navigating, the SSE-capture logic, retry/
humanize pacing, screenshot-on-failure, WhatsApp alerts) is **untouched** — this only replaces
however the consumer used to acquire a `browser`/`context` handle. `BROKER_URL` defaults to
`http://127.0.0.1:4021` (the dashboard's existing port); `BROKER_TOKEN` is a new required env var
for each migrated consumer's own `.env`/pm2 config, matching the token minted for the dashboard.

## 4. Seeding existing profiles

One-time migration, run once, by hand, in this order (each step is independently verifiable
before moving to the next — if content-hub's step fails, qwen-bot/chatgpt-api are unaffected):

1. **qwen-bot**: `admin_cli.py create qwen-1 --tags qwen`, then copy (not move, until verified)
   `qwen-bot/qwen-profile/*` into the new profile's dir (`profiles/qwen-1/`). Verify with
   `admin_cli.py wake qwen-1` + a manual check via the dashboard's live view that it's still
   logged into Qwen (no re-auth needed) before deleting the old `qwen-profile/` dir.
2. **chatgpt-api**: same pattern — `create chatgpt-1 --tags chatgpt`, copy
   `chatgpt-api/chrome-profile/*`, verify login survived, then remove the old dir.
3. **GSC**: for each of the 19 existing dirs under `/profiles/` (`site_1`, `site_6`, ..., `ext_1`
   ... `ext_4`, `lab_test`), `create gsc-<original-name> --tags gsc` and copy the directory
   contents in. Domain names aren't recoverable from the directory names alone (`site_11` doesn't
   self-identify as which of the 14 pun/dream sites it is) — tag with `gsc` only at seed time;
   content-hub's existing DB row per site (which already maps `ext_site_id` → whatever profile
   dir it used) is the source of truth for the name mapping, carried forward unchanged in §7.
4. Registry now shows ~24 profiles total. Confirm via dashboard UI (`GET /api/profiles`) before
   touching any consumer's code.

No step re-does a Google/Qwen login — every account already authenticated stays authenticated;
this only relocates and registers the on-disk profile directories.

## 5. qwen-bot migration + quota-avoidance rotation

`qwen-bot/index.js` currently owns: its own `ensureXvfb()`, its own gost-relay proxy resolution,
its own `chromium.launchPersistentContext(USER_DATA_DIR, {...})` in `init()`. All of that is
deleted. `init()` becomes:

```js
async function init() {
  if (isInitializing) { while (isInitializing) await sleep(200); return; }
  isInitializing = true;
  try {
    const profileName = currentQwenProfile();               // rotation, below
    const r = await fetch(`${BROKER_URL}/broker/profiles/${profileName}/ensure`, {
      method: "POST",
      headers: { "Content-Type": "application/json", "Authorization": `Bearer ${BROKER_TOKEN}` },
      body: JSON.stringify({ requestedBy: "qwen-bot" }),
    });
    if (!r.ok) throw new Error(`broker ensure failed: ${r.status} ${await r.text()}`);
    const { cdp_port, host } = await r.json();
    if (context) { try { await context.close(); } catch {} }   // connectOverCDP handle, not the Chrome process
    const browser = await chromium.connectOverCDP(`http://${host}:${cdp_port}`);
    context = browser.contexts()[0] || await browser.newContext();
    page = context.pages()[0] || await context.newPage();
    page.on('crash', () => { console.error('[qwen-bot] page crashed'); page = null; });
    await page.goto(QWEN_URL, { waitUntil: 'load', timeout: NAV_TIMEOUT });
    await page.waitForSelector(COMPOSER_SEL, { timeout: 25000 });
    await dismissCookieBanner();
    authOk = await page.evaluate(() => {
      const t = document.body.innerText || '';
      return !(/\bLog in\b/.test(t) && /\bSign up\b/.test(t));
    });
    lastError = null;
    console.log(`[qwen-bot] Browser ready (auth=${authOk}, profile=${profileName})`);
  } finally {
    isInitializing = false;
  }
}
```

Notes on what's preserved: `await context.close()` before reconnecting is now closing the
*Playwright connection object*, not the underlying Chrome process (the broker/dashboard owns that
lifecycle now) — this matches `connect_over_cdp`'s documented behavior (closing a CDP-connected
`Browser` handle disconnects, it does not kill the remote Chrome). `enterPrompt()`/`clickSend()`'s
composer-verify-and-retry fix (shipped 2026-07-12, this same day) and `dismissCookieBanner()` are
untouched — they operate on `page`, which still behaves identically.

`UPSTREAM_PROXY`/`resolveChromeProxy()`/`RELAY_PORT`/`GOST_BIN`/`ensureXvfb()`/`DISPLAY`/`SCREEN`
constants are deleted — the broker's underlying Chrome launch (Phase 1's `browser.py`/`config.py`)
already owns proxy resolution per-profile (`profiles.json`'s existing `proxy` field, set at
`admin_cli.py create --proxy` time — the same UK residential SOCKS5 gets set on `qwen-1` at seed
time in §4).

### Rotation

```js
const QWEN_TAG = "qwen";
const ROTATE_EVERY = Number(process.env.QWEN_ROTATE_EVERY || 5);
let qwenPool = [];       // profile names tagged "qwen", refreshed periodically
let qwenPoolAt = 0;
let poolIndex = 0;
let callsOnCurrent = 0;

async function refreshQwenPool() {
  if (Date.now() - qwenPoolAt < 5 * 60 * 1000 && qwenPool.length) return;  // cache 5 min
  const r = await fetch(`${BROKER_URL}/broker/profiles?tag=${QWEN_TAG}`, {
    headers: { "Authorization": `Bearer ${BROKER_TOKEN}` },
  });
  const list = await r.json();
  qwenPool = Object.keys(list).length ? Object.keys(list) : ["qwen-1"];  // never empty
  qwenPoolAt = Date.now();
}

async function currentQwenProfile() {
  await refreshQwenPool();
  return qwenPool[poolIndex % qwenPool.length];
}
```

`processQueue()`'s existing success path (`runResilient`'s `attempt()`, after `genCount++`) calls
`callsOnCurrent++`; when `callsOnCurrent >= ROTATE_EVERY`, reset it to `0`, `poolIndex++`, and set
`context = null` (forcing the next request's `ensureReady()` → `init()` to acquire the next pool
profile). This is a **count-based rotation on successful generations**, not a timer — matches "switch
profiles after 5 calls" from the original ask, with the count configurable via
`QWEN_ROTATE_EVERY` since the right number depends on Qwen's actual (undocumented) quota window,
which will need real-world tuning after this ships.

Discovering the pool by tag (rather than a hardcoded list of names) means growing the quota pool
later is purely a dashboard action — `admin_cli.py create qwen-2 --tags qwen`, log in once via the
dashboard's live view, done. qwen-bot picks it up on its next 5-minute pool refresh with zero code
changes.

## 6. chatgpt-api migration

Identical pattern to §5's `init()` swap, single profile (`chatgpt-1`, `requestedBy: "chatgpt-api"`),
no rotation logic (not requested for chatgpt-api; add later the same way if a quota problem shows
up there too — the pool-discovery pattern in §5 already generalizes to N profiles under any tag).
Its own duplicated Xvfb/gost-relay code (confirmed near-identical to qwen-bot's, byte-for-byte in
places, per the research earlier in this design conversation) is deleted the same way.

## 7. GSC runner + content-hub plugin migration

**`gsc_runner.py`**: replace `start_xvfb_chrome()` (its own Xvfb+Chrome+CDP+VNC launch, one of the
four duplicated implementations this phase eliminates) with a call to
`POST /broker/profiles/gsc-<name>/ensure` (`requestedBy: "gsc-runner"`) and
`chromium.connect_over_cdp(...)` (Python Playwright, same method, different binding) using the
returned `cdp_port`. `gsc_runner.py`'s own semaphore-based concurrency (already reviewed as
working, per the research phase of this design) is unchanged — it now calls `ensure()` once per
account inside its existing concurrent-task loop instead of launching Chrome itself; each account
maps to a distinct profile name (from §4's seeding), so distinct CDP ports, no contention.

**Content Hub plugin** (`systems.shipworkflow.com`'s `wp-content/plugins/content-hub`):
- `/usr/local/bin/gsc-login-manager` (root-privileged bash, its own Xvfb+Chrome+x11vnc+websockify
  stack) is **deleted**. `/etc/sudoers.d/content-hub-gsc-login` (the passwordless-sudo rule that
  let PHP invoke it) is **deleted**. This is a real security simplification, not just less
  duplicate code — the plugin no longer needs root access to do anything Chrome-related.
- The plugin's existing per-site "start GSC login" UI action is replaced with a plain `<select>`
  of profile names tagged `gsc` (fetched via `GET /broker/profiles?tag=gsc`, called from the
  plugin's PHP backend using its existing outbound-HTTP pattern — same shape as its other MCP
  calls, just a new target URL + the broker bearer token stored as a WP option instead of a
  secret file). The selected profile name is stored against the site's existing DB row (the same
  column that used to hold a `site_id`/`profile_dir` pointer, per the research earlier in this
  design conversation — `ext_indexation.php`'s existing schema, unchanged shape, just a different
  value going into it).
- **Logging into a fresh Google account, or viewing a GSC session live, now happens entirely on
  the browser-agent dashboard** (`http://<box>:4021`), not on the WordPress site — per explicit
  user direction ("the same thing can be achieved at the dashboard... What I'd need on the
  content-hub plugin is to select what profile to use for this site"). The plugin's job shrinks to
  a dropdown + a DB column; it never launches, views, or logs into Chrome again.

## 8. Testing

Node (standalone, mirroring Phase 2's existing test style — mock `child_process.execFile`, no
live Chrome):
- `test/test_leases.js` — record/get/clear round-trip; clear with a mismatched `requestedBy` is a
  no-op (lease survives).
- `test/test_broker.js` — `requireBrokerAuth`: missing token → 503; wrong token → 401 (constant-
  time compare, mismatched-length case doesn't throw); correct token → passes through. `ensure`
  happy path (mocked `runAdminCli` for both `wake` and `list`) records a lease and returns
  `{cdp_port, host}`. `release` clears a matching lease, no-ops on a mismatched one, never errors.
  `GET /broker/profiles?tag=X` filters correctly and merges lease info.
- `test/test_profiles_tags.py` (Python, mirroring Phase 1's `test_profiles_ports.py` style) —
  `add(name, tags=[...])` round-trips through `list_profiles()`; a profile created without `tags`
  reads back as `[]`; `MAX_PROFILES=40` still raises `ValueError` past the new bound.

Consumer migrations (qwen-bot, chatgpt-api, gsc_runner.py): no new automated tests beyond what
each already has (qwen-bot's `tests/test_sse.mjs` is untouched — the SSE parser this phase never
touches). Verification is manual/live, same standard already applied earlier this same day when
qwen-bot's composer-race fix was verified end-to-end: real `/chat` and `/generate` calls against
the running service after migration, confirming `auth_ok: true` and a successful generation before
considering each consumer's migration done.

## 9. Rollout order (informs the implementation plan, not a design decision)

1. §1 (tags) + §2 (broker API) — additive, zero risk to any running consumer.
2. §4 (seed profiles) — registers metadata + copies directories; does not touch any running pm2
   process or delete anything until each copy is individually verified.
3. §5 (qwen-bot) — the original, most concrete ask; also the one with the most recent context
   (today's composer-race fix) fresh for regression-checking.
4. §6 (chatgpt-api) — same pattern, lower risk once §5 is proven.
5. §7 (GSC + content-hub) — largest surface (2188-line `gsc_runner.py`, a WordPress plugin, a
   sudoers removal on a production web box) — done last, after the pattern is proven twice over.
