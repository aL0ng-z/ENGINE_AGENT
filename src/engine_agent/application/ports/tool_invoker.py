"""已绑定请求身份的正式工具端口，不暴露框架 state。"""

from collections.abc import Mapping
from typing import Any, Protocol

from engine_agent.application.ports.component_executor import ExecutionScope
from engine_agent.core.results import TaskResult


class ToolInvoker(Protocol):
    def invoke(
        self, component: str, tool_name: str, payload: Mapping[str, Any], *, scope: ExecutionScope
    ) -> TaskResult: ...


__all__ = ["ToolInvoker"]
