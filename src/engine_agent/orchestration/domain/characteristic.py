"""特性线规划的默认值，独立于 LangGraph。"""

from typing import Any, Dict

CHARACTERISTIC_CONFIG_DEFAULTS: Dict[str, Any] = {
    "mode": "line",
    "speed_fractions": [1.0],
    "design_speed_rpm": 61000.0,
    # None 表示会话尚未显式覆盖；执行时再从已发布 CFD 工况恢复。
    "initial_back_pressure": None,
    "pressure_step": 5000,
    "min_choke_pressure": 100000,
    "max_stall_pressure": 250000,
    "max_iterations": 50,
    "binary_search_tolerance": 500,
    "generate_plots": True,
}
