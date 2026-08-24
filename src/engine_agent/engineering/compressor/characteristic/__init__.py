"""压气机特性线的 atomic、step、stage 与公共工具入口。"""

from .adapter import (
    CharacteristicExecutionAdapter,
    PointSolveRequest,
    PointSolveTemplate,
    PostProcessRequest,
    SearchCallbacks,
    build_search_callbacks,
)
from .atomic import (
    CharacteristicStatistics,
    build_characteristic_statistics,
    format_pressure,
    nearest_initial_field,
    parse_numeric_value,
    parse_performance_lines,
    read_performance_tsv,
    validate_performance_point,
    write_characteristic_csv,
    write_multi_speed_csv,
)
from .contracts import (
    CharacteristicExecutionPlan,
    CharacteristicParameters,
    CharacteristicSpeedPlan,
    CharacteristicValidationError,
    normalize_speed_fractions,
)

__all__ = [
    "CharacteristicExecutionAdapter",
    "CharacteristicExecutionPlan",
    "CharacteristicParameters",
    "CharacteristicSpeedPlan",
    "CharacteristicStatistics",
    "CharacteristicValidationError",
    "PointSolveRequest",
    "PointSolveTemplate",
    "PostProcessRequest",
    "SearchCallbacks",
    "build_characteristic_statistics",
    "build_search_callbacks",
    "format_pressure",
    "nearest_initial_field",
    "normalize_speed_fractions",
    "parse_numeric_value",
    "parse_performance_lines",
    "read_performance_tsv",
    "validate_performance_point",
    "write_characteristic_csv",
    "write_multi_speed_csv",
]
