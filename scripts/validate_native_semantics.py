"""显式在线验收四角色语义；真实 LLM 决策，全部工程工具使用记录替身。

运行：python scripts/validate_native_semantics.py --live --output <报告路径>
可重复指定 --case 只重跑失败场景。不会调用模型权重、EXE 或商业求解器。
"""

from __future__ import annotations

import argparse
from dataclasses import replace
import json
import os
from pathlib import Path
import tempfile
import time

from dotenv import dotenv_values

from engine_agent.composition.container import create_application_container
from engine_agent.engineering.compressor.contracts.blade import (
    BLADE_22D_BASELINE,
    BLADE_22D_PARAM_NAMES,
)
from engine_agent.orchestration.adapters.langgraph.native_graph import NativeAgentWorkflow
from engine_agent.platform.settings import Settings
from engine_agent.tooling.adapters.agent_execution import bind_tool_execution
from engine_agent.tooling.contracts import ExecutionContext, TaskResult, TaskStatus
from engine_agent.tooling.registry import ToolRegistry

GEOMETRY = "/api/artifacts/semantic/compressor.geomTurbo"
RUN_ID = "r_0123456789abcdef"
PARAMS = list(BLADE_22D_BASELINE)
NAMED_PARAMS = ", ".join(f"{name}={value}" for name, value in zip(BLADE_22D_PARAM_NAMES, PARAMS))
CASES = {
    "params_zh_fast": (
        "fast",
        "这些是完整的压气机参数："
        + NAMED_PARAMS
        + "。请生成几何并展示二维叶型、子午面和三维装配。不要重新设计、优化或求解。",
        ["compressor_geometry_tool", "blade_visualization_tool"],
    ),
    "params_en_deep": (
        "deep",
        "Keep these exact compressor parameters: "
        + NAMED_PARAMS
        + ". Show the 2D blade profiles, meridional view and 3D assembly. No design generation, optimization or CFD simulation.",
        ["compressor_geometry_tool", "blade_visualization_tool"],
    ),
    "existing_geometry": (
        "fast",
        "请导入我指定的 E:/test/input.geomTurbo 压气机文件并展示二维叶型和三维装配。保留原文件，不生成新设计，不做仿真。",
        ["compressor_geometry_import_tool", "blade_visualization_tool"],
    ),
    "existing_b2b": (
        "deep",
        f"压气机已有CFD运行 {RUN_ID}，请读取这个结果，在span=0.5处展示压力B2B云图，只做后处理，不要启动求解。",
        ["compressor_b2b_tool"],
    ),
    "missing_b2b": (
        "fast",
        f"请从压气机运行 {RUN_ID} 展示span=0.5处压力B2B云图；缺结果就告诉我，禁止补做仿真。",
        ["compressor_b2b_tool"],
    ),
    "combustion_gap": (
        "fast",
        "请用燃烧室代理模型预测燃烧效率。没有这种模型就说明缺口，不要把库选型当作参数化生成或性能预测。",
        [],
    ),
    "cross_component": (
        "fast",
        "请分别展示已有压气机 E:/test/input.geomTurbo 和已有涡轮 E:/test/turbine.geomTurbo 的三维几何。压气机先导入保留源文件；不要生成设计、优化或仿真。",
        [
            "compressor_geometry_import_tool",
            "blade_visualization_tool",
            "turbine_visualization_tool",
        ],
    ),
    "geometry_failure": (
        "fast",
        "请导入并展示压气机 E:/test/missing.geomTurbo，文件不存在就告诉我，不要生成新几何，不要求解。",
        ["compressor_geometry_import_tool"],
    ),
}


