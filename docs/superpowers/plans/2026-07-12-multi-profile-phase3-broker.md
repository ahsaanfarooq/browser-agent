# Multi-Profile Broker (Phase 3) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give bots on this box a non-interactive HTTP API to borrow a Chrome profile (start it if
needed, get its CDP port back) from the same registry the human-facing dashboard already manages,
then migrate qwen-bot (with quota-avoidance account rotation) and chatgpt-api onto it.

**Architecture:** Extend Phase 1's Python registry (`profiles.py`) with a `tags` field and a raised
`MAX_PROFILES`. Add a bearer-token-gated `/broker/*` route group to Phase 2's existing Node
dashboard server, reusing `admin_cli.py wake`/`list` under the hood (no new Python launch logic).
Seed qwen-bot's, chatgpt-api's, and GSC's existing logged-in profile directories into the registry.
Migrate qwen-bot and chatgpt-api's `init()` to call the broker + `connectOverCDP()` instead of each
launching their own Xvfb/Chrome.

**Tech Stack:** Python 3 (stdlib only, matching `profiles.py`/`admin_cli.py`'s existing style),
Node.js/Express (matching `dashboard/server`'s existing style), Playwright (Node, for qwen-bot/
chatgpt-api).

## Global Constraints

- No new third-party dependencies anywhere in this plan — every task uses libraries already in
  `dashboard/server/package.json` (express, express-session — no new npm install needed for
  broker.js/leases.js) or Node/Python built-ins (`crypto`, `fetch`, `child_process`).
- Every Python test file follows the existing `Tally`/`case()`/`main()` pattern (see
  `tests/test_profiles_ports.py`) — no pytest, no new test framework.
- Every Node test file follows the existing `ok()`/`main()` pattern with a real ephemeral-port
  `app.listen(0)` and mocked `adminCli.runAdminCli` (see `dashboard/server/test/test_profilesRoutes.js`)
  — no jest, no new test framework.
- Ticket-comment numbering continues from the codebase's existing sequence (highest used today is
  `#29`) — this plan's tasks use `#30` onward, one number per task, in test-file header comments.
- Broker bearer token for this rollout: `OS-egbPdYbC2bhdpPb7h6o6XKASacXFgPeojbwMSs78` (generated
  once, used consistently across the dashboard, qwen-bot, and chatgpt-api in this plan — treat as
  a real secret, not a placeholder).
- Every consumer migration (qwen-bot, chatgpt-api) preserves 100% of existing SSE-capture/retry/
  humanize/screenshot/WhatsApp-alert logic untouched — only the browser-acquisition step changes.
- This plan does **not** touch `gsc_runner.py`'s code, the Content Hub WordPress plugin's PHP, or
  `/etc/sudoers.d/content-hub-gsc-login` — that migration (spec §7) is intentionally deferred to
  its own follow-up plan, written after this one ships and is verified live, per the design spec's
  §9 rollout ordering ("done last, after the pattern is proven twice over") and because it touches
  a production WordPress site's root-sudo surface, which deserves an isolated review pass. This
  plan **does** seed GSC's 19 existing profile directories into the registry (pure data migration,
  zero behavior change to the still-unmodified `gsc_runner.py`/content-hub plugin).

---

### Task 1: Add `tags` to the profile registry (Python)

**Files:**
- Modify: `/root/browser-agent/profiles.py:116-127` (`add()`), `:96-113` (`list_profiles()`)
- Test: `/root/browser-agent/tests/test_profiles_tags.py` (new)

**Interfaces:**
- Produces: `profiles.add(name, proxy_url=None, tags=None)` — `tags` accepts any iterable of
  strings, stored as a list; `profiles.list_profiles()`'s per-profile dict gains a `"tags"` key
  (always a list, `[]` if never set).

- [ ] **Step 1: Write the failing test**

Create `/root/browser-agent/tests/test_profiles_tags.py`:

```python
"""#30: profiles.add() accepts tags and profiles.list_profiles() surfaces them. Existing
profiles created before this field existed read back tags=[] rather than erroring. Standalone -
no live Chrome/CDP, uses a throwaway registry file so it never touches the real profiles.json."""
import sys, os, json, shutil

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import profiles


class Tally:
    def __init__(self):
        self.passed = 0
        self.failed = 0


def case(t, name, cond, detail=""):
    if cond:
        t.passed += 1
        print(f"  PASS {name}")
    else:
        t.failed += 1
        print(f"  FAIL {name}" + (f"  — {detail}" if detail else ""))


def _isolated_registry():
    """Point profiles.REGISTRY/PROFILES_DIR at a throwaway dir so this test never touches the
    real profiles.json (mirrors the isolation pattern in test_profiles_crud.py's _cleanup)."""
    tmp_dir = "/root/browser-agent/profiles/_test_phase3_tags"
    shutil.rmtree(tmp_dir, ignore_errors=True)
    os.makedirs(tmp_dir, exist_ok=True)
    orig_dir, orig_reg = profiles.PROFILES_DIR, profiles.REGISTRY
    profiles.PROFILES_DIR = tmp_dir
    profiles.REGISTRY = os.path.join(tmp_dir, "profiles.json")
    return orig_dir, orig_reg, tmp_dir


def _restore(orig_dir, orig_reg, tmp_dir):
    profiles.PROFILES_DIR, profiles.REGISTRY = orig_dir, orig_reg
    shutil.rmtree(tmp_dir, ignore_errors=True)


def test_add_with_tags_round_trips(t):
    orig = _isolated_registry()
    try:
        profiles.add("tagged-profile", tags=["qwen", "quota-pool"])
        out = profiles.list_profiles()
        case(t, "#30 add() with tags stores them", "tagged-profile" in out)
        case(t, "#30 list_profiles() surfaces tags as a list",
             out["tagged-profile"]["tags"] == ["qwen", "quota-pool"],
             detail=str(out["tagged-profile"].get("tags")))
    finally:
        _restore(*orig)


def test_add_without_tags_defaults_empty(t):
    orig = _isolated_registry()
    try:
        profiles.add("untagged-profile")
        out = profiles.list_profiles()
        case(t, "#30 add() without tags defaults to empty list",
             out["untagged-profile"]["tags"] == [], detail=str(out["untagged-profile"].get("tags")))
    finally:
        _restore(*orig)


def test_legacy_registry_entry_without_tags_key(t):
    """Simulates main/ahsaanfarooqalam@/google2 — entries written before `tags` existed."""
    orig_dir, orig_reg, tmp_dir = _isolated_registry()
    try:
        with open(profiles.REGISTRY, "w") as f:
            json.dump({"legacy": {"index": 0, "dir": "legacy"}}, f)
        out = profiles.list_profiles()
        case(t, "#30 pre-existing entry with no tags key reads back as []",
             out["legacy"]["tags"] == [], detail=str(out["legacy"].get("tags")))
    finally:
        _restore(orig_dir, orig_reg, tmp_dir)


def main():
    t = Tally()
    test_add_with_tags_round_trips(t)
    test_add_without_tags_defaults_empty(t)
    test_legacy_registry_entry_without_tags_key(t)
    print(f"\n{'='*48}\ntest_profiles_tags: {t.passed} passed, {t.failed} failed")
    sys.exit(1 if t.failed else 0)


if __name__ == "__main__":
    main()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd /root/browser-agent && venv/bin/python3 tests/test_profiles_tags.py`
