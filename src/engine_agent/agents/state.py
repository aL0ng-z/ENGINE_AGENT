"""兼容 facade：MultiAgentState 实际定义位于 orchestration adapter。

导入合同不变：``engine_agent.agents.state`` 继续暴露同一类型与函数。
"""

from __future__ import annotations

from engine_agent.orchestration.adapters.langgraph.state import (  # noqa: F401
    AGENT_CONFIGS,
    AgentBladeParameterSpec,
    AgentNames,
    AgentStatusCallback,
    BLADE_22D_PARAM_NAMES,
    BLADE_22D_PARAMETER_SPECS,
    CHARACTERISTIC_CONFIG_DEFAULTS,
    DEFAULT_PERFORMANCE_TARGETS,
    DEFAULT_PLANNING_MODE,
    EdgeConditions,
    GRAPH_RECURSION_LIMIT,
    MAX_ITERATIONS,
    MessageType,
    MultiAgentState,
    PLANNING_MODES,
    bind_agent_status_callback,
    create_agent_message,
    get_agent_status_callback,
    log_collaboration,
    normalize_planning_mode,
    push_agent_status,
    set_agent_status_callback,
    validate_agent_params_22d,
)

__all__ = [
    "AGENT_CONFIGS",
    "AgentBladeParameterSpec",
    "AgentNames",
    "AgentStatusCallback",
    "BLADE_22D_PARAM_NAMES",
    "BLADE_22D_PARAMETER_SPECS",
    "CHARACTERISTIC_CONFIG_DEFAULTS",
    "DEFAULT_PERFORMANCE_TARGETS",
    "DEFAULT_PLANNING_MODE",
    "EdgeConditions",
    "GRAPH_RECURSION_LIMIT",
    "MAX_ITERATIONS",
    "MessageType",
    "MultiAgentState",
    "PLANNING_MODES",
    "bind_agent_status_callback",
    "create_agent_message",
    "get_agent_status_callback",
    "log_collaboration",
    "normalize_planning_mode",
    "push_agent_status",
    "set_agent_status_callback",
    "validate_agent_params_22d",
]
