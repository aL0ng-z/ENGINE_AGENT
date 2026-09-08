"""压气机应用层端口（PLAN.md Phase 11D）。

以 Protocol 类型化内部能力，替代 ``metadata["component_operations"][name]``
字符串服务定位。旧 ``invoke_component_operation`` adapter 在迁移期保留；
新应用代码通过下列类型化端口使用能力，不再新增字符串 operation。
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Protocol

from engine_agent.tooling.contracts import ExecutionContext


class DesignVersionRepository(Protocol):
    """设计版本读写（CSV 路径、22D 参数与版本描述）。"""

    def resolve_design_version_csv(
        self,
        execution: ExecutionContext,
        task_id: str,
        scheme_idx: int,
        version: int,
        *,
        legacy_reference: str | None = None,
    ) -> str: ...

    def read_design_version_params(
        self,
        execution: ExecutionContext,
        task_id: str,
        scheme_idx: int,
        version: int,
        *,
        legacy_reference: str | None = None,
    ) -> list[float]: ...

    def describe_design_version(
        self,
        execution: ExecutionContext,
        task_id: str,
        scheme_idx: int,
        version: int,
        *,
        legacy_reference: str | None = None,
    ) -> dict[str, Any]: ...


class CfdResultRepository(Protocol):
    """可信 CFD 结果定位（已发布源身份与性能快照）。"""

    def resolve_published_cfd_source_identity(
        self,
        execution: ExecutionContext,
        task_id: str,
        scheme_idx: int,
        version: int,
    ) -> dict[str, Any] | None: ...

    def resolve_cfd_performance(
        self,
        execution: ExecutionContext,
        *,
        run_id: str | None = None,
        artifact_reference: str | None = None,
        design_task_id: str | None = None,
        scheme_index: int | None = None,
        design_version: int | None = None,
    ) -> dict[str, float]: ...


class VisualizationService(Protocol):
    """方案可视化（版本化 CSV 与外部 CSV 两路入口）。"""

    def visualize_schemes_versioned(
        self,
        execution: ExecutionContext,
        *args: Any,
        **kwargs: Any,
    ) -> dict[str, Any]: ...

    def visualize_schemes_from_csv(
        self,
        execution: ExecutionContext,
        *args: Any,
        **kwargs: Any,
    ) -> dict[str, Any]: ...


class B2BPostprocessService(Protocol):
    """从可信 CFD 结果渲染二维叶高云图。"""

    def render_b2b_contour(
        self,
        execution: ExecutionContext,
        *,
        task_id: str | None,
        scheme_index: int,
        version: int,
        variable_keys: Iterable[str],
        spans: Iterable[float],
        source_text: str = "",
        source_run_id: str | None = None,
    ) -> dict[str, Any]: ...


class ArtifactPublisher(Protocol):
    """发布版本化方案 CSV 制品。"""

    def write_versioned_scheme_csv(
        self,
        execution: ExecutionContext,
        *args: Any,
        **kwargs: Any,
    ) -> str: ...


__all__ = [
    "ArtifactPublisher",
    "B2BPostprocessService",
    "CfdResultRepository",
    "DesignVersionRepository",
    "VisualizationService",
]
