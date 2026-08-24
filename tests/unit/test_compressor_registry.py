from __future__ import annotations

import pytest
from pydantic import BaseModel, ValidationError

from engine_agent.bootstrap import create_application_container
from engine_agent.engineering.compressor.component import TOOL_CAPABILITIES, TOOL_NAMES
from engine_agent.platform.settings import Settings
from engine_agent.tooling import ExecutionContext, TaskResult, TaskStatus, ToolSpec
from engine_agent.tooling.langchain import (
    adapt_legacy_result,
    registry_to_structured_tools,
    task_result_to_legacy_payload,
    tool_spec_to_structured_tool,
)


def _context() -> ExecutionContext:
    return ExecutionContext(
        session_id="session_1",
        task_id="task_20260711_120000",
    )


def _container(tmp_path):
    settings = Settings.from_env({}, project_root=tmp_path, warn_legacy=False)
    return create_application_container(
        settings,
        viewer_launcher=lambda **_kwargs: True,
        monitor_launcher=lambda *_args, **_kwargs: None,
    )


def test_component_registers_exact_names_and_langchain_schema_objects(tmp_path):
    container = _container(tmp_path)
    specs = container.registry.query(component="compressor")
    tools = registry_to_structured_tools(container.registry, _context(), component="compressor")

    assert tuple(spec.name for spec in specs) == TOOL_NAMES
    assert tuple(spec.name for spec in specs) == tuple(tool.name for tool in tools)
    assert set(TOOL_NAMES) == set(TOOL_CAPABILITIES)
    assert all(spec.component == "compressor" for spec in specs)
    for tool, spec in zip(tools, specs):
        assert tool.args_schema is spec.input_model
        assert tool.args_schema.model_json_schema() == spec.input_model.model_json_schema()


@pytest.mark.parametrize(
    "payload",
    (
        {"speed_fractions": [True]},
        {"pressure_step": True},
        {"max_iterations": True},
        {"initial_back_pressure": True},
        {"generate_plots": 1},
    ),
)
def test_characteristic_registry_rejects_boolean_coercion_before_handler(
    tmp_path,
    payload,
):
    container = _container(tmp_path)
    spec = container.registry.get("compressor", "characteristic_line_tool")

    with pytest.raises(ValidationError):
        spec.invoke(payload, _context())

    validated = spec.input_model.model_validate({"design_speed_rpm": 18000})
    assert validated.design_speed_rpm == 18000.0


class _DesignInput(BaseModel):
    flow_rate: float


def test_langchain_adapter_invokes_tool_spec_and_returns_legacy_payload():
    calls = []

    def handler(payload, _context):
        calls.append(payload.model_dump())
        return TaskResult(
            TaskStatus.SUCCESS,
            message="generated",
            data={"status": "success", "design_params": [[1.0]]},
            artifacts={"csv": "artifact://design.csv"},
        )

    spec = ToolSpec(
        name="blade_design_tool",
        component="compressor",
        capability="design",
        input_model=_DesignInput,
        handler=handler,
        description="test adapter",
    )
    tool = tool_spec_to_structured_tool(spec, _context())

    result = tool.invoke({"flow_rate": 15.2})

    assert calls == [{"flow_rate": 15.2}]
    assert result["design_params"] == [[1.0]]
    assert result["artifacts"] == {"csv": "artifact://design.csv"}


def test_legacy_result_adapter_preserves_failures_and_artifacts():
    failed = adapt_legacy_result(
        {
            "status": "failed",
            "error": "bad input",
            "artifacts": {"log": "artifact://error.log"},
        }
    )

    assert failed.status is TaskStatus.ERROR
    assert failed.message == "bad input"
    assert failed.artifacts == {"log": "artifact://error.log"}


def test_legacy_result_adapter_round_trips_scalar_payloads():
    adapted = adapt_legacy_result("scalar")

    assert task_result_to_legacy_payload(adapted) == {"result": "scalar"}
    assert task_result_to_legacy_payload(adapted, unwrap_scalar=True) == "scalar"
