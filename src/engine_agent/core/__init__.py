"""框架无关的工作流核心模型层。

只允许依赖 Python 标准库。阶段、计划、结果与状态策略的不可变数据模型
在 ``workflow`` 子包定义；标识与结果合同随 Phase 2 落位。
依赖规则由 ``tests/contract/test_architecture_boundaries.py`` 强制。
"""

from __future__ import annotations

__all__: list[str] = []
