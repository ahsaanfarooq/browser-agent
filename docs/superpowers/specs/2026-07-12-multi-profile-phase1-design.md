# Multi-profile isolation — Phase 1 (backend)

Status: approved for planning
Depends on: nothing (builds on the idle-autoclose / shared-activity work from 2026-07-11)
Followed by: Phase 2 — Node dashboard (separate spec, not written yet)

## Motivation

The user wants multiple Chrome profiles usable by multiple concurrent Claude Code sessions at
once, viewed/managed through a dedicated Node.js dashboard (Phase 2). Today, profiles already
get separate CDP ports and separate on-disk Chrome data (`profiles.py`), and each Claude Code
session already gets its own `server.py` process with its own in-memory "active profile"
pointer — so two sessions *can* already each pick a different profile without directly racing
on which one is selected.

Two things still make that unsafe/unusable:

1. **Every profile's Chrome renders onto the same virtual display** (`config.DISPLAY = ":60"`,
   hardcoded, shared by all profiles) and the same VNC port pair. Two profiles' windows would
   visually stack on the same screen, and there is only one VNC feed for all of them combined.
2. **Idle-autoclose closes every profile at once.** `_idle_check_once()` (added 2026-07-11) calls
   `sess.stop(all_profiles=True, keep_display=True)` when it fires — so one session going quiet
   for 30 minutes kills Chrome for every other profile too, including ones another session is
   actively using.

Phase 1 fixes both, and adds a small admin CLI as the seam Phase 2's dashboard will call into.
No UI work happens in this phase.

## 1. Port/display model

Every profile already has a unique `index` (`profiles.json`) that today only derives `cdp_port`
(`BASE_CDP + index`). Extend the same derivation to display and VNC ports:

| field | base | stride | idx 0 (`main`) | idx 1 (`ahsaanfarooqalam@`) | idx 2 (`google2`) |
|---|---|---|---|---|---|
| `cdp_port` | 9322 | +1 | 9322 | 9323 | 9324 |
| `display` | :60 | +1 | :60 | :61 | :62 |
| `vnc_port` | 5970 | +10 | 5970 | 5980 | 5990 |
| `ws_port` (tunnel) | 6970 | +10 | 6970 | 6980 | 6990 |
| `ws_public_port` | 6971 | +10 | 6971 | 6981 | 6991 |

Note idx 0's values are exactly `config.py`'s current hardcoded defaults — the active-profile
default (before any `activate()` call) is unchanged.

**`profiles.py`**: add constants `DISPLAY_BASE = 60`, `VNC_PORT_BASE = 5970`,
`WS_PORT_BASE = 6970`, `WS_PUBLIC_PORT_BASE = 6971`, `PORT_STRIDE = 10`,
`MAX_PROFILES = 10` (displays `:60`–`:69` — deliberately stops short of the unrelated `Xvfb :71`
process already running on this box, and clear of `gsc.py`'s documented `:50`/`:51+` range;
raising this later is a one-line change plus a check that the new range is still clear).

Add `derived_ports(index) -> dict` (the five fields above), raising `ValueError` past
`MAX_PROFILES`. `list_profiles()` and `activate()` both call it — one formula, not two copies.

**`config.py`**: `set_active()` gains `display`, `vnc_port`, `ws_port`, `ws_public_port`
parameters and repoints those globals alongside the existing `CDP_PORT`/`PROFILE_DIR`/`PROXY`/
`CHROME_FLAGS`. `profiles.activate()` passes `derived_ports(index)`'s values through.

Because `Session`'s VNC/Xvfb code (`xvfb_up`, `_start_xvfb`, `start_vnc`, `stop_vnc`, `vnc_up`,
`public_vnc_up`) already reads `config.DISPLAY`/`config.VNC_PORT`/etc. fresh on every call
instead of caching them at construction time, **no changes to that logic are needed** — it
becomes profile-isolated automatically once `config.*` varies per active profile.

## 2. Cross-profile teardown/probing (new, parameterized)

Today, closing a profile's Chrome/VNC only works for whichever profile is currently active in
this process (`Session.stop()` reads `config.*`/`self._vnc_procs`). The idle sweep (section 3)
needs to close a profile *without* activating it first — activating would repoint this process's
own `config.ACTIVE_PROFILE`, disturbing whatever profile the process's own Claude session thinks
it's on.

Extract the pkill-pattern lines already in `Session.stop()`/`stop_vnc()` into one shared
implementation parameterized on explicit values (`profile_dir`, and a `derived_ports()` dict)
instead of implicit `config.*`/`self` access:

- `browser.profile_is_running(ports) -> bool` — CDP port probe (same technique as `cdp_up()`,
  parameterized).
- `browser.kill_profile(profile_dir, ports, keep_display=True)` — the pkill lines from
  `Session.stop()`'s Chrome-kill and `stop_vnc()`'s VNC-kill, using the passed `ports` dict
  instead of `config.*`.

`Session.stop()`/`stop_vnc()` call the same shared pkill helper with `config.*`-derived values —
existing behavior for "close whatever profile I'm currently on" is unchanged, just no longer
duplicated logic.

## 3. Idle-autoclose becomes a sweep

Replace "check my one global activity timestamp, close everything" with "check every registered
profile's own activity, close only the ones that are actually idle":

- Activity files become per-profile: `f"{config.ACTIVITY_FILE}.{profile_name}"`. `_touch_activity()`
  writes to the file for `config.ACTIVE_PROFILE` (whichever profile *this* process is on) — same
  call site as today (every tool call), just keyed by profile name now.
