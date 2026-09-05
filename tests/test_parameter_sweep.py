import importlib
from pathlib import Path
import sys
import types

import pytest

from engine_agent.engineering.compressor.contracts import (
    BLADE_22D_PARAMETER_SPECS,
)


class _Message:
    def __init__(self, content=""):
        self.content = content


class _Tool:
    def __init__(self):
        self.calls = []

    def invoke(self, payload):
        self.calls.append(payload)
        count = len(payload["params_22d"])
        return {
            "status": "success",
            "performance_fields": ["IsEff2", "MassOut", "PressRatio"],
            "predictions": [
                {
                    "scheme_index": index + 1,
                    "performance": {
                        "IsEff2": 0.74 + index * 0.005,
                        "MassOut": 0.85 + index * 0.01,
                        "PressRatio": 4.5 + index * 0.05,
                    },
                }
                for index in range(count)
            ],
        }


class _Memory:
    def __init__(self):
        self.base_scheme = {}

    def get_scheme_params(self, scheme_index):
        assert scheme_index == 1
        return self.base_scheme


@pytest.fixture
def sweep_module(monkeypatch):
    """Load the design expert with its declared LangChain dependencies."""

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
    config_module.BLADE_22D_PARAMETER_SPECS = BLADE_22D_PARAMETER_SPECS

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


def test_single_design_uses_full_request_and_extracts_chinese_targets(
    sweep_module, monkeypatch
):
    module, _callback_module, _memory, _evaluation_tool = sweep_module
    request = "请帮我设计压气机，需要三个方案，流量0.88，效率0.75，压比4.68"
    state = _base_state("zh", request, ["design"])
    state.update(
        {
            "execution_id": "test-design-extraction",
            "original_user_input": request,
            "task_contexts": {"design": "请帮我设计压气机"},
        }
    )
    captured = []

    monkeypatch.setattr(module, "create_llm", lambda: object())
    monkeypatch.setattr(
        module,
        "track_llm_call",
        lambda *_args, **_kwargs: _Message(
            '{"MassOut": null, "IsEff2": null, "PressRatio": null, '
            '"top_k": null, "batch_size": null, "timesteps": null}'
        ),
    )
    monkeypatch.setattr(
        module,
        "current_execution_settings",
        lambda: types.SimpleNamespace(
            design_top_k=1,
            design_batch_size=200,
            design_timesteps=200,
        ),
    )
    monkeypatch.setattr(module, "current_tool_execution", lambda: None)

    def fake_invoke(_component, _tool, payload, **_kwargs):
        captured.append(dict(payload))
        return {"error": "stop after parameter extraction"}

    monkeypatch.setattr(module, "invoke_registered_tool", fake_invoke)

    result = module.design_expert_node(state)

    assert result["performance_targets"] == {
        "top_k": 3,
        "MassOut": 0.88,
        "IsEff2": 0.75,
        "PressRatio": 4.68,
    }
    assert captured[0]["top_k"] == 3
    assert captured[0]["batch_size"] == 200
    assert captured[0]["timesteps"] == 200
    assert result.get("waiting_for_user") is not True


TIP_MAX_THICKNESS = "span=1.thickness.max_thickness"
TIP_MAX_THICKNESS_BASELINE = 0.6225998457733333
TIP_MAX_THICKNESS_MIN = 0.59150485
TIP_MAX_THICKNESS_MAX = 0.65372939


def test_direct_sweep_preserves_english_table_callbacks_and_contiguous_skip(sweep_module):
    module, callback_module, memory, evaluation_tool = sweep_module
    memory.base_scheme = {TIP_MAX_THICKNESS: TIP_MAX_THICKNESS_BASELINE}
    state = _base_state(
        "en",
        f"Run a parameter sweep of {TIP_MAX_THICKNESS} from 0.60 to 0.64, 4 points",
        ["design", "evaluate", "simulate", "chat", "visualize"],
    )
    callbacks = []
    callback_module.set_task_result_callback(callbacks.append)

    result = module.design_expert_node(state)

    assert result is state
    assert result["design_params"]["sweep_values"] == [0.6, 0.6133, 0.6226, 0.64]
    assert result["design_params"]["variants_count"] == 4
    variants = evaluation_tool.calls[0]["params_22d"]
    assert [variant[14] for variant in variants] == [0.6, 0.6133, 0.6226, 0.64]
    assert all(len(variant) == 22 for variant in variants)

    response = result["final_result"]
    assert f"Sensitivity Analysis: Effect of {TIP_MAX_THICKNESS}" in response
    assert "Sweep range: 0.6 ~ 0.64source-model-unit, 4 points" in response
    assert "| Mass Flow (kg/s) | Total Pressure Ratio | Isentropic Efficiency |" in response
    assert "| 0.6226source-model-unit ⬅ baseline | 0.870 | 4.6000 | 0.7500 |" in response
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
        f"参数扫描完成: {TIP_MAX_THICKNESS}, 4 个变体",
    ]
    assert result["task_results"]["design"] is result["design_params"]
    assert result["task_results"]["evaluate"] is result["evaluation_results"]


