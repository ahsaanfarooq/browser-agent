# Multi-profile isolation — Phase 1 (backend) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make Chrome profiles fully isolated (own display + VNC ports, not just own CDP port/dir) and make idle-autoclose close only the profile that's actually idle — so multiple Claude Code sessions can each drive a different profile at once, and give Phase 2's dashboard a small admin CLI to call into.

**Architecture:** Extend the existing per-profile `index -> cdp_port` derivation (`profiles.py`) to also derive a unique display number and VNC port pair; thread those through `config.set_active()`. Because `Session`'s VNC/Xvfb code already reads `config.*` fresh on every call, no changes to that logic are needed. Add small parameterized (non-`Session`, non-`config.*`) teardown/probe functions in `browser.py` so a profile can be closed without activating it — used by both the reworked idle-autoclose sweep in `server.py` and a new `admin_cli.py`.

**Tech Stack:** Python 3.11 (existing venv at `/root/browser-agent/venv`), no new dependencies.

## Global Constraints

- No git repository exists in `/root/browser-agent` (confirmed via `git status` → "fatal: not a git repository"). **Skip every "Commit" step below** — each task's completion is its test run passing, not a commit. Do not `git init` unless the user asks.
- Every new/modified pure-logic test must be standalone (no live Chrome/CDP connection) unless explicitly noted, per the existing `tests/test_xvfb_poll.py` / `tests/test_kill_profile.py`-style convention in this repo.
- Never call `profiles.activate()` from code paths that must not disturb the calling process's own `config.ACTIVE_PROFILE` (the idle sweep; see Task 5). `admin_cli.py`'s `close`/`list` commands also avoid it (Task 6) — only `wake`/`create`/`rename` legitimately mutate active state.
- Full spec: `docs/superpowers/specs/2026-07-12-multi-profile-phase1-design.md`.

---

### Task 1: Port/display derivation in `profiles.py`

**Files:**
- Modify: `profiles.py:21` (constants), add `derived_ports()` function after `cdp_port_for()` (currently ends at line 66)
- Test: Create `tests/test_profiles_ports.py`

**Interfaces:**
- Produces: `profiles.DISPLAY_BASE`, `profiles.VNC_PORT_BASE`, `profiles.WS_PORT_BASE`, `profiles.WS_PUBLIC_PORT_BASE`, `profiles.PORT_STRIDE`, `profiles.MAX_PROFILES` (ints); `profiles.derived_ports(index: int) -> dict` with keys `cdp_port`, `display`, `vnc_port`, `ws_port`, `ws_public_port`.

- [ ] **Step 1: Write the failing test**

Create `tests/test_profiles_ports.py`:

```python
"""#23: derived_ports() gives every profile index a unique, deterministic display + VNC port
set, the same way cdp_port was already derived from index. Standalone - no live Chrome/CDP."""
import sys, os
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


def test_matches_existing_defaults(t):
    ports = profiles.derived_ports(0)
    case(t, "#23 index 0 cdp_port matches BASE_CDP", ports["cdp_port"] == 9322, detail=str(ports))
    case(t, "#23 index 0 display matches today's hardcoded :60", ports["display"] == ":60", detail=str(ports))
    case(t, "#23 index 0 vnc_port matches today's hardcoded 5970", ports["vnc_port"] == 5970, detail=str(ports))
    case(t, "#23 index 0 ws_port matches today's hardcoded 6970", ports["ws_port"] == 6970, detail=str(ports))
    case(t, "#23 index 0 ws_public_port matches today's hardcoded 6971", ports["ws_public_port"] == 6971, detail=str(ports))


def test_unique_across_indices(t):
    all_ports = [profiles.derived_ports(i) for i in range(profiles.MAX_PROFILES)]
    for key in ("cdp_port", "display", "vnc_port", "ws_port", "ws_public_port"):
        values = [p[key] for p in all_ports]
        case(t, f"#23 {key} is unique across all {profiles.MAX_PROFILES} profile indices",
             len(set(values)) == len(values), detail=str(values))


def test_raises_past_max(t):
    raised = False
    try:
        profiles.derived_ports(profiles.MAX_PROFILES)
    except ValueError:
        raised = True
    case(t, "#23 derived_ports raises ValueError at index == MAX_PROFILES", raised)


def main():
    t = Tally()
    test_matches_existing_defaults(t)
    test_unique_across_indices(t)
    test_raises_past_max(t)
    print(f"\n{'='*48}\ntest_profiles_ports: {t.passed} passed, {t.failed} failed")
    sys.exit(1 if t.failed else 0)


if __name__ == "__main__":
    main()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd /root/browser-agent && ./venv/bin/python tests/test_profiles_ports.py`
Expected: `AttributeError: module 'profiles' has no attribute 'derived_ports'`

- [ ] **Step 3: Write minimal implementation**

In `profiles.py`, replace line 21 (`BASE_CDP     = 9322 ...`) with:

```python
BASE_CDP     = 9322                      # profile index 0 -> 9322 (the original 'main')
DISPLAY_BASE = 60                        # index 0 -> :60 (today's hardcoded default)
VNC_PORT_BASE = 5970
WS_PORT_BASE  = 6970
WS_PUBLIC_PORT_BASE = 6971
PORT_STRIDE   = 10                       # spacing between profiles' vnc/ws ports
MAX_PROFILES  = 10                       # displays :60-:69 - stops short of the unrelated
                                          # Xvfb :71 process on this box and gsc.py's :50/:51+
                                          # range (see config.py's DISPLAY comment). Raise
                                          # deliberately; check the new range is still clear.
```

Then add this function immediately after `cdp_port_for()` (after line 66, before `def list_profiles():`):

```python
def derived_ports(index):
    """All per-profile network/display identity, derived the same deterministic way cdp_port
    already was. One profile = one index = one full set of non-colliding ports/display."""
    if index >= MAX_PROFILES:
        raise ValueError(f"profile index {index} >= MAX_PROFILES={MAX_PROFILES} — display/port "
                          "ranges are pre-reserved; raise MAX_PROFILES deliberately (profiles.py) "
                          "and confirm the new range doesn't collide with anything else on the box.")
    return {
        "cdp_port":       BASE_CDP + index,
        "display":        f":{DISPLAY_BASE + index}",
        "vnc_port":       VNC_PORT_BASE + index * PORT_STRIDE,
        "ws_port":        WS_PORT_BASE + index * PORT_STRIDE,
        "ws_public_port": WS_PUBLIC_PORT_BASE + index * PORT_STRIDE,
    }
```

- [ ] **Step 4: Run test to verify it passes**

Run: `cd /root/browser-agent && ./venv/bin/python tests/test_profiles_ports.py`
Expected: `test_profiles_ports: 9 passed, 0 failed`

- [ ] **Step 5: No commit (no git repo) — proceed to Task 2**

---

### Task 2: Wire `derived_ports()` into `list_profiles()`/`activate()`; extend `config.set_active()`

