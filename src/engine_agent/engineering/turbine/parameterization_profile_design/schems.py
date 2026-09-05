import math
from typing import Dict, List, Literal, Optional, Tuple
from pydantic import BaseModel, ConfigDict, Field, model_validator

from engine_agent.engineering.turbine.parameterization_profile_design.parametric.constants import (
    BETA_MAX,
    BETA_MIN,
    DEFAULT_CANONICAL_BETAS,
    DEFAULT_PRESSURE_CONTROL_COUNT,
    DEFAULT_PRESSURE_MID_CHORD_FRACTION,
    DEFAULT_PRESSURE_MID_NORMAL_FRACTION,
    DEFAULT_SUCTION_CONTROL_COUNT,
    PRESSURE_MID_FRACTION_LIMIT,
)

CREATE_ADVANCED_PARAMETER_FIELDS = {
    "body_curve_method",
    "leading_edge_shape",
    "trailing_edge_shape",
    "leading_edge_fullness",
    "trailing_edge_fullness",
    "throat_mode",
    "free_edge_mode",
    "enforce_g1_continuity",
    "enforce_g2_continuity",
    "delta",
    "pressure_side_order",
    "pressure_mid_chord_fraction",
    "pressure_mid_normal_fraction",
    "beta_25",
    "beta_52",
    "beta_53",
    "beta_35",
    "beta_41",
    "beta_14",
}
CREATE_ADVANCED_OVERRIDE_FIELD = "override_default_curve_parameters"


def _finite_float(value, default=None):
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    return result if math.isfinite(result) else default


def calculate_axial_chord(chord: float, stagger_deg: float) -> float:
    """Return axial chord for a stagger angle expressed in degrees."""
    cosine = math.cos(math.radians(float(stagger_deg)))
    if cosine <= 0.0:
        raise ValueError("stagger must be strictly between -90 and 90 degrees")
    return float(chord) * cosine


def calculate_chord(axial_chord: float, stagger_deg: float) -> float:
    """Return true chord for a positive axial chord and degree stagger."""
    cosine = math.cos(math.radians(float(stagger_deg)))
    if cosine <= 0.0:
        raise ValueError("stagger must be strictly between -90 and 90 degrees")
    return float(axial_chord) / cosine


def calculate_pitch(radius: float, blade_count: int) -> float:
    """Return circumferential pitch from section radius and blade count."""
    radius_value = float(radius)
    count_value = int(blade_count)
    if radius_value <= 0.0:
        raise ValueError("radius must be positive")
    if count_value <= 0:
        raise ValueError("blade_count must be positive")
    return 2.0 * math.pi * radius_value / count_value


def calculate_throat_pitch_ratio(open_value: float, pitch: float) -> float:
    """Return the dimensionless target throat-to-pitch ratio."""
    throat = float(open_value)
    pitch_value = float(pitch)
    if pitch_value <= 0.0:
        raise ValueError("pitch must be positive")
    ratio = throat / pitch_value
    if not 0.0 < ratio < 1.0:
        raise ValueError("throat_pitch_ratio must be strictly between 0 and 1")
    return ratio


def calculate_open_from_throat_pitch_ratio(ratio: float, pitch: float) -> float:
    """Return target throat width from a dimensionless ratio and pitch."""
    ratio_value = float(ratio)
    pitch_value = float(pitch)
    if pitch_value <= 0.0:
        raise ValueError("pitch must be positive")
    if not 0.0 < ratio_value < 1.0:
        raise ValueError("throat_pitch_ratio must be strictly between 0 and 1")
    return ratio_value * pitch_value


def calculate_exit_cosine(theta_out_deg: float) -> float:
    """Return cos(theta_out) for an angle expressed in degrees."""
    return math.cos(math.radians(float(theta_out_deg)))


