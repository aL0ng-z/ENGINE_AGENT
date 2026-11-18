"""orchestration.presentation 合同：与旧展示函数输出一致（Phase 7）。"""

from __future__ import annotations

from engine_agent.agents import component_expert
from engine_agent.orchestration.presentation.common import (
    display_number,
    display_percent_fraction,
)
from engine_agent.orchestration.presentation.component_results import (
    overall_parameter_lines,
    overall_ranking_explanation_lines,
)
from engine_agent.orchestration.presentation.whole_engine_results import integrated_target_comparison_lines

_CANDIDATES = [
    {
        "rank": 1,
        "design_params": {
            "Compressor_pr": 4.6437,
            "Compressor_eff": 0.82,
            "Burner_tt_ex": 1200.0,
        },
        "performance": {"SFC": 0.1359},
        "thrust_error_relative": 0.005,
        "compressor_mass_flow_error_relative": 0.003,
        "ranking_score": 0.008,
    },
    {
        "rank": 2,
        "design_params": {"Turbine_eff": 0.88, "Unknown_field": 1.5},
        "performance": {"SFC": 0.14},
        "thrust_error_relative": 0.01,
        "ranking_score": 0.015,
    },
]


def test_display_primitives_match_legacy_output():
    for value in (0.82, 4.6437, None, "bad", float("nan"), 0, -1):
        assert display_number(value) == component_expert._display_number(value)
        assert display_percent_fraction(value) == component_expert._display_percent_fraction(
            value
        )
    assert display_number(413.10980797848873) == "413.11"
    assert display_number(-1.23456789e-8) == "-1.2346e-08"
    assert display_number(1234567) == "1234567"
    assert display_percent_fraction(0.82) == "82%"


def test_overall_parameter_lines_match_legacy_output():
    for lang in ("zh", "en"):
        assert overall_parameter_lines(_CANDIDATES, lang) == (
            component_expert._overall_parameter_lines(_CANDIDATES, lang)
        )
    # 效率字段按百分比渲染、温度带单位、未知字段落入“其他”。
    zh = "\n".join(overall_parameter_lines(_CANDIDATES, "zh"))
    assert "压气机效率" in zh
    assert "82%" in zh
    assert "1200 K" in zh
    assert "其他" in zh


def test_display_rounding_preserves_small_errors_and_the_tolerance_decision():
    result = {"target": {"target_thrust_n": 400.0},
              "solver_policy": {"conditional_optimization": {"relative_error_tolerance": 1e-8}}}
    rows = integrated_target_comparison_lines(result, {"overall": {"Actual_Thrust": 400.000008}})
    assert any("| 400 N | 400 N | 8e-06 N | 2e-06% | 否" in row for row in rows)


def test_overall_ranking_explanation_lines_match_legacy_output():
    for lang in ("zh", "en"):
        assert overall_ranking_explanation_lines(_CANDIDATES, lang) == (
            component_expert._overall_ranking_explanation_lines(_CANDIDATES, lang)
        )
    zh = "\n".join(overall_ranking_explanation_lines(_CANDIDATES, "zh"))
    assert "排序依据" in zh
    assert "方案1" in zh


def test_presentation_does_not_call_tools_or_read_state():
    from pathlib import Path

    root = Path(__file__).resolve().parents[3] / "src" / "engine_agent" / "orchestration"
    for source in sorted((root / "presentation").rglob("*.py")):
        text = source.read_text(encoding="utf-8")
        assert "invoke_registered_tool" not in text
        assert "invoke_component_operation" not in text
        assert "engine_agent.agents" not in text
