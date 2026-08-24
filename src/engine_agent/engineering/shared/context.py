"""工程执行所需的最小、与对象无关的协议。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Protocol


class PresentationSink(Protocol):
    """记录需要在会话中长期展示的工程结果。"""

    def record(self, payload: Mapping[str, Any]) -> Mapping[str, Any]: ...


class EngineeringContext(Protocol):
    """atomic/step/stage 可共同依赖的调用级上下文。"""

    session_id: str
    task_id: str
    metadata: Mapping[str, Any]

    def check_cancelled(self) -> None: ...

    def report(self, **event: Any) -> None: ...

    def publish_artifact(
        self,
        source: Path,
        *,
        category: str,
        name: str | None = None,
    ) -> str: ...

    def record_presentation(self, payload: Mapping[str, Any]) -> Mapping[str, Any]: ...


__all__ = ["EngineeringContext", "PresentationSink"]
