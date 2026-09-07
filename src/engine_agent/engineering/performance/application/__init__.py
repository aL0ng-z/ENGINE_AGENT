"""总体性能应用服务（PLAN.md Phase 5A）。

``stage_executor`` 把总体设计阶段的 StageSpec 解析为正式工具 payload 并
经请求级执行端口调用；方向为 LangGraph node → ExecuteComponentPlan →
ComponentExecutor → 正式调用入口 → ToolRegistry → engineering tool。
"""

from __future__ import annotations

__all__: list[str] = []
