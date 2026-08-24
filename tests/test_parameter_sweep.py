import importlib
from pathlib import Path
import sys
import types

import pytest


class _Message:
    def __init__(self, content=""):
        self.content = content


class _Tool:
    def __init__(self):
        self.calls = []

    def invoke(self, payload):
        self.calls.append(payload)
        count = len(payload["design_params"])
        return {
            f"第{index + 1}个设计性能结果": {
                "mass flow rate（预测流量[kg/s]）": 13.0 + index,
                "isentropic efficiency（预测等熵效率[-]）": 0.85 + index / 100,
                "total pressure ratio（预测总压比[-]）": 1.4 + index / 10,
            }
            for index in range(count)
        }


class _Memory:
    def __init__(self):
        self.base_scheme = {}

    def get_scheme_params(self, scheme_index):
        assert scheme_index == 1
        return self.base_scheme


@pytest.fixture
def sweep_module(monkeypatch):
    """Load the design expert without importing optional runtime dependencies."""
    messages_module = types.ModuleType("langchain_core.messages")
    messages_module.HumanMessage = _Message
    messages_module.AIMessage = _Message
    messages_module.SystemMessage = _Message
    monkeypatch.setitem(sys.modules, "langchain_core", types.ModuleType("langchain_core"))
    monkeypatch.setitem(sys.modules, "langchain_core.messages", messages_module)
    langchain_tools_module = types.ModuleType("langchain_core.tools")
    langchain_tools_module.StructuredTool = type("StructuredTool", (), {})
    monkeypatch.setitem(sys.modules, "langchain_core.tools", langchain_tools_module)

    openai_module = types.ModuleType("langchain_openai")
    openai_module.ChatOpenAI = type("ChatOpenAI", (), {})
    monkeypatch.setitem(sys.modules, "langchain_openai", openai_module)

    config_module = types.ModuleType("engine_agent.agents.state")
    config_module.MultiAgentState = dict
    config_module.AgentNames = type(
        "AgentNames",
        (),
        {
            "COORDINATOR": "coordinator",
            "DESIGN_EXPERT": "design_expert",
            "EVALUATION_EXPERT": "evaluation_expert",
            "VISUALIZATION_EXPERT": "visualization_expert",
            "OPTIMIZATION_EXPERT": "optimization_expert",
            "SIMULATION_EXPERT": "simulation_expert",
            "CHAT_EXPERT": "chat_expert",
            "USER_INTERFACE": "user_interface",
        },
    )
    config_module.MessageType = type("MessageType", (), {})
    config_module.EdgeConditions = type("EdgeConditions", (), {"TO_END": "to_end"})
    config_module.create_agent_message = lambda *args, **kwargs: {}
    config_module.AGENT_CONFIGS = {}
    config_module.DEFAULT_PERFORMANCE_TARGETS = {}
    config_module.CHARACTERISTIC_CONFIG_DEFAULTS = {
        "mode": "line",
        "speed_fractions": [1.0],
        "design_speed_rpm": 22080.0,
        "initial_back_pressure": 6000,
        "pressure_step": 1000,
        "min_choke_pressure": -10000,
        "max_stall_pressure": 20000,
        "max_iterations": 50,
        "binary_search_tolerance": 100,
        "generate_plots": True,
    }

    def log_collaboration(state, from_agent, to_agent, action, details=None):
        state.setdefault("collaboration_log", []).append(
            {
                "from": from_agent,
                "to": to_agent,
                "action": action,
                "details": details,
            }
        )

    config_module.log_collaboration = log_collaboration
    monkeypatch.setitem(sys.modules, "engine_agent.agents.state", config_module)

    evaluation_tool = _Tool()
    tools_module = types.SimpleNamespace()
    for name in (
        "blade_design_tool",
        "blade_visualization_tool",
        "blade_optimization_tool",
        "cfd_simulation_tool",
        "cfd_solve_stop_tool",
        "cfd_status_check_tool",
    ):
        setattr(tools_module, name, _Tool())
    tools_module.blade_performance_evaluation_tool = evaluation_tool
    tools_module.set_cfd_progress_callback = lambda callback: None
    tools_module.set_optimization_token_usage_callback = lambda callback: None

    memory = _Memory()
    memory_module = types.ModuleType("engine_agent.agents.session")
    agents_root = Path(__file__).resolve().parents[1] / "src" / "engine_agent" / "agents"
    memory_module.__path__ = [str(agents_root / "session")]
    memory_module.get_memory = lambda: memory
    memory_module.reset_memory = lambda: None
    memory_module.validate_session_id = lambda value: value
    monkeypatch.setitem(sys.modules, "engine_agent.agents.session", memory_module)

    i18n_module = types.ModuleType("engine_agent.agents.compressor.prompts")
    i18n_module.get_msg = lambda key, lang="zh", **kwargs: key.format(**kwargs)
    i18n_module.get_lang_from_state = lambda state: state.get("language", "zh")
    i18n_module.get_metric_name = lambda metric, lang="zh": metric
    i18n_module.get_llm_language_instruction = lambda lang="zh": ""
    i18n_module.get_chat_system_prompt = lambda lang="zh": ""
    monkeypatch.setitem(
        sys.modules,
        "engine_agent.agents.compressor.prompts",
        i18n_module,
    )

    module_names = (
        "engine_agent.agents.shared.callbacks",
        "engine_agent.agents.tool_execution",
        "engine_agent.agents.compressor.planning",
        "engine_agent.agents.compressor",
        "engine_agent.agents.compressor.design",
        "engine_agent.tooling.langchain",
    )
    for module_name in module_names:
        sys.modules.pop(module_name, None)
    compressor_package = types.ModuleType("engine_agent.agents.compressor")
    compressor_package.__path__ = [str(agents_root / "compressor")]
    monkeypatch.setitem(
        sys.modules,
        "engine_agent.agents.compressor",
        compressor_package,
    )
    module = importlib.import_module("engine_agent.agents.compressor.design")
    callbacks = importlib.import_module("engine_agent.agents.shared.callbacks")
    monkeypatch.setattr(
        module,
        "invoke_registered_tool",
        lambda component_id, tool_name, payload, **_kwargs: getattr(tools_module, tool_name).invoke(
            payload
        ),
    )
    yield module, callbacks, memory, evaluation_tool
    callbacks.set_task_result_callback(None)
    for module_name in module_names:
        sys.modules.pop(module_name, None)
    parent_modules = (
        ("engine_agent.agents.shared", "callbacks", callbacks),
        ("engine_agent.agents", "session", memory_module),
        ("engine_agent.agents", "compressor", compressor_package),
    )
    for parent_name, attribute, injected_module in parent_modules:
        parent = sys.modules.get(parent_name)
        if parent is not None and getattr(parent, attribute, None) is injected_module:
            delattr(parent, attribute)


