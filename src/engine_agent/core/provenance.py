"""结果来源合同；数据可用不等于当前几何已经通过 CFD 验收。"""

from collections.abc import Mapping
from typing import Any, Literal

SourceKind = Literal[
    "cfd", "surrogate", "reference_map", "demo_projection", "reduced_order_model", "unknown"
]
SOURCE_FIELDS = ("source_kind", "solver_executed", "eligible_for_acceptance", "source_reference")


def source_metadata(
    kind: SourceKind, *, reference: Mapping[str, Any] | None = None
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "source_kind": kind,
        "solver_executed": kind == "cfd",
        "eligible_for_acceptance": kind == "cfd",
    }
    if reference is not None:
        result["source_reference"] = dict(reference)
    return result


def result_provenance(result: Mapping[str, Any]) -> dict[str, Any]:
    """历史数据缺少明确来源时返回 unknown，不根据 success 或工具名推断。"""
    kind = result.get("source_kind", "unknown")
    if not isinstance(kind, str) or kind not in {
        "cfd",
        "surrogate",
        "reference_map",
        "demo_projection",
        "reduced_order_model",
    }:
        kind = "unknown"
    metadata = source_metadata(kind)
    metadata["solver_executed"] = kind == "cfd" and result.get("solver_executed") is True
    metadata["eligible_for_acceptance"] = (
        metadata["solver_executed"] and result.get("eligible_for_acceptance") is True
    )
    reference = result.get("source_reference")
    if isinstance(reference, Mapping):
        metadata["source_reference"] = dict(reference)
    return metadata


__all__ = ["SourceKind", "SOURCE_FIELDS", "source_metadata", "result_provenance"]
