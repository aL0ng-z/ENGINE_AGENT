"""Sampling helpers for generated 2D blade curves."""

import math
from typing import Dict, List, Tuple

import numpy as np

from engine_agent.engineering.turbine.parameterization_profile_design.curve_methods import evaluate_body_curve
from engine_agent.engineering.turbine.parameterization_profile_design.parametric.common import (
    _merge_point_parts,
    _to_tuple_list,
)
from engine_agent.engineering.turbine.parameterization_profile_design.profile_edges import (
    split_circular_edge_at_centerline,
    split_edge_at_parameter,
)
from engine_agent.engineering.turbine.parameterization_profile_design.schems import (
    DesignInput2D,
    resolve_design_wedge_fields,
)


def _parametric_design_to_points(design: DesignInput2D, sample_count: int = 120) -> Dict[str, List[Tuple[float, float]]]:
    if not design.r12_cp or not design.r34_cp:
        return {"suction_points": [], "pressure_points": []}

    leading = _split_design_edge(design, "leading")
    trailing = _split_design_edge(design, "trailing")

    suction_parts = [
        leading.after,
        _sample_design_body_curve(design, "r25", sample_count),
        _sample_design_body_curve(design, "r53", sample_count),
        trailing.before,
    ]
    pressure_parts = [
        leading.before[::-1],
        _sample_design_body_curve(design, "r41", sample_count)[::-1],
        trailing.after[::-1],
    ]

    return {
        "suction_points": _to_tuple_list(_merge_point_parts(suction_parts)),
        "pressure_points": _to_tuple_list(_merge_point_parts(pressure_parts)),
    }


def _split_design_edge(design: DesignInput2D, edge_name: str):
    design = resolve_design_wedge_fields(design)
    if edge_name == "leading":
        controls = design.r12_cp
        weights = design.r12_weights
        shape = design.leading_edge_shape
    elif edge_name == "trailing":
        controls = design.r34_cp
        weights = design.r34_weights
        shape = design.trailing_edge_shape
    else:
        raise ValueError(f"unknown profile edge: {edge_name}")
    points = np.asarray(controls, dtype=float)
    rational_weights = np.asarray(weights, dtype=float)
    degree = min(3, len(points) - 1)
    if bool(design.free_edge_mode) or shape != "circular":
        return split_edge_at_parameter(
            points,
            rational_weights,
            degree=degree,
        )

    stagger = math.radians(float(design.stagger))
    if edge_name == "leading":
        return split_circular_edge_at_centerline(
            points,
            rational_weights,
            degree=degree,
            center=np.asarray([float(design.radius_in), 0.0], dtype=float),
            radius=float(design.radius_in),
            centerline_angle_radians=math.radians(float(design.theta_in)),
            outward_sign=-1.0,
            start_wedge_radians=math.radians(float(design.wedge_in_pressure)),
            end_wedge_radians=math.radians(float(design.wedge_in_suction)),
        )
    center = np.asarray(
        [
            float(design.chord) * math.cos(stagger) - float(design.radius_out),
            float(design.chord) * math.sin(stagger),
        ],
        dtype=float,
    )
    return split_circular_edge_at_centerline(
        points,
        rational_weights,
        degree=degree,
        center=center,
        radius=float(design.radius_out),
        centerline_angle_radians=math.radians(float(design.theta_out)),
        outward_sign=1.0,
        start_wedge_radians=math.radians(float(design.wedge_out_suction)),
        end_wedge_radians=math.radians(float(design.wedge_out_pressure)),
    )


def _sample_design_body_curve(
    design: DesignInput2D,
    segment_name: str,
    count: int = 80,
) -> np.ndarray:
    controls = getattr(design, f"{segment_name}_cp", None)
    if not controls:
        return np.empty((0, 2))
    knots = (getattr(design, "body_curve_knot_vectors", None) or {}).get(
        segment_name
    )
    delta = 1.0 / max(int(count) - 1, 1)
    return evaluate_body_curve(
        controls,
        getattr(design, "body_curve_method", "bezier"),
        delta=delta,
        knot_vector=knots,
    ).curve_points