**Files:**
- Modify: `config.py:141-150` (`set_active` signature + body)
- Modify: `profiles.py:69-84` (`list_profiles`), `profiles.py:1-12` (module docstring), `profiles.py:117-130` (`activate`)
- Test: Create `tests/test_config_set_active.py`

**Interfaces:**
- Consumes: `profiles.derived_ports(index)` from Task 1.
- Produces: `config.set_active(name, profile_dir, cdp_port, proxy_url, display, vnc_port, ws_port, ws_public_port)`; `profiles.list_profiles()` entries now also carry `display`, `vnc_port`, `ws_port`, `ws_public_port`; `profiles.activate(name)` return dict also carries those four keys.

- [ ] **Step 1: Write the failing test**

Create `tests/test_config_set_active.py`:

```python
"""#24: config.set_active() must repoint ALL eight per-profile fields (not just the four that
existed before per-profile displays/VNC) — CDP port+url, profile dir, proxy, display, and all
three VNC ports. Also: profiles.list_profiles()/activate() must merge in derived_ports() for a
real (throwaway) profile. Standalone - no live Chrome/CDP. Mutates the real profiles.json
briefly via a clearly-named throwaway profile; always cleaned up in `finally`."""
import sys, os, shutil
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config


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


def test_set_active_repoints_all_eight_fields(t):
    prev = (config.ACTIVE_PROFILE, config.PROFILE_DIR, config.CDP_PORT, config.CDP_URL,
            config.PROXY, config.DISPLAY, config.VNC_PORT, config.WS_PORT, config.WS_PUBLIC_PORT,
            config.CHROME_FLAGS)
    try:
        config.set_active("test-profile", "/tmp/test-profile-dir", 9399,
                           "socks5://127.0.0.1:20000", ":99", 5999, 6999, 6998)
        case(t, "#24 ACTIVE_PROFILE repointed", config.ACTIVE_PROFILE == "test-profile")
        case(t, "#24 PROFILE_DIR repointed", config.PROFILE_DIR == "/tmp/test-profile-dir")
        case(t, "#24 CDP_PORT repointed", config.CDP_PORT == 9399)
        case(t, "#24 CDP_URL rebuilt from the new CDP_PORT", config.CDP_URL == "http://127.0.0.1:9399")
        case(t, "#24 PROXY repointed", config.PROXY == "socks5://127.0.0.1:20000")
        case(t, "#24 DISPLAY repointed", config.DISPLAY == ":99")
        case(t, "#24 VNC_PORT repointed", config.VNC_PORT == 5999)
        case(t, "#24 WS_PORT repointed", config.WS_PORT == 6999)
        case(t, "#24 WS_PUBLIC_PORT repointed", config.WS_PUBLIC_PORT == 6998)
        case(t, "#24 CHROME_FLAGS rebuilt with the new CDP_PORT/PROFILE_DIR",
             "--remote-debugging-port=9399" in config.CHROME_FLAGS and
             "--user-data-dir=/tmp/test-profile-dir" in config.CHROME_FLAGS,
             detail=str(config.CHROME_FLAGS))
    finally:
        (config.ACTIVE_PROFILE, config.PROFILE_DIR, config.CDP_PORT, config.CDP_URL,
         config.PROXY, config.DISPLAY, config.VNC_PORT, config.WS_PORT, config.WS_PUBLIC_PORT,
         config.CHROME_FLAGS) = prev


def test_list_profiles_and_activate_merge_derived_ports(t):
    import profiles
    name = "_test_phase1_tmp"
    reg = profiles._load()
    if name in reg:
        reg.pop(name)
        profiles._save(reg)
    shutil.rmtree(profiles.profile_dir(name), ignore_errors=True)
    prev_active = profiles.get_active()

    try:
        profiles.add(name)
        info = profiles.list_profiles()[name]
        expected = profiles.derived_ports(info["index"])
        case(t, "#24 list_profiles merges derived_ports for a new profile",
             all(info[k] == expected[k] for k in expected), detail=str(info))

        activated = profiles.activate(name)
        case(t, "#24 activate() returns the full derived ports too",
             all(activated[k] == expected[k] for k in expected), detail=str(activated))
        case(t, "#24 activate() repoints config.DISPLAY to the derived value",
             config.DISPLAY == expected["display"])
    finally:
        reg = profiles._load()
        reg.pop(name, None)
        profiles._save(reg)
        shutil.rmtree(profiles.profile_dir(name), ignore_errors=True)
        profiles.activate(prev_active)


def main():
    t = Tally()
    test_set_active_repoints_all_eight_fields(t)
    test_list_profiles_and_activate_merge_derived_ports(t)
    print(f"\n{'='*48}\ntest_config_set_active: {t.passed} passed, {t.failed} failed")
    sys.exit(1 if t.failed else 0)


if __name__ == "__main__":
    main()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd /root/browser-agent && ./venv/bin/python tests/test_config_set_active.py`
Expected: `TypeError: set_active() takes 5 positional arguments but 9 were given`

- [ ] **Step 3: Write minimal implementation**

In `config.py`, replace lines 141-150 (`def set_active(...): ...`) with:

```python
def set_active(name, profile_dir, cdp_port, proxy_url, display, vnc_port, ws_port, ws_public_port):
    """Repoint the live config.* at one profile so the rest of the MCP (browser.py) drives it.
    Called by profiles.activate(); see profiles.py for the registry and derived_ports()."""
    global ACTIVE_PROFILE, PROFILE_DIR, CDP_PORT, CDP_URL, PROXY, CHROME_FLAGS
    global DISPLAY, VNC_PORT, WS_PORT, WS_PUBLIC_PORT
    ACTIVE_PROFILE = name
    PROFILE_DIR = profile_dir
    CDP_PORT = cdp_port
    CDP_URL = f"http://127.0.0.1:{cdp_port}"
    PROXY = proxy_url
    DISPLAY = display
    VNC_PORT = vnc_port
    WS_PORT = ws_port
    WS_PUBLIC_PORT = ws_public_port
    CHROME_FLAGS = build_chrome_flags()
```

In `profiles.py`, replace the module docstring (lines 1-12) with:

```python
"""Multi-profile registry for the browser-agent MCP.

Each profile = its own Chrome user-data-dir (isolated cookies / Google login), its own CDP port,
its own virtual display, and its own VNC port pair — all derived from a stable per-profile index
(derived_ports()) so nothing ever collides. Exactly ONE profile is 'active' *in this process* at
a time; activate(name) rewrites the live config.* values so every browser op in THIS process
transparently drives that profile. Because each Claude Code session gets its own server.py
process with its own in-memory config.*, different sessions can each activate a DIFFERENT
profile concurrently without racing — see browser.py's kill_profile()/profile_is_running() for
how the idle-autoclose sweep and admin_cli.py act on a profile without going through activate()
(which would disturb whichever profile the CALLING process is on). The active selection is
persisted to disk (the `active` file) so it survives MCP reconnects — you set it once, it sticks.
"""
```

Replace `list_profiles()` (lines 69-84) with:

