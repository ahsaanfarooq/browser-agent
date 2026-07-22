"""Self-improvement loop: auto friction capture on failure, a prioritized browser_maintenance
report, and structured (severity) browser_learn entries."""
import sys, os, json
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from server_harness import run_server, case

TMP = "/root/tmp/claude-0/-/003c2c5a-8c7f-4a43-8bdd-29f4e329d0e7/scratchpad/ba_friction.json"


async def test(srv, page, t):
    # point the friction store at a throwaway file so we don't pollute real data
    srv.FRICTION_FILE = TMP
    if os.path.exists(TMP):
        os.remove(TMP)

    # --- auto friction capture: a guarded failure must bump the counter, no browser_learn needed ---
    r = await srv.browser_click(999999)          # no such ref -> raises inside body -> guard catches
    await case(t, "failing tool returns ok=False", r.get("ok") is False, detail=str(r)[:150])
    data = json.load(open(TMP))
    key = next((k for k in data if k.startswith("click")), None)
    await case(t, "friction recorded for the failing op", key is not None, detail=str(list(data)))
    await case(t, "friction count is 1", key and data[key]["count"] == 1)

    await srv.browser_click(999998)              # fail again, same op+error-class
    data = json.load(open(TMP))
    await case(t, "repeat friction increments same counter", data[key]["count"] == 2, detail=str(data[key]))

    # --- structured browser_learn: severity is stored ---
    lr = await srv.browser_learn(domain="test_maint_xyz", title="slow thing",
                                 content="X is slow", kind="improvement", severity="high")
    await case(t, "learn accepts + reports severity", lr.get("ok") and lr.get("severity") == "high",
               detail=str(lr))

    # --- browser_maintenance surfaces both friction and the backlog, prioritized ---
    m = await srv.browser_maintenance()
    await case(t, "maintenance reports the top friction",
               any(f.get("count", 0) >= 2 and f.get("op", "").startswith("click") for f in m.get("top_friction", [])),
               detail=str(m.get("top_friction")))
    await case(t, "maintenance lists open improvements with severity",
               any(i.get("severity") == "high" for i in m.get("open_improvements", [])),
               detail=str(m.get("open_improvements"))[:300])
    await case(t, "maintenance states the fix contract (tests/ TDD)",
               "tests/" in json.dumps(m), detail=str(m.get("how")))

    # --- 2A: STALE friction is excluded from the report + prunable ---
    # seed one fresh + one 60-day-old friction entry
    import time as _t
    old = _t.strftime("%Y-%m-%d %H:%M:%S", _t.localtime(_t.time() - 60 * 86400))
    json.dump({
        "navigate|Error": {"op": "navigate", "error_type": "Error", "count": 9, "last": old, "sample": "ERR_OLD"},
        "click|RuntimeError": {"op": "click", "error_type": "RuntimeError", "count": 2,
                               "last": _t.strftime("%Y-%m-%d %H:%M:%S"), "sample": "fresh"},
    }, open(TMP, "w"))
    m2 = await srv.browser_maintenance(stale_days=14)
    ops = [f.get("op") for f in m2.get("top_friction", [])]
    await case(t, "2A stale friction excluded from report", "navigate" not in ops and "click" in ops,
               detail=str(ops))
    # clear_stale prunes the old entry from the file, keeps the fresh one
    await srv.browser_maintenance(stale_days=14, clear_stale=True)
    remaining = json.load(open(TMP))
    await case(t, "2A clear_stale prunes old friction from disk",
               "navigate|Error" not in remaining and "click|RuntimeError" in remaining,
               detail=str(list(remaining)))

    # --- 2A: resolves marks a prior improvement done -> excluded from open_improvements ---
    RTMP = TMP.replace("ba_friction.json", "ba_resolved.json")
    srv.RESOLVED_FILE = RTMP
    if os.path.exists(RTMP):
        os.remove(RTMP)
    await srv.browser_learn(domain="test_maint_xyz", title="OLD BACKLOG: flaky clicker",
                            content="stub", kind="improvement", severity="high")
    m3 = await srv.browser_maintenance()
    titles_before = [i.get("title") for i in m3.get("open_improvements", [])]
    await case(t, "2A improvement shows before resolve", any("flaky clicker" in (x or "") for x in titles_before))
    # NOTE: domain must NOT be "global" here — that's the real production knowledge file, and this
    # test used to write a junk "fixed it"/"done" entry into it on every run with no cleanup
    # (2026-07-13, backlog-triage: this was the actual source of the ~18 junk entries found
    # polluting knowledge/global.json). browser_maintenance searches improvements across ALL
    # domains, so any throwaway domain exercises the same resolves-matching behavior.
    await srv.browser_learn(domain="test_maint_xyz", title="fixed it", content="done",
                            kind="improvement", resolves="flaky clicker")
    m4 = await srv.browser_maintenance()
    titles_after = [i.get("title") for i in m4.get("open_improvements", [])]
    await case(t, "2A resolved improvement excluded", not any("flaky clicker" in (x or "") for x in titles_after),
               detail=str(titles_after))

    # cleanup throwaway knowledge domain + friction/resolved files
    kf = os.path.join(srv._know_dir(), "test_maint_xyz.json")
    for f in (kf, TMP, RTMP):
        if os.path.exists(f):
            os.remove(f)


if __name__ == "__main__":
    run_server(test)