def calculate_theta_out_throat_ratio(
    baseline_ratio: float,
    baseline_theta_out_deg: float,
    theta_out_deg: float,
    abs_decrease_strength: float,
    abs_increase_strength: float = 1.0,
) -> float:
    """Resolve the throat ratio for a trial outlet angle."""

    values = (
        float(baseline_ratio),
        float(baseline_theta_out_deg),
        float(theta_out_deg),
        float(abs_decrease_strength),
        float(abs_increase_strength),
    )
    if not all(math.isfinite(value) for value in values):
        raise ValueError("theta-out throat coupling inputs must be finite")
    ratio0, theta0, theta1, decrease_strength, increase_strength = values
    if not 0.0 < ratio0 < 1.0:
        raise ValueError("baseline throat ratio must be within (0, 1)")
    if not 0.0 <= decrease_strength <= 1.0:
        raise ValueError("abs-decrease coupling strength must be within [0, 1]")
    if not 0.0 <= increase_strength <= 1.0:
        raise ValueError("abs-increase coupling strength must be within [0, 1]")

    cosine0 = calculate_exit_cosine(theta0)
    cosine1 = calculate_exit_cosine(theta1)
    if cosine0 <= 0.0 or cosine1 <= 0.0:
        raise ValueError("theta-out throat coupling requires positive cosines")
    full_ratio = ratio0 * cosine1 / cosine0
    if abs(theta1) < abs(theta0):
        strength = decrease_strength
    elif abs(theta1) > abs(theta0):
        strength = increase_strength
    else:
        strength = 1.0
    resolved = ratio0 + strength * (full_ratio - ratio0)
    if not 0.0 < resolved < 1.0:
        raise ValueError("derived throat ratio must be within (0, 1)")
    return resolved


def calculate_post_link_throat_ratio(
    linked_ratio: float,
    residual_percent: float,
) -> float:
    """Apply a percentage residual to an already linked throat ratio."""

    ratio = float(linked_ratio)
    residual = float(residual_percent)
    if not math.isfinite(ratio) or not math.isfinite(residual):
        raise ValueError("post-link throat residual inputs must be finite")
    if not 0.0 < ratio < 1.0:
        raise ValueError("linked throat ratio must be within (0, 1)")
    resolved = ratio * (1.0 + residual / 100.0)
    if not 0.0 < resolved < 1.0:
        raise ValueError("post-link throat ratio must be within (0, 1)")
    return resolved


def resolve_throat_dimensions(data: Dict[str, object]) -> Dict[str, object]:
    """Resolve the explicit throat master input into a consistent width and ratio."""
    values = dict(data or {})
    pitch = values.get("pitch")
    if pitch is None:
        return values
    mode = values.get("throat_input_mode", "open") or "open"
    if mode not in {"open", "throat_pitch_ratio"}:
        raise ValueError("throat_input_mode must be 'open' or 'throat_pitch_ratio'")
    open_value = values.get("open")
    ratio = values.get("throat_pitch_ratio")
    if mode == "open":
        if open_value is None:
            raise ValueError("open is required when throat_input_mode is 'open'")
        resolved_ratio = calculate_throat_pitch_ratio(float(open_value), float(pitch))
        if ratio is not None and not math.isclose(
            float(ratio), resolved_ratio, rel_tol=1e-9, abs_tol=1e-12
        ):
            raise ValueError("open and throat_pitch_ratio are inconsistent")
        values["throat_pitch_ratio"] = resolved_ratio
    else:
        if ratio is None:
            raise ValueError(
                "throat_pitch_ratio is required when it is the throat input mode"
            )
        resolved_open = calculate_open_from_throat_pitch_ratio(
            float(ratio), float(pitch)
        )
        if open_value is not None and not math.isclose(
            float(open_value), resolved_open, rel_tol=1e-9, abs_tol=1e-12
        ):
            raise ValueError("open and throat_pitch_ratio are inconsistent")
        values["open"] = resolved_open
    values["throat_input_mode"] = mode
    return values


def resolve_dependent_blade_dimensions(
    data: Dict[str, object],
    *,
    chord_source: Literal["chord", "axial_chord"] | None = None,
    pitch_source: Literal["pitch", "radius_blade_count"] | None = None,
) -> Dict[str, object]:
    """Resolve chord/axial chord and pitch/radius/blade count relationships."""
    values = dict(data or {})
    stagger = values.get("stagger")
    chord = values.get("chord")
    axial_chord = values.get("axial_chord")
    if stagger is not None:
        if chord_source == "chord" and chord is not None:
            values["axial_chord"] = calculate_axial_chord(chord, stagger)
        elif chord_source == "axial_chord" and axial_chord is not None:
            values["chord"] = calculate_chord(axial_chord, stagger)
        elif axial_chord is not None:
            values["chord"] = calculate_chord(axial_chord, stagger)
        elif chord is not None:
            values["axial_chord"] = calculate_axial_chord(chord, stagger)

    radius = values.get("radius")
    blade_count = values.get("blade_count")
    if (
        pitch_source != "pitch"
        and radius is not None
        and blade_count is not None
    ):
        values["pitch"] = calculate_pitch(radius, blade_count)
    return values


