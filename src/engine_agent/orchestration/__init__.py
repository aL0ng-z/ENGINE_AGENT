"""编排层：意图、解析、计划、展示与 LangGraph 适配。

``planning`` 承担纯解析与计划编译（禁止 Flask/Web）；``adapters/langgraph``
是编排层唯一允许导入 LangGraph 的目录。Phase 4 起按调用链逐步落位。
"""

from __future__ import annotations

__all__: list[str] = []
