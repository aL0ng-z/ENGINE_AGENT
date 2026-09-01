"""压气机特性线工具合同。"""

from __future__ import annotations

import inspect
from typing import Any

from pydantic import BaseModel, create_model, field_validator

from engine_agent.tooling.contracts import ToolSpec

from ..tool_support import input_model_from_function, tool_spec_from_function
from .service import characteristic_line_tool


def _reject_boolean_number(_cls, value: Any) -> Any:
    if isinstance(value, bool):
        raise ValueError("数值参数不能使用布尔值")
    return value


def _reject_boolean_speed(_cls, value: Any) -> Any:
    if isinstance(value, bool) or (
        isinstance(value, (list, tuple)) and any(isinstance(item, bool) for item in value)
    ):
        raise ValueError("speed_fractions 不能包含布尔值")
    return value


def _require_boolean(_cls, value: Any) -> Any:
    if not isinstance(value, bool):
        raise ValueError("布尔参数必须使用 true 或 false")
    return value


def _characteristic_input_model() -> type[BaseModel]:
    base = input_model_from_function(characteristic_line_tool)
    validators = {
        "reject_boolean_number": field_validator(
            "scheme_index",
            "version",
            "initial_pressure",
            "pressure_step",
            "max_iterations",
            "design_angular_velocity",
            "initial_back_pressure",
            "design_speed_rpm",
            "min_choke_pressure",
            "max_stall_pressure",
            "binary_search_tolerance",
            mode="before",
        )(classmethod(_reject_boolean_number)),
        "reject_boolean_speed": field_validator(
            "speed_fractions",
            mode="before",
        )(classmethod(_reject_boolean_speed)),
        "require_boolean": field_validator(
            "generate_plots",
            "reference_map_only",
            mode="before",
        )(classmethod(_require_boolean)),
    }
    return create_model(
        characteristic_line_tool.__name__,
        __base__=base,
        __doc__=inspect.getdoc(characteristic_line_tool) or "",
        __validators__=validators,
    )


def build_tool_spec(runtime) -> ToolSpec:
    base_spec = tool_spec_from_function(
        runtime,
        characteristic_line_tool,
        capability="simulation",
    )
    return ToolSpec(
        name=base_spec.name,
        component=base_spec.component,
        capability=base_spec.capability,
        input_model=_characteristic_input_model(),
        handler=base_spec.handler,
        description=base_spec.description,
    )


__all__ = ["build_tool_spec", "characteristic_line_tool"]
