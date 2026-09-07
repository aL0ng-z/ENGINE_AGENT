"""orchestration 总体解析/计划合同的直接 characterization。

现有 ``tests/contract/test_agent_routing.py`` 已锁定旧行为（162 项经旧
re-export 路径通过）；此处补充新模块的单一来源断言与依赖纯净性。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from engine_agent.orchestration.domain.intent import (
    COMPONENT_INTENT_PATTERNS,
    DISPLAY_NAMES,
)
from engine_agent.orchestration.domain.task_plan import (
    ACTION_TASK_CONTRACT,
    normalized_component_tasks,
)
from engine_agent.orchestration.parsing.common import (
    extract_number,
    is_scheme_reference_number,
    parse_small_positive_integer,
    percent_fraction,
)
from engine_agent.orchestration.parsing.quantities import (
    _OVERALL_DEFAULT_TARGET,
    overall_target_updates,
    overall_validation_error,
    requested_overall_candidate_count,
    requested_overall_scheme_indices,
)
from engine_agent.orchestration.planning.intent_router import resolve_component_intent
from engine_agent.orchestration.planning.performance import (
    detect_overall_action,
    overall_plan_projection,
)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("生成5个总体方案", 5),
        ("给我十二个整机设计方案", 12),
        ("generate 7 overall schemes", 7),
        ("再来一批备选方案", None),
        ("这个方案的实际性能是多少", None),
        ("方案3的推力是多少", None),
    ],
)
def test_overall_candidate_count_characterization(text, expected):
    assert requested_overall_candidate_count(text) == expected


def test_overall_target_updates_characterization():
    updates = overall_target_updates(
        "高度10000m、马赫0.8、燃料RP3、推力413.10980797848873N、" "压气机进口实际流量0.88kg/s"
    )
    assert updates == {
        "altitude_m": 10000.0,
        "mach": 0.8,
        "fuel_type": "RP3",
        "target_thrust_n": 413.10980797848873,
        "compressor_inlet_actual_mass_flow_kg_s": 0.88,
    }
    assert overall_target_updates("你好") == {}
    # 单位换算：km → m，kN → N。
    assert overall_target_updates("高度11km 推力0.5kN") == {
        "altitude_m": 11000.0,
        "target_thrust_n": 500.0,
    }


def test_overall_scheme_indices_characterization():
    assert requested_overall_scheme_indices("比较方案1和2") == [1, 2]
    assert requested_overall_scheme_indices("第三总体方案") == [3]
    assert requested_overall_scheme_indices("最优方案") == [1]
    assert requested_overall_scheme_indices("生成五个方案") == []


def test_overall_validation_error_characterization():
    valid = dict(_OVERALL_DEFAULT_TARGET)
    assert overall_validation_error(valid, 10, "zh") is None
    assert overall_validation_error({**valid, "fuel_type": "RP5"}, 10, "zh") is not None
    assert overall_validation_error({**valid, "mach": 0.5}, 10, "en") is not None
    assert overall_validation_error(valid, 0, "zh") is not None
    assert overall_validation_error(valid, 101, "zh") is not None


@pytest.mark.parametrize(
    "text, expected",
    [
        ("生成5个总体方案", "design"),
        ("查看总体方案的实际性能", "report"),
        ("展示整机三维几何", "visualize"),
        ("停止总体任务", "stop"),
        ("总体任务状态怎么样了", "status"),
        ("你好", "chat"),
        ("执行整机仿真", "simulate"),
    ],
)
def test_detect_overall_action_characterization(text, expected):
    assert detect_overall_action(text) == expected


def test_intent_router_characterization():
    assert resolve_component_intent("生成5个总体方案") == "performance"
    assert (
        resolve_component_intent("压气机设计", workspace_component_id="compressor") == "compressor"
    )
    assert resolve_component_intent("涡轮优化") == "turbine"
    assert resolve_component_intent("燃烧室仿真") == "combustion"
    # 多部件显式提及 → 总体。
    assert resolve_component_intent("压气机和涡轮一起设计") == "performance"
    # 省略部件 + 工作区与上一轮一致 → 承接。
    assert (
        resolve_component_intent(
            "它的性能怎么样",
            workspace_component_id="turbine",
            previous_component_id="turbine",
        )
        == "turbine"
    )
    # 等待用户时的简短回答归提问部件。
    assert (
        resolve_component_intent(
            "是的",
            workspace_component_id="compressor",
            previous_component_id="turbine",
            previous_state={"waiting_for_user": True},
        )
        == "turbine"
    )


def test_task_plan_projection_characterization():
    projection = overall_plan_projection("design", "生成5个总体方案")
    assert projection == {"actions": ["design"], "candidate_count": 5}
    assert overall_plan_projection("design", "总体设计") == {
        "actions": ["design"],
        "candidate_count": 10,
    }
    assert overall_plan_projection("report", "查看方案") is None


def test_normalized_component_tasks_characterization():
    task_ids, subtypes, actions = normalized_component_tasks(
        ["design", "report", "simulate", "simulate"]
    )
    assert task_ids == ["design", "evaluate", "simulate", "simulate_2"]
    assert subtypes == {
        "evaluate": "report",
        "simulate": "cfd",
        "simulate_2": "cfd",
    }
    assert actions == {
        "design": "design",
        "evaluate": "report",
        "simulate": "simulate",
        "simulate_2": "simulate",
    }
    assert ACTION_TASK_CONTRACT["integrated"] == ("simulate", "integrated")


def test_shared_parsing_primitives_characterization():
    assert extract_number("推力为413.1N", ("推力", "thrust")) == 413.1
    assert extract_number("流量 0.88", ("流量",)) == 0.88
    assert extract_number("方案3的性能", ("性能",)) is None
    assert is_scheme_reference_number("方案3的性能", 2, 3) is True
    assert is_scheme_reference_number("推力为3N", 2, 3) is False
    assert parse_small_positive_integer("三") == 3
    assert parse_small_positive_integer("十二") == 12
    assert parse_small_positive_integer("0") is None
    assert percent_fraction(85.0) == 0.85
    assert percent_fraction(0.85) == 0.85


def test_orchestration_modules_do_not_import_web_or_flask():
    root = Path(__file__).resolve().parents[3] / "src" / "engine_agent" / "orchestration"
    offenders = []
    for source in sorted(root.rglob("*.py")):
        text = source.read_text(encoding="utf-8")
        for forbidden in ("engine_agent.web", "engine_agent.viewer", "from flask"):
            if forbidden in text:
                offenders.append((source.name, forbidden))
    assert offenders == []
    assert set(DISPLAY_NAMES) == set(COMPONENT_INTENT_PATTERNS)
