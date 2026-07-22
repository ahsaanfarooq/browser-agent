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
