"""Path-free design continuity and deterministic scheme selection helpers."""

from __future__ import annotations

from collections.abc import Mapping
import math
import re
from typing import Any

from engine_agent.platform.design_identity import design_task_id_for_execution

from ..session import get_memory
from ..tool_execution import (
    current_tool_execution,
    invoke_component_operation,
)
from .planning import BLADE_21D_PARAMS_ORDER

DESIGN_PARAMETER_KEYS = (
    "root_Angle_in（叶根进口金属角[°]）",
    "root_Angle_out（叶根出口金属角[°]）",
    "root_Chord（叶根弦长[m]）",
    "root_THmax_CH（叶根最大相对厚度[%]）",
    "root_THmaxP（叶根最大相对厚度位置[-]）",
    "root_SWA（叶根掠[m]）",
    "root_BOWA（叶根弯[m]）",
    "mid_Angle_in（叶中进口金属角[°]）",
    "mid_Angle_out（叶中出口金属角[°]）",
    "mid_Chord（叶中弦长[m]）",
    "mid_THmax_CH（叶中最大相对厚度[%]）",
    "mid_THmaxP（叶中最大相对厚度位置[-]）",
    "mid_SWA（叶中掠[m]）",
    "mid_BOWA（叶中弯[m]）",
    "tip_Angle_in（叶顶进口金属角[°]）",
    "tip_Angle_out（叶顶出口金属角[°]）",
    "tip_Chord（叶顶弦长[m]）",
    "tip_THmax_CH（叶顶最大相对厚度[%]）",
    "tip_THmaxP（叶顶最大相对厚度位置[-]）",
    "tip_SWA（叶顶掠[m]）",
    "tip_BOWA（叶顶弯[m]）",
)

_PERFORMANCE_KEYS = {
    "flow_rate": "mass flow rate（预测流量[kg/s]）",
    "efficiency": "isentropic efficiency（预测等熵效率[-]）",
    "pressure_ratio": "total pressure ratio（预测总压比[-]）",
}


def _finite_values(values: list[Any]) -> list[float]:
    normalized = [float(value) for value in values]
    if len(normalized) != 21 or not all(math.isfinite(value) for value in normalized):
        raise ValueError("manual design must contain exactly 21 finite parameters")
    return normalized


def persist_manual_design(state: dict[str, Any], params: Mapping[str, Any]) -> dict[str, Any]:
    """Normalize complete direct input into one durable ``manual_input`` design."""

    execution = current_tool_execution()
    if execution is None:
        raise RuntimeError("manual design persistence requires an active execution")
    values = _finite_values([params[key] for key in BLADE_21D_PARAMS_ORDER])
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
        "第1个设计结果": scheme,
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
    for ordinal, scheme_index in enumerate(scheme_indices, start=1):
        item = result.get(f"第{ordinal}个设计性能结果", {})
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
    for key, scheme in design_params.items():
        match = re.fullmatch(r"第(\d+)个设计结果", str(key))
        if match is None or not isinstance(scheme, Mapping):
            continue
        metrics: dict[str, float] = {}
        for name, field in _PERFORMANCE_KEYS.items():
            value = scheme.get(field)
            if isinstance(value, (int, float)) and math.isfinite(float(value)):
                metrics[name] = float(value)
        if metrics:
            result[str(int(match.group(1)))] = metrics
    return result


def select_performance_superlative(
    text: str,
    design_params: Mapping[str, Any],
    evaluated: Mapping[str | int, Mapping[str, float]] | None = None,
) -> int | None:
    """Resolve highest/lowest performance deterministically; ties use the lowest id."""

    normalized = (text or "").lower()
    metric = None
    if any(token in normalized for token in ("效率", "efficiency")):
        metric = "efficiency"
    elif any(token in normalized for token in ("流量", "flow")):
        metric = "flow_rate"
    elif any(token in normalized for token in ("压比", "pressure ratio")):
        metric = "pressure_ratio"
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
