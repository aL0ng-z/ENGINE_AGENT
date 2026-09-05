from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from pydantic import BaseModel, Field, ValidationError
import pytest

from engine_agent.tooling import (
    CancellationToken,
    ComponentModule,
    DuplicateComponentError,
    DuplicateToolError,
    ExecutionCancelled,
    ExecutionContext,
    TaskResult,
    TaskStatus,
    ToolRegistry,
    ToolSpec,
    UnknownToolError,
)


class InputModel(BaseModel):
    value: int = Field(ge=1)


class RecordingSink:
    def __init__(self) -> None:
        self.events = []

    def emit(self, event) -> None:
        self.events.append(dict(event))


class RecordingArtifacts:
    def __init__(self) -> None:
        self.calls = []

    def publish(
        self,
        source: Path,
        *,
        session_id: str,
        execution_id: str,
        turn_id: str,
        category: str,
        name: str | None = None,
        run_context=None,
    ) -> str:
        self.calls.append(
            (source, session_id, execution_id, turn_id, category, name, run_context)
        )
        return f"/api/artifacts/a_{execution_id}"


def _context(*, token: CancellationToken | None = None) -> ExecutionContext:
    return ExecutionContext(
        session_id="session_1",
        task_id="task_20260711_120000",
        progress_sink=RecordingSink(),
        cancellation_token=token or CancellationToken(),
        artifact_store=RecordingArtifacts(),
    )


def _spec(name: str = "sample", capability: str = "design") -> ToolSpec:
    def handler(payload: InputModel, context: ExecutionContext) -> TaskResult:
        context.report(stage="running", value=payload.value)
        return TaskResult(TaskStatus.SUCCESS, data={"value": payload.value})

    return ToolSpec(
        name=name,
        component="compressor",
        capability=capability,
        input_model=InputModel,
        handler=handler,
    )


def test_registry_registers_unique_component_tool_key_and_queries_capability():
    registry = ToolRegistry()
    registry.register(_spec("design_blade", "design"))
    registry.register(_spec("evaluate_blade", "evaluation"))

    assert registry.get("compressor", "design_blade").capability == "design"
    assert [item.name for item in registry.query(capability="evaluation")] == ["evaluate_blade"]
    assert len(registry.tools) == 2


def test_registry_rejects_duplicate_tool_and_unknown_lookup():
    registry = ToolRegistry()
    registry.register(_spec())
    with pytest.raises(DuplicateToolError):
        registry.register(_spec())
    with pytest.raises(UnknownToolError):
        registry.get("compressor", "missing")


def test_spec_validates_input_and_requires_task_result():
    spec = _spec()
    with pytest.raises(ValidationError):
        spec.invoke({"value": 0}, _context())

    bad = ToolSpec(
        name="bad",
        component="compressor",
        capability="design",
        input_model=InputModel,
        handler=lambda payload, context: {"value": payload.value},
    )
    with pytest.raises(TypeError, match="expected TaskResult"):
        bad.invoke({"value": 1}, _context())


def test_execution_context_reports_progress_and_honours_cancellation():
    sink = RecordingSink()
    token = CancellationToken()
    context = ExecutionContext(
        session_id="session_1",
        task_id="task_20260711_120000",
        progress_sink=sink,
        cancellation_token=token,
        artifact_store=RecordingArtifacts(),
    )
    context.report(stage="start")
    assert sink.events == [{"stage": "start"}]

    token.cancel()
    with pytest.raises(ExecutionCancelled):
        context.report(stage="late")
    with pytest.raises(ExecutionCancelled):
        _spec().invoke({"value": 1}, context)


def test_execution_context_publishes_artifacts_with_invocation_identity(tmp_path):
    source = tmp_path / "curve.png"
    source.write_bytes(b"png")
    store = RecordingArtifacts()
    context = ExecutionContext(
        session_id="session_1",
        task_id="task_20260711_120000",
        artifact_store=store,
    )

    uri = context.publish_artifact(source, category="images", name="result.png")

    assert uri == "/api/artifacts/a_task_20260711_120000"
    assert store.calls == [
        (
            source,
            "session_1",
            "task_20260711_120000",
            "task_20260711_120000",
            "images",
            "result.png",
            None,
        )
    ]


