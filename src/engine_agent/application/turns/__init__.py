"""应用层对话轮次用例：把 turn 生命周期与 HTTP 传输解耦。

Phase 9 引入 ``HandleChatTurn``；用例只依赖本层端口，不导入 Flask、LangGraph 或 Web 服务。
"""

from __future__ import annotations

__all__: list[str] = []
