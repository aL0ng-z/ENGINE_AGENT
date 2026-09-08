"""Shared completion checks for persisted task-result envelopes."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from engine_agent.platform.paths import validate_run_id


def simulation_result_is_complete(state: Mapping[str, Any], task_id: str) -> bool:
    """Return whether one simulation instance has a successful, usable result."""

    task_results = state.get("task_results")
    task_subtypes = state.get("task_subtypes")
    if not isinstance(task_results, Mapping) or not isinstance(task_subtypes, Mapping):
        return False

    expected_subtype = task_subtypes.get(task_id)
    result = task_results.get(task_id)
    if (
        not isinstance(expected_subtype, str)
        or not expected_subtype
        or not isinstance(result, Mapping)
        or result.get("status") != "success"
        or result.get("subtype") != expected_subtype
    ):
        return False

    runs = result.get("runs")
    if not isinstance(runs, list):
        return False
    for run in runs:
        if not isinstance(run, Mapping):
            continue
        run_subtype = run.get("subtype")
        if run_subtype is not None and run_subtype != expected_subtype:
            continue
        try:
            validate_run_id(run.get("run_id"))
        except ValueError:
            continue
        return True
    return False


__all__ = ["simulation_result_is_complete"]
