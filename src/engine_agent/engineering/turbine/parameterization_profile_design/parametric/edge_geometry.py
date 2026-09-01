"""Leading/trailing-edge geometry constraints for parametric profiles."""

import math

import numpy as np

from engine_agent.engineering.turbine.parameterization_profile_design.parametric.common import (
    _control_point,
    _sync_control_counts_from_points,
    is_free_edge_mode,
)
from engine_agent.engineering.turbine.parameterization_profile_design.parametric.continuity import enforce_parametric_continuity
from engine_agent.engineering.turbine.parameterization_profile_design.parametric.edge_conics import (
    EdgeConicResult,
    build_edge_conic,
)
from engine_agent.engineering.turbine.parameterization_profile_design.parametric.keypoints import (
    _calculate_key_points,
    _oriented_trailing_edge_angles,
)
from engine_agent.engineering.turbine.parameterization_profile_design.schems import DesignInput2D, resolve_design_wedge_fields


def enforce_parametric_edge_geometry(design: DesignInput2D) -> DesignInput2D:
    """Regenerate leading/trailing edges from radius and wedge unless free edge mode is enabled."""
    design = resolve_design_wedge_fields(design)
    if is_free_edge_mode(design):
        return design
    key_points = {
        "key_point_1": _control_point(getattr(design, "key_point_1", None)),
        "key_point_2": _control_point(getattr(design, "key_point_2", None)),
        "key_point_3": _control_point(getattr(design, "key_point_3", None)),
        "key_point_4": _control_point(getattr(design, "key_point_4", None)),
    }
    if any(value is None for value in key_points.values()):
        return design
    edge_negative = float(getattr(design, "stagger", 0.0) or 0.0) < 0.0
    r12_start, r12_end = (
        (key_points["key_point_2"], key_points["key_point_1"])
        if edge_negative
        else (key_points["key_point_1"], key_points["key_point_2"])
    )
    leading = build_edge_conic(
        r12_start,
        r12_end,
        radius=float(design.radius_in),
        wedge=math.radians(float(design.wedge_in)),
        shape=design.leading_edge_shape,
        fullness=design.leading_edge_fullness,
    )
    design.r12_cp = [tuple(point) for point in leading.control_points]
    design.r12_weights = leading.weights.tolist()
    if edge_negative:
        design.r12_cp = list(reversed(design.r12_cp))
        design.r12_weights = list(reversed(design.r12_weights))
    wedge_out_suction = float(getattr(design, "wedge_out_suction", 4.5) or 4.5)
    wedge_out_pressure = float(getattr(design, "wedge_out_pressure", 4.5) or 4.5)
    wedge_out_mean = 0.5 * (wedge_out_suction + wedge_out_pressure)
    beta3, beta4, _beta5 = _oriented_trailing_edge_angles(
        math.radians(float(design.stagger)),
        math.radians(float(design.theta_out)),
        math.radians(wedge_out_suction),
        math.radians(wedge_out_pressure),
    )
    trailing = build_edge_conic(
        key_points["key_point_3"],
        key_points["key_point_4"],
        radius=float(design.radius_out),
        wedge=math.radians(wedge_out_mean),
        shape=design.trailing_edge_shape,
        fullness=design.trailing_edge_fullness,
        endpoint_tangents=(
            np.array([math.cos(beta3), math.sin(beta3)], dtype=float),
            -np.array([math.cos(beta4), math.sin(beta4)], dtype=float),
        ),
    )
    design.r34_cp = [tuple(point) for point in trailing.control_points]
    design.r34_weights = trailing.weights.tolist()
    return _sync_control_counts_from_points(design)


def edge_shape_metrics(design: DesignInput2D) -> dict[str, dict[str, object]]:
    """Return backend-derived leading/trailing parent-conic metrics for review."""

    if is_free_edge_mode(design):
        unavailable = {
            "available": False,
            "conic_type": None,
            "effective_weight": None,
            "a_over_b": None,
        }
        return {
            "leading_edge": {**unavailable, "shape": design.leading_edge_shape},
            "trailing_edge": {**unavailable, "shape": design.trailing_edge_shape},
        }
    design = resolve_design_wedge_fields(design)
    key_points = _calculate_key_points(design)
    edge_negative = float(design.stagger or 0.0) < 0.0
    leading_start, leading_end = (
        (key_points["key_point_2"], key_points["key_point_1"])
        if edge_negative
        else (key_points["key_point_1"], key_points["key_point_2"])
    )
    leading = build_edge_conic(
        leading_start,
        leading_end,
        radius=float(design.radius_in),
        wedge=math.radians(float(design.wedge_in)),
        shape=design.leading_edge_shape,
        fullness=design.leading_edge_fullness,
    )
    wedge_out_suction = math.radians(float(design.wedge_out_suction))
    wedge_out_pressure = math.radians(float(design.wedge_out_pressure))
    wedge_out_mean = 0.5 * (wedge_out_suction + wedge_out_pressure)
    beta3, beta4, _ = _oriented_trailing_edge_angles(
        math.radians(float(design.stagger)),
        math.radians(float(design.theta_out)),
        wedge_out_suction,
        wedge_out_pressure,
    )
    trailing = build_edge_conic(
        key_points["key_point_3"],
        key_points["key_point_4"],
        radius=float(design.radius_out),
        wedge=wedge_out_mean,
        shape=design.trailing_edge_shape,
        fullness=design.trailing_edge_fullness,
        endpoint_tangents=(
            np.array([math.cos(beta3), math.sin(beta3)], dtype=float),
            -np.array([math.cos(beta4), math.sin(beta4)], dtype=float),
        ),
    )
    return {
        "leading_edge": _metric_payload(design.leading_edge_shape, design.leading_edge_fullness, leading),
        "trailing_edge": _metric_payload(design.trailing_edge_shape, design.trailing_edge_fullness, trailing),
    }


def _metric_payload(shape: str, fullness: float, result: EdgeConicResult) -> dict[str, object]:
    return {
        "available": True,
        "shape": shape,
        "fullness": float(fullness),
        "conic_type": result.conic_type,
        "effective_weight": result.effective_weight,
        "a_over_b": result.axis_ratio,
    }


def enforce_parametric_edge_tangency(design: DesignInput2D) -> DesignInput2D:
    """Enforce optional continuity for the five-segment parametric profile."""
    design = enforce_parametric_edge_geometry(design)
    enforce_g2 = bool(getattr(design, "enforce_g2_continuity", False))
    enforce_g1 = bool(getattr(design, "enforce_g1_continuity", True)) or enforce_g2
    return enforce_parametric_continuity(
        design,
        enforce_g1=enforce_g1,
        enforce_g2=enforce_g2,
        lock_parametric_edges=not is_free_edge_mode(design),
    )
