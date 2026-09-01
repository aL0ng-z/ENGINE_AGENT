"""Continuous two-sided inscribed-circle thickness extraction."""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Callable

import numpy as np
from scipy.optimize import brentq, minimize_scalar

from engine_agent.engineering.turbine.parameterization_profile_design.curve_methods import (
    evaluate_body_curve_parameters,
)
from engine_agent.engineering.turbine.parameterization_profile_design.schems import DesignInput2D

from .contracts import (
    ProfileQuality2DSettings,
    ThicknessDistribution2D,
    ThicknessStation2D,
)


@dataclass
class _Curve:
    point_function: Callable[[np.ndarray], np.ndarray]
    derivative_function: Callable[[np.ndarray], np.ndarray]
    _coarse_parameters: np.ndarray | None = None
    _coarse_points: np.ndarray | None = None

    def points(self, parameters: np.ndarray) -> np.ndarray:
        return self.point_function(np.asarray(parameters, dtype=float))

    def derivatives(self, parameters: np.ndarray) -> np.ndarray:
        return self.derivative_function(np.asarray(parameters, dtype=float))

    def coarse_sample(self) -> tuple[np.ndarray, np.ndarray]:
        if self._coarse_parameters is None or self._coarse_points is None:
            self._coarse_parameters = np.linspace(0.0, 1.0, 61)
            self._coarse_points = self.points(self._coarse_parameters)
        return self._coarse_parameters, self._coarse_points


@dataclass(frozen=True)
class _TracePoint:
    center: np.ndarray
    radius: float
    seed_contact: np.ndarray
    opposite_contact: np.ndarray
    residual: float


def extract_inscribed_circle_thickness(
    design: DesignInput2D,
    settings: ProfileQuality2DSettings | None = None,
) -> ThicknessDistribution2D:
    """Extract the principal two-sided inscribed-circle thickness distribution.

    The returned center locus is diagnostic provenance, not a recovered design
    camber line.  Thickness is always the local circle diameter ``2 * radius``.
    """

    active = settings or ProfileQuality2DSettings()
    edge_fields = _edge_fields(design)
    try:
        chord = _positive_axial_chord(design)
        tolerance = max(1e-12, active.relative_length_tolerance * chord)
        pressure, suction = _main_curves(design)
        trace_count = min(41, active.max_trace_points, active.station_count)
        forward = _trace_side(
            pressure,
            suction,
            chord=chord,
            tolerance=tolerance,
            count=trace_count,
        )
        reverse = _trace_side(
            suction,
            pressure,
            chord=chord,
            tolerance=tolerance,
            count=trace_count,
        )
        stations = _resample_trace(forward, active.station_count)
        agreement = _bidirectional_agreement(forward, reverse)
        agreement_limit = max(50.0 * tolerance, 2e-3 * chord)
        status = "passed" if agreement <= agreement_limit else "ambiguous"
        reason_key = None if status == "passed" else "thickness_branch_inconsistent"
        message = (
            None
            if status == "passed"
            else (
                "pressure- and suction-seeded medial traces differ by "
                f"{agreement:.6g} m"
            )
        )
        values = [item.thickness for item in stations]
        return ThicknessDistribution2D(
            status=status,
            reason_key=reason_key,
            message=message,
            stations=tuple(stations),
            minimum_thickness=min(values),
            maximum_thickness=max(values),
            **edge_fields,
        )
    except Exception as exc:
        message = str(exc).strip() or type(exc).__name__
        return ThicknessDistribution2D(
            status="failed",
            reason_key="thickness_extraction_failed",
            message=f"{type(exc).__name__}: {message}",
            **edge_fields,
        )


def _main_curves(design: DesignInput2D) -> tuple[_Curve, _Curve]:
    method = str(design.body_curve_method)
    knots = dict(design.body_curve_knot_vectors or {})
    pressure = _single_curve(
        design.r41_cp,
        method,
        knots.get("r41"),
        reverse=True,
    )
    suction = _piecewise_curve(
        (
            _single_curve(design.r25_cp, method, knots.get("r25")),
            _single_curve(design.r53_cp, method, knots.get("r53")),
        )
    )
    return pressure, suction


