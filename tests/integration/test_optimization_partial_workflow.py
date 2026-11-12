from __future__ import annotations

import json

from langchain_core.messages import AIMessage
import pytest

from engine_agent.agents.compressor import optimization
from engine_agent.agents.session.model import ConversationMemory
from engine_agent.agents.compressor.design_state import DESIGN_PARAMETER_KEYS
from engine_agent.engineering.compressor.contracts import BLADE_22D_BASELINE


class _Memory(ConversationMemory):
    # 下方替身主动注入写入故障，版本序列由 current_version 独立记录。
    get_scheme_version_info = None

    def __init__(self, task_id: str, *, record_fail_attempts: int = 1) -> None:
        super().__init__()
        self.task_id = task_id
        self.current_version = 1
        self.version_records: list[dict] = []
        self.optimization_records: list[dict] = []
        self.record_attempts = 0
        self.record_fail_attempts = record_fail_attempts

    def get_active_task_id(self) -> str:
        return self.task_id

    def get_current_scheme_version(self, task_id: str, scheme_index: int) -> int:
        assert (task_id, scheme_index) == (self.task_id, 1)
        return self.current_version

    def get_scheme_csv_path(self, task_id: str, scheme_index: int, version: int) -> str:
        return f"C:\\tmp\\{task_id}_scheme{scheme_index}_v{version}.csv"

    def record_scheme_version(
        self,
        task_id: str,
        scheme_index: int,
        version: int,
        artifact_id: str,
        _modification_detail: str,
        **metadata,
    ) -> int:
        assert version == self.current_version + 1
        self.record_attempts += 1
        if self.record_attempts <= self.record_fail_attempts:
            raise RuntimeError("synthetic first memory registration failure")
        self.version_records.append(
            {
                "task_id": task_id,
                "scheme_index": scheme_index,
                "version": version,
                "artifact_id": artifact_id,
                **metadata,
            }
        )
        self.current_version = version
        return version

    def set_selected_scheme_version(
        self,
        task_id: str,
        scheme_index: int,
        version: int,
    ) -> None:
        found = False
        for record in self.version_records:
            if (record["task_id"], record["scheme_index"]) != (task_id, scheme_index):
                continue
            record["selected"] = record["version"] == version
            found = found or record["selected"]
        assert found

    def set_active_design_ref(
        self,
        design_ref: dict,
        selected_scheme_indices: list[int],
    ) -> None:
        self.current_state["active_design_ref"] = dict(design_ref)
        self.current_state["selected_scheme_indices"] = list(selected_scheme_indices)

    def set_selected_optimization_output(self, output: dict) -> None:
        self.current_state["selected_optimization_output"] = dict(output)

    def record_optimization_task(self, **record) -> None:
        self.optimization_records.append(record)


