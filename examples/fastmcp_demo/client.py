"""FastMCP 封装示例：客户端通过 MCP 协议调用 server 暴露的工具。

运行（先启动 server，再跑客户端；这里用 stdio 进程内连）：
    python -m examples.fastmcp_demo.client
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src"
sys.path.insert(0, str(SRC))

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main() -> None:
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "examples.fastmcp_demo.server"],
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            # 1. 列出工具 —— 应能看到 blade_design_tool
            tools = await session.list_tools()
            print("=== MCP tools ===")
            for tool in tools.tools:
                print(f"  - {tool.name}: {tool.description}")

            # 2. 调用工具
            print("\n=== call blade_design_tool ===")
            result = await session.call_tool(
                "blade_design_tool",
                {
                    "mass_flow_kg_s": 15.0,
                    "pressure_ratio": 1.5,
                    "efficiency": 0.85,
                },
            )
            print(json.dumps(result.model_dump(), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    asyncio.run(main())
