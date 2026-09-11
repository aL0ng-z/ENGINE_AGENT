"""FastMCP 封装示例：把 ENGINE_AGENT 的 ToolSpec 注册为 FastMCP 工具。

这是一个"教学示例"，用一个假的 blade_design_tool 演示完整封装流程：
1. 定义 ToolSpec（复用 engine_agent.tooling.contracts.ToolSpec）
2. 用 FastMcpToolAdapter 注册到 FastMCP
3. 通过 stdio 启动，客户端可以调用

运行：
    python -m examples.fastmcp_demo.server

或者作为 MCP server 注册到客户端（stdio 协议）：
    python -m examples.fastmcp_demo.server
"""

from __future__ import annotations

import sys
from pathlib import Path

# 让示例能 import engine_agent（从 src 目录）
SRC = Path(__file__).resolve().parents[2] / "src"
sys.path.insert(0, str(SRC))

from pydantic import BaseModel, Field

from engine_agent.tooling.contracts import TaskResult, TaskStatus, ToolSpec
from engine_agent.tooling.fastmcp import register_specs_with_fastmcp

# ---------------------------------------------------------------------------
# 1. 定义一个 ToolSpec —— 完全复用 ENGINE_AGENT 现有合同
# ---------------------------------------------------------------------------


class BladeDesignInput(BaseModel):
    """模拟 blade_design_tool 的输入（真实实现是 21D 参数）。"""

    mass_flow_kg_s: float = Field(gt=0.0)
    pressure_ratio: float = Field(gt=1.0)
    efficiency: float = Field(gt=0.0, le=1.0)


def _blade_design_handler(payload: BladeDesignInput, context) -> TaskResult:
    """模拟真实 handler：返回一个 TaskResult。"""
    # 真实实现会调用工程组件；这里用确定性结果演示。
    design_id = "des_" + format(hash((payload.mass_flow_kg_s, payload.pressure_ratio)) & 0xFFFFFFFFFFFFFFFF, "016x")
    return TaskResult(
        status=TaskStatus.SUCCESS,
        message="blade design generated",
        data={
            "design_id": design_id,
            "mass_flow_kg_s": payload.mass_flow_kg_s,
            "pressure_ratio": payload.pressure_ratio,
            "efficiency": payload.efficiency,
        },
        artifacts={
            "design_csv": f"artifact://{design_id}/design.csv",
        },
    )


blade_design_spec = ToolSpec(
    name="blade_design_tool",
    component="compressor",
    capability="design",
    input_model=BladeDesignInput,
    handler=_blade_design_handler,
    description="根据流量、压比和效率目标生成压气机叶型方案。",
)


# ---------------------------------------------------------------------------
# 2. 注册到 FastMCP 并启动
# ---------------------------------------------------------------------------


def main() -> None:
    from fastmcp import FastMCP

    mcp = FastMCP(name="engine-agent-demo", version="0.3.0")
    register_specs_with_fastmcp([blade_design_spec], mcp)
    mcp.run()  # 默认 stdio 传输


if __name__ == "__main__":
    main()