```python
def list_profiles():
    """Registry as {name: {index, dir, cdp_port, display, vnc_port, ws_port, ws_public_port,
    proxy, exists, active}}."""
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
            "exists":   os.path.isdir(d) and bool(os.listdir(d)) if os.path.isdir(d) else False,
            "active":   name == active,
        }
    return out
```

Replace `activate()` (lines 117-130) with:

```python
def activate(name):
    """Point the live config.* at `name` (CDP port, display, VNC ports, proxy, on-disk dir).
    Does NOT (re)launch Chrome — the caller restarts the session so the next ensure() cold-starts
    this profile's Chrome on its own CDP port/display."""
    reg = _load()
    if name not in reg:
        raise KeyError(f"unknown profile {name!r} — add it first (browser_add_profile)")
    e = reg[name]
    ports = derived_ports(e.get("index", 0))
    px = e.get("proxy") or config.DEFAULT_PROXY
    os.makedirs(profile_dir(name), exist_ok=True)
    config.set_active(name, profile_dir(name), ports["cdp_port"], px, ports["display"],
                       ports["vnc_port"], ports["ws_port"], ports["ws_public_port"])
    _persist_active(name)
    log.info("activated profile %s | dir=%s cdp=%s display=%s vnc=%s ws=%s proxy=%s",
              name, profile_dir(name), ports["cdp_port"], ports["display"], ports["vnc_port"],
              ports["ws_port"], px)
    return {"name": name, "dir": profile_dir(name), "proxy": px, **ports}
```

- [ ] **Step 4: Run test to verify it passes**

Run: `cd /root/browser-agent && ./venv/bin/python tests/test_config_set_active.py`
Expected: `test_config_set_active: 13 passed, 0 failed`

Also re-run Task 1's test to confirm no regression: `./venv/bin/python tests/test_profiles_ports.py` → `9 passed, 0 failed`

- [ ] **Step 5: No commit (no git repo) — proceed to Task 3**

---

### Task 3: Cross-profile kill/probe functions in `browser.py`

**Files:**
- Modify: `browser.py` — add new module-level functions before `class Session:` (line 322); modify `Session.stop_vnc()` (currently lines 631-642)
- Test: Create `tests/test_kill_profile.py`

**Interfaces:**
- Produces: `browser.profile_is_running(ports: dict) -> bool`; `browser.kill_profile(profile_dir: str, ports: dict, keep_display: bool = True) -> None`. `ports` is always a `profiles.derived_ports()`-shaped dict (or `profiles.list_profiles()[name]`, which is a superset).

- [ ] **Step 1: Write the failing test**

Create `tests/test_kill_profile.py`:

```python
"""#25: kill_profile()/profile_is_running() must act on an explicit ports dict, never config.*
— this is what lets the idle sweep and admin_cli.py close a profile OTHER than whichever one
the calling process is currently on, without disturbing that process's own active profile.
subprocess is monkeypatched so this never touches real processes. Standalone - no live Chrome."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import browser
import config

FAKE_PORTS = {"cdp_port": 9399, "display": ":99", "vnc_port": 5999,
              "ws_port": 6999, "ws_public_port": 6998}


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


def test_kill_profile_uses_explicit_ports_not_config(t):
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        class _R:
            returncode = 1
        return _R()

    orig_run, orig_cdp_port = browser.subprocess.run, config.CDP_PORT
    browser.subprocess.run = fake_run
    config.CDP_PORT = 1111   # deliberately different from FAKE_PORTS — proves kill_profile
                             # ignores config.* entirely and only uses the passed dict
    try:
        browser.kill_profile("/tmp/fake-profile-dir", FAKE_PORTS, keep_display=True)
    finally:
        browser.subprocess.run, config.CDP_PORT = orig_run, orig_cdp_port

    joined = [" ".join(c) for c in calls]
    case(t, "#25 kills by the PASSED cdp_port (9399), not config.CDP_PORT (1111)",
         any("remote-debugging-port=9399" in c for c in joined), detail=str(joined))
    case(t, "#25 kills by the passed profile_dir",
         any("user-data-dir=/tmp/fake-profile-dir" in c for c in joined), detail=str(joined))
    case(t, "#25 kills by the passed vnc_port", any("rfbport 5999" in c for c in joined), detail=str(joined))
    case(t, "#25 kills by the passed ws_port", any("127.0.0.1:6999" in c for c in joined), detail=str(joined))
    case(t, "#25 kills by the passed ws_public_port", any("0.0.0.0:6998" in c for c in joined), detail=str(joined))
    case(t, "#25 keep_display=True never touches Xvfb",
         not any("Xvfb" in c for c in joined), detail=str(joined))


def test_kill_profile_keep_display_false_kills_xvfb(t):
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        class _R:
            returncode = 1
        return _R()

    orig_run = browser.subprocess.run
    browser.subprocess.run = fake_run
    try:
        browser.kill_profile("/tmp/fake-profile-dir", FAKE_PORTS, keep_display=False)
    finally:
        browser.subprocess.run = orig_run

    joined = [" ".join(c) for c in calls]
    case(t, "#25 keep_display=False kills Xvfb on the passed display",
         any("Xvfb :99" in c for c in joined), detail=str(joined))


def test_profile_is_running_probes_passed_cdp_port(t):
    case(t, "#25 profile_is_running returns False for an unreachable cdp_port",
         browser.profile_is_running(FAKE_PORTS) is False)


def main():
    t = Tally()
    test_kill_profile_uses_explicit_ports_not_config(t)
    test_kill_profile_keep_display_false_kills_xvfb(t)
    test_profile_is_running_probes_passed_cdp_port(t)
    print(f"\n{'='*48}\ntest_kill_profile: {t.passed} passed, {t.failed} failed")
    sys.exit(1 if t.failed else 0)


if __name__ == "__main__":
    main()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd /root/browser-agent && ./venv/bin/python tests/test_kill_profile.py`
Expected: `AttributeError: module 'browser' has no attribute 'kill_profile'`

- [ ] **Step 3: Write minimal implementation**

In `browser.py`, insert this block immediately before `class Session:` (line 322):

```python
# ---------- cross-profile process control (no live Session/Playwright connection needed) ----------
# Used by server.py's idle-sweep and admin_cli.py to act on a profile OTHER than whichever one
# this process is currently "on" — must never go through profiles.activate()/config.set_active(),
# which would repoint THIS process's own active-profile pointer. Session.stop_vnc() calls the
# same _pkill_vnc() helper with config.*-derived values for "close whatever I'm currently on".

def profile_is_running(ports):
    """True if a profile's Chrome (CDP) is reachable. `ports` = a profiles.derived_ports() dict."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{ports['cdp_port']}/json/version", timeout=2) as r:
            return r.status == 200
    except Exception:
        return False


def _pkill_vnc(vnc_port, ws_port, ws_public_port):
    subprocess.run(["pkill", "-f", f"rfbport {vnc_port}"], check=False)
    subprocess.run(["pkill", "-f", f"127.0.0.1:{ws_port}"], check=False)
    subprocess.run(["pkill", "-f", f"0.0.0.0:{ws_public_port}"], check=False)


def kill_profile(profile_dir, ports, keep_display=True):
    """Tear down ONE profile's Chrome + VNC by pattern-match only. `ports` = a
    profiles.derived_ports() dict. Safe to call for a profile this process never activated —
    does not touch config.*, does not require a live connection."""
    subprocess.run(["pkill", "-f", f"remote-debugging-port={ports['cdp_port']}"], check=False)
    subprocess.run(["pkill", "-f", f"user-data-dir={profile_dir}"], check=False)
    _pkill_vnc(ports["vnc_port"], ports["ws_port"], ports["ws_public_port"])
    if not keep_display:
        subprocess.run(["pkill", "-f", f"Xvfb {ports['display']}"], check=False)
```

