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
