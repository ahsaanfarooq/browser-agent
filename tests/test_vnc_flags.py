"""#29 (corrected 2026-07-12): Session.start_vnc() MUST launch x11vnc WITH -noxdamage. This
inverts a same-day-earlier version of this test that asserted the opposite — that earlier
version's premise was wrong and caused a real regression: two freshly-woken profiles (qwen-1,
chatgpt-1) each had x11vnc pegged at 15-30% CPU in a spin loop that NEVER completed the RFB
handshake (raw socket test: zero bytes back; noVNC stuck on "Connecting..." forever). Root
cause: under this box's Xvfb + Chrome --use-angle=swiftshader-webgl (software GL), Chrome
repaints continuously enough that the X DAMAGE extension's event-driven change-tracking can't
keep up and x11vnc's DAMAGE-based select()/poll() loop spins instead of blocking. Direct A/B
confirmed it: killing a broken (no -noxdamage) instance and relaunching the SAME profile with
-noxdamage added fixed it immediately (1% CPU, instant "RFB 003.008\\n" handshake), and the fix
was re-verified through the real wake() code path on THREE profiles (qwen-1, chatgpt-1, google2)
plus a full VNC->browser round trip via browser-agent MCP. This also matches this box's own
OLDER knowledge (knowledge/global.json, 2026-06-28 entries) which already documented -noxdamage
as part of the correct interactive x11vnc launch command — the same-day-earlier version of this
test had it backwards, not the 2026-06-28 knowledge. If a future profile shows a "View" hang
again, check `ps -o pcpu,cmd` for that profile's x11vnc PID BEFORE assuming this flag is the
culprit — a busy x11vnc with no client attached is the signature of this exact bug recurring
(or of -noxdamage being removed again by mistake).
Mocks subprocess.Popen so this never touches a real x11vnc process. Standalone."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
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


def test_start_vnc_always_passes_noxdamage(t):
    sess = browser.Session()
    calls = []

    def fake_popen(cmd, **kw):
        calls.append(cmd)
        class _P:
            pid = 12345
        return _P()

    def fake_run(cmd, **kw):
        class _R:
            returncode = 1  # no -viewonly squatter found
        return _R()

    orig_popen, orig_run, orig_sleep = browser.subprocess.Popen, browser.subprocess.run, browser.time.sleep
    browser.subprocess.Popen = fake_popen
    browser.subprocess.run = fake_run
    browser.time.sleep = lambda s: None
    browser.open = lambda *a, **kw: open(os.devnull, "ab")  # keep real log dir untouched
    sess.vnc_up = lambda: len(calls) >= 3        # "up" once x11vnc + both websockify Popen calls happened
    sess.public_vnc_up = lambda: len(calls) >= 3
    sess._interactive_x11vnc_running = staticmethod(lambda: False)
    sess.xvfb_up = lambda: True
    # #38 (2026-07-13): start_vnc() now verifies a REAL RFB handshake, not just that the ports
    # are listening — mock it "healthy" so this test exercises only the launch-args assertions
    # below, not a real (and here, impossible-to-satisfy) socket connection.
    sess._x11vnc_handshake_ok = staticmethod(lambda *a, **kw: True)
    try:
        sess.start_vnc()
    except Exception as e:
        case(t, "#29 start_vnc completes without error under mocked subprocess", False, detail=repr(e))
        return
    finally:
        browser.subprocess.Popen, browser.subprocess.run, browser.time.sleep = orig_popen, orig_run, orig_sleep
        del browser.open

    x11vnc_calls = [c for c in calls if c and c[0] == "x11vnc"]
    case(t, "#29 x11vnc was launched exactly once", len(x11vnc_calls) == 1, detail=str(calls))
    if x11vnc_calls:
        case(t, "#29 x11vnc launch args DO include -noxdamage",
             "-noxdamage" in x11vnc_calls[0], detail=str(x11vnc_calls[0]))
        # #44: RECORD-extension scroll detection + wireframing wedge x11vnc (90%+ CPU spin, no
        # RFB answer) when attaching to a display with a busy just-woken Chrome.
        case(t, "#44 x11vnc disables the RECORD/wireframe wedge triggers (-noscr -nowf -noxrecord)",
             all(f in x11vnc_calls[0] for f in ("-noscr", "-nowf", "-noxrecord")),
             detail=str(x11vnc_calls[0]))
        # #45: without -noipv6, every instance after the first collides on [::]:5900 (the ipv6
        # listener ignores -rfbport) and wedges libvncserver's accept loop at ~97% CPU.
        case(t, "#45 x11vnc disables the ipv6 listener (-noipv6) — [::]:5900 collision wedge",
             "-noipv6" in x11vnc_calls[0], detail=str(x11vnc_calls[0]))
        case(t, "#29 x11vnc still launches interactive (no -viewonly)",
             "-viewonly" not in x11vnc_calls[0], detail=str(x11vnc_calls[0]))
        case(t, "#29 x11vnc still keeps -listen 127.0.0.1 (never binds publicly)",
             "127.0.0.1" in x11vnc_calls[0], detail=str(x11vnc_calls[0]))


def test_start_vnc_retries_once_on_failed_handshake(t):
    """#38 (2026-07-13): a spinning x11vnc still lets the ports come up (vnc_up()/
    public_vnc_up() are just TCP connects) — the only real signal is the RFB handshake. First
    attempt's handshake never succeeds; second attempt's does. start_vnc() must retry once
    (relaunching x11vnc a second time) and return normally, not raise."""
    sess = browser.Session()
    calls = []

    def fake_popen(cmd, **kw):
        calls.append(cmd)
        class _P:
            pid = 12345
        return _P()

    def fake_run(cmd, **kw):
        class _R:
            returncode = 1
        return _R()

    orig_popen, orig_run, orig_sleep = browser.subprocess.Popen, browser.subprocess.run, browser.time.sleep
    browser.subprocess.Popen = fake_popen
    browser.subprocess.run = fake_run
    browser.time.sleep = lambda s: None
    browser.open = lambda *a, **kw: open(os.devnull, "ab")
    sess.vnc_up = lambda: True
    sess.public_vnc_up = lambda: True
    sess._interactive_x11vnc_running = staticmethod(lambda: False)
    sess.xvfb_up = lambda: True

    x11vnc_launches = [0]
    def fake_handshake(vnc_port, timeout=2):
        # Only the SECOND x11vnc launch (i.e. attempt 2) reports a healthy handshake.
        return x11vnc_launches[0] >= 2
    orig_popen_hook = fake_popen
    def counting_popen(cmd, **kw):
        if cmd and cmd[0] == "x11vnc":
            x11vnc_launches[0] += 1
        return orig_popen_hook(cmd, **kw)
    browser.subprocess.Popen = counting_popen
    sess._x11vnc_handshake_ok = staticmethod(fake_handshake)

    try:
        sess.start_vnc()
    except Exception as e:
        case(t, "#38 start_vnc succeeds after one retry", False, detail=repr(e))
        return
    finally:
        browser.subprocess.Popen, browser.subprocess.run, browser.time.sleep = orig_popen, orig_run, orig_sleep
        del browser.open

    x11vnc_calls = [c for c in calls if c and c[0] == "x11vnc"]
    case(t, "#38 x11vnc was launched twice (one retry after failed handshake)",
         len(x11vnc_calls) == 2, detail=str(x11vnc_calls))


def test_start_vnc_raises_after_two_failed_handshakes(t):
    """If x11vnc NEVER answers the handshake across both attempts, start_vnc() must raise —
    silently declaring success (the old behavior, port-listening only) is exactly what left the
    dashboard's View stuck on 'Connecting...' with no automatic recovery."""
    sess = browser.Session()

    def fake_popen(cmd, **kw):
        class _P:
            pid = 12345
        return _P()

    def fake_run(cmd, **kw):
        class _R:
            returncode = 1
        return _R()

    orig_popen, orig_run, orig_sleep = browser.subprocess.Popen, browser.subprocess.run, browser.time.sleep
    browser.subprocess.Popen = fake_popen
    browser.subprocess.run = fake_run
    browser.time.sleep = lambda s: None
    browser.open = lambda *a, **kw: open(os.devnull, "ab")
    sess.vnc_up = lambda: True
    sess.public_vnc_up = lambda: True
    sess._interactive_x11vnc_running = staticmethod(lambda: False)
    sess.xvfb_up = lambda: True
    sess._x11vnc_handshake_ok = staticmethod(lambda *a, **kw: False)   # never healthy

    raised = False
    try:
        sess.start_vnc()
    except RuntimeError:
        raised = True
    finally:
        browser.subprocess.Popen, browser.subprocess.run, browser.time.sleep = orig_popen, orig_run, orig_sleep
        del browser.open

    case(t, "#38 start_vnc raises RuntimeError when handshake never succeeds (no silent false-success)", raised)


