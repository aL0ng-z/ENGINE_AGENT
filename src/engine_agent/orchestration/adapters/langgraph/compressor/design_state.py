"""Path-free design continuity and deterministic scheme selection helpers."""

from __future__ import annotations

from collections.abc import Mapping
import math
import re
from typing import Any

from engine_agent.platform.design_identity import design_task_id_for_execution

from engine_agent.agents.session import get_memory
from engine_agent.orchestration.adapters.langgraph.state import BLADE_22D_PARAM_NAMES
from engine_agent.tooling.adapters.agent_execution import (
    current_tool_execution,
    invoke_component_operation,
)
from engine_agent.orchestration.adapters.langgraph.compressor.planning import BLADE_22D_PARAMS_ORDER

DESIGN_PARAMETER_KEYS = BLADE_22D_PARAM_NAMES

_PERFORMANCE_KEYS = {
    "MassOut": "MassOut",
    "IsEff2": "IsEff2",
    "PressRatio": "PressRatio",
}


def invalidate_whole_engine_geometry(state: dict[str, Any]) -> None:
    """Drop a saved assembly when the active compressor design changes."""

    workspaces = state.get("component_workspaces")
    if not isinstance(workspaces, dict):
        return
    performance = workspaces.get("performance")
    if not isinstance(performance, dict):
        return
    performance.pop("visualization_path", None)
    performance.pop("visualization_json_path", None)
    nested = performance.get("component_state")
    if isinstance(nested, dict):
        nested.pop("visualization_path", None)
        nested.pop("visualization_json_path", None)
        nested.pop("geometry_readiness", None)


def _finite_values(values: list[Any]) -> list[float]:
    normalized = [float(value) for value in values]
    if len(normalized) != 22 or not all(math.isfinite(value) for value in normalized):
        raise ValueError("manual design must contain exactly 22 finite parameters")
    return normalized