- `_idle_check_once()` loops `profiles.list_profiles()`; for each profile that
  `profile_is_running()` and whose own activity file is older than `IDLE_TIMEOUT_SECONDS`, calls
  `kill_profile()` — never `profiles.activate()`, so it can never disturb this process's own
  active profile while sweeping others.
- The `_idle_closed` latch (2026-07-11 fix) is no longer needed and is removed: "already closed"
  is just `profile_is_running() == False`, checked fresh every tick.
- A profile you've switched away from (left warm in the background, per existing
  `browser_profile(warm=True)` semantics) is no longer immune to idle-autoclose just because no
  process is currently "on" it — the sweep catches it independent of which process last touched
  it. This is intentional: it's the resource-efficiency property the lazy-start design depends on.
- `browser_status`'s `idle_seconds` reports for `config.ACTIVE_PROFILE` specifically (this
  process's own profile), reading that profile's activity file.

`test_idle.py` and `test_idle_shared_activity.py` (from 2026-07-11) test the old single-clock,
single-stop-all-profiles mechanism and will be substantially rewritten, not patched, since the
underlying model changes from "one global idle clock" to "per-profile sweep."

## 4. Admin CLI

New `admin_cli.py` (top-level, alongside `taskgen.py`/`smoke.py`), argparse-based, one subcommand
per action. This is a **fresh, short-lived process per invocation** — unlike the in-server sweep,
it's always safe for it to call `profiles.activate(name)` before acting, since it never shares
process memory with any running `server.py`.

- `list` — `profiles.list_profiles()` plus running-status per profile (`profile_is_running`).
- `create NAME [--proxy URL]` — wraps existing `profiles.add()`.
- `rename OLD NEW` — new `profiles.rename()`; refuses if `OLD` is currently running (must `close`
  first); moves the on-disk dir, updates the registry, updates the persisted "last active"
  pointer if `OLD` was it.
- `delete NAME [--yes]` — new `profiles.delete()`; refuses without `--yes` and refuses if running;
  removes the registry entry and `rmtree`s the profile dir; resets the persisted active pointer
  to `main` if the deleted profile was it.
- `wake NAME` — `profiles.activate(name)` then `asyncio.run(Session().ensure())`. Reuses the
  existing cold-start path as-is; the CLI process exiting afterward doesn't affect the now-detached
  Chrome/Xvfb/VNC processes (`start_new_session=True` already, from the existing code). Activating
  also persists `NAME` as the on-disk "last active profile" (existing `activate()` behavior) — an
  intentional side effect here: explicitly waking a profile is a reasonable signal that the next
  fresh session should default to it.
- `close NAME` — **must not** call `profiles.activate()` (caught in spec self-review:
  `activate()` unconditionally persists the "last active profile" pointer via `_persist_active()`,
  so closing a profile would silently make it the new bootstrap default — wrong). Instead reuses
  the same parameterized path the idle sweep uses — `profiles.list_profiles()[name]` already
  carries the merged `derived_ports()` fields (section 1), so:
  `browser.kill_profile(profiles.profile_dir(name), profiles.list_profiles()[name], keep_display=True)`.
  No config mutation, no persisted-pointer side effect — this is the same reasoning as section 2.

## 5. Testing

All standalone (no live Chrome/CDP connection required), same style as the 2026-07-11
`test_xvfb_poll.py`/`test_idle_shared_activity.py`:

- `tests/test_profiles_ports.py` — `derived_ports()` formula, uniqueness across
  `0..MAX_PROFILES-1`, `ValueError` past `MAX_PROFILES`.
- `tests/test_config_set_active.py` — `set_active()` repoints all eight fields consistently
  (`CDP_URL`/`CHROME_FLAGS` regenerate from the new values, not stale ones).
- `tests/test_kill_profile.py` — `profile_is_running()`/`kill_profile()` issue the right
  pkill/probe calls for arbitrary explicit ports (subprocess mocked, same pattern as
  `test_xvfb_poll.py`); confirms `keep_display=True` never touches Xvfb.
- `tests/test_idle_sweep.py` — replaces the idle-sweep-relevant scenarios from
  `test_idle_shared_activity.py`: profile A (running, idle) gets closed; profile B (running,
  recently active) does not; profile C (not running) is skipped without error; the sweep never
  calls `profiles.activate()` (assert `config.ACTIVE_PROFILE` unchanged throughout).
- `tests/test_profiles_crud.py` — `rename()`/`delete()` happy path and the refuse-while-running
  guard (`profile_is_running` mocked).
- `test_idle.py` — updated for the removed `_idle_closed` latch and per-profile activity file.

## Non-goals (explicitly out of scope for Phase 1)

- The Node dashboard itself (Phase 2 — separate spec).
- Hard locking to prevent two sessions from both activating the same profile. Phase 1 doesn't add
  enforcement; Phase 2's dashboard will surface "last active" info as an advisory signal.
- Any change to MCP tool signatures (`browser_profile`, `browser_view`, etc.).
- Generalizing `viewer/server.js` (the port-4021 proxy from 2026-07-11) to be profile-selectable.
  It currently only proxies profile `main`'s tunnel port (6970). Phase 2's dashboard replaces it
  entirely with a profile-aware view switcher; until then, `browser_view` on a non-`main` profile
  still requires the SSH-tunnel fallback it already reports. This is a known, accepted gap for the
  duration of Phase 1.
