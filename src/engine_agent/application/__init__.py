"""应用层：端口与跨部件用例。

只允许依赖 ``core``、本层合同与自身端口；禁止导入 Flask、LangGraph、
LangChain、SQLite/文件系统实现、Torch、商业求解器及 ``orchestration``、
``engineering``、``tooling``、``platform``、``web``、``viewer`` 等实现层。
``ports`` 定义外部边界协议，``workflows`` 定义跨部件执行用例。
依赖规则由 ``tests/contract/test_architecture_boundaries.py`` 强制。
"""

from __future__ import annotations

__all__: list[str] = []