def migrate_continuity_fields(data: Dict[str, object]) -> Dict[str, object]:
    """Map legacy C1/C2 field names to the canonical G1/G2 contract."""
    resolved = dict(data or {})
    if "enforce_g1_continuity" not in resolved and "enforce_c1_continuity" in resolved:
        resolved["enforce_g1_continuity"] = resolved["enforce_c1_continuity"]
    if "enforce_g2_continuity" not in resolved and "enforce_c2_continuity" in resolved:
        resolved["enforce_g2_continuity"] = resolved["enforce_c2_continuity"]
    if bool(resolved.get("enforce_g2_continuity", False)):
        resolved["enforce_g1_continuity"] = True
    resolved.pop("enforce_c1_continuity", None)
    resolved.pop("enforce_c2_continuity", None)
    return resolved


WEDGE_LIMITS = {
    ("in", "suction"): (0.1, 45.0),
    ("in", "pressure"): (0.1, 45.0),
    ("out", "suction"): (0.1, 35.0),
    ("out", "pressure"): (0.1, 35.0),
    ("in", None): (0.1, 45.0),
    ("out", None): (0.1, 35.0),
    (None, None): (0.1, 45.0),
}


def _bounded_wedge(value, default, edge=None, side=None):
    result = _finite_float(value, default)
    if result is None:
        result = default
    low, high = WEDGE_LIMITS.get((edge, side), WEDGE_LIMITS.get((edge, None), WEDGE_LIMITS[(None, None)]))
    return max(low, min(high, float(result)))


def resolve_wedge_data(data: Dict[str, object]) -> Dict[str, object]:
    resolved = dict(data or {})

    def average_existing(keys, default):
        values = [_finite_float(resolved.get(key), None) for key in keys]
        values = [value for value in values if value is not None]
        if not values:
            return default
        return sum(values) / len(values)

    wedge_in_raw = _finite_float(resolved.get("wedge_in"), None)
    if wedge_in_raw is None:
        wedge_in_raw = average_existing(("wedge_in_suction", "wedge_in_pressure"), 2.0)
    wedge_out_raw = _finite_float(resolved.get("wedge_out"), None)
    outlet_values = [
        _finite_float(resolved.get("wedge_out_suction"), None),
        _finite_float(resolved.get("wedge_out_pressure"), None),
    ]
    existing_outlet_values = [value for value in outlet_values if value is not None]
    if wedge_out_raw is None:
        wedge_out_raw = (
            sum(existing_outlet_values) / len(existing_outlet_values)
            if existing_outlet_values
            else 4.5
        )

    wedge_in_base = _bounded_wedge(wedge_in_raw, 2.0, "in")
    wedge_out_base = _bounded_wedge(wedge_out_raw, 4.5, "out")

    def side_value(key, base, edge, side):
        value = _finite_float(resolved.get(key), None)
        if value is None:
            value = base
        return _bounded_wedge(value, base, edge, side)

    in_suction = side_value("wedge_in_suction", wedge_in_base, "in", "suction")
    in_pressure = side_value("wedge_in_pressure", wedge_in_base, "in", "pressure")
    out_suction = side_value("wedge_out_suction", wedge_out_base, "out", "suction")
    out_pressure = side_value("wedge_out_pressure", wedge_out_base, "out", "pressure")

    resolved["wedge_in_suction"] = in_suction
    resolved["wedge_in_pressure"] = in_pressure
    resolved["wedge_in"] = 0.5 * (in_suction + in_pressure)
    resolved["wedge_out_suction"] = out_suction
    resolved["wedge_out_pressure"] = out_pressure
    resolved["wedge_out"] = 0.5 * (out_suction + out_pressure)
    return resolved


def resolve_design_wedge_fields(design):
    field_names = getattr(design.__class__, "model_fields", {})
    data = {key: getattr(design, key, None) for key in field_names}
    resolved = resolve_wedge_data(data)
    for key in (
        "wedge_in_suction",
        "wedge_in_pressure",
        "wedge_out_suction",
        "wedge_out_pressure",
        "wedge_in",
        "wedge_out",
    ):
        if hasattr(design, key):
            setattr(design, key, resolved.get(key))
    return design


