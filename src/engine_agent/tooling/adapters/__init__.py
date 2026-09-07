"""ToolRegistry 边界上的请求级适配器。

``request_execution`` 持有正式工具调用入口（planned/before_tool/after_tool
checkpoint、run ID 收集、取消传播与 ContextVar 生命周期）；
``component_executor`` 把 TaskResult 无损映射为 StageOutcome。
"""

from __future__ import annotations

__all__: list[str] = []
