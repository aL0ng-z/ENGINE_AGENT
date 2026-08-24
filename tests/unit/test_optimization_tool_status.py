from __future__ import annotations

from engine_agent.engineering.compressor.optimization import tool
from engine_agent.tooling import ExecutionContext, TaskStatus


def test_optimization_tool_publishes_usable_partial_result(monkeypatch) -> None:
    def fake_optimization(**_kwargs):
        return {
            "success": True,
            "status": "partial",
            "message": "one algorithm failed",
            "selected_algorithm": "ga",
            "selected_output": {"algorithm": "ga"},
            "warnings": ["pso: synthetic failure"],
        }

    monkeypatch.setattr(tool, "blade_optimization", fake_optimization)
    result = tool.build_tool_spec(object()).invoke(
        {
            "initial_design": [0.0] * 21,
            "initial_performance": {
                "flow": 15.0,
                "efficiency": 0.85,
                "pressure_ratio": 1.5,
            },
            "algorithms": ["ga", "pso"],
        },
        ExecutionContext(
            session_id="session_optimization_partial",
            task_id="task_20260727_120000_partial",
        ),
    )

    assert result.status is TaskStatus.PARTIAL
    assert result.data["status"] == "partial"
    assert result.data["publish_partial"] is True
    assert result.data["selected_algorithm"] == "ga"
