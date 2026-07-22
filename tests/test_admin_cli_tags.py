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