def _single_curve(
    control_points,
    method: str,
    knot_vector,
    *,
    reverse: bool = False,
) -> _Curve:
    if not control_points:
        raise ValueError("main body control points are missing")

    def point(parameters: np.ndarray) -> np.ndarray:
        values = 1.0 - parameters if reverse else parameters
        return evaluate_body_curve_parameters(
            control_points,
            method,
            values,
            knot_vector=knot_vector,
        )

    def derivative(parameters: np.ndarray) -> np.ndarray:
        values = 1.0 - parameters if reverse else parameters
        result = evaluate_body_curve_parameters(
            control_points,
            method,
            values,
            knot_vector=knot_vector,
            derivative_order=1,
        )
        return -result if reverse else result

    return _Curve(point, derivative)


def _piecewise_curve(curves: tuple[_Curve, ...]) -> _Curve:
    lengths = []
    for curve in curves:
        points = curve.points(np.linspace(0.0, 1.0, 301))
        lengths.append(float(np.linalg.norm(np.diff(points, axis=0), axis=1).sum()))
    total = sum(lengths)
    if not math.isfinite(total) or total <= 0.0:
        raise ValueError("main body curve has zero length")
    breaks = np.concatenate(([0.0], np.cumsum(lengths) / total))

    def evaluate(parameters: np.ndarray, *, derivative: bool) -> np.ndarray:
        output = np.empty((len(parameters), 2), dtype=float)
        for index, value in enumerate(parameters):
            segment_index = min(
                len(curves) - 1,
                int(np.searchsorted(breaks, value, side="right") - 1),
            )
            low, high = breaks[segment_index], breaks[segment_index + 1]
            local = np.asarray([(value - low) / (high - low)], dtype=float)
            if derivative:
                output[index] = curves[segment_index].derivatives(local)[0] / (
                    high - low
                )
            else:
                output[index] = curves[segment_index].points(local)[0]
        return output

    return _Curve(
        lambda values: evaluate(values, derivative=False),
        lambda values: evaluate(values, derivative=True),
    )


def _trace_side(
    seed_curve: _Curve,
    opposite_curve: _Curve,
    *,
    chord: float,
    tolerance: float,
    count: int,
) -> list[_TracePoint]:
    epsilon = 1.0 / (count + 1.0)
    parameters = np.linspace(epsilon, 1.0 - epsilon, count)
    traced: list[_TracePoint] = []
    for parameter in parameters:
        seed = seed_curve.points(np.asarray([parameter]))[0]
        tangent = seed_curve.derivatives(np.asarray([parameter]))[0]
        speed = float(np.linalg.norm(tangent))
        if speed <= tolerance:
            raise ValueError("main body tangent is degenerate")
        tangent /= speed
        opposite_parameter, nearest = _closest_point(opposite_curve, seed)
        toward_opposite = nearest - seed
        normal = np.asarray([-tangent[1], tangent[0]])
        if float(np.dot(normal, toward_opposite)) < 0.0:
            normal = -normal

        def distance_difference(distance: float) -> float:
            center = seed + distance * normal
            _, seed_contact = _closest_point(seed_curve, center)
            _, opposite_contact = _closest_point(opposite_curve, center)
            seed_distance = float(np.linalg.norm(seed_contact - center))
            opposite_distance = float(np.linalg.norm(opposite_contact - center))
            return opposite_distance - seed_distance

        high = max(float(np.linalg.norm(toward_opposite)), 100.0 * tolerance)
        high = min(high, 2.0 * chord)
        value_high = distance_difference(high)
        while value_high > 0.0 and high < 2.0 * chord:
            high = min(2.0 * chord, high * 1.5)
            value_high = distance_difference(high)
        if value_high > 0.0:
            raise ValueError("could not bracket the opposite-surface tangency")
        travel = float(
            brentq(distance_difference, 0.0, high, xtol=tolerance, rtol=1e-12)
        )
        center = seed + travel * normal
        _, seed_contact = _closest_point(seed_curve, center)
        opposite_parameter, contact = _closest_point(opposite_curve, center)
        seed_distance = float(np.linalg.norm(seed_contact - center))
        opposite_distance = float(np.linalg.norm(contact - center))
        radius = 0.5 * (seed_distance + opposite_distance)
        if radius <= tolerance:
            raise ValueError("inscribed-circle radius is non-positive")
        traced.append(
            _TracePoint(
                center=center,
                radius=radius,
                seed_contact=seed_contact,
                opposite_contact=contact,
                residual=abs(opposite_distance - seed_distance),
            )
        )
    return traced


