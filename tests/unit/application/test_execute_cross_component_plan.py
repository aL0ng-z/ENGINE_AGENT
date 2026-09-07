"""ExecuteCrossComponentPlan 合同：与旧 _run_cross_component_workflow 语义一致（Phase 6A）。

计划编译经 composition 的 ``build_cross_component_stage_planner`` 注入
（绑定旧部件 planner）；dispatcher/workspace_writer/event_sink 用 fake 复现
既有测试的 fake child 行为。
"""

from __future__ import annotations

from typing import Any

from engine_agent.application.workflows.execute_cross_component_plan import (
    ExecuteCrossComponentPlan,
)
from engine_agent.agents import component_expert
from engine_agent.composition.services import build_cross_component_stage_planner


def _stage_planner():
    return build_cross_component_stage_planner(
        compressor_plan=component_expert._compressor_cross_component_plan,
        combustion_plan=component_expert._combustion_task_plan,
        turbine_plan=component_expert._turbine_task_plan,
    )


def _fake_components():
    routed: list[tuple[str, str]] = []

    def dispatcher(
        *,
        component,
        action,
        request_text,
        state,
        language,
        index,
        total,
        task_id,
        task_type,
        subtype,
    ):
        routed.append((component, action))
        return {
            "component_state": {"last_action": action},
            "run_id": f"r_cross_{len(routed)}",
            "final_result": f"{component}-{action}-完成",
        }

    def workspace_writer(*, component, action, result, state):
        workspaces = dict(state.get("component_workspaces") or {})
        workspaces[component] = {"component_state": dict(result.get("component_state") or {})}
        state["component_workspaces"] = workspaces
        return {
            "component_id": component,
            "component_state": workspaces[component]["component_state"],
        }

    return dispatcher, workspace_writer, routed


def test_cross_component_plan_executes_stages_in_plan_order():
    question = "燃烧室生成2个方案并可视化，然后涡轮生成2个方案并评估，不运行CFD"
    dispatcher, writer, routed = _fake_components()
    events: list[dict[str, Any]] = []
    use_case = ExecuteCrossComponentPlan(
        stage_planner=_stage_planner(),
        dispatcher=dispatcher,
        workspace_writer=writer,
        event_sink=events.append,
    )
    state: dict[str, Any] = {}
    result = use_case.execute(
        request_text=question,
        performance_state={},
        state=state,
        full_access_mode=False,
    )

    assert routed == [
        ("combustion", "design"),
        ("combustion", "visualize"),
        ("turbine", "design"),
        ("turbine", "evaluate"),
    ]
    workflow = result["multi_component_workflow"]
    assert workflow["status"] == "success"
    assert workflow["task_queue"] == ["design", "visualize", "design_2", "evaluate"]
    assert set(state["component_workspaces"]) == {"combustion", "turbine"}
    assert [e["component_id"] for e in events] == [
        "combustion",
        "combustion",
        "turbine",
        "turbine",
    ]
    assert all(e.get("workspace_update") for e in events)
    assert result["results_usable"] is True


def test_solver_action_requires_full_access():
    question = "设计压气机，然后对压气机执行CFD仿真"
    dispatcher, writer, _ = _fake_components()
    use_case = ExecuteCrossComponentPlan(
        stage_planner=_stage_planner(),
        dispatcher=dispatcher,
        workspace_writer=writer,
    )
    result = use_case.execute(
        request_text=question,
        performance_state={},
        state={},
        full_access_mode=False,
    )
    assert result.get("requires_full_access") is True or result.get("error")
    assert result["results_usable"] is False


def test_failure_stops_remaining_stages():
    dispatcher, writer, routed = _fake_components()

    def failing_dispatcher(**kwargs):
        routed.append((kwargs["component"], kwargs["action"]))
        if len(routed) == 1:
            return {"error_message": "阶段失败", "final_result": ""}
        return dispatcher(**kwargs)

    use_case = ExecuteCrossComponentPlan(
        stage_planner=_stage_planner(),
        dispatcher=failing_dispatcher,
        workspace_writer=writer,
    )
    question = "燃烧室生成2个方案并可视化，然后涡轮生成2个方案并评估，不运行CFD"
    result = use_case.execute(
        request_text=question,
        performance_state={},
        state={},
        full_access_mode=False,
    )
    assert result["multi_component_workflow"]["status"] == "failed"
    assert result["results_usable"] is False
    assert result["error"]
    assert len(result["multi_component_workflow"]["stages"]) == 1
    assert routed == [("combustion", "design")]


def test_empty_plan_returns_legacy_error():
    dispatcher, writer, _ = _fake_components()
    use_case = ExecuteCrossComponentPlan(
        stage_planner=_stage_planner(),
        dispatcher=dispatcher,
        workspace_writer=writer,
    )
    result = use_case.execute(
        request_text="你好",
        performance_state={},
        state={},
        full_access_mode=False,
    )
    assert result == {
        "error": "没有从请求中解析出可执行的跨部件阶段。",
        "results_usable": False,
    }


def test_use_case_does_not_import_component_expert_directly():
    """应用用例不直接依赖旧节点模块或 orchestration（由装配注入）。"""

    from pathlib import Path

    source = (
        Path(__file__).resolve().parents[3]
        / "src"
        / "engine_agent"
        / "application"
        / "workflows"
        / "execute_cross_component_plan.py"
    ).read_text(encoding="utf-8")
    assert "engine_agent.agents" not in source
    assert "engine_agent.orchestration" not in source
