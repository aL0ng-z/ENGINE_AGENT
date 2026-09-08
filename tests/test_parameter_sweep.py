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
    from engine_agent.orchestration.adapters.langgraph.compressor import design, planning
    from engine_agent.orchestration.adapters.langgraph.shared import callbacks
    memory = _Memory()
    evaluation_tool = _Tool()
    monkeypatch.setattr(design, "get_memory", lambda: memory)
    monkeypatch.setattr(planning, "get_memory", lambda: memory)
    def invoke(component_id, tool_name, payload, **kwargs):
        assert component_id == "compressor"
        assert tool_name == "blade_performance_evaluation_tool"
        return evaluation_tool.invoke(payload)
    monkeypatch.setattr(design, "invoke_registered_tool", invoke)
    yield design, callbacks, memory, evaluation_tool
    callbacks.set_task_result_callback(None)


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
    event = dict(callbacks[-1])
    workspace = event.pop("workspace_update")
    assert workspace["component_id"] == "compressor"
    assert workspace["design_params"]["sweep_values"] == result["design_params"]["sweep_values"]
    assert event == {
        "stage": "task_result",
        "phase": "completed",
        "task": "design",
        "result": response,
        "task_index": 1,
        "total_tasks": 5,
        "component_id": "compressor",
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
