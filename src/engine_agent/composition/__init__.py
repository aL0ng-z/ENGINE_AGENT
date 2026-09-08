"""Composition Root：全局装配与启动恢复（PLAN.md Phase 10）。

``container.py`` 持有 ApplicationContainer 与纯对象装配，``startup.py`` 持有
冷启动恢复副作用，``services.py`` 持有服务装配占位（Phase 3/6）。允许导入全部层。
"""

from __future__ import annotations

__all__: list[str] = []
