"""涡轮应用所需的工程 I/O；由组件装配原生实现。"""

from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Protocol


class TurbineEngineeringIO(Protocol):
    def resolve_cfd_result(self, source_root: Path) -> Path: ...

    def render_b2b(
        self, *, result_file: Path, output_dir: Path, bundle_dir: Path, request: Any
    ) -> Any: ...

    def structural(
        self,
        source_root: Path,
        bundle_dir: Path,
        rotation_speed_rpm: float | None,
        *,
        on_start: Callable[[], None],
        on_complete: Callable[[], None],
    ) -> Mapping[str, Any]: ...
