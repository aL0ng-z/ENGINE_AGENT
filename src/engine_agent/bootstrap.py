"""EngineAgent 唯一应用装配根的兼容 facade（Phase 10）。

实现已迁至 ``engine_agent.composition.container``。此模块仅保留公开导入
合同：``engine_agent.bootstrap.ApplicationContainer`` 与
``engine_agent.bootstrap.create_application_container`` 继续可用。
"""

from __future__ import annotations

from engine_agent.composition.container import (
    ApplicationContainer,
    create_application_container,
)

__all__ = ["ApplicationContainer", "create_application_container"]