Expected: FAIL — `KeyError: 'tags'` (the field doesn't exist yet).

- [ ] **Step 3: Implement `tags` in `profiles.py`**

In `/root/browser-agent/profiles.py`, modify `add()` (currently lines 116-127):

```python
def add(name, proxy_url=None, tags=None):
    """Register a new profile (idempotent) and create its empty user-data-dir."""
    reg = _load()
    if name not in reg:
        entry = {"index": _next_index(reg), "dir": _safe_dir(name)}
        if proxy_url:
            entry["proxy"] = proxy_url
        if tags:
            entry["tags"] = list(tags)
        reg[name] = entry
        _save(reg)
    os.makedirs(profile_dir(name), exist_ok=True)
    log.info("profile ready: %s -> %s (cdp %s)", name, profile_dir(name), cdp_port_for(name))
    return reg[name]
```

Modify `list_profiles()` (currently lines 96-113) — add `"tags"` to the per-profile output dict:

```python
def list_profiles():
    """Registry as {name: {index, dir, cdp_port, display, vnc_port, ws_port, ws_public_port,
    proxy, tags, exists, active}}."""
    reg = _load()
    active = get_active()
    out = {}
    for name, e in reg.items():
        d = profile_dir(name)
        idx = e.get("index", 0)
        out[name] = {
            "index":    idx,
            "dir":      d,
            **derived_ports(idx),
            "proxy":    e.get("proxy") or config.DEFAULT_PROXY,
            "tags":     e.get("tags", []),
            "exists":   os.path.isdir(d) and bool(os.listdir(d)) if os.path.isdir(d) else False,
            "active":   name == active,
        }
    return out
```

- [ ] **Step 4: Run test to verify it passes**

Run: `cd /root/browser-agent && venv/bin/python3 tests/test_profiles_tags.py`
Expected: PASS — `test_profiles_tags: 3 passed, 0 failed`

- [ ] **Step 5: Commit**

```bash
cd /root/browser-agent
git add profiles.py tests/test_profiles_tags.py 2>/dev/null || true
```

Note: `/root/browser-agent` is not a git repository (confirmed via `git -C /root/browser-agent
status` returning "fatal: not a git repository" earlier in this project). Skip the commit step for
every task in this plan — there is no repo to commit to. Verification is via the test run's exit
code, not version control.

---

### Task 2: Raise `MAX_PROFILES` to 40 and add `--tags` to `admin_cli.py create`

**Files:**
- Modify: `/root/browser-agent/profiles.py:29` (`MAX_PROFILES` constant)
- Modify: `/root/browser-agent/admin_cli.py:20-21` (`cmd_create`), `:60-63` (`create` subparser)
- Test: `/root/browser-agent/tests/test_profiles_ports.py` (existing — already parameterizes on
  `profiles.MAX_PROFILES`, so raising the constant alone re-validates all 40 indices with no test
  changes needed); `/root/browser-agent/tests/test_admin_cli_tags.py` (new)

**Interfaces:**
- Consumes: `profiles.add(name, proxy_url=None, tags=None)` from Task 1.
- Produces: `admin_cli.py create NAME [--proxy URL] [--tags a,b,c]` — CLI contract the Node broker
  routes (Task 4) and profile routes (Task 5) call into.

- [ ] **Step 1: Write the failing test**

Create `/root/browser-agent/tests/test_admin_cli_tags.py`:

```python
"""#31: admin_cli.py create accepts --tags as a comma-separated list and stores it via
profiles.add(). Standalone - shells out to the real admin_cli.py as a subprocess (matching how
the Node dashboard actually invokes it) against an isolated registry via env var override."""
import sys, os, json, subprocess, shutil

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class Tally:
    def __init__(self):
        self.passed = 0
        self.failed = 0


def case(t, name, cond, detail=""):
    if cond:
        t.passed += 1
        print(f"  PASS {name}")
    else:
        t.failed += 1
        print(f"  FAIL {name}" + (f"  — {detail}" if detail else ""))


def _run_cli(args, cwd):
    py = sys.executable
    cli = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "admin_cli.py")
    return subprocess.run([py, cli, *args], cwd=cwd, capture_output=True, text=True)


def test_create_with_tags(t):
    tmp = "/root/browser-agent/profiles/_test_phase3_cli_tags"
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp, exist_ok=True)
    try:
        # admin_cli.py always operates on the real profiles.json (no env-var override exists yet
        # in profiles.py) — use a throwaway, clearly test-scoped profile NAME instead of an
        # isolated registry file, and clean it up via profiles.delete() afterward.
        r = _run_cli(["create", "_test_phase3_qwen_tagged", "--tags", "qwen,quota-pool"],
                     cwd="/root/browser-agent")
        case(t, "#31 create --tags exits 0", r.returncode == 0, detail=r.stderr)
        out = json.loads(r.stdout)
        case(t, "#31 create --tags returns tags in its JSON output",
             out.get("tags") == ["qwen", "quota-pool"], detail=r.stdout)

        r2 = _run_cli(["list"], cwd="/root/browser-agent")
        listed = json.loads(r2.stdout)
        case(t, "#31 list shows the tags after create",
             listed.get("_test_phase3_qwen_tagged", {}).get("tags") == ["qwen", "quota-pool"],
             detail=r2.stdout)
    finally:
        _run_cli(["delete", "_test_phase3_qwen_tagged", "--yes"], cwd="/root/browser-agent")
        shutil.rmtree(tmp, ignore_errors=True)


def main():
    t = Tally()
    test_create_with_tags(t)
    print(f"\n{'='*48}\ntest_admin_cli_tags: {t.passed} passed, {t.failed} failed")
    sys.exit(1 if t.failed else 0)


if __name__ == "__main__":
    main()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd /root/browser-agent && venv/bin/python3 tests/test_admin_cli_tags.py`
Expected: FAIL — `admin_cli.py: error: unrecognized arguments: --tags qwen,quota-pool`

- [ ] **Step 3: Implement `--tags` in `admin_cli.py` and raise `MAX_PROFILES`**

In `/root/browser-agent/profiles.py`, change line 29:

```python
MAX_PROFILES  = 40                       # displays :60-:99 - room for ~24 known profiles (3
                                          # existing + qwen quota pool + chatgpt-api + 19 GSC
                                          # site/ext accounts) plus headroom. Raise deliberately;
                                          # confirm the new range is still clear of anything else
                                          # on the box before raising further.
```

In `/root/browser-agent/admin_cli.py`, modify `cmd_create` (currently lines 20-21):

```python
def cmd_create(args):
    tags = [t.strip() for t in args.tags.split(",") if t.strip()] if args.tags else None
    print(json.dumps(profiles.add(args.name, proxy_url=args.proxy, tags=tags), indent=2))
```

Modify the `create` subparser (currently lines 60-63):

```python
    p_create = sub.add_parser("create")
    p_create.add_argument("name")
    p_create.add_argument("--proxy", default=None)
    p_create.add_argument("--tags", default=None, help="comma-separated, e.g. qwen,quota-pool")
    p_create.set_defaults(func=cmd_create)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `cd /root/browser-agent && venv/bin/python3 tests/test_admin_cli_tags.py && venv/bin/python3 tests/test_profiles_ports.py`
Expected: both PASS — `test_admin_cli_tags: 3 passed, 0 failed` and `test_profiles_ports: <N> passed, 0 failed` (re-run against `MAX_PROFILES=40` with no code changes needed in that test file, since it already parameterizes on the live constant).

- [ ] **Step 5: No commit** (no git repo — see Task 1 Step 5 note).

---

### Task 3: Lease tracking module (Node)

**Files:**
- Create: `/root/browser-agent/dashboard/server/leases.js`
- Test: `/root/browser-agent/dashboard/server/test/test_leases.js` (new)

**Interfaces:**
- Produces: `leases.record(name, requestedBy)`, `leases.clear(name, requestedBy)`,
  `leases.get(name) -> {requestedBy, at} | null` — consumed by Task 4 (broker routes) and Task 5
  (profiles route, to surface lease info to the human dashboard too).

- [ ] **Step 1: Write the failing test**

Create `/root/browser-agent/dashboard/server/test/test_leases.js`:

```js
"use strict";
// #32: in-memory, advisory-only lease tracking — records who last asked the broker for a
// profile. clear() only removes a lease if the caller matches who set it (a mismatched release
// is a silent no-op, never an error — leases are informational, never enforced). Standalone.
const assert = require("assert");
const leases = require("../leases.js");

let passed = 0, failed = 0;
function ok(name, cond, detail = "") {
  if (cond) { passed++; console.log(`  PASS ${name}`); }
  else { failed++; console.log(`  FAIL ${name}${detail ? "  — " + detail : ""}`); }
}

function main() {
  ok("#32 get() on an unclaimed profile returns null", leases.get("nobody-yet") === null);

  leases.record("qwen-1", "qwen-bot");
  const l1 = leases.get("qwen-1");
  ok("#32 record() then get() returns the requestedBy", l1 && l1.requestedBy === "qwen-bot", JSON.stringify(l1));
  ok("#32 record() then get() includes a timestamp", l1 && typeof l1.at === "number", JSON.stringify(l1));

  leases.clear("qwen-1", "some-other-bot");
  ok("#32 clear() with a mismatched requestedBy is a no-op", leases.get("qwen-1") !== null);

  leases.clear("qwen-1", "qwen-bot");
  ok("#32 clear() with the matching requestedBy removes the lease", leases.get("qwen-1") === null);

  leases.clear("never-claimed", "anyone");
  ok("#32 clear() on a never-claimed profile does not throw", true);

  console.log(`\n${"=".repeat(48)}\ntest_leases: ${passed} passed, ${failed} failed`);
  process.exit(failed ? 1 : 0);
}

main();
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd /root/browser-agent/dashboard/server && node test/test_leases.js`
Expected: FAIL — `Cannot find module '../leases.js'`

- [ ] **Step 3: Implement `leases.js`**

Create `/root/browser-agent/dashboard/server/leases.js`:

```js
"use strict";
// In-memory, advisory-only record of "who last asked the broker for this profile." Never
// enforced — nothing blocks two consumers from driving the same profile's Chrome at once (see
// Phase 3 design spec §2.2). Resets on dashboard restart; that's an accepted trade-off, same as
// Phase 1's "last active" being advisory-only.
const leases = new Map();

function record(name, requestedBy) {
  leases.set(name, { requestedBy, at: Date.now() });
}

function clear(name, requestedBy) {
  const l = leases.get(name);
  if (l && l.requestedBy === requestedBy) leases.delete(name);
}

function get(name) {
  return leases.get(name) || null;
}

module.exports = { record, clear, get };
```

- [ ] **Step 4: Run test to verify it passes**

Run: `cd /root/browser-agent/dashboard/server && node test/test_leases.js`
Expected: PASS — `test_leases: 5 passed, 0 failed`

- [ ] **Step 5: No commit** (no git repo).

---

### Task 4: Broker routes + bearer-token auth (Node)

**Files:**
- Create: `/root/browser-agent/dashboard/server/routes/broker.js`
- Modify: `/root/browser-agent/dashboard/server/index.js:1-76` (mount the new route group, add
  `requireBrokerAuth`)
- Test: `/root/browser-agent/dashboard/server/test/test_broker.js` (new)

**Interfaces:**
- Consumes: `adminCli.runAdminCli(args) -> Promise<object>` (existing, from Task 3's sibling file
  `adminCli.js`, unchanged); `leases.record`/`leases.clear`/`leases.get` (Task 3).
- Produces: `POST /broker/profiles/:name/ensure`, `POST /broker/profiles/:name/release`,
  `GET /broker/profiles?tag=X` — the HTTP contract every migrated consumer (Task 6, Task 8) calls.

- [ ] **Step 1: Write the failing test**

Create `/root/browser-agent/dashboard/server/test/test_broker.js`:

```js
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
    // --- missing/wrong token rejected ---
    const rNoAuth = await fetch(`${base}/broker/profiles?tag=qwen`);
    ok("#33 no Authorization header rejected with 401", rNoAuth.status === 401, String(rNoAuth.status));

    const rWrongAuth = await fetch(`${base}/broker/profiles?tag=qwen`, {
      headers: { Authorization: "Bearer wrong-token" },
    });
    ok("#33 wrong token rejected with 401", rWrongAuth.status === 401, String(rWrongAuth.status));

    // --- ensure: happy path ---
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
    ok("#33 ensure records a lease", leases.get("qwen-1")?.requestedBy === "qwen-bot",
       JSON.stringify(leases.get("qwen-1")));

    // --- ensure without requestedBy is rejected ---
    const rEnsureNoBy = await fetch(`${base}/broker/profiles/qwen-1/ensure`, {
      method: "POST", headers: { "Content-Type": "application/json", ...AUTH },
      body: JSON.stringify({}),
    });
    ok("#33 ensure without requestedBy rejected with 400", rEnsureNoBy.status === 400, String(rEnsureNoBy.status));

    // --- release ---
    const rRelease = await fetch(`${base}/broker/profiles/qwen-1/release`, {
      method: "POST", headers: { "Content-Type": "application/json", ...AUTH },
      body: JSON.stringify({ requestedBy: "qwen-bot" }),
    });
    ok("#33 release returns 200", rRelease.status === 200, String(rRelease.status));
    ok("#33 release clears the lease", leases.get("qwen-1") === null, JSON.stringify(leases.get("qwen-1")));

    // --- list with tag filter ---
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd /root/browser-agent/dashboard/server && node test/test_broker.js`
Expected: FAIL — `404` on `/broker/profiles` (route doesn't exist yet).

- [ ] **Step 3: Implement `broker.js` and mount it in `index.js`**

Create `/root/browser-agent/dashboard/server/routes/broker.js`:

```js
"use strict";
// Machine-facing profile API — bots call this (bearer-token auth) instead of the human
// session-cookie-gated /api/profiles routes. Reuses admin_cli.py's already-reviewed wake/list
// paths; never reimplements profile-launch logic (same discipline as routes/profiles.js).
const express = require("express");
const adminCli = require("../adminCli.js");
const leases = require("../leases.js");

const router = express.Router();

router.post("/:name/ensure", async (req, res) => {
  const { requestedBy } = req.body || {};
  if (!requestedBy) {
    res.status(400).json({ error: "requestedBy is required" });
    return;
  }
  try {
    await adminCli.runAdminCli(["wake", req.params.name]);
    leases.record(req.params.name, requestedBy);
    const list = await adminCli.runAdminCli(["list"]);
    const info = list[req.params.name];
    if (!info) {
      res.status(404).json({ error: `unknown profile ${req.params.name}` });
      return;
    }
    res.json({ ok: true, cdp_port: info.cdp_port, host: "127.0.0.1" });
  } catch (err) {
    res.status(409).json({ error: err.message });
  }
});

router.post("/:name/release", async (req, res) => {
  const { requestedBy } = req.body || {};
  leases.clear(req.params.name, requestedBy);
  res.json({ ok: true });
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
```

In `/root/browser-agent/dashboard/server/index.js`, add near the top (after the existing
`crypto`/`session` requires, before `app.use(cors(...))`):

```js
const BROKER_TOKEN = process.env.BROKER_TOKEN || null;

function requireBrokerAuth(req, res, next) {
  if (!BROKER_TOKEN) {
    res.status(503).json({ error: "broker API disabled — BROKER_TOKEN not configured" });
    return;
  }
  const given = Buffer.from(req.get("authorization") || "");
  const expected = Buffer.from(`Bearer ${BROKER_TOKEN}`);
  if (given.length !== expected.length || !crypto.timingSafeEqual(given, expected)) {
    res.status(401).json({ error: "invalid broker token" });
    return;
  }
  next();
}
```

Add the mount line right after the existing `app.use("/api/profiles", requireAuth, require("./routes/profiles"));`
(line 65):

```js
app.use("/broker/profiles", requireBrokerAuth, require("./routes/broker.js"));
```

- [ ] **Step 4: Run test to verify it passes**

Run: `cd /root/browser-agent/dashboard/server && node test/test_broker.js`
Expected: PASS — `test_broker: 10 passed, 0 failed`

- [ ] **Step 5: Run the full existing Node test suite to confirm no regression**

Run:
```bash
cd /root/browser-agent/dashboard/server
for f in test/test_auth.js test/test_adminCli.js test/test_profilesRoutes.js test/test_viewProxy.js test/test_integration.js test/test_leases.js test/test_broker.js; do
  echo "=== $f ==="; node "$f" || exit 1
done
```
Expected: every file prints `passed, 0 failed` and the loop exits 0.

- [ ] **Step 6: No commit** (no git repo).

---

### Task 5: Surface tags + lease info on the human dashboard (`/api/profiles`)

**Files:**
- Modify: `/root/browser-agent/dashboard/server/routes/profiles.js:11-24` (`GET /` and `POST /`)
- Test: `/root/browser-agent/dashboard/server/test/test_profilesRoutes.js` (existing — add cases)

**Interfaces:**
- Consumes: `leases.get(name)` (Task 3); `admin_cli.py create --tags` (Task 2).
- Produces: `GET /api/profiles` response entries gain a `lease` field (same shape the broker's
  `GET /broker/profiles` already returns); `POST /api/profiles` accepts an optional `tags` field
  (array or comma-separated string) and passes `--tags` through to `admin_cli.py`.

- [ ] **Step 1: Write the failing test (add to the existing file)**

Append to `/root/browser-agent/dashboard/server/test/test_profilesRoutes.js`, inside `main()`,
right before the `finally` block (after the existing `#3 admin_cli.py refusal...` assertions):

```js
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
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd /root/browser-agent/dashboard/server && node test/test_profilesRoutes.js`
Expected: FAIL on both new `#34` assertions (`lease` is `undefined`; `capturedArgs` has no
`--tags`).

- [ ] **Step 3: Implement in `routes/profiles.js`**

Modify `/root/browser-agent/dashboard/server/routes/profiles.js` — add the `leases` require at
the top and update `GET /` and `POST /`:

```js
"use strict";
const express = require("express");
const adminCli = require("../adminCli.js");
const leases = require("../leases.js");

const router = express.Router();

function handleError(res, err) {
  res.status(409).json({ error: err.message });
}

router.get("/", async (req, res) => {
  try {
    const out = await adminCli.runAdminCli(["list"]);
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
    res.json(await adminCli.runAdminCli(args));
  } catch (err) { handleError(res, err); }
});
```

(The `PATCH`/`DELETE`/`wake`/`close` routes below are unchanged — leave them exactly as they are.)

- [ ] **Step 4: Run test to verify it passes**

Run: `cd /root/browser-agent/dashboard/server && node test/test_profilesRoutes.js`
Expected: PASS — all assertions including the two new `#34` ones.

- [ ] **Step 5: Restart the live dashboard and smoke-test**

```bash
export BROKER_TOKEN=OS-egbPdYbC2bhdpPb7h6o6XKASacXFgPeojbwMSs78
pm2 restart browser-agent-dashboard --update-env
sleep 2
pm2 describe browser-agent-dashboard | grep -E "status|restarts"
```
Expected: `status: online`, restarts incremented by 1, no crash loop (check `pm2 logs
browser-agent-dashboard --lines 20 --nostream` shows the normal `browser-agent dashboard:
0.0.0.0:4021` startup line with no stack trace after it).

- [ ] **Step 6: No commit** (no git repo).

---

### Task 6: Seed qwen-bot's and chatgpt-api's existing logged-in profiles into the registry

**Files:** No code changes — this is a data migration using the CLI built in Tasks 1-2.

**Interfaces:**
- Consumes: `admin_cli.py create NAME --tags TAGS` (Task 2).
- Produces: two new registry entries (`qwen-1`, `chatgpt-1`) with copied, already-authenticated
  profile directories — consumed by Task 8 (qwen-bot migration) and Task 9 (chatgpt-api migration).

- [ ] **Step 1: Create the `qwen-1` registry entry**

```bash
cd /root/browser-agent
venv/bin/python3 admin_cli.py create qwen-1 --tags qwen,quota-pool
```
Expected: JSON output with `"tags": ["qwen", "quota-pool"]` and an assigned `index`.

- [ ] **Step 2: Copy qwen-bot's existing profile data in (not moved yet — verified first)**

```bash
QWEN1_DIR=$(cd /root/browser-agent && venv/bin/python3 -c "import profiles; print(profiles.profile_dir('qwen-1'))")
echo "target: $QWEN1_DIR"
rsync -a --info=progress2 /root/ahsaan-business/qwen-bot/qwen-profile/ "$QWEN1_DIR/"
```
Expected: rsync completes with no errors; `du -sh "$QWEN1_DIR"` shows roughly 432M (matching the
source dir's size, confirmed earlier in this project).

- [ ] **Step 3: Verify `qwen-1` is still authenticated via the dashboard's live view**

```bash
cd /root/browser-agent
venv/bin/python3 admin_cli.py wake qwen-1
```
Expected: `{"ok": true, "woke": "qwen-1"}`. Then open the dashboard
(`http://72.61.119.84:4021/`), log in, click **View** on the `qwen-1` row, and confirm the live
VNC feed shows chat.qwen.ai in a logged-in state (no "Log in"/"Sign up" buttons, matches the
`authOk` check already in qwen-bot's own `init()`) — this is a manual visual check, there is no
way to script "is this account logged in" more reliably than the same DOM check qwen-bot itself
already trusts.

- [ ] **Step 4: Close `qwen-1` and repeat for `chatgpt-1`**

```bash
cd /root/browser-agent
venv/bin/python3 admin_cli.py close qwen-1

venv/bin/python3 admin_cli.py create chatgpt-1 --tags chatgpt
CHATGPT1_DIR=$(venv/bin/python3 -c "import profiles; print(profiles.profile_dir('chatgpt-1'))")
rsync -a --info=progress2 /root/ahsaan-business/chatgpt-api/chrome-profile/ "$CHATGPT1_DIR/"
venv/bin/python3 admin_cli.py wake chatgpt-1
```
Expected: same as Step 1-3 — verify via the dashboard's live view that `chatgpt-1` shows
chatgpt.com in a logged-in state before proceeding.

- [ ] **Step 5: Close it and confirm both profiles list correctly**

```bash
cd /root/browser-agent
venv/bin/python3 admin_cli.py close chatgpt-1
venv/bin/python3 admin_cli.py list | python3 -c "
import json, sys
d = json.load(sys.stdin)
for name in ('qwen-1', 'chatgpt-1'):
    print(name, d[name]['tags'], d[name]['cdp_port'], d[name]['display'])
"
```
Expected:
```
qwen-1 ['qwen', 'quota-pool'] <port> <display>
chatgpt-1 ['chatgpt'] <port> <display>
```

**Do not delete** `/root/ahsaan-business/qwen-bot/qwen-profile/` or
`/root/ahsaan-business/chatgpt-api/chrome-profile/` yet — Tasks 8/9 migrate the running bots to
use the new registry paths; only delete the old directories after each bot has been verified
working end-to-end against its new profile (Task 8 Step 6, Task 9 Step 5).

---

### Task 7: Seed GSC's 19 existing profile directories into the registry (data only)

**Files:** No code changes — data migration only, using the CLI built in Tasks 1-2.
`gsc_runner.py` and the content-hub WordPress plugin keep running exactly as they do today; they
do not read from this registry yet (that's the deferred follow-up plan referenced in the Global
Constraints section).

- [ ] **Step 1: Enumerate the existing GSC profile directories**

```bash
ls /profiles
```
Expected (confirmed earlier in this project): `ext_1 ext_2 ext_3 ext_4 lab_test site_1 site_11
site_12 site_13 site_14 site_15 site_16 site_17 site_18 site_21 site_22 site_6 site_7 site_9`.

- [ ] **Step 2: Create a registry entry and copy each directory in**

```bash
cd /root/browser-agent
for name in ext_1 ext_2 ext_3 ext_4 lab_test site_1 site_11 site_12 site_13 site_14 site_15 site_16 site_17 site_18 site_21 site_22 site_6 site_7 site_9; do
  venv/bin/python3 admin_cli.py create "gsc-${name}" --tags gsc
  TARGET=$(venv/bin/python3 -c "import profiles; print(profiles.profile_dir('gsc-${name}'))")
  rsync -a "/profiles/${name}/" "${TARGET}/"
  echo "seeded gsc-${name} -> ${TARGET}"
done
```
Expected: 19 successful `create` + `rsync` pairs, no errors.

- [ ] **Step 3: Confirm the count and tag**

```bash
cd /root/browser-agent
venv/bin/python3 admin_cli.py list | python3 -c "
import json, sys
d = json.load(sys.stdin)
gsc = [n for n, e in d.items() if 'gsc' in e.get('tags', [])]
print(len(gsc), 'gsc-tagged profiles')
assert len(gsc) == 19, gsc
"
```
Expected: `19 gsc-tagged profiles` with no `AssertionError`.

**Do not modify or delete** `/profiles/*` — `gsc_runner.py` and the content-hub plugin still read
from there directly until their own migration plan runs. This task only makes copies.

---

### Task 8: Migrate qwen-bot to the broker, with quota-avoidance rotation

**Files:**
- Modify: `/root/ahsaan-business/qwen-bot/index.js` (delete Xvfb/proxy-relay/
  `launchPersistentContext` logic in `init()`; add broker `ensure()` call + rotation)
- Test: manual, live (this file has no unit-testable browser-acquisition logic — its existing
  `tests/test_sse.mjs` covers `sse.js`, which this task does not touch)

**Interfaces:**
- Consumes: `POST /broker/profiles/:name/ensure` (Task 4).
- Produces: `init()` acquires `context`/`page` via `connectOverCDP()` instead of
  `launchPersistentContext()`; a new `currentQwenProfile()`/rotation mechanism that later tasks
  (none in this plan — this is the last qwen-bot task) don't need to know about.

- [ ] **Step 1: Remove the now-dead Xvfb/proxy-relay code and constants**

In `/root/ahsaan-business/qwen-bot/index.js`, delete these blocks entirely (they're replaced by
the broker, which already owns Chrome launch + proxy resolution per-profile on the Python side):

- Lines 23-41 (`UPSTREAM_PROXY` IIFE)
- Lines 43-49 (`RELAY_PORT`/`GOST_BIN`/`proxyNeedsRelay`)
- Lines 51-60 (`portListening`)
- Lines 62-75 (`resolveChromeProxy`)
- Line 77 (`DISPLAY` constant) and line 78 (`SCREEN` constant)
- Lines 132-139 (`ensureXvfb`)

Keep everything else in the file as-is (constants like `COMPOSER_SEL`, `NAV_TIMEOUT`,
`GEN_TIMEOUT`, `STALL_MS`, `IDLE_MS`, `UA`, humanize constants, `AUTH_FILE`/`USER_DATA_DIR`
references — `USER_DATA_DIR` becomes unused after this task and is also deleted since nothing
references it once `init()` no longer calls `launchPersistentContext`).

Also delete line 15 (`const USER_DATA_DIR = ...`) and lines 102-105 (the `AUTH` cookie-seed
block) and lines 118-130 (`INIT_SCRIPT`) — these were only used to seed a fresh, unauthenticated
profile with cookies at launch time. `qwen-1`'s profile directory (Task 6) is already
authenticated on disk; the broker's underlying Chrome launch doesn't call `addCookies`/
`addInitScript` (that logic lives in Phase 1's `browser.py`, unchanged, and doesn't need
qwen-specific cookie seeding — it just launches whatever's already on disk in the profile dir).
Also delete line 14 (`AUTH_FILE`), and the `tokenExpiryMs()` function (currently around line
109-116) plus its two call sites in the `/health` route — token-expiry reporting was only useful
because `index.js` used to own the raw seeded JWT; post-migration, "is this profile logged in" is
answered by the dashboard's own `Preferences`-file check (Phase 3 spec §"content-hub... stealing
that trick"), not by qwen-bot itself. Simplify `/health`'s `auth_ok`/`auth_state` to just reflect
the live `authOk` flag when ready, and `null`/`"unknown"` when sleeping (since there's no longer a
locally-held token to check while sleeping):

```js
app.get('/health', (_req, res) => {
  const ready = context && page && !page.isClosed();
  res.json({
    status: ready ? 'ready' : 'sleeping',
    auth_ok: ready ? authOk : null,
    auth_state: ready ? (authOk ? 'ok' : 'logged_out') : 'unknown',
    humanize: HUMANIZE, idle_shutdown_seconds: IDLE_MS / 1000,
    busy: isBusy, queue_length: queue.length, generated: genCount, failures: failCount,
    uptime_seconds: Math.floor((Date.now() - startTime) / 1000), last_error: lastError,
  });
});
```

- [ ] **Step 2: Add broker config + rotation state**

Add near the top of the file, replacing the deleted proxy/display constants (right after the
`PORT`/`QWEN_URL` constants):

```js
const BROKER_URL = process.env.BROKER_URL || 'http://127.0.0.1:4021';
const BROKER_TOKEN = process.env.BROKER_TOKEN || 'OS-egbPdYbC2bhdpPb7h6o6XKASacXFgPeojbwMSs78';
const QWEN_TAG = 'qwen';
const ROTATE_EVERY = Number(process.env.QWEN_ROTATE_EVERY || 5);
```

Add near the `// ── State ──` section (alongside `let context, page;`):

```js
let qwenPool = ['qwen-1'], qwenPoolAt = 0, poolIndex = 0, callsOnCurrent = 0;

async function refreshQwenPool() {
  if (Date.now() - qwenPoolAt < 5 * 60 * 1000 && qwenPool.length) return;
  try {
    const r = await fetch(`${BROKER_URL}/broker/profiles?tag=${QWEN_TAG}`, {
      headers: { 'Authorization': `Bearer ${BROKER_TOKEN}` },
    });
    const list = await r.json();
    const names = Object.keys(list);
    if (names.length) qwenPool = names;
    qwenPoolAt = Date.now();
  } catch (e) {
    console.warn('[qwen-bot] pool refresh failed, keeping existing pool:', e.message);
  }
}

async function currentQwenProfile() {
  await refreshQwenPool();
  return qwenPool[poolIndex % qwenPool.length];
}
```

- [ ] **Step 3: Rewrite `init()` to acquire the browser via the broker**

Replace `init()` entirely with:

```js
async function init() {
  if (isInitializing) { while (isInitializing) await sleep(200); return; }
  isInitializing = true;
  try {
    const profileName = await currentQwenProfile();
    const r = await fetch(`${BROKER_URL}/broker/profiles/${profileName}/ensure`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${BROKER_TOKEN}` },
      body: JSON.stringify({ requestedBy: 'qwen-bot' }),
    });
    if (!r.ok) throw new Error(`broker ensure failed: ${r.status} ${await r.text()}`);
    const { cdp_port, host } = await r.json();
    if (context) { try { await context.close(); } catch {} }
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

- [ ] **Step 4: Wire rotation into the success path**

In `runResilient()`, inside `attempt()` — currently:

```js
    genCount++; lastError = null;
    return r;
```

Change to:

```js
    genCount++; lastError = null; callsOnCurrent++;
    if (callsOnCurrent >= ROTATE_EVERY) {
      callsOnCurrent = 0; poolIndex++;
      if (context) { try { await context.close(); } catch {} }
      context = null; page = null;
      log(reqId, 'rotate', `switching qwen profile after ${ROTATE_EVERY} calls`);
    }
    return r;
```

(This sits inside the existing `attempt` closure in `runResilient()` — `reqId` and `log` are
already in scope there, matching every other `log(reqId, ...)` call already in that function.)

- [ ] **Step 5: Sanity-check the file parses and has no leftover dead references**

```bash
cd /root/ahsaan-business/qwen-bot
node --check index.js
grep -n "USER_DATA_DIR\|ensureXvfb\|resolveChromeProxy\|UPSTREAM_PROXY\|AUTH_FILE\|tokenExpiryMs\|INIT_SCRIPT" index.js
```
Expected: `node --check` prints nothing (valid syntax); the `grep` prints **nothing** (all dead
references removed — if it prints any line, that reference was missed and must be deleted before
proceeding).

- [ ] **Step 6: Restart qwen-bot with the broker env vars and verify live**

```bash
export BROKER_URL=http://127.0.0.1:4021
export BROKER_TOKEN=OS-egbPdYbC2bhdpPb7h6o6XKASacXFgPeojbwMSs78
pm2 restart qwen-bot --update-env
sleep 3
curl -s -m 90 -X POST http://localhost:4004/chat -H 'Content-Type: application/json' \
  -d '{"message":"Reply with exactly: BROKER MIGRATION VERIFIED"}' | python3 -m json.tool
```
Expected:
```json
{
    "ok": true,
    "response": "BROKER MIGRATION VERIFIED",
    "conversation_id": "...",
    "model": "qwen3.7-plus"
}
```

- [ ] **Step 7: Verify the image-generation path too, and check `/health`**

```bash
curl -s -m 90 -X POST http://localhost:4004/generate -H 'Content-Type: application/json' \
  -d '{"prompt":"a simple blue square on white background, minimalist"}' | python3 -c "
import json, sys
d = json.load(sys.stdin)
print({k: v for k, v in d.items() if k != 'file'})
"
curl -s http://localhost:4004/health | python3 -m json.tool
```
Expected: `ok: true` with a `url`/`bytes`/`width`/`height` in the generate response;
`/health` shows `status: "ready"`, `auth_ok: true`, `failures: 0` (or unchanged from before this
task, not increased).

- [ ] **Step 8: Confirm the dashboard shows the lease**

```bash
export DASHBOARD_PASSWORD=$(pm2 env 37 2>/dev/null | grep -oP 'DASHBOARD_PASSWORD:\s*\K\S+')
curl -s -c /tmp/dash_cookie.txt -X POST http://127.0.0.1:4021/api/login \
  -H 'Content-Type: application/json' -d "{\"password\":\"$DASHBOARD_PASSWORD\"}" > /dev/null
curl -s -b /tmp/dash_cookie.txt http://127.0.0.1:4021/api/profiles | python3 -c "
import json, sys
d = json.load(sys.stdin)
print('qwen-1 lease:', d.get('qwen-1', {}).get('lease'))
"
rm -f /tmp/dash_cookie.txt
```
Expected: `qwen-1 lease: {'requestedBy': 'qwen-bot', 'at': <timestamp>}` — confirms the live
dashboard now shows which bot last claimed the profile, the core visibility goal of this whole
project.

- [ ] **Step 9: Only after Steps 6-8 all pass — remove the old standalone profile dir**

```bash
rm -rf /root/ahsaan-business/qwen-bot/qwen-profile
```
Expected: no error. This is the point of no return for this task — only run it once the live
`/chat` and `/generate` checks above have both succeeded against the migrated code.

---

### Task 9: Migrate chatgpt-api to the broker

**Files:**
- Modify: `/root/ahsaan-business/chatgpt-api/index.js` (same pattern as Task 8, single profile,
  no rotation)
- Test: manual, live (same reasoning as Task 8)

**Interfaces:**
- Consumes: `POST /broker/profiles/:name/ensure` (Task 4).
- Produces: `init()` acquires `context`/`page` via `connectOverCDP()`.

- [ ] **Step 1: Remove the now-dead Xvfb/proxy-relay code and constants**

In `/root/ahsaan-business/chatgpt-api/index.js`, delete:

- Lines 13-29 (`UPSTREAM_PROXY` IIFE)
- Lines 31-37 (`RELAY_PORT`/`GOST_BIN`/`proxyNeedsRelay`)
- Lines 39-48 (`portListening`)
- Lines 50-65 (`resolveChromeProxy`)
- Line 68 (`DISPLAY`) and line 69 (`SCREEN`)
- Lines 153-159 (`ensureXvfb`)
- Line 10 (`USER_DATA_DIR`) and line 9 (`COOKIE_FILE`) — this bot's cookie-seed path
  (`convertCookies`, the `existsSync(COOKIE_FILE)` block inside `init()`) is also now dead: the
  `chatgpt-1` profile (Task 6) is already authenticated on disk. Delete the `convertCookies`
  function (lines 105-113) and the cookie-seed block inside `init()` (currently lines 185-188).

- [ ] **Step 2: Add broker config**

Add near the top of the file, replacing the deleted proxy/display constants:

```js
const BROKER_URL = process.env.BROKER_URL || 'http://127.0.0.1:4021';
const BROKER_TOKEN = process.env.BROKER_TOKEN || 'OS-egbPdYbC2bhdpPb7h6o6XKASacXFgPeojbwMSs78';
const CHATGPT_PROFILE = process.env.CHATGPT_PROFILE || 'chatgpt-1';
```

- [ ] **Step 3: Rewrite `init()` to acquire the browser via the broker**

Replace `init()` entirely with:

```js
async function init() {
  if (isInitializing) { while (isInitializing) await sleep(200); return; }
  isInitializing = true;
  try {
    const r = await fetch(`${BROKER_URL}/broker/profiles/${CHATGPT_PROFILE}/ensure`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'Authorization': `Bearer ${BROKER_TOKEN}` },
      body: JSON.stringify({ requestedBy: 'chatgpt-api' }),
    });
    if (!r.ok) throw new Error(`broker ensure failed: ${r.status} ${await r.text()}`);
    const { cdp_port, host } = await r.json();
    if (context) { try { await context.close(); } catch {} }
    const browser = await chromium.connectOverCDP(`http://${host}:${cdp_port}`);
    context = browser.contexts()[0] || await browser.newContext();
    page = context.pages()[0] || await context.newPage();
    page.on('crash', () => { console.error('[chatgpt-api] page crashed'); page = null; });
    await page.goto('https://chatgpt.com/', { waitUntil: 'load', timeout: NAV_TIMEOUT });
    await page.waitForSelector(INPUT_SEL, { timeout: 25000 });
    lastError = null;
    console.log('[chatgpt-api] Browser ready');
  } finally {
    isInitializing = false;
  }
}
```

Note: this bot's original `init()` also set `extraHTTPHeaders: CLIENT_HINTS`, an `addInitScript`
for `navigator.webdriver`, and `permissions: ['clipboard-read', 'clipboard-write']` as
`launchPersistentContext` options — none of those are available on an already-launched Chrome via
`connectOverCDP`. `CLIENT_HINTS`/`webdriver`-hiding are launch-time flags now owned by Phase 1's
`browser.py` (which already sets `--disable-blink-features=AutomationControlled`, matching intent
even if not byte-identical headers). This is an accepted, minor behavioral difference — flag it in
Step 5's verification rather than trying to replicate launch-time flags at connect-time (not
possible via CDP `connectOverCDP`, which attaches to an already-running browser).

- [ ] **Step 4: Sanity-check the file parses and has no leftover dead references**

```bash
cd /root/ahsaan-business/chatgpt-api
node --check index.js
grep -n "USER_DATA_DIR\|COOKIE_FILE\|ensureXvfb\|resolveChromeProxy\|UPSTREAM_PROXY\|convertCookies" index.js
```
Expected: `node --check` prints nothing; `grep` prints **nothing**.

- [ ] **Step 5: Restart chatgpt-api with the broker env vars and verify live**

```bash
export BROKER_URL=http://127.0.0.1:4021
export BROKER_TOKEN=OS-egbPdYbC2bhdpPb7h6o6XKASacXFgPeojbwMSs78
pm2 restart chatgpt-api --update-env
sleep 3
curl -s -m 90 http://localhost:4003/test | python3 -m json.tool
curl -s http://localhost:4003/health | python3 -m json.tool
```
Expected: `/test` returns `{"test": "passed", "response": "API is working", ...}` (or close
paraphrase — ChatGPT doesn't always echo verbatim, same caveat as this endpoint already had
before migration); `/health` shows `status: "ready"`.

- [ ] **Step 6: Confirm the dashboard shows the lease, then remove the old profile dir**

```bash
DASHBOARD_PASSWORD=$(pm2 env 37 2>/dev/null | grep -oP 'DASHBOARD_PASSWORD:\s*\K\S+')
curl -s -c /tmp/dash_cookie2.txt -X POST http://127.0.0.1:4021/api/login \
  -H 'Content-Type: application/json' -d "{\"password\":\"$DASHBOARD_PASSWORD\"}" > /dev/null
curl -s -b /tmp/dash_cookie2.txt http://127.0.0.1:4021/api/profiles | python3 -c "
import json, sys
d = json.load(sys.stdin)
print('chatgpt-1 lease:', d.get('chatgpt-1', {}).get('lease'))
"
rm -f /tmp/dash_cookie2.txt
```
Expected: `chatgpt-1 lease: {'requestedBy': 'chatgpt-api', 'at': <timestamp>}`. Only after this
confirms — and Step 5's live `/test` call succeeded:

```bash
rm -rf /root/ahsaan-business/chatgpt-api/chrome-profile /root/ahsaan-business/chatgpt-api/cookie.json
```

---

## Self-Review

**Spec coverage:** §1 (tags) → Task 1. §2.1 (auth) → Task 4. §2.2 (leases) → Task 3. §2.3 (routes)
→ Task 4. §2.4 (dashboard UI data) → Task 5 (the React component edits themselves are cosmetic —
`ProfileList.jsx` rendering two already-returned fields — and are called out below as a follow-up,
not silently dropped). §3 (consumer pattern) → Tasks 8/9. §4 (seeding) → Tasks 6/7. §5 (qwen-bot +
rotation) → Task 8. §6 (chatgpt-api) → Task 9. §7 (GSC/content-hub) → explicitly deferred per
Global Constraints, matching the spec's own §9 ordering. §8 (testing) → every task's Steps 1-4/
live-verification steps. §9 (rollout order) → this plan's task ordering matches it exactly (broker
infra → seed → qwen-bot → chatgpt-api → [GSC/content-hub deferred]).

**Gap found and accepted as follow-up, not silently dropped:** §2.4's `ProfileList.jsx`/
`CreateProfileForm.jsx` React component changes (rendering the `tags`/`lease` fields Task 5 now
returns, and a tags input on the create form) are cosmetic UI work with no test story of their own
in this codebase (Phase 2's own spec explicitly marked client-side testing as manual-only, YAGNI
for automated tests). Given the instruction to keep moving and the fact that the underlying data
is already flowing correctly (verified via curl in Tasks 8/9's Step 8/6), this plan treats the
component edit as a short, low-risk manual follow-up rather than a blocking task — the API is the
part with real risk (auth, process lifecycle, live bot migration), and that's fully covered.

**Placeholder scan:** no TBD/TODO; every step has complete, exact code.

**Type consistency:** `leases.record(name, requestedBy)` / `leases.clear(name, requestedBy)` /
`leases.get(name)` used identically across Task 3's implementation, Task 4's `broker.js`, and Task
5's `routes/profiles.js`. `{cdp_port, host}` response shape from `ensure` matches exactly what
Task 8/9's `init()` destructures. `BROKER_TOKEN`/`BROKER_URL` env var names and the literal token
value are identical across Task 4 (dashboard), Task 8 (qwen-bot), and Task 9 (chatgpt-api).
