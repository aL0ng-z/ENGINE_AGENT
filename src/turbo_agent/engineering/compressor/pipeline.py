"""压气机长工程链的公开编排门面。

Pipeline 只面向各功能 stage；独立 step 应从其功能子包调用。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

PIPELINE_STAGE_ORDER = ("geometry", "cfd", "structural", "characteristic")


def execute_engineering_pipeline(
    stages: Mapping[str, Callable[[], Mapping[str, Any]]],
    *,
    selected_stages: Sequence[str] = PIPELINE_STAGE_ORDER,
    context: Any | None = None,
) -> dict[str, Any]:
    """Run selected feature stages in canonical order and short-circuit failures."""

    unknown = [name for name in selected_stages if name not in PIPELINE_STAGE_ORDER]
    if unknown:
        raise ValueError(f"unknown compressor pipeline stages: {unknown}")
    missing = [name for name in selected_stages if name not in stages]
    if missing:
        raise ValueError(f"missing compressor pipeline stage callables: {missing}")

    result: dict[str, Any] = {
        "status": "success",
        "completed_stages": [],
        "results": {},
        "message": "",
    }
    for name in selected_stages:
        if context is not None:
            context.check_cancelled()
        stage_result = stages[name]()
        if not isinstance(stage_result, Mapping):
            raise TypeError(f"compressor pipeline stage {name!r} must return a mapping")
        payload = dict(stage_result)
        status = str(payload.get("status", "success")).strip().lower()
        if status in {"success", "succeeded", "complete", "completed", "ok"}:
            result["completed_stages"].append(name)
            result["results"][name] = payload
            continue
        result["status"] = "stopped" if status in {"stopped", "cancelled", "canceled"} else "error"
        result["message"] = str(payload.get("message") or payload.get("error") or "")
        return result
    return result


def preprocess_geometry(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from .geometry.stage import preprocess_geometry as run_stage

    return run_stage(*args, **kwargs)


def run_full_simulation(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from .cfd.stage import run_full_simulation as run_stage

    return run_stage(*args, **kwargs)


def run_full_structural_analysis(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from .structural.stage import run_full_structural_analysis as run_stage

    return run_stage(*args, **kwargs)


def run_full_characteristic_line(*args: Any, **kwargs: Any) -> dict[str, Any]:
    from .characteristic.stage import calculate_full_characteristic_line as run_stage

    return run_stage(*args, **kwargs)


__all__ = [
    "PIPELINE_STAGE_ORDER",
    "execute_engineering_pipeline",
    "preprocess_geometry",
    "run_full_characteristic_line",
    "run_full_simulation",
    "run_full_structural_analysis",
]