class BladeGeo2D(BaseModel):
    '''叶型几何参数'''
    chord: float = Field(default=None, title='弦长', description='', json_schema_extra={"unit": "m", "formatter": "%.3f"})
    axial_chord: Optional[float] = Field(default=None, title='轴向弦长', description='', json_schema_extra={"unit": "m", "formatter": "%.6f"})
    stagger: float = Field(default=None, title='安装角', description='', json_schema_extra={"unit": "°", "formatter": "%.3f"})
    open: float = Field(default=None, title='喉部宽度', description='', json_schema_extra={"unit": "m", "formatter": "%.3f"})
    throat_input_mode: Literal["open", "throat_pitch_ratio"] = Field(default="open", title="喉宽主输入")
    throat_pitch_ratio: Optional[float] = Field(default=None, gt=0.0, lt=1.0, title="喉宽栅距比", json_schema_extra={"unit": "1", "formatter": "%.6f"})
    theta_in: float = Field(default=None, title='入口几何角', description='', json_schema_extra={"unit": "°"})
    theta_out: float = Field(default=None, title='出口几何角', description='', json_schema_extra={"unit": "°", "formatter": "%.3f"})
    wedge_in_suction: Optional[float] = Field(default=None, ge=0.1, le=45.0, title='入口吸力面楔角', description='范围0.1-45°；留空时使用入口平均楔角', json_schema_extra={"minimum": 0.1, "maximum": 45.0, "unit": "°"})
    wedge_in_pressure: Optional[float] = Field(default=None, ge=0.1, le=45.0, title='入口压力面楔角', description='范围0.1-45°；留空时使用入口平均楔角', json_schema_extra={"minimum": 0.1, "maximum": 45.0, "unit": "°"})
    wedge_out_suction: Optional[float] = Field(default=None, ge=0.1, le=35.0, title='出口吸力面楔角', description='范围0.1-35°', json_schema_extra={"minimum": 0.1, "maximum": 35.0, "unit": "°"})
    wedge_out_pressure: Optional[float] = Field(default=None, ge=0.1, le=35.0, title='出口压力面楔角', description='范围0.1-35°', json_schema_extra={"minimum": 0.1, "maximum": 35.0, "unit": "°"})
    unguided_turning: float = Field(default=5.0, ge=0.0, le=180.0, title='非导向段转角幅值', description='P3与P5切线夹角的非负幅值', json_schema_extra={"unit": "°"})
    radius_in: float = Field(default=None, title='前缘半径', description='', json_schema_extra={"unit": "m", "formatter": "%.6f"})
    radius_out: float = Field(default=None, title='尾缘半径', description='', json_schema_extra={"unit": "m", "formatter": "%.6f"})
    pitch: float = Field(default=None, title='栅距', description='', json_schema_extra={"unit": "m", "formatter": "%.6f"})
    radius: Optional[float] = Field(default=None, gt=0.0, title='截面半径', description='', json_schema_extra={"unit": "m", "formatter": "%.6f"})
    blade_count: Optional[int] = Field(default=None, gt=0, title='叶片数', description='')

    @model_validator(mode="before")
    @classmethod
    def _normalize_dimensions_before_validation(cls, data):
        if isinstance(data, dict):
            resolved = resolve_wedge_data(data)
            return resolve_throat_dimensions(resolved)
        return data