def test_start_vnc_cleans_ports_on_final_failure(t):
    """#44: when both attempts fail, the LAST wedged x11vnc must not be left spinning at 90%+
    CPU — the final raise must be preceded by a port cleanup (fuser -k on all three ports).
    Found live: ghayyas634's wedged instance burned 91% CPU for 5+ minutes after start_vnc
    raised, because failure skipped the cleanup that only ran at the top of each attempt."""
    sess = browser.Session()
    run_calls = []

    def fake_popen(cmd, **kw):
        class _P:
            pid = 12345
        return _P()

    def fake_run(cmd, **kw):
        run_calls.append(cmd)
        class _R:
            returncode = 1
            stdout = ""
        return _R()

    orig_popen, orig_run, orig_sleep = browser.subprocess.Popen, browser.subprocess.run, browser.time.sleep
    browser.subprocess.Popen = fake_popen
    browser.subprocess.run = fake_run
    browser.time.sleep = lambda s: None
    browser.open = lambda *a, **kw: open(os.devnull, "ab")
    sess.vnc_up = lambda: True
    sess.public_vnc_up = lambda: True
    sess._interactive_x11vnc_running = staticmethod(lambda vnc_port=None: False)
    sess.xvfb_up = lambda: True
    sess._x11vnc_handshake_ok = staticmethod(lambda *a, **kw: False)

    try:
        sess.start_vnc()
    except RuntimeError:
        pass
    finally:
        browser.subprocess.Popen, browser.subprocess.run, browser.time.sleep = orig_popen, orig_run, orig_sleep
        del browser.open

    fuser_kills = [c for c in run_calls if c and c[0] == "fuser"]
    # 2 attempts x 3 ports = 6 pre-attempt kills; final-failure cleanup adds 3 more.
    case(t, "#44 final failure still fuser-kills all three ports (no wedged zombie left behind)",
         len(fuser_kills) >= 9, detail=f"{len(fuser_kills)} fuser calls")


