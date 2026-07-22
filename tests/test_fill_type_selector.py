"""#39 gap 4 (2026-07-13, peer-agent audit): fill/type steps only accepted {ref} or {by,target},
while click/hover already accepted a bare {selector} — an asymmetric calling convention inside the
same batched-steps array that caused a hard validation error mid-task for the auditing agent.
_resolve_target() now also accepts {selector} for every op that resolves a target, including
fill/type. Uses server_harness (real server.py _do_step, real page)."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from server_harness import run_server, case


async def test(srv, page, t):
    res = await srv._run_steps(page, [{"op": "fill", "selector": "#email", "text": "a@b.com"}])
    await case(t, "#39 fill{selector} succeeds", res["ok"] is True, detail=str(res))
    val = await page.eval_on_selector("#email", "el => el.value")
    await case(t, "#39 fill{selector} actually set the value", val == "a@b.com", detail=val)

    res2 = await srv._run_steps(page, [{"op": "type", "selector": "#notes", "text": "hello"}])
    await case(t, "#39 type{selector} succeeds", res2["ok"] is True, detail=str(res2))
    val2 = await page.eval_on_selector("#notes", "el => el.value")
    await case(t, "#39 type{selector} actually set the value", val2 == "hello", detail=val2)

    res3 = await srv._run_steps(page, [{"op": "fill", "selector": "#does-not-exist", "text": "x"}])
    await case(t, "#39 fill{selector} with no match fails cleanly", res3["ok"] is False, detail=str(res3))


if __name__ == "__main__":
    run_server(test)