class ControlPoints2D(BaseModel):
    '''控制点参数'''
    leading_edge_order: int = Field(default=5, ge=4, le=8, title='前缘阶数', description='4-8；后台映射到前缘r12控制点规模')
    suction_pre_throat_order: int = Field(default=DEFAULT_SUCTION_CONTROL_COUNT, ge=4, le=8, title='吸力面喉部前控制点数', description='4-8；固定映射r25')
    suction_post_throat_order: int = Field(default=DEFAULT_SUCTION_CONTROL_COUNT, ge=4, le=8, title='吸力面喉部后控制点数', description='4-8；固定映射r53')
    pressure_side_order: int = Field(default=DEFAULT_PRESSURE_CONTROL_COUNT, ge=4, le=8, title='压力面控制点数', description='4-8；固定映射r41')
    pressure_mid_chord_fraction: float = Field(
        default=DEFAULT_PRESSURE_MID_CHORD_FRACTION,
        ge=-PRESSURE_MID_FRACTION_LIMIT,
        le=PRESSURE_MID_FRACTION_LIMIT,
        title='压力面中点弦向位移比例',
    )
    pressure_mid_normal_fraction: float = Field(
        default=DEFAULT_PRESSURE_MID_NORMAL_FRACTION,
        ge=-PRESSURE_MID_FRACTION_LIMIT,
        le=PRESSURE_MID_FRACTION_LIMIT,
        title='压力面中点法向位移比例',
    )
    trailing_edge_order: int = Field(default=5, ge=4, le=8, title='尾缘阶数', description='4-8；后台映射到尾缘r34控制点规模')
    leading_edge_shape: Literal["circular", "elliptic"] = Field(
        default="circular",
        title="前缘预设形状",
        description="参数化前缘使用圆弧或椭圆弧有理NURBS",
    )
    trailing_edge_shape: Literal["circular", "elliptic"] = Field(
        default="circular",
        title="尾缘预设形状",
        description="参数化尾缘使用圆弧或椭圆弧有理NURBS",
    )
    leading_edge_fullness: float = Field(default=1.0, ge=0.25, le=1.35, title="前缘椭圆饱满度")
    trailing_edge_fullness: float = Field(default=1.0, ge=0.25, le=1.35, title="尾缘椭圆饱满度")
    free_edge_mode: bool = Field(
        default=False,
        title='自由前尾缘',
        description='勾选后前尾缘使用曲线控制点；默认按半径/楔角生成参数化圆弧'
    )
    enforce_g1_continuity: bool = Field(default=True, title='保持G1斜率连续', description='拖拽控制点后保持相邻线段切线方向连续，手柄长度独立')
    enforce_g2_continuity: bool = Field(default=False, title='保持G2曲率连续', description='在吸力面P5处保持曲率连续，并自动保持G1')
    delta: float = Field(default=0.01, title='曲线精度', description='')

    @model_validator(mode="before")
    @classmethod
    def _migrate_continuity_before_validation(cls, data):
        if isinstance(data, dict):
            return migrate_continuity_fields(data)
        return data

    @model_validator(mode="after")
    def _validate_pressure_midpoint_controls(self):
        if self.pressure_side_order == 4 and (
            abs(self.pressure_mid_chord_fraction) > 1e-15
            or abs(self.pressure_mid_normal_fraction) > 1e-15
        ):
            raise ValueError(
                "pressure midpoint fractions require at least five pressure control points"
            )
        return self


class ControlPointCoefficients2D(BaseModel):
    '''控制点系数设置'''
    beta_25: Optional[float] = Field(default=DEFAULT_CANONICAL_BETAS["beta_25"], ge=BETA_MIN, le=BETA_MAX, title='r25控制点相对位置系数')
    beta_52: Optional[float] = Field(default=DEFAULT_CANONICAL_BETAS["beta_52"], ge=BETA_MIN, le=BETA_MAX, title='r52控制点相对位置系数')
    beta_53: Optional[float] = Field(default=DEFAULT_CANONICAL_BETAS["beta_53"], ge=BETA_MIN, le=BETA_MAX, title='r53控制点相对位置系数')
    beta_35: Optional[float] = Field(default=DEFAULT_CANONICAL_BETAS["beta_35"], ge=BETA_MIN, le=BETA_MAX, title='r35控制点相对位置系数')
    beta_41: Optional[float] = Field(default=DEFAULT_CANONICAL_BETAS["beta_41"], ge=BETA_MIN, le=BETA_MAX, title='r41控制点相对位置系数')
    beta_14: Optional[float] = Field(default=DEFAULT_CANONICAL_BETAS["beta_14"], ge=BETA_MIN, le=BETA_MAX, title='r14控制点相对位置系数')
    beta_23: Optional[float] = Field(default=0.4, title='legacy r23系数', exclude=True)
    beta_32: Optional[float] = Field(default=0.4, title='legacy r32系数', exclude=True)
    beta_45: Optional[float] = Field(default=0.4, title='legacy r45系数', exclude=True)
    beta_54: Optional[float] = Field(default=0.4, title='legacy r54系数', exclude=True)
    beta_51: Optional[float] = Field(default=0.2, title='legacy r51系数', exclude=True)
    beta_15: Optional[float] = Field(default=0.2, title='legacy r15系数', exclude=True)


class LegacyControlCounts2D(BaseModel):
    leading_edge_control_count: Optional[int] = Field(default=None, ge=4, le=8, title='前缘r12控制点数', description='')
    r25_control_count: Optional[int] = Field(default=None, ge=4, le=8, title='r25控制点数', description='')
    r53_control_count: Optional[int] = Field(default=None, ge=4, le=8, title='r53控制点数', description='')
    r41_control_count: Optional[int] = Field(default=None, ge=4, le=8, title='r41控制点数', description='')
    r23_control_count: Optional[int] = Field(default=None, ge=4, le=8, title='legacy r23控制点数', exclude=True)
    r45_control_count: Optional[int] = Field(default=None, ge=4, le=8, title='legacy r45控制点数', exclude=True)
    r51_control_count: Optional[int] = Field(default=None, ge=4, le=8, title='legacy r51控制点数', exclude=True)
    trailing_edge_control_count: Optional[int] = Field(default=None, ge=4, le=8, title='尾缘r34控制点数', description='')