def test_followup_sweep_preserves_chinese_table_callback_and_full_queue_skip(sweep_module):
    module, callback_module, memory, evaluation_tool = sweep_module
    memory.base_scheme = {TIP_MAX_THICKNESS: TIP_MAX_THICKNESS_BASELINE}
    state = _base_state(
        "zh",
        "从0.60到0.64，4个点",
        ["design", "chat", "evaluate", "visualize"],
    )
    state.update(
        {
            "pending_agent": module.AgentNames.DESIGN_EXPERT,
            "waiting_for_user": True,
            "user_question": "扫描配置？",
            "_sweep_context": {
                "param_key": TIP_MAX_THICKNESS,
                "base_value": TIP_MAX_THICKNESS_BASELINE,
                "p_min": TIP_MAX_THICKNESS_MIN,
                "p_max": TIP_MAX_THICKNESS_MAX,
            },
        }
    )
    callbacks = []
    callback_module.set_task_result_callback(callbacks.append)

    result = module.design_expert_node(state)

    assert result is state
    assert result["design_params"]["sweep_values"] == [0.6, 0.6133, 0.6226, 0.64]
    variants = evaluation_tool.calls[0]["params_22d"]
    assert [variant[14] for variant in variants] == [0.6, 0.6133, 0.6226, 0.64]

    response = result["final_result"]
    assert f"参数敏感性分析结果：{TIP_MAX_THICKNESS}" in response
    assert "扫描范围：0.6 ~ 0.64source-model-unit，共 4 个点" in response
    assert "| 流量 (kg/s) | 总压比 | 等熵效率 |" in response
    assert "| 0.6226source-model-unit ⬅ 基准 | 0.870 | 4.6000 | 0.7500 |" in response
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
    memory.base_scheme = {TIP_MAX_THICKNESS: TIP_MAX_THICKNESS_BASELINE}
    state = _base_state("zh", f"研究 {TIP_MAX_THICKNESS} 参数扫描", ["design"])

    result = module.design_expert_node(state)

    assert evaluation_tool.calls == []
    assert result["waiting_for_user"] is True
    assert result["pending_agent"] == module.AgentNames.DESIGN_EXPERT
    assert result["next_action"] == "to_end"
    assert result["_sweep_context"] == {
        "param_key": TIP_MAX_THICKNESS,
        "base_value": TIP_MAX_THICKNESS_BASELINE,
        "p_min": TIP_MAX_THICKNESS_MIN,
        "p_max": TIP_MAX_THICKNESS_MAX,
    }
    assert result["messages"][-1].content == result["user_question"]
    assert "参数敏感性分析配置" in result["user_question"]
    assert "直接回复 「**确认**」使用默认设置" in result["user_question"]


def test_followup_confirmation_keyword_keeps_default_even_with_explicit_settings(sweep_module):
    module, _, memory, _ = sweep_module
    memory.base_scheme = {TIP_MAX_THICKNESS: TIP_MAX_THICKNESS_BASELINE}
    state = _base_state(
        "en",
        "confirm, from 0.60 to 0.64, 3 points",
        ["design", "evaluate"],
    )
    state.update(
        {
            "pending_agent": module.AgentNames.DESIGN_EXPERT,
            "waiting_for_user": True,
            "user_question": "Sweep settings?",
            "_sweep_context": {
                "param_key": TIP_MAX_THICKNESS,
                "base_value": TIP_MAX_THICKNESS_BASELINE,
                "p_min": TIP_MAX_THICKNESS_MIN,
                "p_max": TIP_MAX_THICKNESS_MAX,
            },
        }
    )

    result = module.design_expert_node(state)

    assert result["design_params"]["sweep_values"] == [
        0.5915,
        0.6071,
        0.6226,
        0.6382,
        0.6537,
    ]
    assert (
        "Sweep range: 0.59150485 ~ 0.65372939source-model-unit, 5 points"
        in result["final_result"]
    )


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
                "param_key": TIP_MAX_THICKNESS,
                "base_value": TIP_MAX_THICKNESS_BASELINE,
                "p_min": TIP_MAX_THICKNESS_MIN,
                "p_max": TIP_MAX_THICKNESS_MAX,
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
