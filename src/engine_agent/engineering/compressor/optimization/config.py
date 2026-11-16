"""压气机优化的公开配置合同；目标值与初始性能分开传递。"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from .objective import DEFAULT_PENALTY_WEIGHT, DEFAULT_TOLERANCE

Target = Literal["maximize", "minimize", "equal"]
PositiveValue = Annotated[float, Field(gt=0, allow_inf_nan=False)]
Penalty = Annotated[float, Field(ge=0, allow_inf_nan=False)]


class OptimizationConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    constraint_mode: Literal["soft", "hard"] = "soft"
    primary_objective: Literal["IsEff2", "MassOut", "PressRatio"] = "IsEff2"
    IsEff2_target: Target = "maximize"
    IsEff2_value: PositiveValue | None = None
    IsEff2_tolerance: PositiveValue = DEFAULT_TOLERANCE
    IsEff2_penalty_weight: Penalty = DEFAULT_PENALTY_WEIGHT
    MassOut_target: Target = "equal"
    MassOut_value: PositiveValue | None = None
    MassOut_tolerance: PositiveValue = DEFAULT_TOLERANCE
    MassOut_penalty_weight: Penalty = DEFAULT_PENALTY_WEIGHT
    PressRatio_target: Target = "equal"
    PressRatio_value: PositiveValue | None = None
    PressRatio_tolerance: PositiveValue = DEFAULT_TOLERANCE
    PressRatio_penalty_weight: Penalty = DEFAULT_PENALTY_WEIGHT