def persist_manual_design(state: dict[str, Any], params: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize complete direct input into one durable ``manual_input`` design."""

    invalidate_whole_engine_geometry(state)
    execution = current_tool_execution()
    if execution is None:
        raise RuntimeError("manual design persistence requires an active execution")
    values = _finite_values([params[key] for key in BLADE_22D_PARAMS_ORDER])
    task_id = design_task_id_for_execution(
        execution.context.execution_id,
        int(state.get("current_task_index", 0)) + 1,
    )
    invoke_component_operation(
        "compressor",
        "write_versioned_scheme_csv",
        task_id,
        1,
        1,
        values,
    )
    reference = invoke_component_operation("compressor", "describe_design_version", task_id, 1, 1)
    design_ref = {"design_task_id": task_id, "schemes": [reference]}
    scheme = dict(zip(DESIGN_PARAMETER_KEYS, values, strict=True))
    design_params = {
        "parameter_contract": "centrifugal-22d-v1",
        "designs": [{"rank": 1, "params_22d": values, "params_by_name": scheme}],
        "task_id": task_id,
        "scheme_count": 1,
        "design_ref": design_ref,
        "_source": "manual_input",
    }
    state["design_params"] = design_params
    state.setdefault("task_results", {})["design"] = design_params
    state["active_design_ref"] = design_ref
    state["selected_scheme_indices"] = [1]
    state["selected_optimization_output"] = None
    memory = get_memory()
    memory.record_design_task(
        performance_targets={},
        generated_schemes=[scheme],
        top_k=1,
        batch_size=1,
        timesteps=0,
        task_id=task_id,
        design_ref=design_ref,
        source="manual_input",
        turn_id=state.get("turn_id"),
    )
    return design_params


def read_design_params(
    task_id: str,
    scheme_index: int,
    version: int,
    *,
    legacy_reference: str | None = None,
) -> list[float]:
    """Read one version through the compressor component boundary."""

    return invoke_component_operation(
        "compressor",
        "read_design_version_params",
        task_id,
        scheme_index,
        version,
        legacy_reference=legacy_reference,
    )


def update_active_design_selection(
    state: dict[str, Any],
    task_id: str,
    scheme_indices: list[int],
    versions: Mapping[int, int],
) -> dict[str, Any]:
    """Select exact versions and persist a safe active reference."""

    invalidate_whole_engine_geometry(state)
    schemes = [
        invoke_component_operation(
            "compressor",
            "describe_design_version",
            task_id,
            scheme_index,
            int(versions[scheme_index]),
        )
        for scheme_index in sorted(set(scheme_indices))
    ]
    design_ref = {"design_task_id": task_id, "schemes": schemes}
    state["active_design_ref"] = design_ref
    state["selected_scheme_indices"] = [item["scheme_index"] for item in schemes]
    state["selected_optimization_output"] = None
    get_memory().set_active_design_ref(design_ref, state["selected_scheme_indices"])
    return design_ref


def update_design_ref_version(
    state: dict[str, Any], task_id: str, scheme_index: int, version: int
) -> dict[str, Any]:
    """Replace one scheme reference after a successful immutable version write."""

    invalidate_whole_engine_geometry(state)
    reference = invoke_component_operation(
        "compressor", "describe_design_version", task_id, scheme_index, version
    )
    design_params = state.get("design_params") or {}
    existing_ref = design_params.get("design_ref") or {
        "design_task_id": task_id,
        "schemes": [],
    }
    by_scheme = {
        int(item["scheme_index"]): dict(item)
        for item in existing_ref.get("schemes", [])
        if isinstance(item, Mapping) and type(item.get("scheme_index")) is int
    }
    by_scheme[scheme_index] = reference
    full_ref = {
        "design_task_id": task_id,
        "schemes": [by_scheme[index] for index in sorted(by_scheme)],
    }
    if design_params:
        design_params["design_ref"] = full_ref
    active_ref = {"design_task_id": task_id, "schemes": [reference]}
    state["active_design_ref"] = active_ref
    state["selected_scheme_indices"] = [scheme_index]
    state["selected_optimization_output"] = None
    get_memory().set_active_design_ref(active_ref, [scheme_index])
    return reference


def record_evaluated_performance(
    state: dict[str, Any], scheme_indices: list[int], result: Mapping[str, Any]
) -> dict[str, dict[str, float]]:
    """Store the latest evaluated metrics with their actual scheme identities."""

    performance: dict[str, dict[str, float]] = {}
    predictions = list(result.get("predictions") or [])
    for ordinal, scheme_index in enumerate(scheme_indices, start=1):
        item = (
            predictions[ordinal - 1].get("performance", {}) if ordinal <= len(predictions) else {}
        )
        if not isinstance(item, Mapping):
            continue
        metrics: dict[str, float] = {}
        for name, key in _PERFORMANCE_KEYS.items():
            value = item.get(key)
            if isinstance(value, (int, float)) and math.isfinite(float(value)):
                metrics[name] = float(value)
        if metrics:
            # Checkpoint JSON requires string mapping keys. Consumers normalize
            # the scheme identity back to ``int`` only while selecting a scheme.
            performance[str(int(scheme_index))] = metrics
    state["performance_by_scheme"] = performance
    return performance


def _predicted_performance(design_params: Mapping[str, Any]) -> dict[str, dict[str, float]]:
    result: dict[str, dict[str, float]] = {}
    for ordinal, scheme in enumerate(design_params.get("designs") or [], start=1):
        if not isinstance(scheme, Mapping):
            continue
        performance = scheme.get("predicted_performance") or {}
        metrics: dict[str, float] = {}
        for name, field in _PERFORMANCE_KEYS.items():
            value = performance.get(field)
            if isinstance(value, (int, float)) and math.isfinite(float(value)):
                metrics[name] = float(value)
        if metrics:
            result[str(ordinal)] = metrics
    return result


def select_performance_superlative(
    text: str,
    design_params: Mapping[str, Any],
    evaluated: Mapping[str | int, Mapping[str, float]] | None = None,
) -> int | None:
    """Resolve highest/lowest performance deterministically; ties use the lowest id."""

    normalized = (text or "").lower()
    metric = None
    if any(token in normalized for token in ("效率", "iseff2")):
        metric = "IsEff2"
    elif any(token in normalized for token in ("流量", "flow", "massout")):
        metric = "MassOut"
    elif any(token in normalized for token in ("压比", "pressure ratio", "pressratio")):
        metric = "PressRatio"
    if metric is None:
        return None
    highest = any(
        token in normalized
        for token in ("最高", "最大", "最优", "best", "highest", "maximum", "max")
    )
    lowest = any(
        token in normalized
        for token in ("最低", "最小", "最差", "lowest", "minimum", "min", "worst")
    )
    if not highest and not lowest:
        return None
    source = dict(evaluated or {}) or _predicted_performance(design_params)
    candidates = [
        (int(index), float(metrics[metric]))
        for index, metrics in source.items()
        if metric in metrics and math.isfinite(float(metrics[metric]))
    ]
    if not candidates:
        return None
    target = (max if highest else min)(value for _, value in candidates)
    return min(index for index, value in candidates if value == target)


__all__ = [
    "DESIGN_PARAMETER_KEYS",
    "persist_manual_design",
    "read_design_params",
    "record_evaluated_performance",
    "select_performance_superlative",
    "update_active_design_selection",
    "update_design_ref_version",
]