def test_vnc_is_healthy_detects_zombie_websockify(t):
    """#41 (2026-07-14): the dashboard's viewProxy.js used to gate its on-demand VNC start on
    nothing but a bare TCP connect to websockify's port — which also succeeds for an ORPHANED
    websockify process whose x11vnc backend has already died (see gotcha_vnc_duplicate_websockify
    memory; reproduced live 2026-07-14: 18 orphaned websockify pairs, zero real x11vnc processes
    system-wide, View permanently stuck on "Connecting..."). vnc_is_healthy() is the stateless,
    per-profile check admin_cli.py's `list` now reports instead — it must return False for a
    "zombie" (ports listening, no real x11vnc answering the RFB handshake), True only when
    everything actually checks out."""
    ports = {"vnc_port": 15900, "ws_port": 15901, "ws_public_port": 15902}

    orig_port_listening = browser.Session._port_listening
    orig_interactive = browser.Session._interactive_x11vnc_running
    orig_handshake = browser.Session._x11vnc_handshake_ok
    try:
        # Zombie: both websockify ports listening, but no real interactive x11vnc process and
        # no RFB handshake — must be reported UNHEALTHY.
        browser.Session._port_listening = staticmethod(lambda port, host="127.0.0.1": True)
        browser.Session._interactive_x11vnc_running = staticmethod(lambda vnc_port=None: False)
        browser.Session._x11vnc_handshake_ok = staticmethod(lambda vnc_port, timeout=2: False)
        case(t, "vnc_is_healthy() reports False for a zombie websockify (ports up, x11vnc dead)",
             browser.vnc_is_healthy(ports) is False)

        # Genuinely healthy: everything checks out.
        browser.Session._interactive_x11vnc_running = staticmethod(lambda vnc_port=None: True)
        browser.Session._x11vnc_handshake_ok = staticmethod(lambda vnc_port, timeout=2: True)
        case(t, "vnc_is_healthy() reports True only when ports+process+handshake all check out",
             browser.vnc_is_healthy(ports) is True)

        # Ports not even listening: unhealthy regardless of the other two.
        browser.Session._port_listening = staticmethod(lambda port, host="127.0.0.1": False)
        case(t, "vnc_is_healthy() reports False when the websockify ports aren't even listening",
             browser.vnc_is_healthy(ports) is False)
    finally:
        browser.Session._port_listening = orig_port_listening
        browser.Session._interactive_x11vnc_running = orig_interactive
        browser.Session._x11vnc_handshake_ok = orig_handshake


