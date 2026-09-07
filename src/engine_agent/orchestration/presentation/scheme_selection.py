"""部件方案选择与总体状态结果（PLAN.md Phase 7，从 component_expert 原样下移）。

从部件工作区状态中按方案编号选择候选（纯读投影，不写 state、不调工具），
以及总体状态/停止/能力检查的只读结果组装。函数体原样下移。
"""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from typing import Any

from engine_agent.orchestration.presentation.common import (
    display_number,
    display_percent_fraction,
)


def turbine_candidate_for_scheme(
    component_state: Mapping[str, Any], scheme_index: int
) -> dict[str, Any] | None:
    candidates = component_state.get("candidates")
    if not isinstance(candidates, list):
        return None
    for candidate in candidates:
        if not isinstance(candidate, Mapping):
            continue
        candidate_scheme = candidate.get("scheme_index", candidate.get("rank"))
        if candidate_scheme == scheme_index:
            return dict(candidate)
    return None


def combustion_candidate_for_scheme(
    component_state: Mapping[str, Any], scheme_index: int
) -> dict[str, Any] | None:
    candidates = component_state.get("candidates")
    if not isinstance(candidates, list):
        return None
    for candidate in candidates:
        if not isinstance(candidate, Mapping):
            continue
        candidate_scheme = candidate.get("scheme_index", candidate.get("rank"))
        if candidate_scheme == scheme_index:
            return dict(candidate)
    return None


def overall_candidate_for_scheme(
    component_state: Mapping[str, Any], scheme_index: int
) -> dict[str, Any] | None:
    candidates = component_state.get("candidates")
    if not isinstance(candidates, list):
        return None
    for candidate in candidates:
        if not isinstance(candidate, Mapping) or candidate.get("rank") is None:
            continue
        if int(candidate["rank"]) == scheme_index:
            return dict(candidate)
    return None


def overall_status_result(component_state: Mapping[str, Any]) -> dict[str, Any]:
    candidates = component_state.get("candidates")
    run_id = component_state.get("last_design_run_id") or component_state.get("last_run_id")
    if isinstance(candidates, list) and candidates:
        return {
            "status_query": True,
            "no_new_run": True,
            "referenced_run_id": run_id,
            "candidate_count": len(candidates),
            "valid_candidate_count": sum(
                1
                for item in candidates
                if isinstance(item, Mapping) and item.get("rank") is not None
            ),
            "selected_scheme_index": int(component_state.get("selected_scheme_index") or 1),
            "target": deepcopy(component_state.get("target") or {}),
        }
    return {
        "status_query": True,
        "no_new_run": True,
        "referenced_run_id": run_id,
        "empty_workspace": True,
    }


def overall_stop_result(component_state: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "stop_query": True,
        "no_new_run": True,
        "active_task_found": False,
        "referenced_run_id": component_state.get("last_design_run_id")
        or component_state.get("last_run_id"),
    }


def overall_capability_result(action: str) -> dict[str, Any]:
    return {
        "capability_notice": action,
        "operation_supported": False,
        "no_new_run": True,
    }


__all__ = [
    "turbine_candidate_for_scheme",
    "combustion_candidate_for_scheme",
    "overall_candidate_for_scheme",
    "overall_status_result",
    "overall_stop_result",
    "overall_capability_result",
]