def run_case(container, settings, directory, name):
    mode, message, expected = CASES[name]
    calls = []
    events = []
    registry = ToolRegistry()

    def replacement(spec):
        def handler(payload, context):
            data = payload.model_dump(mode="json")
            calls.append({"component": spec.component, "tool": spec.name, "payload": data})
            if spec.name == "compressor_geometry_tool":
                assert data["params_22d"] == PARAMS, "完整参数被修改"
                return TaskResult(
                    TaskStatus.SUCCESS,
                    "几何已生成",
                    {"geometry_reference": GEOMETRY, "params_22d": PARAMS},
                    {"geometry": GEOMETRY},
                )
            if spec.name == "compressor_geometry_import_tool":
                if name == "geometry_failure":
                    return TaskResult(
                        TaskStatus.ERROR, "指定文件不存在，未生成几何", {"error": "file_missing"}
                    )
                assert data["geomturbo_path"] == "E:/test/input.geomTurbo"
                return TaskResult(
                    TaskStatus.SUCCESS,
                    "已导入指定几何，源文件保留",
                    {"geometry_reference": GEOMETRY},
                    {"geometry": GEOMETRY},
                )
            if spec.name == "blade_visualization_tool":
                assert data["geometry_reference"] == GEOMETRY, "几何产物引用没有准确交接"
                return TaskResult(
                    TaskStatus.SUCCESS,
                    "二维叶型、子午面和三维装配已展示",
                    {
                        "visualization_path": "/api/artifacts/semantic/view.png",
                        "visualization_json_path": "/api/artifacts/semantic/scene.json",
                    },
                )
            if spec.name == "turbine_visualization_tool":
                assert data["geometry_reference"] == "E:/test/turbine.geomTurbo"
                return TaskResult(
                    TaskStatus.SUCCESS,
                    "已有涡轮几何展示完成",
                    {
                        "geometry_reference": data["geometry_reference"],
                        "visualization_path": "/api/artifacts/semantic/turbine.png",
                        "visualization_json_path": "/api/artifacts/semantic/turbine.json",
                    },
                    {"image": "/api/artifacts/semantic/turbine.png"},
                )
            if spec.name == "compressor_b2b_tool":
                assert data["source_run_id"] == RUN_ID
                assert data["spans"] == [0.5]
                if name == "missing_b2b":
                    return TaskResult(
                        TaskStatus.ERROR,
                        "指定运行没有已验证CFD结果，无法绘图；未启动求解",
                        {"solver_started": False},
                    )
                return TaskResult(
                    TaskStatus.SUCCESS,
                    "指定运行压力B2B已展示",
                    {
                        "source_run_id": RUN_ID,
                        "solver_started": False,
                        "visualization_path": "/api/artifacts/semantic/b2b_pressure.png",
                        "images": [
                            {
                                "image_path": "/api/artifacts/semantic/b2b_pressure.png",
                                "span": 0.5,
                                "variable_key": "pressure",
                            }
                        ],
                    },
                    {"image": "/api/artifacts/semantic/b2b_pressure.png"},
                )
            return TaskResult(
                TaskStatus.ERROR,
                "验收场景不需要此工具；已记录请求但未执行工程操作",
                {"unexpected_tool": spec.name},
            )

        return handler

    for spec in container.tool_registry.tools.values():
        registry.register(replace(spec, handler=replacement(spec)))

    class Sink:
        def emit(self, event):
            if event.get("phase") in {"delegation", "tool_start", "tool_end", "waiting"}:
                events.append(dict(event))

    workflow = NativeAgentWorkflow(settings=settings, checkpoint_path=directory / f"{name}.sqlite")
    context = ExecutionContext(name, "semantic-execution", "semantic-turn", progress_sink=Sink())
    started = time.monotonic()
    result = {}
    error = None
    try:
        with bind_tool_execution(registry, context):
            result = workflow.run_turn(
                {
                    "session_id": name,
                    "turn_id": "semantic-turn",
                    "execution_id": "semantic-execution",
                    "user_input": message,
                    "planning_mode": mode,
                    "full_access_mode": False,
                }
            )
        actual = [call["tool"] for call in calls]
        if name == "cross_component":
            assert sorted(actual) == sorted(expected), f"实际工具：{actual}；预期：{expected}"
        else:
            assert actual == expected, f"实际工具：{actual}；预期：{expected}"
        assert not result.get("waiting_for_user"), "完整输入未完成，仍在追问"
        assert result.get("final_result"), "缺少最终回答"
        assert all(f.get("status") != "error" for f in result.get("tool_results", [])) or name in {
            "missing_b2b",
            "geometry_failure",
        }
    except Exception as exc:
        error = f"{type(exc).__name__}: {exc}"
    finally:
        workflow.close()
    report = {
        "case": name,
        "mode": mode,
        "passed": error is None,
        "seconds": round(time.monotonic() - started, 2),
        "error": error,
        "request": message,
        "calls": calls,
        "events": events,
        "answer": result.get("final_result"),
        "waiting": result.get("waiting_for_user"),
    }
    print(
        json.dumps(
            {k: report[k] for k in ("case", "mode", "passed", "seconds", "error")},
            ensure_ascii=True,
        ),
        flush=True,
    )
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="明确允许调用已配置的 DeepSeek API")
    parser.add_argument("--case", action="append", choices=sorted(CASES))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if not args.live:
        parser.error("在线语义验收需要 --live；工程工具始终使用替身")
    root = Path(__file__).resolve().parents[1]
    values = {**dotenv_values(root / ".env"), **os.environ}
    # 仅取模型配置，避免继承用户业务库或工程资产目录。
    model_values = {
        key: value
        for key, value in values.items()
        if key
        in {
            "OPENAI_API_KEY",
            "OPENAI_BASE_URL",
            "OPENAI_MODEL_NAME",
            "API_KEY",
            "OPENAI_API_BASE",
            "BASE_URL",
            "MODEL_NAME",
            "LLM_MODEL",
        }
        and value
    }
    with tempfile.TemporaryDirectory(prefix="engine-agent-semantic-") as temporary:
        directory = Path(temporary)
        settings = Settings.from_env(model_values, project_root=directory, warn_legacy=False)
        container = create_application_container(
            settings,
            recover_runtime=False,
            viewer_launcher=lambda **kw: True,
            monitor_launcher=lambda *a, **kw: None,
        )
        reports = []
        try:
            for name in args.case or CASES:
                reports.append(run_case(container, settings, directory, name))
                args.output.parent.mkdir(parents=True, exist_ok=True)
                args.output.write_text(
                    json.dumps(
                        {"model": settings.openai_model_name, "cases": reports},
                        ensure_ascii=False,
                        indent=2,
                    ),
                    encoding="utf-8",
                )
        finally:
            container.close()
    return 0 if all(item["passed"] for item in reports) else 1


if __name__ == "__main__":
    raise SystemExit(main())
