"""Minimal MCP client: launches server.py over stdio, lists the tools and calls one."""
import asyncio, sys
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

async def main():
    params = StdioServerParameters(command=sys.executable, args=["server.py"])
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            tools = (await s.list_tools()).tools
            print("TOOLS:", [t.name for t in tools])
            res = await s.call_tool("finect_search", {"query": "msci world", "kind": "etf", "limit": 3})
            print(res.content[0].text[:500])
asyncio.run(main())