def _closest_point(curve: _Curve, query: np.ndarray) -> tuple[float, np.ndarray]:
    grid, points = curve.coarse_sample()
    distances = np.sum((points - query) ** 2, axis=1)
    index = int(np.argmin(distances))
    low = grid[max(0, index - 1)]
    high = grid[min(len(grid) - 1, index + 1)]
    if high <= low:
        parameter = float(grid[index])
    else:
        result = minimize_scalar(
            lambda value: float(
                np.sum((curve.points(np.asarray([value]))[0] - query) ** 2)
            ),
            bounds=(float(low), float(high)),
            method="bounded",
            options={"xatol": 1e-12},
        )
        parameter = float(result.x) if result.success else float(grid[index])
    return parameter, curve.points(np.asarray([parameter]))[0]


def _resample_trace(trace: list[_TracePoint], count: int) -> list[ThicknessStation2D]:
    centers = np.asarray([item.center for item in trace])
    cumulative = np.concatenate(
        ([0.0], np.cumsum(np.linalg.norm(np.diff(centers, axis=0), axis=1)))
    )
    if cumulative[-1] <= 0.0:
        raise ValueError("medial trace has zero length")
    source_eta = cumulative / cumulative[-1]
    target_eta = np.linspace(0.0, 1.0, count)

    def interpolate(values: np.ndarray) -> np.ndarray:
        if values.ndim == 1:
            return np.interp(target_eta, source_eta, values)
        return np.column_stack(
            [np.interp(target_eta, source_eta, values[:, axis]) for axis in range(2)]
        )

    radii = interpolate(np.asarray([item.radius for item in trace]))
    centers = interpolate(centers)
    seed = interpolate(np.asarray([item.seed_contact for item in trace]))
    opposite = interpolate(np.asarray([item.opposite_contact for item in trace]))
    residuals = interpolate(np.asarray([item.residual for item in trace]))
    return [
        ThicknessStation2D(
            eta=float(eta),
            thickness=float(2.0 * radius),
            medial_radius=float(radius),
            center=tuple(map(float, center)),
            pressure_contact=tuple(map(float, pressure_contact)),
            suction_contact=tuple(map(float, suction_contact)),
            equal_distance_residual=float(residual),
        )
        for eta, radius, center, pressure_contact, suction_contact, residual in zip(
            target_eta,
            radii,
            centers,
            seed,
            opposite,
            residuals,
            strict=True,
        )
    ]


def _bidirectional_agreement(
    forward: list[_TracePoint],
    reverse: list[_TracePoint],
) -> float:
    first = np.asarray([item.center for item in forward])
    second = np.asarray([item.center for item in reverse])
    trim_first = max(1, len(first) // 20)
    trim_second = max(1, len(second) // 20)
    first = first[trim_first:-trim_first]
    second = second[trim_second:-trim_second]
    distances = np.linalg.norm(first[:, None, :] - second[None, :, :], axis=2)
    return max(float(np.max(np.min(distances, axis=1))), float(np.max(np.min(distances, axis=0))))


def _positive_axial_chord(design: DesignInput2D) -> float:
    chord = float(design.axial_chord)
    if not math.isfinite(chord) or chord <= 0.0:
        raise ValueError("axial_chord must be finite and positive")
    return chord


def _edge_fields(design: DesignInput2D) -> dict[str, float | str]:
    return {
        "leading_edge_radius": float(design.radius_in),
        "trailing_edge_radius": float(design.radius_out),
        "leading_edge_shape": str(design.leading_edge_shape),
        "trailing_edge_shape": str(design.trailing_edge_shape),
        "leading_edge_fullness": float(design.leading_edge_fullness),
        "trailing_edge_fullness": float(design.trailing_edge_fullness),
    }
