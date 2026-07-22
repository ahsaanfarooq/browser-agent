"""End-to-end MCP harness: spawn a FRESH server.py over stdio (so it loads current code),
initialize a client session, and hand the test coroutine a `call(name, **args)` helper. Drives
the real, whole tool stack — the only faithful way to test browser_do / profile tools.

Reuses the ALREADY-RUNNING shared Chrome (server.ensure() reattaches over CDP), so no new Chrome
is launched. Exits non-zero on any failed case (same contract as harness.run)."""
import os, sys, json, asyncio
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from harness import Tally, case, FIXTURE   # reuse assert/report + fixture path
import config


def unwrap(res):
    data = getattr(res, "structuredContent", None)
    if isinstance(data, dict) and set(data.keys()) == {"result"}:
        data = data["result"]
    if data is None:
        txt = "".join(getattr(c, "text", "") for c in (res.content or []))
        try: data = json.loads(txt)
        except Exception: data = {"raw": txt}
    return data


def run_mcp(test_coro):
    async def main():
        t = Tally()
        params = StdioServerParameters(
            command=os.path.join(config.BASE, "venv/bin/python"),
            args=[os.path.join(config.BASE, "server.py")],
            cwd=config.BASE)
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as s:
                await s.initialize()
                async def call(name, **a):
                    return unwrap(await s.call_tool(name, a))
                await test_coro(call, t)
        print(f"\n{'='*48}\n{test_coro.__module__}: {t.passed} passed, {t.failed} failed")
        sys.exit(1 if t.failed else 0)

    asyncio.run(main())