@pytest.mark.parametrize(
    "failure_mode",
    ["pre_write", "post_write_record", "already_published"],
    ids=[
        "write-failure-continues",
        "post-write-record-failure-stops",
        "formal-tool-already-published",
    ],
)
def test_version_commit_failure_recovery_obeys_write_boundary(
    monkeypatch,
    failure_mode: str,
) -> None:
    task_id = "task_20260727_130000_fallback"
    memory = _Memory(
        task_id,
        record_fail_attempts=(
            0
            if failure_mode == "already_published"
            else 2 if failure_mode == "post_write_record" else 1
        ),
    )
    base_design = dict(zip(DESIGN_PARAMETER_KEYS, BLADE_22D_BASELINE, strict=True))
    initial = {"IsEff2": 0.7568, "MassOut": 0.8566, "PressRatio": 4.6757}
    write_calls = 0
    handled: dict[str, object] = {}
    progress_events: list[dict] = []

    def fake_component_operation(_component, operation, *args, **_kwargs):
        nonlocal write_calls
        if operation == "write_versioned_scheme_csv":
            write_calls += 1
            if failure_mode == "pre_write" and write_calls == 1:
                raise OSError("synthetic GA version save failure")
            return None
        if operation == "describe_design_version":
            design_task_id, scheme_index, version = args
            return {
                "artifact_id": f"a_{version:016x}",
                "design_task_id": design_task_id,
                "scheme_index": scheme_index,
                "design_version": version,
            }
        raise AssertionError(f"unexpected operation: {operation}")

    def result_for(name: str, offset: float, objective: float) -> dict:
        performance = {
            "IsEff2": -objective,
            "MassOut": 0.8566,
            "PressRatio": 4.6757,
        }
        return {
            "algorithm": name,
            "status": "success",
            "success": True,
            "feasible": True,
            "constraint_violation": 0.0,
            "objective": objective,
            "reward": -objective,
            "optimized_design": [value + offset for value in base_design.values()],
            "initial_performance": initial,
            "optimized_performance": performance,
            "improvement": {
                metric: {
                    "before": initial[metric],
                    "after": performance[metric],
                    "percent": 0.0,
                }
                for metric in initial
            },
            "history": [],
        }

    algorithm_results = [
        result_for("ga", 0.01, -0.95),
        result_for("pso", 0.02, -0.88),
        result_for("de", 0.03, -0.91),
    ]
    if failure_mode == "already_published":
        for version, item in enumerate(algorithm_results, start=2):
            item.update(
                version=version,
                design_ref={
                    "design_task_id": task_id,
                    "schemes": [
                        {
                            "scheme_index": 1,
                            "design_version": version,
                            "artifact_id": f"a_{version:016x}",
                        }
                    ],
                },
            )

    def fake_tool(_component, tool_name, payload, *, state):
        del state
        if tool_name == "blade_performance_evaluation_tool":
            return {"predictions": [{"rank": 1, "performance": dict(initial)}]}
        assert tool_name == "blade_optimization_tool"
        assert payload["algorithms"] == ["ga", "pso", "de"]
        assert payload["design_task_id"] == task_id
        assert payload["scheme_index"] == 1
        assert payload["design_version"] == 1
        assert payload["task_id"].endswith("_scheme1")
        return {
            "success": True,
            "status": "success",
            "optimized_design": algorithm_results[0]["optimized_design"],
            "optimized_performance": algorithm_results[0]["optimized_performance"],
            "initial_performance": initial,
            "improvement": algorithm_results[0]["improvement"],
            "selected_algorithm": "ga",
            "selected_output": algorithm_results[0],
            "algorithm_results": algorithm_results,
            "warnings": [],
        }

    def fake_handle_next_task(state, current_task, response_msg, **kwargs):
        handled.update(
            {
                "task": current_task,
                "response": response_msg,
                "phase": kwargs.get("phase"),
            }
        )
        state["next_action"] = "to_coordinator"
        return state

    def fake_update_design_ref_version(state, design_task_id, scheme_index, version):
        reference = fake_component_operation(
            "compressor",
            "describe_design_version",
            design_task_id,
            scheme_index,
            version,
        )
        active_ref = {"design_task_id": design_task_id, "schemes": [reference]}
        state["active_design_ref"] = active_ref
        state["selected_scheme_indices"] = [scheme_index]
        memory.set_active_design_ref(active_ref, [scheme_index])
        return reference

    monkeypatch.setattr(optimization, "create_llm", lambda *_args, **_kwargs: object())
    monkeypatch.setattr(
        optimization,
        "track_llm_call",
        lambda *_args, **_kwargs: AIMessage(
            content=json.dumps(
                {
                    "algorithm": "ga",
                    "IsEff2_target": "maximize",
                }
            )
        ),
    )
    monkeypatch.setattr(
        optimization,
        "extract_task_specific_schemes",
        lambda *_args, **_kwargs: [1],
    )
    monkeypatch.setattr(optimization, "_extract_version_info", lambda *_args, **_kwargs: {})
    monkeypatch.setattr(
        optimization, "read_design_params", lambda *_args, **_kwargs: list(base_design.values())
    )
    monkeypatch.setattr(optimization, "get_memory", lambda: memory)
    monkeypatch.setattr(optimization, "invoke_component_operation", fake_component_operation)
    monkeypatch.setattr(optimization, "invoke_registered_tool", fake_tool)
    monkeypatch.setattr(
        optimization,
        "update_design_ref_version",
        fake_update_design_ref_version,
    )
    monkeypatch.setattr(optimization, "_handle_next_task", fake_handle_next_task)
    monkeypatch.setattr(
        optimization.callbacks,
        "get_task_result_callback",
        lambda: progress_events.append,
    )

    design_ref = {
        "design_task_id": task_id,
        "schemes": [
            {
                "artifact_id": "a_0000000000000001",
                "scheme_index": 1,
                "design_version": 1,
            }
        ],
    }
    state = {
        "user_input": "执行优化",
        "original_user_input": "使用GA、PSO和DE独立优化方案1效率",
        "language": "zh",
        "messages": [],
        "collaboration_log": [],
        "task_mode": "sequential",
        "task_queue": ["optimize", "simulate"],
        "current_task_index": 0,
        "task_contexts": {"optimize": "使用GA、PSO和DE独立优化方案1效率"},
        "task_parameters": {"optimize": {"algorithms": ["ga", "pso", "de"]}},
        "task_subtypes": {},
        "task_conditions": {},
        "selected_scheme_indices": [1],
        "performance_targets": initial,
        "design_params": {
            "task_id": task_id,
            "scheme_count": 1,
            "design_ref": design_ref,
            "parameter_contract": "centrifugal-22d-v1",
            "designs": [
                {
                    "rank": 1,
                    "params_22d": list(base_design.values()),
                    "params_by_name": dict(base_design),
                    "predicted_performance": dict(initial),
                }
            ],
        },
        "active_design_ref": design_ref,
        "task_results": {},
        "optimization_config": None,
        "use_existing_result": True,
        "intent_type": "continue",
    }

    result = optimization.optimization_expert_node(state)

    if failure_mode == "already_published":
        assert write_calls == 0
        assert [record["version"] for record in memory.version_records] == [2, 3, 4]
        assert result["selected_optimization_output"]["version"] == 2
        return

    if failure_mode == "post_write_record":
        assert write_calls == 1
        assert memory.record_attempts == 2
        assert memory.version_records == []
        assert result["next_action"] == "to_end"
        return

    assert result["optimization_result"]["status"] == "partial"
    assert result["optimization_result"]["selected_algorithm"] == "de"
    assert result["optimization_result"]["algorithm_used"] == "de"
    assert "synthetic GA version save failure" in "\n".join(
        result["optimization_result"]["warnings"]
    )
    assert result["selected_optimization_output"] == {
        "scheme_index": 1,
        "version": 3,
        "algorithm": "de",
        "artifact_id": "a_0000000000000003",
    }
    assert [record["algorithm"] for record in memory.version_records] == ["pso", "de"]
    assert [record["version"] for record in memory.version_records] == [2, 3]
    assert [record["selected"] for record in memory.version_records] == [False, True]
    assert {record["source_version"] for record in memory.version_records} == {1}
    assert memory.record_attempts == 3
    assert handled["task"] == "optimize"
    assert handled["phase"] == "partial"
    assert "| 流量 |" in str(handled["response"])
    assert "| 总压比 |" in str(handled["response"])
    assert "| 等熵效率 |" in str(handled["response"])
    assert "`[" in str(handled["response"])
    assert any(
        event.get("stage") == "optimization_batch_selected"
        for event in progress_events
    )
    assert result["next_action"] == "to_coordinator"
