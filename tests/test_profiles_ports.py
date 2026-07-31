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