def _base_state(language, user_input, task_queue):
    return {
        "messages": [],
        "user_input": user_input,
        "language": language,
        "pending_agent": None,
        "task_contexts": {},
        "task_mode": "sequential",
        "task_queue": task_queue,
        "current_task_index": 0,
        "task_results": {},
        "collaboration_log": [],
    }


def test_direct_sweep_preserves_english_table_callbacks_and_contiguous_skip(sweep_module):
    module, callback_module, memory, evaluation_tool = sweep_module
    memory.base_scheme = {"tip_Chord（叶顶弦长[m]）": 0.167}
    state = _base_state(
        "en",
        "Study the impact of tip chord from 0.14 to 0.20, 4 points",
        ["design", "evaluate", "simulate", "chat", "visualize"],
    )
    callbacks = []
    callback_module.set_task_result_callback(callbacks.append)

    result = module.design_expert_node(state)

    assert result is state
    assert result["design_params"]["sweep_values"] == [0.14, 0.167, 0.18, 0.2]
    assert result["design_params"]["variants_count"] == 4
    variants = evaluation_tool.calls[0]["design_params"]
    assert [variant[16] for variant in variants] == [0.14, 0.167, 0.18, 0.2]
    assert all(len(variant) == 21 for variant in variants)

    response = result["final_result"]
    assert "Sensitivity Analysis: Effect of 叶顶弦长(C) (tip_Chord)" in response
    assert "Sweep range: 0.14 ~ 0.2m, 4 points" in response
    assert "| 0.167m ⬅ baseline | 14.000 | 0.8600 | 1.5000 |" in response
    assert result["messages"][-1].content == response

    assert [event["stage"] for event in callbacks] == ["thinking", "task_result"]
    assert callbacks[-1] == {
        "stage": "task_result",
        "phase": "completed",
        "task": "design",
        "result": response,
        "task_index": 1,
        "total_tasks": 5,
    }
    assert result["current_task_index"] == 3
    assert result["next_action"] == "to_coordinator"
    assert [entry["action"] for entry in result["collaboration_log"]] == [
        "Parameter sweep: evaluating 4 variants",
        "参数扫描完成: 叶顶弦长(C), 4 个变体",
    ]
    assert result["task_results"]["design"] is result["design_params"]
    assert result["task_results"]["evaluate"] is result["evaluation_results"]


