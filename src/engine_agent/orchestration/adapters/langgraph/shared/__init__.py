"""Agent nodes and request-scoped helpers shared across components.

节点按属性惰性导入，避免通用 ``chat`` 节点与当前对象的 planning 模块形成
包初始化环；工作流仍可使用稳定的 ``from .shared import ...`` 门面。
"""

from importlib import import_module
from typing import Any

__all__ = ["chat_expert_node", "error_handler_node"]


def __getattr__(name: str) -> Any:
    if name == "chat_expert_node":
        return import_module(f"{__name__}.chat").chat_expert_node
    if name == "error_handler_node":
        return import_module(f"{__name__}.error").error_handler_node
    raise AttributeError(name)