def test_component_registration_is_atomic_and_capability_checked():
    registry = ToolRegistry()

    def register_valid(target: ToolRegistry) -> None:
        target.register(_spec())

    component = ComponentModule(
        component_id="compressor",
        display_name="Compressor",
        capabilities=frozenset({"design"}),
        prompt_config={"system": "compressor only"},
        register_tools=register_valid,
    )
    registry.register_component(component)
    assert tuple(registry.components) == ("compressor",)
    assert registry.get("compressor", "sample").name == "sample"
    with pytest.raises(DuplicateComponentError):
        registry.register_component(component)

    failing_registry = ToolRegistry()

    def register_invalid(target: ToolRegistry) -> None:
        target.register(_spec(capability="simulation"))

    invalid = ComponentModule(
        component_id="compressor",
        display_name="Compressor",
        capabilities=frozenset({"design"}),
        prompt_config={},
        register_tools=register_invalid,
    )
    with pytest.raises(ValueError, match="not declared"):
        failing_registry.register_component(invalid)
    assert not failing_registry.components
    assert not failing_registry.tools


def test_canonical_compressor_spec_invokes_with_execution_context(monkeypatch):
    from engine_agent.engineering.compressor.evaluation import tool as evaluation
    from engine_agent.engineering.compressor.contracts import BLADE_22D_BASELINE

    calls = []

    runtime = object()

    def fake_evaluation(design_params, *, runtime, context):
        calls.append(design_params)
        return {
            "status": "success",
            "message": "evaluated",
            "payload": {"count": len(design_params)},
        }

    monkeypatch.setattr(evaluation, "blade_performance_evaluation", fake_evaluation)
    spec = evaluation.build_tool_spec(runtime)
    context = _context()

    result = spec.invoke({"params_22d": [list(BLADE_22D_BASELINE)]}, context)

    assert result.status is TaskStatus.SUCCESS
    assert result.message == "evaluated"
    assert result.data["payload"] == {"count": 1}
    assert calls == [[list(BLADE_22D_BASELINE)]]
    assert (
        spec.input_model.model_json_schema()
        == evaluation.BladePerformanceEvaluationInput.model_json_schema()
    )


def test_design_tool_uses_request_settings_for_omitted_defaults(monkeypatch):
    from engine_agent.engineering.compressor.design import tool as design

    calls = []

    def fake_design(**kwargs):
        calls.append(kwargs)
        return {}

    monkeypatch.setattr(design, "blade_design", fake_design)
    spec = design.build_tool_spec(object())
    context = ExecutionContext(
        session_id="session_1",
        task_id="task_20260722_120000",
        metadata={
            "settings": SimpleNamespace(
                design_top_k=5,
                design_batch_size=80,
                design_timesteps=120,
            )
        },
    )

    result = spec.invoke(
        {"IsEff2": 0.87, "MassOut": 0.856, "PressRatio": 4.675},
        context,
    )

    assert result.status is TaskStatus.SUCCESS
    assert result.data["_config"] == {
        "top_k": 5,
        "batch_size": 80,
        "sampling_steps": 120,
    }
    assert calls[0]["top_k"] == 5
    assert calls[0]["batch_size"] == 80
    assert calls[0]["timesteps"] == 120


def test_canonical_compressor_spec_honours_context_cancellation_before_handler(
    monkeypatch,
):
    from engine_agent.engineering.compressor.evaluation import tool as evaluation
    from engine_agent.engineering.compressor.contracts import BLADE_22D_BASELINE

    called = False

    def forbidden_call(design_params, *, runtime, context):
        nonlocal called
        called = True
        return {"status": "success", "design_params": design_params}

    monkeypatch.setattr(evaluation, "blade_performance_evaluation", forbidden_call)
    token = CancellationToken()
    token.cancel()
    context = _context(token=token)
    spec = evaluation.build_tool_spec(object())

    with pytest.raises(ExecutionCancelled):
        spec.invoke({"params_22d": [list(BLADE_22D_BASELINE)]}, context)
    assert called is False
