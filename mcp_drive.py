"""Drives the GSC export THROUGH THE MCP PROTOCOL using only generic tools.
This is what the tmux Claude does turn-by-turn — proves the tool layer, not gsc.py."""
import asyncio, json, time
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

PERF = ("https://search.google.com/search-console/performance/search-analytics"
        "?resource_id=https://shipworkflow.com/")

def unwrap(res):
    data = getattr(res, "structuredContent", None)
    if isinstance(data, dict) and set(data.keys()) == {"result"}:
        data = data["result"]
    if data is None:
        txt = "".join(getattr(c, "text", "") for c in (res.content or []))
        try: data = json.loads(txt)
        except Exception: data = {"raw": txt}
    return data

async def main():
    params = StdioServerParameters(
        command="/root/browser-agent/venv/bin/python",
        args=["/root/browser-agent/server.py"],
        cwd="/root/browser-agent")
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as s:
            await s.initialize()
            tools = await s.list_tools()
            print("MCP TOOLS:", len(tools.tools))

            async def call(name, **a):
                r = unwrap(await s.call_tool(name, a))
                print(f"  -> {name}: {json.dumps(r)[:140]}")
                return r

            start_ts = int(time.time())
            await call("browser_list_downloads")

            print("STEP navigate"); await call("browser_navigate", url=PERF, wait_until="networkidle")
            await call("browser_wait", ms=3000)
            print("STEP set 7 days"); await call("browser_click_text", text="7 days", exact=True)
            await call("browser_wait", ms=3000)

            print("STEP open EXPORT menu (retry until CSV item visible)")
            for i in range(5):
                await call("browser_click_text", text="EXPORT", exact=True)
                await call("browser_wait", ms=1000)
                if (await call("browser_has_text", text="Download CSV", exact=True)).get("found"):
                    print("  menu open on attempt", i + 1); break

            print("STEP click Download CSV"); await call("browser_click_text", text="Download CSV", exact=True)
            await call("browser_wait", ms=3000)

            after = await call("browser_list_downloads")
            fresh = [f for f in after.get("files", []) if f["mtime"] >= start_ts]
            print("FRESH DOWNLOADS:", json.dumps(fresh))
            print("RESULT:", "PASS" if fresh else "FAIL")

if __name__ == "__main__":
    asyncio.run(main())
