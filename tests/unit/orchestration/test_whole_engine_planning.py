"""整机计划编译合同：stage 顺序/命名/task 投影与旧 pipeline 一致（Phase 6）。"""

from __future__ import annotations

from engine_agent.orchestration.planning.whole_engine import (
    WHOLE_ENGINE_STAGE_ACTIONS,
    WHOLE_ENGINE_STAGE_ORDER,
    filter_stage_order,
    legacy_task_projection,
    stage_component,
    whole_engine_plan_projection,
)


def test_stage_order_matches_the_legacy_pipeline_order():
    # 与 agents/component_expert._WHOLE_ENGINE_STAGE_ORDER 逐项对照。
    from engine_agent.agents import component_expert

    assert list(WHOLE_ENGINE_STAGE_ORDER) == list(component_expert._WHOLE_ENGINE_STAGE_ORDER)
    assert dict(WHOLE_ENGINE_STAGE_ACTIONS) == dict(component_expert._WHOLE_ENGINE_STAGE_ACTIONS)


def test_stage_component_resolves_each_prefix():
    assert stage_component("overall.design") == "performance"
    assert stage_component("compressor.cfd") == "compressor"
    assert stage_component("combustion.design") == "combustion"
    assert stage_component("turbine.pipeline") == "turbine"


def test_filter_stage_order_matches_legacy_conditional_rules():
    # 全部选项开启：完整顺序。
    full = filter_stage_order(
        structural_enabled=True,
        characteristic_enabled=True,
        weak_coupling_enabled=True,
        optimization_enabled=True,
    )
    assert full == list(WHOLE_ENGINE_STAGE_ORDER)
    # 全部关闭：去掉结构/特性/弱耦合/优化阶段（旧规则原样）。
    minimal = filter_stage_order(
        structural_enabled=False,
        characteristic_enabled=False,
        weak_coupling_enabled=False,
        optimization_enabled=False,
    )
    assert "compressor.structural" not in minimal
    assert "turbine.characteristic" not in minimal
    assert "overall.weak_coupling" not in minimal
    assert "compressor.optimization" not in minimal
    assert "compressor.optimized_evaluation" not in minimal
    assert "turbine.optimization" not in minimal
    assert "turbine.optimized_evaluation" not in minimal
    assert "overall.design" in minimal
    assert "overall.summary" in minimal
    assert minimal[0] == "overall.design"
    assert minimal[-1] == "overall.summary"


def test_legacy_task_projection_uses_the_compressor_numbering_rules():
    # 完整顺序下的编号（与旧 _normalized_component_tasks 的 zip 一致）。
    stage_task_ids, task_subtypes = legacy_task_projection()
    assert stage_task_ids["overall.design"] == "design"
    assert stage_task_ids["compressor.design"] == "design_2"
    assert stage_task_ids["combustion.design"] == "design_3"
    assert stage_task_ids["turbine.design"] == "design_4"
    assert stage_task_ids["overall.summary"].startswith("evaluate")
    # simulate 系列按 subtype 编号（cfd/characteristic/structural…）。
    assert "simulate" in task_subtypes
    assert task_subtypes["simulate"] == "cfd"


def test_whole_engine_plan_projection_shape_matches_legacy_fields():
    projection = whole_engine_plan_projection(
        target={"mach": 0.8},
        solver_policy={"structural_enabled": False},
    )
    assert projection["pipeline_version"] == "whole-engine-pipeline-v1"
    assert projection["stage_order"][0] == "overall.design"
    assert projection["stage_order"][-1] == "overall.summary"
    assert projection["target"] == {"mach": 0.8}
    assert projection["solver_policy"] == {"structural_enabled": False}
    assert projection["stage_task_ids"]["overall.design"] == "design"
    assert isinstance(projection["task_subtypes"], dict)
