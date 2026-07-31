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
        reg = profiles._load()
        case(t, "#26 rename-refusal leaves the registry untouched (old still present, new absent)",
             "_test_phase1_crud_a" in reg and "_test_phase1_crud_b" not in reg, detail=str(reg))
        case(t, "#26 rename-refusal leaves the on-disk dir untouched",
             os.path.isdir(profiles.profile_dir("_test_phase1_crud_a")))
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
        reg = profiles._load()
        case(t, "#26 delete-refusal leaves the registry entry untouched",
             "_test_phase1_crud_a" in reg, detail=str(reg))
        case(t, "#26 delete-refusal leaves the on-disk dir untouched",
             os.path.isdir(profiles.profile_dir("_test_phase1_crud_a")))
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