class LegacyWedge2D(BaseModel):
    wedge_in: Optional[float] = Field(default=None, ge=0.1, le=45.0, title='入口平均楔角', description='')
    wedge_out: Optional[float] = Field(default=None, ge=0.1, le=35.0, title='旧出口平均楔角', description='', exclude=True)


class Blade2DCreateParameters(BaseModel):
    """User-supplied parameters needed to create one parametric blade section."""

    model_config = ConfigDict(extra="forbid")

    chord: Optional[float] = Field(default=None, gt=0.0)
    axial_chord: Optional[float] = Field(default=None, gt=0.0)
    pitch: Optional[float] = Field(default=None, gt=0.0)
    radius: Optional[float] = Field(default=None, gt=0.0)
    blade_count: Optional[int] = Field(default=None, gt=0)
    open: Optional[float] = Field(default=None, gt=0.0)
    throat_input_mode: Literal["open", "throat_pitch_ratio"] = "open"
    throat_pitch_ratio: Optional[float] = Field(default=None, gt=0.0, lt=1.0)
    stagger: float = Field(gt=-90.0, lt=90.0)
    theta_in: float = Field(ge=-180.0, le=180.0)
    theta_out: float = Field(ge=-180.0, le=180.0)
    radius_in: float = Field(gt=0.0)
    radius_out: float = Field(gt=0.0)
    wedge_in_suction: float = Field(ge=0.1, le=45.0)
    wedge_in_pressure: float = Field(ge=0.1, le=45.0)
    wedge_out_suction: float = Field(ge=0.1, le=35.0)
    wedge_out_pressure: float = Field(ge=0.1, le=35.0)
    unguided_turning: float = Field(ge=0.0, le=180.0)
    body_curve_method: Literal["bezier", "nurbs"] = "bezier"
    leading_edge_shape: Literal["circular", "elliptic"] = "circular"
    trailing_edge_shape: Literal["circular", "elliptic"] = "circular"
    leading_edge_fullness: float = Field(default=1.0, ge=0.25, le=1.35)
    trailing_edge_fullness: float = Field(default=1.0, ge=0.25, le=1.35)
    throat_mode: Literal["free", "locked", "locked_actual"] = "locked"
    free_edge_mode: bool = False
    enforce_g1_continuity: bool = True
    enforce_g2_continuity: bool = False
    delta: float = Field(default=0.01, gt=0.0)
    pressure_side_order: int = Field(default=DEFAULT_PRESSURE_CONTROL_COUNT, ge=4, le=8)
    pressure_mid_chord_fraction: float = Field(default=DEFAULT_PRESSURE_MID_CHORD_FRACTION, ge=-PRESSURE_MID_FRACTION_LIMIT, le=PRESSURE_MID_FRACTION_LIMIT)
    pressure_mid_normal_fraction: float = Field(default=DEFAULT_PRESSURE_MID_NORMAL_FRACTION, ge=-PRESSURE_MID_FRACTION_LIMIT, le=PRESSURE_MID_FRACTION_LIMIT)
    beta_25: float = Field(default=DEFAULT_CANONICAL_BETAS["beta_25"], ge=BETA_MIN, le=BETA_MAX)
    beta_52: float = Field(default=DEFAULT_CANONICAL_BETAS["beta_52"], ge=BETA_MIN, le=BETA_MAX)
    beta_53: float = Field(default=DEFAULT_CANONICAL_BETAS["beta_53"], ge=BETA_MIN, le=BETA_MAX)
    beta_35: float = Field(default=DEFAULT_CANONICAL_BETAS["beta_35"], ge=BETA_MIN, le=BETA_MAX)
    beta_41: float = Field(default=DEFAULT_CANONICAL_BETAS["beta_41"], ge=BETA_MIN, le=BETA_MAX)
    beta_14: float = Field(default=DEFAULT_CANONICAL_BETAS["beta_14"], ge=BETA_MIN, le=BETA_MAX)

    @model_validator(mode="before")
    @classmethod
    def _derive_dependent_dimensions(cls, data):
        if not isinstance(data, dict):
            return data
        values = migrate_continuity_fields(data)
        values = resolve_dependent_blade_dimensions(values)
        return resolve_throat_dimensions(values)

    @model_validator(mode="after")
    def _validate_passage_dimensions(self):
        if self.chord is None or self.axial_chord is None:
            raise ValueError("one of chord or axial_chord is required")
        if self.pitch is None:
            raise ValueError(
                "pitch is required unless radius and blade_count are both provided"
            )
        if self.open >= self.pitch:
            raise ValueError("open must be smaller than pitch")
        if self.pressure_side_order == 4 and (
            abs(self.pressure_mid_chord_fraction) > 1e-15
            or abs(self.pressure_mid_normal_fraction) > 1e-15
        ):
            raise ValueError(
                "pressure midpoint fractions require at least five pressure control points"
            )
        return self


