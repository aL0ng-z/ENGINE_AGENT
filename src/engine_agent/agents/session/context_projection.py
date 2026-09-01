"""Project ConversationMemory and workflow state into purpose-built context."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
import math
from typing import Any

from ..tool_execution import invoke_component_operation
from .context_builder import ContextBuildResult, ContextBuilder, ContextInputs, ContextPurpose
from .model import ConversationMemory


def _first_present(
    workflow_state: Mapping[str, Any],
    current_state: Mapping[str, Any],
    key: str,
) -> Any:
    value = workflow_state.get(key)
    return current_state.get(key) if value is None else value


def _scheme_count(value: Any) -> int | None:
    if isinstance(value, (list, tuple)):
        return len(value)
    if not isinstance(value, Mapping):
        return None
    explicit = value.get("scheme_count")
    if isinstance(explicit, int) and explicit >= 0:
        return explicit
    schemes = value.get("schemes")
    if isinstance(schemes, (list, tuple)):
        return len(schemes)
    design_keys = [key for key in value if "设计结果" in str(key)]
    if design_keys:
        return len(design_keys)
    return 1 if value else 0


def _compact_metrics(value: Any, *, max_items: int = 12) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Mapping):
        compact: dict[str, Any] = {}
        for key, item in list(value.items())[:max_items]:
            if item is None or isinstance(item, (str, int, float, bool)):
                compact[str(key)] = item
            elif isinstance(item, Mapping):
                compact[str(key)] = {
                    str(nested_key): nested_value
                    for nested_key, nested_value in list(item.items())[:max_items]
                    if nested_value is None or isinstance(nested_value, (str, int, float, bool))
                }
            elif isinstance(item, (list, tuple)):
                compact[str(key)] = {"item_count": len(item)}
        return compact
    if isinstance(value, (list, tuple)):
        if all(isinstance(item, Mapping) for item in value[:max_items]):
            return [_compact_metrics(item, max_items=max_items) for item in value[:max_items]]
        return {"item_count": len(value)}
    return str(type(value).__name__)


def _has_finite_cfd_performance(value: Any) -> bool:
    if not isinstance(value, Mapping):
        return False
    for metric in ("MassOut", "IsEff2", "PressRatio"):
        raw = value.get(metric)
        if isinstance(raw, bool):
            return False
        try:
            number = float(raw)
        except (TypeError, ValueError):
            return False
        if not math.isfinite(number):
            return False
    return True


def _project_old_tasks_with_cfd_performance(tasks: Any) -> Any:
    """Hydrate legacy CFD task projections without mutating saved memory."""

    if not isinstance(tasks, (list, tuple)):
        return tasks
    projected: list[Any] = []
    for task in tasks:
        if not isinstance(task, Mapping):
            projected.append(task)
            continue
        request = task.get("request")
        result = task.get("result")
        if (
            str(task.get("task_type") or "").lower() != "simulate"
            or not isinstance(request, Mapping)
            or str(request.get("analysis_type") or "").lower() != "cfd"
            or not isinstance(result, Mapping)
            or _has_finite_cfd_performance(result.get("performance"))
        ):
            projected.append(task)
            continue
        try:
            performance = invoke_component_operation(
                "compressor",
                "resolve_cfd_performance",
                run_id=result.get("run_id"),
                design_task_id=request.get("task_id"),
                scheme_index=request.get("scheme_index"),
                design_version=request.get("version"),
            )
        except (OSError, RuntimeError, TypeError, ValueError):
            projected.append(task)
            continue
        if not _has_finite_cfd_performance(performance):
            projected.append(task)
            continue
        hydrated = deepcopy(dict(task))
        hydrated_result = dict(hydrated.get("result") or {})
        hydrated_result["performance"] = dict(performance)
        hydrated["result"] = hydrated_result
        projected.append(hydrated)
    return projected


def _planner_active_design(
    workflow_state: Mapping[str, Any],
    current_state: Mapping[str, Any],
) -> dict[str, Any]:
    design_params = _first_present(workflow_state, current_state, "design_params")
    performance = _first_present(workflow_state, current_state, "performance_by_scheme")
    if performance is None:
        performance = _first_present(workflow_state, current_state, "evaluation_results")
    summary = {
        "active_task_id": _first_present(workflow_state, current_state, "active_task_id"),
        "active_design_ref": _first_present(workflow_state, current_state, "active_design_ref"),
        "scheme_count": _scheme_count(design_params),
        "selected_scheme_indices": _first_present(
            workflow_state, current_state, "selected_scheme_indices"
        ),
        "performance_targets": _compact_metrics(
            _first_present(workflow_state, current_state, "performance_targets")
        ),
        "performance_by_scheme": _compact_metrics(performance),
    }
    return {key: value for key, value in summary.items() if value not in (None, {}, [])}


def _project_task_results_compact(value: Any) -> Any:
    """Project task results without copying arrays, fields, or long tool text.

    Each task result keeps only its identity, status, run/artifact references,
    result field names, and short previews.  The raw results remain available
    through state/Memory/Artifact.
    """

    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, Mapping):
        compact: dict[str, Any] = {}
        for key, item in value.items():
            if item is None or isinstance(item, (str, int, float, bool)):
                compact[str(key)] = item
            elif isinstance(item, Mapping):
                nested = {
                    str(nested_key): nested_value
                    for nested_key, nested_value in item.items()
                    if nested_value is None or isinstance(nested_value, (str, int, float, bool))
                }
                if item.get("run_id") is not None:
                    nested["run_id"] = item["run_id"]
                if item.get("artifact_id") is not None:
                    nested["artifact_id"] = item["artifact_id"]
                if item.get("status") is not None:
                    nested["status"] = item["status"]
                compact[str(key)] = nested if nested else {"item_count": len(item)}
            elif isinstance(item, (list, tuple)):
                compact[str(key)] = {"item_count": len(item)}
        return compact
    if isinstance(value, (list, tuple)):
        if all(isinstance(item, Mapping) for item in value[:8]):
            return [_project_task_results_compact(item) for item in value[:8]]
        return {"item_count": len(value)}
    return str(type(value).__name__)


def _project_component_workspaces_for_chat(value: Any) -> dict[str, Any]:
    """Expose bounded facts from every workspace to the unified chat task."""

    if not isinstance(value, Mapping):
        return {}
    projected: dict[str, Any] = {}
    for component in ("performance", "compressor", "turbine", "combustion"):
        workspace = value.get(component)
        if not isinstance(workspace, Mapping):
            continue
        component_state = workspace.get("component_state")
        component_state = component_state if isinstance(component_state, Mapping) else {}
        candidates = component_state.get("candidates")
        snapshot = {
            "selected_scheme_index": component_state.get("selected_scheme_index"),
            "last_design_run_id": component_state.get("last_design_run_id"),
            "simulation_run_id": component_state.get("simulation_run_id"),
            "target": _compact_metrics(component_state.get("target")),
            "candidate_count": len(candidates) if isinstance(candidates, list) else None,
            "candidates": _compact_metrics(candidates, max_items=12),
            "predicted_performance": _compact_metrics(
                component_state.get("predicted_performance")
            ),
            "cfd_performance": _compact_metrics(component_state.get("cfd_performance")),
            "performance_by_scheme": _compact_metrics(
                workspace.get("performance_by_scheme")
            ),
            "overall_design_requirements": _compact_metrics(
                component_state.get("overall_design_requirements")
            ),
            "overall_simulation_boundaries": _compact_metrics(
                component_state.get("overall_simulation_boundaries")
            ),
        }
        projected[component] = {
            key: item for key, item in snapshot.items() if item not in (None, {}, [])
        }
    return projected


def build_memory_context(
    memory: ConversationMemory,
    state: Mapping[str, Any] | None,
    purpose: ContextPurpose | str,
) -> ContextBuildResult:
    """Build a bounded context without exposing mutable memory collections."""

    snapshot = memory.snapshot()
    workflow_state = dict(state or {})
    current_state = snapshot.get("current_state", {})
    resolved_purpose = purpose if isinstance(purpose, ContextPurpose) else ContextPurpose(purpose)
    if resolved_purpose is ContextPurpose.PLANNER:
        active_design = _planner_active_design(workflow_state, current_state)
    elif resolved_purpose is ContextPurpose.CHAT:
        workspaces = workflow_state.get("component_workspaces")
        if not isinstance(workspaces, Mapping):
            workspaces = current_state.get("component_workspaces")
        active_design = {
            "active_data_scope": workflow_state.get("component_id")
            or current_state.get("component_id"),
            "component_workspaces": _project_component_workspaces_for_chat(workspaces),
        }
    else:
        active_design = {
            "active_task_id": current_state.get("active_task_id"),
            "design_params": current_state.get("design_params"),
            "evaluation_results": current_state.get("evaluation_results"),
        }
    current_run = {
        key: workflow_state.get(key)
        for key in (
            "run_id",
            "simulation_status",
            "simulation_target_task",
            "current_agent",
            "current_task_index",
        )
        if workflow_state.get(key) is not None
    }
    if workflow_state.get("task_results") is not None:
        current_run["task_results"] = _project_task_results_compact(
            workflow_state.get("task_results")
        )
    turn_id = workflow_state.get("turn_id")
    # 当前轮的 task executions 与当前轮 conversation 消息一起排除，避免
    # 中间 Agent 结果在同轮后续 LLM 调用中重复出现。
    if turn_id is not None:
        old_tasks = _project_old_tasks_with_cfd_performance(
            [
                task
                for task in snapshot.get("task_executions", ())
                if isinstance(task, Mapping) and task.get("turn_id") != turn_id
            ]
        )
    else:
        old_tasks = _project_old_tasks_with_cfd_performance(snapshot.get("task_executions", ()))
    return ContextBuilder().build(
        resolved_purpose,
        ContextInputs(
            explicit_references=workflow_state.get("explicit_references", ()),
            active_design=active_design,
            current_run=current_run,
            conversation_history=snapshot.get("conversation_history", ()),
            old_tasks=old_tasks,
            current_turn_id=turn_id,
            current_input=workflow_state.get("user_input"),
        ),
    )


__all__ = ["build_memory_context"]
