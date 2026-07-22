"""Server-level MCP `instructions` are delivered to EVERY client at the initialize handshake,
BEFORE its first tool call — so a fresh session is taught how to drive this MCP smartly and
token-efficiently up front, not after it has already fumbled a few calls. Guards that the
onboarding contract exists and names the load-bearing rules. Pure static check (no CDP)."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import server


def main():
    ins = getattr(server.mcp, "instructions", None)
    passed = 0
    failed = 0

    def check(name, cond):
        nonlocal passed, failed
        if cond:
            passed += 1
            print(f"  ok   {name}")
        else:
            failed += 1
            print(f"  FAIL {name}")

    check("instructions is a non-empty string", isinstance(ins, str) and len(ins.strip()) > 0)
    low = (ins or "").lower()
    # The smart-usage pillars a new session must learn up front:
    check("points to browser_guide (deep manual)", "browser_guide" in low)
    check("knowledge-first before a site", "browser_knowledge" in low)
    check("SEE via browser_snapshot", "browser_snapshot" in low)
    check("screenshots are the expensive exception", "screenshot" in low)
    check("BATCH via browser_do", "browser_do" in low)
    check("self-improve via browser_learn", "browser_learn" in low)
    check("kept lean (< 1400 chars, since it lands in every client prompt)", len(ins or "") < 1400)

    print(f"\n{passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