Then replace `Session.stop_vnc()` (currently lines 631-642) with:

```python
    def stop_vnc(self):
        for p in self._vnc_procs:
            try:
                os.killpg(os.getpgid(p.pid), signal.SIGTERM)
            except Exception as e:
                log.warning("stop_vnc: %s", e)
        self._vnc_procs = []
        _pkill_vnc(config.VNC_PORT, config.WS_PORT, config.WS_PUBLIC_PORT)
        log.info("VNC torn down")
```

- [ ] **Step 4: Run test to verify it passes**

Run: `cd /root/browser-agent && ./venv/bin/python tests/test_kill_profile.py`
Expected: `test_kill_profile: 8 passed, 0 failed`

Also sanity-check `browser.py` still imports and `Session.stop_vnc()`'s refactor didn't break syntax:
`./venv/bin/python -c "import browser; print('OK')"` → `OK`

- [ ] **Step 5: No commit (no git repo) — proceed to Task 4**

---

### Task 4: `profiles.rename()` / `profiles.delete()`

**Files:**
- Modify: `profiles.py` — add `import browser` near the top imports (line 13-14), add `rename()`/`delete()` after `activate()` (after the function added in Task 2)
- Test: Create `tests/test_profiles_crud.py`

**Interfaces:**
- Consumes: `browser.profile_is_running(ports)` from Task 3; `profiles.derived_ports(index)` from Task 1.
- Produces: `profiles.rename(old: str, new: str) -> dict` (raises `KeyError` if `old` missing or `new` exists; raises `RuntimeError` if `old` is running); `profiles.delete(name: str, force: bool = False) -> None` (raises `KeyError` if missing; raises `RuntimeError` if running and not `force`).

- [ ] **Step 1: Write the failing test**

Create `tests/test_profiles_crud.py`:

```python
"""#26: profiles.rename()/delete() must refuse when the profile is currently running (checked
via browser.profile_is_running, mocked here — never touches real Chrome), and must correctly
move/remove on-disk state + registry entries + the persisted active-profile pointer when
allowed. Uses throwaway registry entries (_test_phase1_crud_*) and restores prior state; safe to
run against the real profiles.json. Standalone - no live Chrome/CDP."""
import sys, os, shutil
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import profiles
import browser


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


def _cleanup(*names):
    reg = profiles._load()
    changed = False
    for n in names:
        if n in reg:
            shutil.rmtree(profiles.profile_dir(n), ignore_errors=True)
            del reg[n]
            changed = True
    if changed:
        profiles._save(reg)


def test_rename_refuses_while_running(t):
    _cleanup("_test_phase1_crud_a", "_test_phase1_crud_b")
    profiles.add("_test_phase1_crud_a")
    orig = browser.profile_is_running
    browser.profile_is_running = lambda ports: True   # pretend it's running
    try:
        raised = False
        try:
            profiles.rename("_test_phase1_crud_a", "_test_phase1_crud_b")
        except RuntimeError:
            raised = True
        case(t, "#26 rename refuses a currently-running profile", raised)
    finally:
        browser.profile_is_running = orig
        _cleanup("_test_phase1_crud_a", "_test_phase1_crud_b")


def test_rename_moves_dir_and_registry(t):
    _cleanup("_test_phase1_crud_a", "_test_phase1_crud_b")
    profiles.add("_test_phase1_crud_a")
    orig = browser.profile_is_running
    browser.profile_is_running = lambda ports: False
    try:
        result = profiles.rename("_test_phase1_crud_a", "_test_phase1_crud_b")
        reg = profiles._load()
        case(t, "#26 rename removes the old registry key", "_test_phase1_crud_a" not in reg)
        case(t, "#26 rename adds the new registry key", "_test_phase1_crud_b" in reg)
        case(t, "#26 rename moves the on-disk dir",
             os.path.isdir(profiles.profile_dir("_test_phase1_crud_b")))
        case(t, "#26 rename returns the new profile's derived ports",
             "cdp_port" in result and "display" in result, detail=str(result))
    finally:
        browser.profile_is_running = orig
        _cleanup("_test_phase1_crud_a", "_test_phase1_crud_b")


def test_delete_refuses_while_running(t):
    _cleanup("_test_phase1_crud_a")
    profiles.add("_test_phase1_crud_a")
    orig = browser.profile_is_running
    browser.profile_is_running = lambda ports: True
    try:
        raised = False
        try:
            profiles.delete("_test_phase1_crud_a")
        except RuntimeError:
            raised = True
        case(t, "#26 delete refuses a currently-running profile", raised)
    finally:
        browser.profile_is_running = orig
        _cleanup("_test_phase1_crud_a")


def test_delete_removes_dir_and_registry(t):
    _cleanup("_test_phase1_crud_a")
    profiles.add("_test_phase1_crud_a")
    orig = browser.profile_is_running
    browser.profile_is_running = lambda ports: False
    try:
        profiles.delete("_test_phase1_crud_a")
        reg = profiles._load()
        case(t, "#26 delete removes the registry key", "_test_phase1_crud_a" not in reg)
        case(t, "#26 delete removes the on-disk dir",
             not os.path.isdir(profiles.profile_dir("_test_phase1_crud_a")))
    finally:
        browser.profile_is_running = orig
        _cleanup("_test_phase1_crud_a")


def main():
    t = Tally()
    test_rename_refuses_while_running(t)
    test_rename_moves_dir_and_registry(t)
    test_delete_refuses_while_running(t)
    test_delete_removes_dir_and_registry(t)
    print(f"\n{'='*48}\ntest_profiles_crud: {t.passed} passed, {t.failed} failed")
    sys.exit(1 if t.failed else 0)


if __name__ == "__main__":
    main()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd /root/browser-agent && ./venv/bin/python tests/test_profiles_crud.py`
Expected: `AttributeError: module 'profiles' has no attribute 'rename'`

- [ ] **Step 3: Write minimal implementation**

In `profiles.py`, change the import line (currently `import os, re, json, logging` / `import config`) to also import `browser`:

```python
import os, re, json, logging, shutil
import config
import browser
```

