import asyncio
import os
import time

from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


async def main():
    params = StdioServerParameters(command=f"{ROOT}/run-mcp", env={**os.environ, "IPHONE_CUA_URL": os.environ.get("IPHONE_CUA_URL", "http://127.0.0.1:8765")})
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            tools = await s.list_tools()
            print("tools:", len(tools.tools), [t.name for t in tools.tools])
            for name, args in [("iphone_status", {}), ("iphone_open", {"target": "Settings > General > About"}),
                               ("iphone_tap", {"label": "General"}), ("iphone_home", {})] + [tuple(a.split("=", 1)) for a in []]:
                t0 = time.time()
                res = await s.call_tool(name, args)
                text = " ".join(getattr(c, "text", "") for c in res.content)
                print(f"{name} {args} {1000 * (time.time() - t0):.0f}ms -> {text[:160]!r}")


asyncio.run(main())