def test_interactive_x11vnc_running_accepts_explicit_port(t):
    """#41 (2026-07-14): _interactive_x11vnc_running() used to ONLY ever check config.VNC_PORT
    (the currently-active profile), making it useless for checking any OTHER profile's health
    without first activating it. Now accepts an explicit port so admin_cli.py's `list` can check
    every profile's real x11vnc process without switching the active profile between each one."""
    orig_run = browser.subprocess.run

    def fake_run(cmd, **kw):
        class _R:
            stdout = "12345 x11vnc -rfbport 5901 -listen 127.0.0.1 -noxdamage\n"
        return _R()

    browser.subprocess.run = fake_run
    try:
        case(t, "_interactive_x11vnc_running(5901) finds the matching process by explicit port",
             browser.Session._interactive_x11vnc_running(5901) is True)
        case(t, "_interactive_x11vnc_running(9999) does NOT match a different profile's port",
             browser.Session._interactive_x11vnc_running(9999) is False)
    finally:
        browser.subprocess.run = orig_run


FAKE_IPCS_OUTPUT = """
------ Shared Memory Segments --------
key        shmid      owner      perms      bytes      nattch     status
0x031ef0dd 0          postgres   600        56         6
0x00000000 1441795    root       600        7680       0
0x00000000 1441796    root       600        8294400    0
0x00000000 1576867    root       600        7680       2
0x00000000 1577244    root       606        12423606   2          dest
"""


def test_cleanup_orphaned_shm_removes_only_zero_attach_root_segments(t):
    """#42 (2026-07-14): root-caused the recurring 'x11vnc accepted the port but never answered
    the RFB handshake' failure — NOT the historical X DAMAGE busy-loop this error message assumed,
    but SysV shared-memory exhaustion (kernel shmmni hard limit, default 4096). x11vnc's framebuffer
    shm segments are never released when it's killed (SIGTERM or SIGKILL) rather than exiting
    cleanly; over many wake/kill cycles across ~20 concurrently-managed profiles, these accumulate
    until every NEW x11vnc launch box-wide fails outright with 'shmget: No space left on device' —
    which looks IDENTICAL to a busy-loop from the handshake check's point of view (both just mean
    'never answers'). Confirmed live: this box was at exactly 4096/4096 segments, 4029 of them
    orphaned (nattch=0); removing them took every failing profile from 23s+/2-attempt failures to
    ~0.4-2s successes immediately. _cleanup_orphaned_shm() must remove ONLY root-owned segments
    with nattch==0 (unconditionally safe — zero attachments means no process has it mapped) and
    must NOT touch segments owned by other processes (e.g. postgres) or ones still attached
    (nattch>0, including the 'dest' status ones already marked for removal on last detach)."""
    orig_run = browser.subprocess.run
    calls = []

    def fake_run(cmd, **kw):
        calls.append(cmd)
        class _R:
            pass
        r = _R()
        if cmd[0] == "ipcs":
            r.stdout = FAKE_IPCS_OUTPUT
        return r

    browser.subprocess.run = fake_run
    try:
        removed = browser._cleanup_orphaned_shm()
    finally:
        browser.subprocess.run = orig_run

    ipcrm_calls = [c for c in calls if c[0] == "ipcrm"]
    ipcrm_ids = sorted(c[2] for c in ipcrm_calls)
    case(t, "#42 removes exactly the 2 orphaned (nattch=0) root-owned segments",
         ipcrm_ids == ["1441795", "1441796"], detail=str(ipcrm_ids))
    case(t, "#42 does NOT remove the postgres-owned segment even though shmid 0 could look unset",
         "0" not in ipcrm_ids, detail=str(ipcrm_ids))
    case(t, "#42 does NOT remove segments still attached (nattch>0), including 'dest'-status ones",
         "1576867" not in ipcrm_ids and "1577244" not in ipcrm_ids, detail=str(ipcrm_ids))
    case(t, "#42 return value reports the count actually removed", removed == 2, detail=str(removed))


def main():
    t = Tally()
    test_start_vnc_always_passes_noxdamage(t)
    test_start_vnc_retries_once_on_failed_handshake(t)
    test_start_vnc_raises_after_two_failed_handshakes(t)
    test_start_vnc_cleans_ports_on_final_failure(t)
    test_vnc_is_healthy_detects_zombie_websockify(t)
    test_interactive_x11vnc_running_accepts_explicit_port(t)
    test_cleanup_orphaned_shm_removes_only_zero_attach_root_segments(t)
    print(f"\n{'='*48}\ntest_vnc_flags: {t.passed} passed, {t.failed} failed")
    sys.exit(1 if t.failed else 0)


if __name__ == "__main__":
    main()
