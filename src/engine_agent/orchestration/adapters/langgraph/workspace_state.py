"""把纯工作区投影应用到兼容 LangGraph DTO；展示层不再修改输入。"""

from engine_agent.orchestration.presentation.workspace_projection import (
    component_stage_workspace_projection,
    pipeline_stage_workspace_projection,
    pipeline_state_projection,
)


def checkpoint_pipeline(state, component_state, pipeline):
    state.update(pipeline_state_projection(state, component_state, pipeline))


def component_stage_workspace_update(state, component, component_state):
    patch, update = component_stage_workspace_projection(state, component, component_state)
    state.update(patch)
    return update


def pipeline_stage_workspace_update(state, pipeline, *, stage, component, result):
    patch, update = pipeline_stage_workspace_projection(
        state, pipeline, stage=stage, component=component, result=result
    )
    state.update(patch)
    return update


__all__ = [
    "checkpoint_pipeline",
    "component_stage_workspace_update",
    "pipeline_stage_workspace_update",
]
