"""计划编译与意图路由：从用户请求到 ``ExecutionPlan``。

可依赖 ``core``、应用合同与部件领域模型；禁止依赖 Flask/Web。
Phase 4 先落位总体设计首条调用链的纯解析与计划函数。
"""

from __future__ import annotations

__all__: list[str] = []
