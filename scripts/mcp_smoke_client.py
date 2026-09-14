"""MCP client 冒烟测试：连接 mcp_server.py，列出并调用几个核心工具。

用法（在 langgraph_agent 环境）：
    python scripts/mcp_smoke_client.py
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SRC = PROJECT_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def main() -> None:
    python = sys.executable
    server_args = [str(PROJECT_ROOT / "scripts" / "mcp_server.py")]
    params = StdioServerParameters(
        command=python,
        args=server_args,
        env={
            "PYTHONPATH": str(SRC),
            "ENGINE_AGENT_PROJECT_ROOT": str(PROJECT_ROOT),
            "ENGINE_AGENT_FAKE_TOOLS": "1",
            "ENGINE_AGENT_SESSION_ID": "mcp-smoke",
        },
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            names = [t.name for t in tools.tools]
            print(f"=== {len(names)} MCP tools ===")
            for n in names:
                print(f"  - {n}")

            # 调用 blade_design_tool（用真实输入模型字段）
            print("\n=== call blade_design_tool ===")
            result = await session.call_tool(
                "blade_design_tool",
                {
                    "IsEff2": 0.85,
                    "MassOut": 15.0,
                    "PressRatio": 1.5,
                    "top_k": 1,
                },
            )
            print(json.dumps(result.model_dump(), ensure_ascii=False, indent=2)[:1500])


if __name__ == "__main__":
    asyncio.run(main())
