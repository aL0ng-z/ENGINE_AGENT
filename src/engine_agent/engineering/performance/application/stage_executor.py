"""总体阶段执行器（PLAN.md Phase 5A/5B）。

把总体 ``StageSpec`` 解析为对应工具的正式 payload（design/visualize/
weak_coupling/pipeline_summary），经 ``RequestToolExecution`` 正式入口调用
registry，返回无损 ``StageOutcome``。payload 形状与旧 ``_tool_request`` /
``_pipeline_call`` 分支逐字段一致（含 generation_sequence/seed 语义与
装配 artifact 引用）。5B 只迁移独立动作；整机管线内部的弱耦合/装配/
汇总调用属于 Phase 6 的整机用例，不在本执行器重复实现。
"""

from __future__ import annotations

from typing import Any, Mapping

from engine_agent.core.results import TaskResult
from engine_agent.core.workflow.model import Action, ComponentId, StageOutcome
from engine_agent.core.workflow.status_policy import task_status_to_stage_status
from engine_agent.tooling.adapters.request_execution import RequestToolExecution

_TOOL_BY_ACTION = {
    Action.DESIGN: "overall_design_tool",
    Action.VISUALIZE: "overall_visualization_tool",
    Action.SIMULATE: "overall_weak_coupling_tool",
    Action.REPORT: "overall_pipeline_summary_tool",
}


class PerformanceStageExecutor:
    """总体性能组件的阶段执行器（独立动作；整机管线阶段由 Phase 6 用例持有）。"""

    __slots__ = ("_request_execution",)

    def __init__(self, request_execution: RequestToolExecution) -> None:
        self._request_execution = request_execution

    def execute_visualization(
        self,
        *,
        payload: Mapping[str, Any],
        state: dict[str, Any] | None,
    ) -> StageOutcome:
        """独立整机几何装配（旧 ``_tool_request`` visualize 分支）。"""

        result = self._request_execution.invoke_tool(
            "performance",
            "overall_visualization_tool",
            dict(payload),
            state=state,
        )
        return _to_outcome(Action.VISUALIZE, result, dict(result.data))

    def execute_weak_coupling(
        self,
        *,
        payload: Mapping[str, Any],
        state: dict[str, Any] | None,
    ) -> StageOutcome:
        """独立 0D 弱耦合（payload 与旧整机管线内调用一致）。"""

        result = self._request_execution.invoke_tool(
            "performance",
            "overall_weak_coupling_tool",
            dict(payload),
            state=state,
        )
        return _to_outcome(Action.SIMULATE, result, dict(result.data))

    def execute_pipeline_summary(
        self,
        *,
        payload: Mapping[str, Any],
        state: dict[str, Any] | None,
    ) -> StageOutcome:
        """独立整机验收摘要发布（payload 与旧整机管线 summary 调用一致）。"""

        result = self._request_execution.invoke_tool(
            "performance",
            "overall_pipeline_summary_tool",
            dict(payload),
            state=state,
        )
        return _to_outcome(Action.REPORT, result, dict(result.data))

    def execute_design(
        self,
        *,
        target: dict[str, Any],
        candidate_count: int,
        generation_sequence: int,
        request_include_parameters: bool,
        state: dict[str, Any] | None,
    ) -> StageOutcome:
        generation_seed = 20260829 + generation_sequence
        result = self._request_execution.invoke_tool(
            "performance",
            "overall_design_tool",
            {
                **target,
                "candidate_count": candidate_count,
                "top_k": min(candidate_count, 20),
                "batch_size": 200,
                "sampling_steps": 200,
                "seed": generation_seed,
            },
            state=state,
        )
        data = dict(result.data)
        data["generation_sequence"] = generation_sequence
        data["generation_seed"] = generation_seed
        data["request_include_parameters"] = request_include_parameters
        candidates = data.get("candidates")
        if isinstance(candidates, list):
            from copy import deepcopy

            for item in candidates:
                if isinstance(item, dict):
                    item["active"] = item.get("rank") == 1
            active = next(
                (item for item in candidates if isinstance(item, dict) and item.get("rank") == 1),
                None,
            )
            if isinstance(active, dict):
                data["selected_scheme_index"] = 1
                data["active_design"] = deepcopy(active)
                data["design_params"] = deepcopy(active.get("design_params") or {})
                data["performance"] = deepcopy(active.get("performance") or {})
        return _to_outcome(Action.DESIGN, result, data)

    def execute(
        self,
        stage: Any,
        context: Any,
    ) -> StageOutcome:
        """ComponentExecutor 协议入口：按 StageSpec 解析并执行。"""

        parameters = dict(stage.parameters)
        tool_name = _TOOL_BY_ACTION.get(stage.action)
        if tool_name is None or tool_name == "overall_design_tool":
            target = {
                key: parameters[key]
                for key in (
                    "altitude_m",
                    "mach",
                    "fuel_type",
                    "target_thrust_n",
                    "compressor_inlet_actual_mass_flow_kg_s",
                )
                if key in parameters
            }
            return self.execute_design(
                target=target,
                candidate_count=int(parameters.get("candidate_count") or 10),
                generation_sequence=int(parameters.get("generation_sequence") or 1),
                request_include_parameters=bool(parameters.get("request_include_parameters")),
                state=None,
            )
        if tool_name == "overall_visualization_tool":
            return self.execute_visualization(payload=parameters, state=None)
        if tool_name == "overall_weak_coupling_tool":
            return self.execute_weak_coupling(payload=parameters, state=None)
        return self.execute_pipeline_summary(payload=parameters, state=None)


def _to_outcome(action: Action, result: TaskResult, data: dict[str, Any]) -> StageOutcome:
    stage_id = {
        Action.DESIGN: "overall.design",
        Action.VISUALIZE: "overall.visualization",
        Action.SIMULATE: "overall.weak_coupling",
        Action.REPORT: "overall.summary",
    }.get(action, "overall.design")
    return StageOutcome(
        stage_id=stage_id,
        component=ComponentId.PERFORMANCE,
        action=action,
        status=task_status_to_stage_status(result.status),
        message=result.message,
        data=data,
        artifacts=dict(result.artifacts),
    )


__all__ = ["PerformanceStageExecutor"]