(This is safe — `browser.py` imports only `config, proxy`, neither of which imports `profiles` or `browser`, so there's no circular import.)

Then add these two functions after `activate()`:

```python
def rename(old, new):
    """Rename a profile: move its on-disk dir, update the registry key, and carry over the
    persisted 'last active' pointer if `old` was it. Refuses if `old` is currently running (its
    Chrome must be closed first — see admin_cli.py's `close` command / browser.profile_is_running)."""
    reg = _load()
    if old not in reg:
        raise KeyError(f"unknown profile {old!r}")
    if new in reg:
        raise KeyError(f"a profile named {new!r} already exists")
    ports = derived_ports(reg[old].get("index", 0))
    if browser.profile_is_running(ports):
        raise RuntimeError(f"profile {old!r} is currently running — close it first")
    old_dir, new_dir = profile_dir(old), os.path.join(PROFILES_DIR, _safe_dir(new))
    if os.path.isdir(old_dir):
        os.rename(old_dir, new_dir)
    entry = reg.pop(old)
    entry["dir"] = _safe_dir(new)
    reg[new] = entry
    _save(reg)
    if get_active() == old:
        _persist_active(new)
    log.info("renamed profile %s -> %s", old, new)
    return {"name": new, "dir": new_dir, **derived_ports(entry.get("index", 0))}


def delete(name, force=False):
    """Remove a profile from the registry and delete its on-disk dir. Refuses if it's currently
    running unless force=True (admin_cli.py's `delete` requires an explicit --yes AND still
    checks running state itself before calling this)."""
    reg = _load()
    if name not in reg:
        raise KeyError(f"unknown profile {name!r}")
    ports = derived_ports(reg[name].get("index", 0))
    if not force and browser.profile_is_running(ports):
        raise RuntimeError(f"profile {name!r} is currently running — close it first")
    shutil.rmtree(profile_dir(name), ignore_errors=True)
    del reg[name]
    _save(reg)
    if get_active() == name:
        _persist_active("main" if "main" in reg else next(iter(reg), "main"))
    log.info("deleted profile %s", name)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `cd /root/browser-agent && ./venv/bin/python tests/test_profiles_crud.py`
Expected: `test_profiles_crud: 6 passed, 0 failed`

Also re-run Tasks 1-3's tests to confirm no regression:
```
./venv/bin/python tests/test_profiles_ports.py
./venv/bin/python tests/test_config_set_active.py
./venv/bin/python tests/test_kill_profile.py
```
Expected: all still fully passing.

- [ ] **Step 5: No commit (no git repo) — proceed to Task 5**

---

### Task 5: Idle-autoclose becomes a per-profile sweep in `server.py`

**Files:**
- Modify: `server.py:21-100` (the entire idle-tracking section — constants through `_idle_watchdog()`)
- Modify: `server.py:1848-1867` (`browser_idle_autoclose` tool — remove `_idle_closed` references)
- Modify: `tests/test_idle.py` (rewrite for the new API — requires live Chrome to actually run; see Step 5 note)
- Create: `tests/test_idle_sweep.py` (standalone, no live Chrome — the primary automated proof)
- Delete: `tests/test_idle_shared_activity.py` (superseded by `test_idle_sweep.py`)

**Interfaces:**
- Consumes: `profiles.list_profiles()` (Task 2), `browsermod.profile_is_running()`/`kill_profile()` (Task 3).
- Produces: `server._activity_file_for(profile_name) -> str`; `server._touch_activity(ts=None)` (now profile-keyed, no `profile_name` param — always writes for `config.ACTIVE_PROFILE`); `server._last_activity() -> float` (unchanged signature/semantics, now profile-keyed internally); `server._idle_check_once() -> list[str]` (changed from `-> bool`: now returns the list of profile names closed this tick, `[]` if none). `server._idle_closed` **removed** — do not reference it anywhere after this task.

**Known inherited limitation (not fixed in Phase 1, document via code comment):** `_idle_autoclose_enabled` is still a per-process flag. If process A disables it to protect a long-running task, but process B (an unrelated session) has it enabled, B's own sweep tick can still close A's profile if A hasn't called a tool in 30 minutes — B's sweep has no way to know A asked for an exemption. This gap already existed before Phase 1 (in the single-shared-resource design); Phase 1 does not change this. Out of scope per the approved spec's non-goals.

- [ ] **Step 1: Write the failing test (standalone sweep proof)**

Create `tests/test_idle_sweep.py`:

```python
"""#27: the idle sweep must (a) close a profile that's running+idle, (b) skip one that's
running+recently-active, (c) skip one that isn't running at all, and (d) NEVER call
profiles.activate() / touch config.ACTIVE_PROFILE while sweeping a DIFFERENT profile than
whichever this process is on. profiles.list_profiles()/browser.profile_is_running/kill_profile
are all monkeypatched — standalone, no live Chrome/CDP. Supersedes test_idle_shared_activity.py
(2026-07-11), which tested the old single-global-clock mechanism this replaces."""
import sys, os, time, asyncio
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import config
import server as srv

FAKE_PROFILES = {
    "profile-a-idle":  {"cdp_port": 9401, "display": ":81", "vnc_port": 6001, "ws_port": 6002, "ws_public_port": 6003},
    "profile-b-fresh": {"cdp_port": 9402, "display": ":82", "vnc_port": 6004, "ws_port": 6005, "ws_public_port": 6006},
    "profile-c-down":  {"cdp_port": 9403, "display": ":83", "vnc_port": 6007, "ws_port": 6008, "ws_public_port": 6009},
}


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


async def main():
    t = Tally()

    prev_list_profiles = srv.profiles.list_profiles
    prev_is_running = srv.browsermod.profile_is_running
    prev_kill = srv.browsermod.kill_profile
    prev_active = config.ACTIVE_PROFILE
    prev_enabled = srv._idle_autoclose_enabled

    old = time.time() - (config.IDLE_TIMEOUT_SECONDS + 5)
    fresh = time.time()

    for name, ts in (("profile-a-idle", old), ("profile-b-fresh", fresh), ("profile-c-down", old)):
        with open(srv._activity_file_for(name), "w") as f:
            f.write(repr(ts))

    killed = []
    srv.profiles.list_profiles = lambda: FAKE_PROFILES
    srv.browsermod.profile_is_running = lambda ports: ports["cdp_port"] != 9403   # c is "down"
    srv.browsermod.kill_profile = lambda profile_dir, ports, keep_display=True: killed.append(ports["cdp_port"])
    config.ACTIVE_PROFILE = "profile-b-fresh"   # this process is "on" b — must never be disturbed
    srv._idle_autoclose_enabled = True

    try:
        closed = await srv._idle_check_once()
        case(t, "#27 closes the idle+running profile", "profile-a-idle" in closed, detail=str(closed))
        case(t, "#27 does not close the recently-active profile", "profile-b-fresh" not in closed, detail=str(closed))
        case(t, "#27 does not close the not-running profile", "profile-c-down" not in closed, detail=str(closed))
        case(t, "#27 kill_profile was called exactly once (profile-a-idle only)",
             killed == [9401], detail=str(killed))
        case(t, "#27 sweeping a different profile never touches config.ACTIVE_PROFILE",
             config.ACTIVE_PROFILE == "profile-b-fresh")
    finally:
        srv.profiles.list_profiles = prev_list_profiles
        srv.browsermod.profile_is_running = prev_is_running
        srv.browsermod.kill_profile = prev_kill
        config.ACTIVE_PROFILE = prev_active
        srv._idle_autoclose_enabled = prev_enabled
        for name in FAKE_PROFILES:
            try:
                os.remove(srv._activity_file_for(name))
            except OSError:
                pass

    print(f"\n{'='*48}\ntest_idle_sweep: {t.passed} passed, {t.failed} failed")
    sys.exit(1 if t.failed else 0)


if __name__ == "__main__":
    asyncio.run(main())
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd /root/browser-agent && ./venv/bin/python tests/test_idle_sweep.py`
Expected: `AttributeError: module 'server' has no attribute '_activity_file_for'`

- [ ] **Step 3: Write minimal implementation**

In `server.py`, replace the entire block from line 21 (`# ---------- idle auto-close ...`) through line 100 (end of `_idle_watchdog()`) with:

```python
# ---------- idle auto-close (toggleable via browser_idle_autoclose tool) ----------
# Every MCP tool call funnels through FastMCP.call_tool (registered once, in the SDK's
# _setup_handlers(), as the low-level server's call-tool handler) — patching it at the CLASS
# level, before the FastMCP instance below is constructed, gives one choke point that sees ALL
# tools, including the handful that bypass guard() (e.g. browser_status). Hooking guard() instead
# would miss those. (2026-07-10)
#
# Activity is tracked PER PROFILE (one file per profile name), not as a single global timestamp:
# one server.py process spawns per open Claude Code / MCP client session, and different sessions
# can each be active on a DIFFERENT profile at once (2026-07-12, multi-profile phase 1). The
# watchdog sweeps every REGISTERED profile each tick and closes only the ones that are actually
# idle, using each profile's own activity file — it never calls profiles.activate(), so sweeping
# never disturbs whichever profile THIS process's own Claude session is on.
#
# Known limitation (inherited from the 2026-07-10 design, not fixed here): _idle_autoclose_enabled
# is still per-process. If this process disables it to protect a long task, an unrelated sibling
# process's own sweep tick (if IT has autoclose enabled) can still close this process's active
# profile after 30 idle minutes — it has no way to know this process asked for an exemption.
_last_activity_ts = time.time()
_idle_autoclose_enabled = True

_orig_fastmcp_call_tool = FastMCP.call_tool


def _activity_file_for(profile_name):
    return f"{config.ACTIVITY_FILE}.{profile_name}"


def _touch_activity(ts=None):
    """Record activity for THIS process's own active profile (config.ACTIVE_PROFILE) — both
    in-process and in that profile's shared activity file, so sibling processes on the SAME
    profile see it too."""
    global _last_activity_ts
    _last_activity_ts = ts if ts is not None else time.time()
    try:
        with open(_activity_file_for(config.ACTIVE_PROFILE), "w") as f:
            f.write(repr(_last_activity_ts))
    except OSError:
        pass


def _read_activity(profile_name):
    """Last known activity timestamp for `profile_name`, or None if it has none on record."""
    try:
        return float(open(_activity_file_for(profile_name)).read().strip())
    except (OSError, ValueError):
        return None


def _last_activity():
    """Most recent activity on THIS process's own active profile, across every process that has
    also been on it: this process's own timestamp, or the shared file's if more recent."""
    shared = _read_activity(config.ACTIVE_PROFILE)
    if shared is None:
        return _last_activity_ts
    return max(shared, _last_activity_ts)


async def _call_tool_tracked(self, name, arguments):
    _touch_activity()
    return await _orig_fastmcp_call_tool(self, name, arguments)


FastMCP.call_tool = _call_tool_tracked


async def _idle_check_once():
    """One sweep tick: close every REGISTERED profile that is running AND idle past
    IDLE_TIMEOUT_SECONDS, using each profile's own activity file. Never calls
    profiles.activate() — must not disturb config.ACTIVE_PROFILE (whichever profile THIS
    process's own Claude session is actually on). Returns the list of profile names closed."""
    if not _idle_autoclose_enabled:
        return []
    closed = []
    for name, info in profiles.list_profiles().items():
        ports = {k: info[k] for k in ("cdp_port", "display", "vnc_port", "ws_port", "ws_public_port")}
        if not browsermod.profile_is_running(ports):
            continue
        last = _read_activity(name)
        idle_for = (time.time() - last) if last is not None else float("inf")
        if idle_for < config.IDLE_TIMEOUT_SECONDS:
            continue
        log.info("idle_watchdog: %.0fs since last tool call on profile %r (>= %ds) — closing it",
                  idle_for, name, config.IDLE_TIMEOUT_SECONDS)
        try:
            if name == config.ACTIVE_PROFILE:
                async with sess.lock:
                    browsermod.kill_profile(profiles.profile_dir(name), info, keep_display=True)
            else:
                browsermod.kill_profile(profiles.profile_dir(name), info, keep_display=True)
        except Exception:
            log.exception("idle_watchdog: closing profile %r failed", name)
            continue
        closed.append(name)
    return closed


async def _idle_watchdog():
    """Background loop (started via the lifespan= below): sweeps every registered profile every
    IDLE_CHECK_INTERVAL_SECONDS and closes any that have gone idle — same effect as calling
    browser_stop() on just that profile. This is what lets a profile's public, unauthenticated VNC
    view stay closed by default instead of sitting open indefinitely."""
    while True:
        await asyncio.sleep(config.IDLE_CHECK_INTERVAL_SECONDS)
        await _idle_check_once()
```

Then find `browser_idle_autoclose` (currently around line 1848-1867) and replace its body:

```python
@mcp.tool()
async def browser_idle_autoclose(enabled: bool) -> dict:
    """Turn the 30-minute idle auto-close on/off. When ON (the default), any REGISTERED profile
    that goes IDLE_TIMEOUT_SECONDS (30 min) without a tool call gets its Chrome + both VNC
    endpoints closed automatically — same effect as browser_stop() on just that profile. Turn
    this OFF before starting a long-running task that has quiet gaps between tool calls (e.g.
    waiting on an external process) so it doesn't get killed out from under you, then turn it
    back ON when done. Re-enabling resets the idle clock to now for THIS process's active
    profile, so you always get a fresh 30 minutes before it can fire — turning it on never
    instantly closes something that was merely idle while it was off."""
    global _idle_autoclose_enabled
    _idle_autoclose_enabled = enabled
    if enabled:
        _touch_activity()
    return {
        "ok": True,
        "idle_autoclose_enabled": _idle_autoclose_enabled,
        "idle_timeout_seconds": config.IDLE_TIMEOUT_SECONDS,
    }
```

(`browser_status`'s `idle_seconds` line at server.py:1468 — `"idle_seconds": round(time.time() - _last_activity()),` — needs no change; `_last_activity()` keeps the same name/signature.)

Delete the superseded test: `rm tests/test_idle_shared_activity.py`

- [ ] **Step 4: Run test to verify it passes**

Run: `cd /root/browser-agent && ./venv/bin/python tests/test_idle_sweep.py`
Expected: `test_idle_sweep: 5 passed, 0 failed`

Sanity-check imports: `./venv/bin/python -c "import server; print('OK')"` → `OK` (this will log a profile-activation line — expected, matches existing behavior).

- [ ] **Step 5: Update `tests/test_idle.py` for the new API (requires live Chrome to run — see note)**

Replace the full contents of `tests/test_idle.py` with:

```python
"""#20 (updated 2026-07-12 for the per-profile sweep, #21/#25): idle auto-close toggle + watchdog
sweep-tick logic on the ACTIVE profile. browser.kill_profile is monkeypatched to a call-recorder
so this test never kills the real shared Chrome. _idle_check_once() now returns a LIST of closed
profile names (not a bool) since it sweeps every registered profile each tick; see
test_idle_sweep.py for the multi-profile sweep behavior itself (standalone, no live Chrome)."""
import sys, os, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from server_harness import run_server, case
import config


async def test(srv, page, t):
    try:
        # --- toggle tool ---
        r_off = await srv.browser_idle_autoclose(False)
        await case(t, "#20 toggle off reports disabled",
                   r_off == {"ok": True, "idle_autoclose_enabled": False,
                             "idle_timeout_seconds": config.IDLE_TIMEOUT_SECONDS},
                   detail=str(r_off))

        srv._touch_activity(time.time() - 999999)   # force "very idle" while disabled
        closed = await srv._idle_check_once()
        await case(t, "#20 disabled sweep never fires even when very idle", closed == [])

        r_on = await srv.browser_idle_autoclose(True)
        await case(t, "#20 toggle on reports enabled", r_on["idle_autoclose_enabled"] is True)
        await case(t, "#20 re-enabling resets the idle clock to ~now",
                   time.time() - srv._last_activity() < 2)

        # --- status surfaces idle fields ---
        st = await srv.browser_status()
        await case(t, "#20 status carries idle fields",
                   {"idle_autoclose_enabled", "idle_seconds", "idle_timeout_seconds"} <= set(st.keys()),
                   detail=str(list(st.keys())))

        # --- sweep trigger path on the active profile (kill_profile monkeypatched — never
        #     touches the real Chrome) ---
        calls = []

        def fake_kill_profile(profile_dir, ports, keep_display=True):
            calls.append((profile_dir, ports.get("cdp_port"), keep_display))

        orig_kill = srv.browsermod.kill_profile
        srv.browsermod.kill_profile = fake_kill_profile
        try:
            srv._touch_activity(time.time() - (config.IDLE_TIMEOUT_SECONDS + 5))
            closed = await srv._idle_check_once()
            await case(t, "#20 sweep closes the active profile once idle >= timeout",
                       closed == [config.ACTIVE_PROFILE], detail=str(closed))
            await case(t, "#20 sweep calls kill_profile with keep_display=True",
                       len(calls) == 1 and calls[0][2] is True, detail=str(calls))

            # kill_profile is mocked, so profile_is_running() still reports it as "running" — the
            # sweep would keep re-selecting it every tick as long as activity stays stale.
            # Simulate fresh activity to stop it, matching how a real close (profile_is_running
            # -> False) would naturally stop the sweep from re-selecting it.
            srv._touch_activity()
            closed2 = await srv._idle_check_once()
            await case(t, "#20 sweep does not re-close once activity is fresh again",
                       closed2 == [], detail=str(closed2))

            await srv.browser_idle_autoclose(False)
            srv._touch_activity(time.time() - (config.IDLE_TIMEOUT_SECONDS + 5))
            closed3 = await srv._idle_check_once()
            await case(t, "#20 disabling suppresses the sweep even past the idle threshold",
                       closed3 == [], detail=str(closed3))
        finally:
            srv.browsermod.kill_profile = orig_kill
    finally:
        srv._idle_autoclose_enabled = True
        srv._touch_activity()


if __name__ == "__main__":
    run_server(test, load_fixture=False)
```

**Note (do not skip silently — flag to the user instead):** this test connects to the real shared Chrome via CDP (`server_harness.run_server`). Do not run it against the live production browser without checking `browser_status` first to confirm no other Claude Code session is mid-task. If the browser is idle/closed, running this test will cold-start it (same cost as any real tool call). Treat this step as **manual verification**, not part of the automated regression gate in Task 7.

- [ ] **Step 6: No commit (no git repo) — proceed to Task 6**

---

### Task 6: `admin_cli.py`

**Files:**
- Create: `admin_cli.py` (repo root, alongside `taskgen.py`/`smoke.py`)
- Test: Create `tests/test_admin_cli.py`

**Interfaces:**
- Consumes: `profiles.list_profiles()`/`add()`/`rename()`/`delete()`/`activate()` (Tasks 1, 2, 4), `browser.profile_is_running()`/`kill_profile()`/`Session` (Task 3, existing).
- Produces: CLI subcommands `list`, `create NAME [--proxy URL]`, `rename OLD NEW`, `delete NAME [--yes]`, `wake NAME`, `close NAME`. This is the seam Phase 2's dashboard will call into (out of scope here).

- [ ] **Step 1: Write the failing test**

Create `tests/test_admin_cli.py`:

```python
"""#28: admin_cli.py subcommands, exercised as a real subprocess (argparse dispatch + JSON
output), using a throwaway profile name so it's safe against the real profiles.json. `wake` is
NOT covered here — it launches a real Chrome/Xvfb/Playwright session and needs the residential
proxy up; verify it manually (`./venv/bin/python admin_cli.py wake <name>`) after this suite
passes. `close` IS covered — pattern-match pkill on a never-started profile is a harmless no-op.
Standalone otherwise - no live Chrome/CDP."""
import sys, os, json, subprocess, shutil
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import profiles

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PY = os.path.join(ROOT, "venv", "bin", "python3")
NAME = "_test_phase1_cli"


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


def run(*args):
    return subprocess.run([PY, os.path.join(ROOT, "admin_cli.py"), *args],
                           capture_output=True, text=True, cwd=ROOT)


def cleanup():
    reg = profiles._load()
    for n in (NAME, f"{NAME}_renamed"):
        reg.pop(n, None)
    profiles._save(reg)
    shutil.rmtree(profiles.profile_dir(NAME), ignore_errors=True)
    shutil.rmtree(profiles.profile_dir(f"{NAME}_renamed"), ignore_errors=True)


def main():
    t = Tally()
    cleanup()
    try:
        r = run("create", NAME)
        case(t, "#28 create exits 0", r.returncode == 0, detail=r.stderr)
        created = json.loads(r.stdout)
        case(t, "#28 create returns the new profile's index", "index" in created, detail=r.stdout)

        r = run("list")
        listed = json.loads(r.stdout)
        case(t, "#28 list includes the new profile with a running flag",
             NAME in listed and "running" in listed[NAME], detail=r.stdout)
        case(t, "#28 list reports the never-started profile as not running",
             listed[NAME]["running"] is False, detail=r.stdout)

        r = run("close", NAME)
        case(t, "#28 close on a never-started profile is a harmless no-op", r.returncode == 0, detail=r.stderr)

        r = run("delete", NAME)
        case(t, "#28 delete without --yes refuses (exit != 0)", r.returncode != 0)

        r = run("rename", NAME, f"{NAME}_renamed")
        case(t, "#28 rename exits 0", r.returncode == 0, detail=r.stderr)
        case(t, "#28 rename moved the on-disk dir",
             os.path.isdir(profiles.profile_dir(f"{NAME}_renamed")))

        r = run("delete", f"{NAME}_renamed", "--yes")
        case(t, "#28 delete --yes exits 0", r.returncode == 0, detail=r.stderr)
        case(t, "#28 delete --yes removed the registry entry",
             f"{NAME}_renamed" not in profiles._load())
    finally:
        cleanup()

    print(f"\n{'='*48}\ntest_admin_cli: {t.passed} passed, {t.failed} failed")
    sys.exit(1 if t.failed else 0)


if __name__ == "__main__":
    main()
```

- [ ] **Step 2: Run test to verify it fails**

Run: `cd /root/browser-agent && ./venv/bin/python tests/test_admin_cli.py`
Expected: `FileNotFoundError` or a non-zero exit from `run()` because `admin_cli.py` doesn't exist yet — inspect `r.stderr` if the assertion output isn't self-evident (e.g. `python3: can't open file '.../admin_cli.py': [Errno 2] No such file or directory`).

- [ ] **Step 3: Write minimal implementation**

Create `admin_cli.py`:

```python
#!/usr/bin/env python3
"""Admin CLI for browser-agent profiles — the seam the Phase 2 Node dashboard calls into.
Each invocation is a fresh, short-lived process, so (unlike server.py's idle sweep) it's always
safe for `wake` to call profiles.activate(). `close`/`list` deliberately do NOT activate — see
profiles.py's rename()/delete() and browser.kill_profile() for why."""
import argparse, asyncio, json, sys
import profiles
import browser


def cmd_list(args):
    out = profiles.list_profiles()
    for name, info in out.items():
        ports = {k: info[k] for k in ("cdp_port", "display", "vnc_port", "ws_port", "ws_public_port")}
        info["running"] = browser.profile_is_running(ports)
    print(json.dumps(out, indent=2))


def cmd_create(args):
    print(json.dumps(profiles.add(args.name, proxy_url=args.proxy), indent=2))


def cmd_rename(args):
    print(json.dumps(profiles.rename(args.old, args.new), indent=2))


def cmd_delete(args):
    if not args.yes:
        print("refusing to delete without --yes", file=sys.stderr)
        sys.exit(1)
    profiles.delete(args.name)
    print(json.dumps({"ok": True, "deleted": args.name}))


def cmd_wake(args):
    profiles.activate(args.name)
    asyncio.run(browser.Session().ensure())
    print(json.dumps({"ok": True, "woke": args.name}))


def cmd_close(args):
    info = profiles.list_profiles().get(args.name)
    if info is None:
        print(f"unknown profile {args.name!r}", file=sys.stderr)
        sys.exit(1)
    ports = {k: info[k] for k in ("cdp_port", "display", "vnc_port", "ws_port", "ws_public_port")}
    browser.kill_profile(profiles.profile_dir(args.name), ports, keep_display=True)
    print(json.dumps({"ok": True, "closed": args.name}))


def main():
    p = argparse.ArgumentParser(description="browser-agent profile admin CLI")
    sub = p.add_subparsers(dest="command", required=True)

    sub.add_parser("list").set_defaults(func=cmd_list)

    p_create = sub.add_parser("create")
    p_create.add_argument("name")
    p_create.add_argument("--proxy", default=None)
    p_create.set_defaults(func=cmd_create)

    p_rename = sub.add_parser("rename")
    p_rename.add_argument("old")
    p_rename.add_argument("new")
    p_rename.set_defaults(func=cmd_rename)

    p_delete = sub.add_parser("delete")
    p_delete.add_argument("name")
    p_delete.add_argument("--yes", action="store_true")
    p_delete.set_defaults(func=cmd_delete)

    p_wake = sub.add_parser("wake")
    p_wake.add_argument("name")
    p_wake.set_defaults(func=cmd_wake)

    p_close = sub.add_parser("close")
    p_close.add_argument("name")
    p_close.set_defaults(func=cmd_close)

    args = p.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()
```

- [ ] **Step 4: Run test to verify it passes**

Run: `cd /root/browser-agent && ./venv/bin/python tests/test_admin_cli.py`
Expected: `test_admin_cli: 9 passed, 0 failed`

- [ ] **Step 5: No commit (no git repo) — proceed to Task 7**

---

### Task 7: Full regression pass + refresh the graphify graph

**Files:** None new — verification only.

- [ ] **Step 1: Byte-compile every touched/created Python file**

Run:
```
cd /root/browser-agent && ./venv/bin/python -m py_compile profiles.py config.py browser.py server.py admin_cli.py
```
Expected: no output, exit 0.

- [ ] **Step 2: Run every standalone test from this plan together**

Run:
```
cd /root/browser-agent
for f in tests/test_profiles_ports.py tests/test_config_set_active.py tests/test_kill_profile.py \
         tests/test_profiles_crud.py tests/test_idle_sweep.py tests/test_admin_cli.py \
         tests/test_xvfb_poll.py; do
  echo "=== $f ==="; ./venv/bin/python "$f" || exit 1
done
```
Expected: every file prints `... passed, 0 failed` and the loop completes without `exit 1` firing.

- [ ] **Step 3: Confirm `profiles.json`/`active` file are unchanged from before this plan started**

Run: `cat profiles/profiles.json profiles/active`
Expected: only `main`, `ahsaanfarooqalam@`, `google2` remain (no leftover `_test_phase1_*` entries — every test's `finally`/`cleanup()` should have already removed them; this step is a final confirmation, not the primary cleanup mechanism).

- [ ] **Step 4: Manual verification (not automated — requires live Chrome, do only when no other session is mid-task)**

Check `browser_status` first. If clear:
```
./venv/bin/python tests/test_idle.py
```
Then, separately, exercise `wake`/`close` for real:
```
./venv/bin/python admin_cli.py wake main
sleep 3
./venv/bin/python admin_cli.py list        # confirm "main" now shows "running": true
./venv/bin/python admin_cli.py close main
./venv/bin/python admin_cli.py list        # confirm "main" now shows "running": false
```

- [ ] **Step 5: Refresh the graphify graph**

The graph at `graphify-out/graph.json` was built before this plan's edits and is now stale (line numbers moved, `derived_ports`/`kill_profile`/`admin_cli.py` don't exist in it yet). Run `/graphify --update` (per the memory note saved this session: always keep the graph current so future exploration goes through it, not repeated grep/Read).

- [ ] **Step 6: No commit (no git repo) — Phase 1 complete**

Phase 2 (the Node dashboard) is a separate, not-yet-written spec — see the Phase 1 spec's "Non-goals" section for what it will need to pick up (profile-aware view URLs, generalizing/replacing `viewer/server.js`, advisory "who's active where" display).
