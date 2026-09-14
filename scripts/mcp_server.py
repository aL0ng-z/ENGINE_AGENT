"""启动 FastMCP server，把 ENGINE_AGENT 全部真实 ToolSpec 注册为 MCP 工具。

用法（在 langgraph_agent 环境）：
    python scripts/mcp_server.py

或注册到 Codex：
    codex mcp add engine-agent -- D:\\Anaconda\\envs\\langgraph_agent\\python.exe \\
        D:\\ENGINE_AGENT\\scripts\\mcp_server.py

环境变量：
    ENGINE_AGENT_PROJECT_ROOT  项目根（默认 d:\\ENGINE_AGENT）
    ENGINE_AGENT_FAKE_TOOLS    设为 1 时用 fake handler 替换真实工具（不碰求解器）
    ENGINE_AGENT_SESSION_ID    MCP 会话 ID（默认 mcp）
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

PROJECT_ROOT = Path(
    os.environ.get("ENGINE_AGENT_PROJECT_ROOT", r"d:\ENGINE_AGENT")
).resolve()
SRC = PROJECT_ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from fastmcp import FastMCP  # noqa: E402

from engine_agent.tooling.contracts import ToolSpec  # noqa: E402
from engine_agent.tooling.fastmcp import register_specs_with_fastmcp  # noqa: E402


def _build_container():
    """加载真实容器（读取 .env 里的 OPENAI_API_KEY 等）。"""
    from engine_agent.composition.container import create_application_container
    from engine_agent.platform.settings import Settings

    settings = Settings.from_env(
        os.environ,
        project_root=PROJECT_ROOT,
        warn_legacy=False,
    )
    return create_application_container(settings, recover_runtime=False)


def _install_fake_tools(container):
    """用 fake handler 替换 registry 工具，不碰真实求解器（复现测试模式）。

    返回 calls 列表：每次工具调用都会 append (component, name, payload)。
    """
    from dataclasses import replace

    from engine_agent.core.results import TaskResult, TaskStatus

    calls = []

    def _log_call(component, name, payload_dict):
        """路径 B 对比测试：把 MCP 工具调用序列落盘（ENGINE_AGENT_MCP_CALL_LOG）。"""
        log_path = os.environ.get("ENGINE_AGENT_MCP_CALL_LOG")
        if not log_path:
            return
        try:
            import json

            with open(log_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"component": component, "tool": name, "payload": payload_dict}, ensure_ascii=False) + "\n")
        except OSError:
            pass

    def handler(spec, payload, context):
        payload_dict = payload.model_dump()
        calls.append((spec.component, spec.name, payload_dict))
        _log_call(spec.component, spec.name, payload_dict)
        data = {"run_id": "r_" + format(len(calls), "016x")}
        if spec.name == "blade_design_tool":
            from engine_agent.engineering.compressor.contracts import BLADE_22D_BASELINE

            data.update(
                task_id=context.execution_id,
                scheme_count=getattr(payload, "top_k", 1) or 1,
                # 真实 blade_design 会写版本化 CSV 并返回 csv_path；
                # fake 模式提供占位路径，供 geometry/cfd 工具接续（不落盘）。
                # scheme_csv_paths 的键必须是字符串：checkpoint codec
                # （agents/session/codec.py）只接受字符串键。
                csv_path=f"memory/{context.execution_id}_s1_v1.csv",
                scheme_csv_paths={str(1): f"memory/{context.execution_id}_s1_v1.csv"},
                designs=[
                    {
                        "rank": 1,
                        "params_22d": list(BLADE_22D_BASELINE),
                        "predicted_performance": {
                            "MassOut": 0.88,
                            "PressRatio": 4.68,
                            "IsEff2": 0.75,
                        },
                    }
                ],
            )
        elif spec.name == "blade_performance_evaluation_tool":
            data.update(
                predictions=[
                    {
                        "rank": 1,
                        "performance": {"MassOut": 0.88, "PressRatio": 4.68, "IsEff2": 0.75},
                    }
                ],
                predicted_performance={"MassOut": 0.88, "PressRatio": 4.68, "IsEff2": 0.75},
            )
        elif spec.name == "turbine_design_tool":
            from engine_agent.engineering.turbine.design.parameter_space import load_parameter_space

            space = load_parameter_space()
            params_66d = [(low + high) / 2 for low, high in zip(space.lower, space.upper)]
            data.update(
                params_66d=params_66d,
                candidate_count=payload.candidate_count or 1,
                candidates=[{"scheme_index": 1, "params_66d": params_66d}],
            )
        elif spec.name == "turbine_performance_evaluation_tool":
            data.update(
                performance={"mass_flow": 0.863, "expansion_ratio": 2.073, "efficiency": 0.874}
            )
        elif spec.name == "combustion_design_tool":
            data.update(
                geometry_id="scheme_01",
                candidate_count=payload.candidate_count or 1,
                candidates=[{"scheme_index": 1, "geometry_id": "scheme_01"}],
            )
        elif spec.name == "overall_design_tool":
            data.update(
                run_id=data["run_id"],
                best_design={
                    "candidate_id": 1,
                    "design_params": {"Compressor_pr": 4.68},
                    "performance": {"Actual_Thrust": 413.1},
                },
                candidates=[
                    {
                        "rank": 1,
                        "design_params": {"Compressor_pr": 4.68},
                        "performance": {"Actual_Thrust": 413.1},
                    }
                ],
            )
        elif spec.name == "overall_pipeline_summary_tool":
            data["summary"] = payload.model_dump()
        elif "simulation" in spec.name and spec.name not in {
            "turbine_simulation_tool",
            "turbine_characteristic_line_tool",
            "combustion_simulation_tool",
        }:
            data.update(
                status="completed",
                results_usable=True,
                accepted=False,
                source_kind="cfd",
                solver_executed=True,
                eligible_for_acceptance=True,
                performance={"MassOut": 0.7, "PressRatio": 4.0, "IsEff2": 0.6},
                results={
                    "post": {"performance": {"MassOut": 0.7, "PressRatio": 4.0, "IsEff2": 0.6}}
                },
            )
        elif spec.name == "turbine_simulation_tool":
            data.update(
                results_usable=True,
                accepted=False,
                source_kind="cfd",
                solver_executed=True,
                performance={"mass_flow": 0.86, "expansion_ratio": 2.07, "efficiency": 0.87},
            )
        elif spec.name == "turbine_characteristic_line_tool":
            data.update(
                results_usable=True,
                accepted=True,
                speed_lines_completed=[100],
                coverage_complete=True,
            )
        elif spec.name == "combustion_simulation_tool":
            data.update(
                results_usable=True,
                accepted=False,
                source_kind="fluent",
                solver_executed=True,
                performance={"efficiency": 0.98, "pressure_loss_pct": 4.9},
            )
        elif "visualization" in spec.name:
            data.update(
                visualization_path="/api/artifacts/a_0000000000000101",
                visualization_json_path="/api/artifacts/a_0000000000000102",
                image_path="/api/artifacts/a_0000000000000101",
                json_path="/api/artifacts/a_0000000000000102",
            )
        elif "optimization" in spec.name:
            from engine_agent.engineering.compressor.contracts import BLADE_22D_BASELINE

            # 优化专家要求 optimized_design 为完整 22 维参数列表，才能写入新版本。
            optimized = [round(v * 1.02, 6) for v in BLADE_22D_BASELINE]
            data.update(
                optimized_design_id="des_opt_" + format(len(calls), "016x"),
                status="success",
                success=True,
                feasible=True,
                optimized_design=optimized,
                best_individual={
                    "params_22d": optimized,
                    "predicted_performance": {"MassOut": 0.9, "PressRatio": 4.7, "IsEff2": 0.78},
                },
            )
        elif spec.name in {"cfd_status_check_tool", "turbine_status_check_tool",
                            "combustion_status_check_tool", "structural_status_check_tool"}:
            data.update(
                status="running",
                progress={"current": 1, "total": 10},
                message="simulation running",
            )
        elif "stop" in spec.name:
            data.update(stop_requested=True, stopped_run_ids=[data["run_id"]])
        elif spec.name in {"geometry_preprocessing_tool", "turbine_geometry_tool"}:
            data.update(
                geometry_id="geo_" + format(len(calls), "016x"),
                artifacts={"geomturbo": f"artifact://geo_{len(calls):016x}/geomturbo"},
            )
        return TaskResult(TaskStatus.SUCCESS, data=data)

    for spec in container.registry.query():
        container.registry._tools[spec.key] = replace(
            spec, handler=lambda payload, context, spec=spec: handler(spec, payload, context)
        )
    return calls


def main() -> None:
    container = _build_container()
    # 注意：真实工具链需要 NUMECA/CFX/模型权重；测试模式用 fake handler。
    if os.environ.get("ENGINE_AGENT_FAKE_TOOLS", "1") == "1":
        calls = _install_fake_tools(container)
        print(f"[mcp_server] fake tools installed: {len(calls)} calls tracked", file=sys.stderr)
    specs = tuple(container.registry.query())
    print(f"[mcp_server] registering {len(specs)} tools to FastMCP", file=sys.stderr)

    mcp = FastMCP(
        name="engine-agent",
        version="0.3.0",
        instructions=(
            "ENGINE_AGENT 领域工具：通过 design→optimization→geometry→simulation→status "
            "完成压气机/涡轮/燃烧室/总体设计链。工具名即 ToolSpec.name，参数来自各自输入模型。"
        ),
    )
    register_specs_with_fastmcp(
        specs,
        mcp,
        session_id=os.environ.get("ENGINE_AGENT_SESSION_ID", "mcp"),
    )
    mcp.run()  # stdio


if __name__ == "__main__":
    main()