class Blade2DCreateRequest(BaseModel):
    """Location and parameters for one unsaved parametric blade section."""

    model_config = ConfigDict(extra="forbid")

    schema_version: Literal["1.1"] = "1.1"
    cascade_idx: int = Field(ge=0)
    section_idx: int = Field(ge=0)
    design: Blade2DCreateParameters

    @model_validator(mode="before")
    @classmethod
    def _flatten_grouped_design(cls, data):
        if not isinstance(data, dict):
            return data
        values = dict(data)
        grouped = values.get("design")
        if not isinstance(grouped, dict):
            return values
        group_keys = set(grouped)
        if group_keys - {"basic", "advanced"}:
            raise ValueError("design must contain only basic and advanced groups")
        if "basic" not in grouped or "advanced" not in grouped:
            raise ValueError("design must contain basic and advanced groups")
        basic = grouped["basic"]
        advanced = grouped["advanced"]
        if not isinstance(basic, dict) or not isinstance(advanced, dict):
            raise ValueError("design.basic and design.advanced must be objects")
        if CREATE_ADVANCED_OVERRIDE_FIELD not in advanced:
            raise ValueError(
                f"design.advanced.{CREATE_ADVANCED_OVERRIDE_FIELD} is required"
            )
        advanced_keys = set(advanced)
        unknown_advanced = advanced_keys - CREATE_ADVANCED_PARAMETER_FIELDS - {
            CREATE_ADVANCED_OVERRIDE_FIELD
        }
        if unknown_advanced:
            raise ValueError(
                "unknown advanced create parameters: "
                + ", ".join(sorted(unknown_advanced))
            )
        flattened = dict(basic)
        if bool(advanced.get(CREATE_ADVANCED_OVERRIDE_FIELD, False)):
            flattened.update(
                {
                    field: advanced[field]
                    for field in CREATE_ADVANCED_PARAMETER_FIELDS
                    if field in advanced
                }
            )
        values["design"] = flattened
        return values


