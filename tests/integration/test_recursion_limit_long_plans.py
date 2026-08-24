"""Recursion-limit coverage for legal long plans through the compiled graph."""

from __future__ import annotations

from langchain_core.messages import HumanMessage

from engine_agent.agents.compressor import coordinator
from engine_agent.agents.state import AgentNames, GRAPH_RECURSION_LIMIT
from engine_agent.agents.workflow import build_multi_agent_workflow


class _Memory:
    def snapshot(self) -> dict:
        return {"conversation_history": []}


class _Message:
    def __init__(self, content):
        self.content = content


def _sequence_plan(task_count: int) -> dict:
    tasks = []
    contexts = {}
    for index in range(1, task_count + 1):
        task_id = "evaluate" if index == 1 else f"evaluate_{index}"
        tasks.append(task_id)
        contexts[task_id] = f"评估第{index}个方案"
    return {
        "mode": "sequential",
        "tasks": tasks,
        "task_contexts": contexts,
        "task_subtypes": {},
        "task_conditions": {},
        "has_conditional_logic": False,
        "thinking": f"{task_count} 个串行评估任务",
    }


def _install_mocked_dispatch(monkeypatch):
    """Install coordinator mocks and a stubbed evaluation node that ends each task."""

    class _WorkflowMemory:
        def __init__(self):
            self.history = []

        def snapshot(self):
            return {"conversation_history": list(self.history)}

        def add_assistant_message(self, content, turn_id=None):
            self.history.append({"role": "assistant", "content": content})

        def get_active_task_id(self):
            return None

        def get_task_count(self):
            return {}

        def get_token_summary(self):
            return {}

    memory = _WorkflowMemory()
    monkeypatch.setattr(coordinator, "get_memory", lambda: memory)
    monkeypatch.setattr(
        coordinator,
        "create_llm",
        lambda *_args, **_kwargs: object(),
    )

    def fake_parse(user_input, llm, state=None):
        del user_input, llm, state
        return _sequence_plan(20)

    monkeypatch.setattr(coordinator, "parse_task_sequence", fake_parse)
    monkeypatch.setattr(
        coordinator,
        "analyze_intent_type",
        lambda *_args, **_kwargs: {"intent_type": "new", "use_existing_result": False},
    )
    return memory


def _stub_evaluation_node(monkeypatch):
    """Replace the evaluation expert with a node that returns to the coordinator.

    This keeps the compiled graph routing real while avoiding real LLM/tool calls.
    The workflow module imported ``evaluation_expert_node`` by reference, so the
    patch must target that module-level name.
    """

    import engine_agent.agents.workflow as workflow_module

    def fake_evaluation_node(state):
        state["current_task_index"] = state.get("current_task_index", 0) + 1
        state["final_result"] = "评估完成"
        state["next_action"] = "to_coordinator"
        state["target_agent"] = None
        state["current_agent"] = None
        return state

    monkeypatch.setattr(workflow_module, "evaluation_expert_node", fake_evaluation_node)


def _initial_state():
    state = {
        "session_id": "recursion-session",
        "turn_id": "turn-recursion",
        "execution_id": "execution-recursion",
        "component_id": "compressor",
        "component_state": {},
        "user_input": "请执行20个串行评估任务",
        "messages": [HumanMessage(content="请执行20个串行评估任务")],
        "language": "zh",
        "waiting_for_user": False,
        "user_question": None,
        "pending_agent": None,
        "current_agent": AgentNames.COORDINATOR,
        "target_agent": None,
        "agent_messages": [],
        "intent": "unknown",
        "task_mode": "single",
        "task_queue": [],
        "current_task_index": 0,
        "task_results": {},
        "task_contexts": {},
        "task_subtypes": {},
        "task_conditions": {},
        "task_parameters": {},
        "collaboration_log": [],
        "_task_dispatches": [],
        "final_result": None,
        "error_message": None,
        "next_action": None,
        "awaiting_confirmation": False,
    }
    # 提供已有设计结果，避免协调者在缺少设计时提前进入等待状态。
    state["design_params"] = {"task_id": "task_20260101_000000", "scheme_count": 1}
    state["task_results"]["design"] = state["design_params"]
    state["evaluation_results"] = {
        "第1个设计性能结果": {
            "mass flow rate（预测流量[kg/s]）": 15.0,
            "isentropic efficiency（预测等熵效率[-]）": 0.86,
            "total pressure ratio（预测总压比[-]）": 1.5,
        }
    }
    return state


def test_compiled_graph_stream_handles_long_serial_plans_without_recursion_error(
    monkeypatch,
):
    """通过真实 compiled graph 执行 20 个串行任务，确认无 GraphRecursionError。

    生产 path 使用 stream(stream_mode="values", recursion_limit=GRAPH_RECURSION_LIMIT)，
    而不是默认 25 步 invoke 限制。Coordinator→Evaluation→Coordinator 的往返
    需要覆盖 2 × 任务实例数 + 编排余量。
    """
    _install_mocked_dispatch(monkeypatch)
    _stub_evaluation_node(monkeypatch)
    graph = build_multi_agent_workflow().compile()

    chunks = list(
        graph.stream(
            _initial_state(),
            stream_mode="values",
            config={"recursion_limit": GRAPH_RECURSION_LIMIT},
        )
    )

    final = chunks[-1]
    assert final.get("error_message") is None
    # 20 个串行任务全部推进：协调者 + 评估专家交替产生 ≥ 40 个节点输出。
    assert len(chunks) >= 40
    assert len(final.get("_task_dispatches", [])) == 20
    assert final.get("waiting_for_user") is False
