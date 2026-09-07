"""跨部件计划编译合同：与旧 _cross_component_stage_plan 输出一致（Phase 6A）。"""

from __future__ import annotations

from engine_agent.agents import component_expert
from engine_agent.orchestration.planning.cross_component import (
    cross_component_stage_plan,
    ordered_explicit_components,
)


def _planners():
    """绑定旧部件 planner（迁移期注入：未提取的部分继续用旧实现）。"""

    return dict(
        compressor_plan=component_expert._compressor_cross_component_plan,
        combustion_plan=component_expert._combustion_task_plan,
        turbine_plan=component_expert._turbine_task_plan,
    )


def test_cross_component_stage_plan_matches_legacy_output():
    samples = [
        "设计压气机和涡轮，然后对压气机执行CFD仿真",
        "压气机设计，接着涡轮设计，最后可视化涡轮",
        "先设计燃烧室，然后仿真燃烧室",
        "压气机和涡轮一起优化",
        "设计涡轮叶片然后执行结构强度校核",
        "不要启动压气机CFD仿真，只做设计",
    ]
    for text in samples:
        expected = component_expert._cross_component_stage_plan(text)
        actual = cross_component_stage_plan(text, **_planners())
        assert actual == expected, text


def test_ordered_explicit_components_preserves_conversational_order():
    assert ordered_explicit_components("先压气机再涡轮") == ["compressor", "turbine"]
    assert ordered_explicit_components("涡轮和压气机") == ["turbine", "compressor"]
    assert ordered_explicit_components("总体方案") == ["performance"]
    assert ordered_explicit_components("你好") == []


def test_negated_actions_are_filtered():
    plan = cross_component_stage_plan("生成压气机方案，不要执行压气机CFD仿真", **_planners())
    actions = [(stage["component_id"], stage["action"]) for stage in plan]
    # 旧行为：否定 simulate 后 compressor planner 仍产出 design；simulate 被过滤。
    assert ("compressor", "simulate") not in actions
    assert ("compressor", "design") in actions


def test_stage_plan_shape_is_component_action_request():
    plan = cross_component_stage_plan("设计压气机，然后可视化压气机", **_planners())
    for stage in plan:
        assert set(stage) == {"component_id", "action", "request_text"}
        assert stage["component_id"] in {"compressor", "turbine", "combustion"}