class DesignInput2D(BladeGeo2D, ControlPoints2D, ControlPointCoefficients2D, LegacyControlCounts2D, LegacyWedge2D):
    surface_topology_version: Literal["surface_fixed_v1"] = "surface_fixed_v1"
    body_curve_method: Literal["bezier", "nurbs"] = Field(
        default="bezier",
        title="叶身曲线方法",
        description="bezier 或 nurbs；仅作用于吸力面和压力面叶身曲线",
    )
    body_curve_knot_vectors: Optional[Dict[str, List[float]]] = Field(
        default=None,
        title="叶身NURBS节点向量",
        description="按固定表面语义的r25/r53/r41保存",
    )
    geometry_mode: Optional[str] = Field(default='parametric', title='几何模式', description='')
    profile_library_id: Optional[str] = Field(default=None, title='参考叶型ID', description='')
    profile_library_name: Optional[str] = Field(default=None, title='参考叶型名称', description='')
    profile_row_index: Optional[int] = Field(default=None, title='参考叶排', description='')
    profile_section_index: Optional[int] = Field(default=None, title='参考截面', description='')
    profile_fit_message: Optional[str] = Field(default=None, title='叶型库导入信息', description='')
    library_shape_message: Optional[str] = Field(default=None, title='库形状模式信息', description='')
    library_shape_strength: Optional[float] = Field(default=None, title='库形状强度', description='')
    library_sync_end_params: Optional[bool] = Field(default=False, title='同步库端部参数', description='')
    library_synced_end_params: Optional[Dict[str, float]] = Field(default=None, title='已同步库端部参数', description='')
    library_suction_cp: Optional[List[Tuple[float, float]]] = Field(default=None, title='库形状吸力面控制点', description='')
    library_pressure_cp: Optional[List[Tuple[float, float]]] = Field(default=None, title='库形状压力面控制点', description='')
    library_suction_points: Optional[List[Tuple[float, float]]] = Field(default=None, title='库形状吸力面点', description='')
    library_pressure_points: Optional[List[Tuple[float, float]]] = Field(default=None, title='库形状压力面点', description='')
    throat_mode: Optional[str] = Field(default='locked', title='喉部控制模式', description='')
    throat_target: Optional[float] = Field(default=None, title='目标喉宽', description='', json_schema_extra={"unit": "m", "formatter": "%.6f"})
    throat_actual: Optional[float] = Field(default=None, title='实际喉宽', description='', json_schema_extra={"unit": "m", "formatter": "%.6f"})
    throat_error_pct: Optional[float] = Field(default=None, title='喉宽偏差', description='', json_schema_extra={"unit": "%", "formatter": "%.3f"})

    @model_validator(mode="after")
    def _resolve_split_wedges(self):
        return resolve_design_wedge_fields(self)

    # 关键控制点（计算产生，不在表单中显示）
    key_point_1: Tuple[float, float] = Field(
        default=None, title='关键控制点1', description='')
    key_point_2: Tuple[float, float] = Field(
        default=None, title='关键控制点2', description='')
    key_point_3: Tuple[float, float] = Field(
        default=None, title='关键控制点3', description='')
    key_point_4: Tuple[float, float] = Field(
        default=None, title='关键控制点4', description='')
    key_point_5: Tuple[float, float] = Field(
        default=None, title='关键控制点5', description='')
    key_point_5_shape: Tuple[float, float] = Field(
        default=None, title='P5 shape point', description='')

    # 曲线控制点参数（计算产生，不在表单中显示）
    r12_cp: Optional[List[Tuple[float, float]]] = Field(
        default=None, title='r12控制点', description='')
    r12_weights: Optional[List[float]] = Field(
        default=None, title='r12有理NURBS权重', description='Free edge模式下冻结保存')
    r25_cp: Optional[List[Tuple[float, float]]] = Field(
        default=None, title='r25控制点', description='')
    r53_cp: Optional[List[Tuple[float, float]]] = Field(
        default=None, title='r53控制点', description='')
    r41_cp: Optional[List[Tuple[float, float]]] = Field(
        default=None, title='r41控制点', description='')
    r23_cp: Optional[List[Tuple[float, float]]] = Field(
        default=None, title='legacy r23控制点', exclude=True)
    r45_cp: Optional[List[Tuple[float, float]]] = Field(
        default=None, title='legacy r45控制点', exclude=True)
    r51_cp: Optional[List[Tuple[float, float]]] = Field(
        default=None, title='legacy r51控制点', exclude=True)
    r34_cp: Optional[List[Tuple[float, float]]] = Field(
        default=None, title='r34控制点', description='')
    r34_weights: Optional[List[float]] = Field(
        default=None, title='r34有理NURBS权重', description='Free edge模式下冻结保存')


class Blade2DPointsFilepath(BaseModel):
    """二维叶型设计点文件"""
    points_suction: str = Field(..., title="吸力面文件路径", description="吸力面坐标文件txt")
    points_pressure: str = Field(..., title="压力面文件路径", description="压力面坐标文件txt")


class ThroatData(BaseModel):
    """喉道数据"""
    start: Tuple[float, float] = Field(title="喉道起点")
    end: Tuple[float, float] = Field(title="喉道终点")
    width: float = Field(title="喉道宽度")


class PassageCircle(BaseModel):
    """通道内切圆"""
    center: Tuple[float, float] = Field(title="圆心")
    radius: float = Field(title="半径")


class PassageData(BaseModel):
    """通道数据"""
    circles: List[PassageCircle] = Field(default_factory=list, title="内切圆列表")
    centerline: List[Tuple[float, float]] = Field(default_factory=list, title="中心线点列表")



class Points2D(BaseModel):
    """吸力面和压力面二维坐标点"""
    suction_points: List[Tuple[float, float]
                         ] = Field(..., title="吸力面坐标数据列表", description="吸力面坐标数据")
    pressure_points: List[Tuple[float, float]
                          ] = Field(..., title="压力面坐标数据列表", description="压力面坐标数据")