def test_followup_sweep_preserves_chinese_table_callback_and_full_queue_skip(sweep_module):
    module, callback_module, memory, evaluation_tool = sweep_module
    memory.base_scheme = {"tip_Chord（叶顶弦长[m]）": 0.167}
    state = _base_state(
        "zh",
        "从0.14到0.20，4个点",
        ["design", "chat", "evaluate", "visualize"],
    )
    state.update(
        {
            "pending_agent": module.AgentNames.DESIGN_EXPERT,
            "waiting_for_user": True,
            "user_question": "扫描配置？",
            "_sweep_context": {
                "param_key": "tip_Chord",
                "base_value": 0.167,
                "p_min": 0.13,
                "p_max": 0.21,
            },
        }
    )
    callbacks = []
    callback_module.set_task_result_callback(callbacks.append)

    result = module.design_expert_node(state)

    assert result is state
    assert result["design_params"]["sweep_values"] == [0.14, 0.167, 0.18, 0.2]
    variants = evaluation_tool.calls[0]["design_params"]
    assert [variant[16] for variant in variants] == [0.14, 0.167, 0.18, 0.2]

    response = result["final_result"]
    assert "参数敏感性分析结果：叶顶弦长(C)（tip_Chord）对性能的影响" in response
    assert "扫描范围：0.14 ~ 0.2m，共 4 个点" in response
    assert "| 0.167m ⬅ 基准 | 14.000 | 0.8600 | 1.5000 |" in response
    assert result["messages"][-1].content == response

    assert [event["stage"] for event in callbacks] == ["thinking"]
    assert result["pending_agent"] is None
    assert result["waiting_for_user"] is False
    assert result["user_question"] is None
    assert result["_sweep_context"] is None
    assert result["current_task_index"] == 4
    assert result["next_action"] == "to_end"
    assert [entry["action"] for entry in result["collaboration_log"]] == ["参数扫描：评估 4 个变体"]


def test_direct_sweep_without_settings_preserves_chinese_followup_contract(sweep_module):
    module, _, memory, evaluation_tool = sweep_module
    memory.base_scheme = {"tip_Chord（叶顶弦长[m]）": 0.167}
    state = _base_state("zh", "研究叶顶弦长对性能的影响", ["design"])

    result = module.design_expert_node(state)

    assert evaluation_tool.calls == []
    assert result["waiting_for_user"] is True
    assert result["pending_agent"] == module.AgentNames.DESIGN_EXPERT
    assert result["next_action"] == "to_end"
    assert result["_sweep_context"] == {
        "param_key": "tip_Chord",
        "base_value": 0.167,
        "p_min": 0.13,
        "p_max": 0.21,
    }
    assert result["messages"][-1].content == result["user_question"]
    assert "参数敏感性分析配置" in result["user_question"]
    assert "直接回复 「**确认**」使用默认设置" in result["user_question"]


def test_followup_confirmation_keyword_keeps_default_even_with_explicit_settings(sweep_module):
    module, _, memory, _ = sweep_module
    memory.base_scheme = {"tip_Chord（叶顶弦长[m]）": 0.167}
    state = _base_state(
        "en",
        "confirm, from 0.14 to 0.20, 3 points",
        ["design", "evaluate"],
    )
    state.update(
        {
            "pending_agent": module.AgentNames.DESIGN_EXPERT,
            "waiting_for_user": True,
            "user_question": "Sweep settings?",
            "_sweep_context": {
                "param_key": "tip_Chord",
                "base_value": 0.167,
                "p_min": 0.13,
                "p_max": 0.21,
            },
        }
    )

    result = module.design_expert_node(state)

    assert result["design_params"]["sweep_values"] == [0.13, 0.15, 0.167, 0.19, 0.21]
    assert "Sweep range: 0.13 ~ 0.21m, 5 points" in result["final_result"]


def test_followup_missing_baseline_clears_followup_state_and_ends(sweep_module):
    module, _, memory, evaluation_tool = sweep_module
    memory.base_scheme = {}
    state = _base_state("zh", "确认", ["design"])
    state.update(
        {
            "pending_agent": module.AgentNames.DESIGN_EXPERT,
            "waiting_for_user": True,
            "user_question": "扫描配置？",
            "_sweep_context": {
                "param_key": "tip_Chord",
                "base_value": 0.167,
                "p_min": 0.13,
                "p_max": 0.21,
            },
        }
    )

    result = module.design_expert_node(state)

    assert evaluation_tool.calls == []
    assert result["pending_agent"] is None
    assert result["waiting_for_user"] is False
    assert result["user_question"] is None
    assert result["_sweep_context"] is None
    assert result["final_result"] == "❌ 无法获取基准方案参数，请先执行一次设计任务。"
    assert result["messages"][-1].content == result["final_result"]
    assert result["next_action"] == "to_end"
