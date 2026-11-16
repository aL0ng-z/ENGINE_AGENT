"""总体阶段执行器（PLAN.md Phase 5A/5B）。

把总体 ``StageSpec`` 解析为对应工具的正式 payload（design/visualize/
weak_coupling/pipeline_summary），经 ``RequestToolExecution`` 正式入口调用
registry，返回无损 ``StageOutcome``。payload 形状与旧 ``_tool_request`` /
``_pipeline_call`` 分支逐字段一致（含 generation_sequence/seed 语义与
装配 artifact 引用）。5B 只迁移独立动作；整机管线内部的弱耦合/装配/
汇总调用属于 Phase 6 的整机用例，不在本执行器重复实现。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from engine_agent.application.ports.component_executor import StageExecutionContext
from engine_agent.application.ports.tool_invoker import ToolInvoker
from engine_agent.core.immutable import thaw
from engine_agent.core.workflow.model import (
    Action,
    ComponentId,
    StageSpec,
    StageOutcome,
    StageStatus,
)
from engine_agent.platform.settings import Settings
from engine_agent.core.workflow.status_policy import task_result_to_stage_outcome

_TOOL_BY_ACTION = {
    Action.DESIGN: "overall_design_tool",
    Action.VISUALIZE: "overall_visualization_tool",
    Action.SIMULATE: "overall_weak_coupling_tool",
    Action.REPORT: "overall_pipeline_summary_tool",
}


def _generation(stage: StageSpec, context: StageExecutionContext) -> tuple[int, bool]:
    state = context.component_workspace.get("component_state", {})
    sequence = int(
        stage.parameters.get("generation_sequence")
        or int(state.get("generation_sequence") or 0) + 1
    )
    include = bool(
        stage.parameters.get(
            "request_include_parameters", stage.metadata.get("request_include_parameters", False)
        )
    )
    return sequence, include


class PerformanceStageInputResolver:
    def __init__(self, settings: Settings | None = None):
        self.settings = settings if settings is not None else Settings.from_env({})

    def resolve(self, stage: StageSpec, context: StageExecutionContext) -> Mapping[str, Any]:
        payload = thaw(stage.parameters)
        if stage.action is Action.DESIGN:
            sequence, _include = _generation(stage, context)
            payload.pop("generation_sequence", None)
            payload.pop("request_include_parameters", None)
            count = int(payload.get("candidate_count") or self.settings.overall_design_candidate_count)
            payload = {
                "candidate_count": count,
                "top_k": min(count, self.settings.overall_design_top_k),
                "batch_size": self.settings.overall_design_batch_size,
                "sampling_steps": self.settings.overall_design_sampling_steps,
                "seed": self.settings.overall_design_seed + sequence - 1,
                **payload,
            }
        return payload


class PerformanceStageExecutor:
    supported_actions = frozenset(_TOOL_BY_ACTION)

    def __init__(self, tools: ToolInvoker):
        self._tools = tools

    def execute(
        self, stage: StageSpec, context: StageExecutionContext, resolved_payload: Mapping[str, Any]
    ) -> StageOutcome:
        if stage.component is not ComponentId.PERFORMANCE:
            raise ValueError("executor component identity mismatch")
        if stage.action not in _TOOL_BY_ACTION:
            return StageOutcome(
                stage.stage_id,
                stage.component,
                stage.action,
                StageStatus.FAILED,
                message=f"unsupported performance action: {stage.action}",
            )
        result = self._tools.invoke(
            "performance", _TOOL_BY_ACTION[stage.action], resolved_payload, scope=context.scope
        )
        data = thaw(result.data)
        if stage.action is Action.DESIGN:
            sequence, include = _generation(stage, context)
            data.update(generation_sequence=sequence, request_include_parameters=include)
            if "seed" in resolved_payload:
                data["generation_seed"] = resolved_payload["seed"]
            candidates = data.get("candidates")
            if isinstance(candidates, list):
                for item in candidates:
                    if isinstance(item, dict):
                        item["active"] = item.get("rank") == 1
                active = next(
                    (
                        item
                        for item in candidates
                        if isinstance(item, dict) and item.get("rank") == 1
                    ),
                    None,
                )
                if active is not None:
                    data.update(
                        selected_scheme_index=1,
                        active_design=thaw(active),
                        design_params=thaw(active.get("design_params") or {}),
                        performance=thaw(active.get("performance") or {}),
                    )
        return task_result_to_stage_outcome(stage, result, data=data)


__all__ = ["PerformanceStageExecutor", "PerformanceStageInputResolver"]
