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
