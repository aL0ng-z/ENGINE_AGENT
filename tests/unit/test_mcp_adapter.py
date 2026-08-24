from __future__ import annotations

from pydantic import BaseModel
import pytest

from engine_agent.tooling import TaskResult, TaskStatus, ToolSpec
from engine_agent.tooling.mcp import register_specs_with_mcp


class _Input(BaseModel):
    value: int


def _spec(name: str) -> ToolSpec:
    return ToolSpec(
        name=name,
        component="compressor",
        capability="design",
        input_model=_Input,
        handler=lambda payload, _context: TaskResult(
            TaskStatus.SUCCESS,
            data={"value": payload.value},
        ),
    )


class _RecordingAdapter:
    def __init__(self) -> None:
        self.specs: list[ToolSpec] = []

    def register_tool(self, spec: ToolSpec) -> None:
        self.specs.append(spec)


def test_future_mcp_adapter_consumes_canonical_specs_in_source_order():
    specs = (_spec("first_tool"), _spec("second_tool"))
    adapter = _RecordingAdapter()

    register_specs_with_mcp(specs, adapter)

    assert tuple(adapter.specs) == specs
    assert adapter.specs[0] is specs[0]
    assert adapter.specs[1].input_model is _Input


def test_future_mcp_adapter_rejects_an_invalid_transport():
    with pytest.raises(TypeError, match="McpToolAdapter"):
        register_specs_with_mcp((_spec("valid_tool"),), object())


def test_future_mcp_adapter_rejects_non_specs_without_adapting_them():
    adapter = _RecordingAdapter()

    with pytest.raises(TypeError, match="ToolSpec"):
        register_specs_with_mcp((_spec("valid_tool"), object()), adapter)

    assert [spec.name for spec in adapter.specs] == ["valid_tool"]
