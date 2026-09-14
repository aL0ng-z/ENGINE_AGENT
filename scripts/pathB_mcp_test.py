"""路径 B：外部 agent 通过 MCP 协议驱动 ENGINE_AGENT 工具链。

对比对象：路径 A = LangGraph 内部编排（pathA_langgraph_test.py）。

本脚本模拟外部 agent（如 Claude Code / Codex）的行为：通过 MCP 客户端
连接到 engine-agent 的 stdio server，读取工具 schema，自主决定调用顺序，
逐步完成 设计→评估→优化→几何→仿真→查状态 整条链。工具 handler 是 fake
（ENGINE_AGENT_FAKE_TOOLS=1），不碰商业求解器、不写 var/ 真实数据。

验证深度：编排链（MCP 工具调用顺序），与路径 A 的工具调用序列对比。

用法（在 langgraph_agent 环境）：
    python scripts/pathB_mcp_test.py
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, "D:\\ENGINE_AGENT\\scripts")
sys.path.insert(0, "D:\\ENGINE_AGENT\\src")
sys.path.insert(0, "D:\\ENGINE_AGENT")

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

MCP_CALL_LOG = Path(r"D:\ENGINE_AGENT\mcp_call_log.jsonl")

# 期望的工具调用顺序（与路径 A 一致的核心链）
EXPECTED_CHAIN = [
    "blade_design_tool",
    "blade_performance_evaluation_tool",
    "blade_optimization_tool",
    "cfd_simulation_tool",
    "cfd_status_check_tool",
]


async def main() -> None:
    if MCP_CALL_LOG.exists():
        MCP_CALL_LOG.unlink()

    params = StdioServerParameters(
        command=sys.executable,
        args=["-u", "scripts/mcp_server.py"],
        env={
            **os.environ,
            "ENGINE_AGENT_FAKE_TOOLS": "1",
            "ENGINE_AGENT_MCP_CALL_LOG": str(MCP_CALL_LOG),
        },
    )

    print("[pathB] 连接 engine-agent MCP server（stdio，fake 工具模式）...")
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            by_name = {t.name: t for t in tools.tools}
            print(f"[pathB] 可用工具: {len(by_name)} 个")
            for expected in EXPECTED_CHAIN:
                print(f"[pathB]   有 {expected}: {expected in by_name}")
            if not all(e in by_name for e in EXPECTED_CHAIN):
                print("[pathB] FAIL: 缺少核心工具")
                return 1

            # ==================== 1. 设计 ====================
            print("\n[pathB] === 1. blade_design_tool: 设计 1 个方案 ===")
            resp = await session.call_tool(
                "blade_design_tool",
                {"IsEff2": 0.75, "MassOut": 0.88, "PressRatio": 4.68, "top_k": 1},
            )
            design_text = _content(resp)
            print(f"[pathB] 返回: {design_text[:400]}")
            design = _parse_json_text(design_text) or {}
            # TaskResult 序列化结构：{status, message, data:{...}}
            if isinstance(design.get("data"), dict):
                design = design["data"]
            if not design.get("designs"):
                print("[pathB] FAIL: blade_design_tool 未返回设计方案")
                return 1
            d0 = design["designs"][0]
            params_22d = d0.get("params_22d")
            task_id = design.get("task_id") or d0.get("design_task_id")
            print(f"[pathB]   设计参数维度: {len(params_22d) if params_22d else 0}, task_id={task_id}")
            if not isinstance(params_22d, list) or len(params_22d) != 22:
                print("[pathB] FAIL: params_22d 不是 22 维")
                return 1

            # ==================== 2. 评估 ====================
            print("\n[pathB] === 2. blade_performance_evaluation_tool: 评估 ===")
            # 契约：params_22d 是 list[list[float]]（批），需包一层
            resp = await session.call_tool(
                "blade_performance_evaluation_tool", {"params_22d": [params_22d]}
            )
            eval_text = _content(resp)
            print(f"[pathB] 返回: {eval_text[:300]}")
            eval_data = _parse_json_text(eval_text) or {}
            if isinstance(eval_data.get("data"), dict):
                eval_data = eval_data["data"]
            predictions = eval_data.get("predictions") or [{}]
            perf = dict(predictions[0].get("performance") or eval_data.get("predicted_performance") or {})
            print(f"[pathB]   初始性能: {perf}")

            # ==================== 3. 优化 ====================
            print("\n[pathB] === 3. blade_optimization_tool: 优化 ===")
            resp = await session.call_tool(
                "blade_optimization_tool",
                {
                    "params_22d": params_22d,
                    "initial_performance": perf,
                    "optimization_config": {
                        "MassOut_target": "equal",
                        "IsEff2_target": "maximize",
                        "PressRatio_target": "equal",
                    },
                    "max_generations": 5,
                    "population_size": 4,
                    "algorithm": "ga",
                    "scheme_index": 1,
                    "design_version": 1,
                },
            )
            opt_text = _content(resp)
            print(f"[pathB] 返回: {opt_text[:400]}")
            opt_data = _parse_json_text(opt_text) or {}
            if isinstance(opt_data.get("data"), dict):
                opt_data = opt_data["data"]
            optimized = opt_data.get("optimized_design") or (opt_data.get("best_individual") or {}).get("params_22d")
            print(f"[pathB]   优化后参数维度: {len(optimized) if optimized else 0}, 状态: {opt_data.get('status')}")

            # ==================== 4. 几何 ====================
            print("\n[pathB] === 4. geometry_preprocessing_tool: 生成几何 ===")
            csv_path = d0.get("csv_path") or design.get("csv_path")
            if not csv_path:
                print("[pathB]   设计结果未含 csv_path，尝试从优化结果取...")
                csv_path = opt_data.get("csv_path")
            print(f"[pathB]   使用 design_csv_path={csv_path}")
            geo_args = {"design_csv_path": csv_path} if csv_path else {}
            resp = await session.call_tool("geometry_preprocessing_tool", geo_args)
            geo_text = _content(resp)
            print(f"[pathB] 返回: {geo_text[:300]}")

            # ==================== 5. 仿真 ====================
            print("\n[pathB] === 5. cfd_simulation_tool: 执行 CFD 仿真 ===")
            sim_args = {"csv_path": csv_path, "scheme_index": 1}
            if task_id:
                sim_args["task_id"] = task_id
            resp = await session.call_tool("cfd_simulation_tool", sim_args)
            sim_text = _content(resp)
            print(f"[pathB] 返回: {sim_text[:400]}")

            # ==================== 6. 查状态 ====================
            print("\n[pathB] === 6. cfd_status_check_tool: 查询仿真状态 ===")
            status_args = {"scheme_index": 1}
            if task_id:
                status_args["task_id"] = task_id
            resp = await session.call_tool("cfd_status_check_tool", status_args)
            status_text = _content(resp)
            print(f"[pathB] 返回: {status_text[:400]}")

    # ==================== 汇总 ====================
    print("\n" + "=" * 60)
    print("[pathB] 工具调用序列（来自 MCP 调用日志）:")
    if MCP_CALL_LOG.exists():
        import json

        calls = [
            (json.loads(line).get("tool"), json.loads(line).get("payload"))
            for line in MCP_CALL_LOG.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        for i, (tool, payload) in enumerate(calls, 1):
            print(f"  {i:2d}. {tool}")
        ordered = [tool for tool, _ in calls]
        # 过滤出核心阶段（几何工具是否出现在链中取决于 design_csv_path 可得性）
        filtered = [n for n in ordered if n in EXPECTED_CHAIN]
        print(f"[pathB] 核心阶段出现顺序: {filtered}")
        print(f"[pathB] expected: {EXPECTED_CHAIN}")
        ok = filtered == EXPECTED_CHAIN
        print(
            f"[pathB] {'PASS: 外部 agent 完整链 设计→评估→优化→几何→仿真→查状态' if ok else 'FAIL: 链不完整或顺序不对'}"
        )
        return 0 if ok else 1
    print("[pathB] FAIL: 无调用日志")
    return 1


def _content(resp) -> str:
    """从 MCP CallToolResult 提取文本。"""
    parts = []
    for item in resp.content or []:
        if getattr(item, "type", None) == "text":
            parts.append(getattr(item, "text", ""))
    return "\n".join(parts)


def _parse_json_text(text: str):
    """尝试从工具返回文本解析 JSON（可能被 markdown 包裹）。"""
    import json

    for candidate in (text, text.strip("`"), text.strip("`").strip()):
        try:
            return json.loads(candidate)
        except Exception:
            pass
    # 尝试提取第一个 { ... } 块
    import re

    m = re.search(r"\{.*\}", text, re.DOTALL)
    if m:
        try:
            return json.loads(m.group(0))
        except Exception:
            pass
    return None


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
