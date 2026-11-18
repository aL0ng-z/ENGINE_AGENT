"""按请求装配统一组件计划用例与真实执行器。"""

from engine_agent.application.workflows.execute_component_plan import ExecuteComponentPlan
from engine_agent.compatibility.legacy_execution_policy import LegacyExecutionPolicy
from engine_agent.core.workflow.model import ComponentId
from engine_agent.orchestration.planning.performance_stages import (
    PerformanceStageExecutor,
    PerformanceStageInputResolver,
)
from engine_agent.orchestration.planning.combustion_stages import (
    CombustionStageExecutor,
    CombustionStageInputResolver,
)
from engine_agent.orchestration.planning.turbine_stages import (
    TurbineStageExecutor,
    TurbineStageInputResolver,
)
from engine_agent.orchestration.component_catalog import ComponentCatalog
from engine_agent.orchestration.planning.performance_stages import (
    _TOOL_BY_ACTION as PERFORMANCE_TOOLS,
)
from engine_agent.orchestration.planning.combustion_stages import (
    _TOOL_BY_ACTION as COMBUSTION_TOOLS,
)
from engine_agent.orchestration.planning.turbine_stages import (
    _TOOL_BY_ACTION as TURBINE_TOOLS,
)
from engine_agent.application.workflows.execute_plan import ExecutePlan
from engine_agent.tooling.adapters.component_executor import RegistryComponentExecutor
from engine_agent.core.workflow.model import Action
from engine_agent.tooling.adapters.agent_execution import current_execution_settings

_COMPONENT_EXECUTION = {
    "performance": (PerformanceStageExecutor, PerformanceStageInputResolver),
    "combustion": (CombustionStageExecutor, CombustionStageInputResolver),
    "turbine": (TurbineStageExecutor, TurbineStageInputResolver),
}
_TOOLS = {
    "performance": PERFORMANCE_TOOLS,
    "combustion": COMBUSTION_TOOLS,
    "turbine": TURBINE_TOOLS,
}


def build_component_use_case(component, tools, *, registry=None, observers=(), projector=None):
    executor_type, resolver_type = _COMPONENT_EXECUTION[component]
    executor = executor_type(tools)
    if component == "performance":
        remote = hasattr(registry, "client")
        resolver = resolver_type(None if remote else current_execution_settings(), server_defaults=remote)
    else:
        resolver = resolver_type()
    if registry is not None:
        catalog = ComponentCatalog.from_registry(registry.components)
        catalog.bind_executor(ComponentId(component), executor)
        executor = catalog.get(ComponentId(component)).executor
    return ExecuteComponentPlan(
        executor=executor,
        policy=LegacyExecutionPolicy(),
        resolvers={"default": resolver},
        observers=observers,
        projector=projector,
    )


def build_registered_stage_use_case(component, tool_name, tools, *, registry=None):
    action = next(
        (action for action, name in _TOOLS.get(component, {}).items() if name == tool_name), None
    )
    if action is not None:
        return build_component_use_case(component, tools, registry=registry), action
    # 公开工具中还有不对应独立动作的几何原子步骤；仍使用同一正式执行合同。
    return (
        ExecutePlan(executor=RegistryComponentExecutor(tools), policy=LegacyExecutionPolicy()),
        Action.VISUALIZE,
    )
