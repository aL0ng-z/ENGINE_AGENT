"""Phase 7 B6：整机管线执行绑定层的结构合同（langgraph adapter 所有者）。

``run_whole_engine_pipeline`` 及阶段调度/记录的函数体已从
``agents/component_expert.py`` 迁至
``orchestration/adapters/langgraph/execution.py``；工具调用与回调经参数注入，
本模块不导入 ``engine_agent.agents``，旧 facade wrapper 传入模块级名称
（``monkeypatch`` 替换继续生效——由 contract/test_agent_routing.py 的
整机 characterization 覆盖行为）。
"""

from __future__ import annotations

from pathlib import Path

EXECUTION_PATH = (
    Path(__file__).resolve().parents[3]
    / "src"
    / "engine_agent"
    / "orchestration"
    / "adapters"
    / "langgraph"
    / "execution.py"
)
EXECUTION_SOURCE = EXECUTION_PATH.read_text(encoding="utf-8")


def test_pipeline_execution_stays_decoupled_from_legacy_agents():
    import ast

    tree = ast.parse(EXECUTION_SOURCE, filename=str(EXECUTION_PATH))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
    assert not any(
        module == "engine_agent.agents" or module.startswith("engine_agent.agents.")
        for module in modules
    )


def test_pipeline_execution_binds_callbacks_through_injection():
    assert "def run_whole_engine_pipeline(" in EXECUTION_SOURCE
    for parameter in (
        "invoke: Callable",
        "invoke_operation: Callable",
        "send_thinking: Callable",
        "send_task_result: Callable",
        "emit_task_plan: Callable",
    ):
        assert parameter in EXECUTION_SOURCE, parameter
