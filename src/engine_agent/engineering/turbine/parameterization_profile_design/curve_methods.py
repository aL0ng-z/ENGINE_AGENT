"""Independent Bézier and NURBS evaluation for parametric blade body curves."""

from __future__ import annotations

from dataclasses import dataclass
import math
from typing import Literal, Sequence

import numpy as np
from geomdl import BSpline, operations, utilities


BodyCurveMethod = Literal["bezier", "nurbs"]
BODY_CURVE_METHODS = {"bezier", "nurbs"}
NURBS_DEGREE = 3
MIN_BODY_CONTROL_POINTS = 4
MAX_BODY_CONTROL_POINTS = 8


@dataclass(frozen=True)
class BodyCurveResult:
    control_points: np.ndarray
    curve_points: np.ndarray
    degree: int
    knot_vector: list[float]
    weights: np.ndarray


def evaluate_body_curve_parameters(
    control_points: Sequence[Sequence[float]] | np.ndarray,
    method: BodyCurveMethod | str,
    parameters: Sequence[float] | np.ndarray,
    *,
    knot_vector: Sequence[float] | None = None,
    derivative_order: int = 0,
) -> np.ndarray:
    """Evaluate a body curve or its derivative at explicit parameters."""

    controls = _controls_array(control_points, minimum=MIN_BODY_CONTROL_POINTS)
    normalized_method = _normalize_method(method)
    values = np.asarray(parameters, dtype=float)
    if values.ndim != 1 or not np.all(np.isfinite(values)):
        raise ValueError("parameters must be a finite one-dimensional array")
    if np.any(values < 0.0) or np.any(values > 1.0):
        raise ValueError("parameters must be within [0, 1]")
    if derivative_order not in {0, 1}:
        raise ValueError("derivative_order must be 0 or 1")

    if normalized_method == "bezier":
        degree = len(controls) - 1
        if derivative_order == 1:
            derivative_controls = degree * (controls[1:] - controls[:-1])
            return _evaluate_bezier_at(derivative_controls, values)
        return _evaluate_bezier_at(controls, values)

    from scipy.interpolate import BSpline as SciPyBSpline

    knots = _valid_or_default_knots(knot_vector, len(controls), NURBS_DEGREE)
    curve = SciPyBSpline(knots, controls, NURBS_DEGREE, axis=0)
    if derivative_order:
        curve = curve.derivative(derivative_order)
    return np.asarray(curve(values), dtype=float)


def evaluate_body_curve(
    control_points: Sequence[Sequence[float]] | np.ndarray,
    method: BodyCurveMethod | str,
    *,
    delta: float = 0.01,
    knot_vector: Sequence[float] | None = None,
    sample_count: int | None = None,
) -> BodyCurveResult:
    """Evaluate one body curve without changing its control polygon."""
    controls = _controls_array(control_points, minimum=MIN_BODY_CONTROL_POINTS)
    method = _normalize_method(method)
    sample_count = _sample_count(delta) if sample_count is None else int(sample_count)
    if sample_count < 2:
        raise ValueError("curve sample count must be at least two")
    if method == "bezier":
        degree = len(controls) - 1
        knots = [0.0] * (degree + 1) + [1.0] * (degree + 1)
        points = _evaluate_bezier(controls, sample_count)
    else:
        degree = NURBS_DEGREE
        knots = _valid_or_default_knots(knot_vector, len(controls), degree)
        points = _evaluate_nurbs(controls, knots, sample_count)
    return BodyCurveResult(
        control_points=controls,
        curve_points=points,
        degree=degree,
        knot_vector=knots,
        weights=np.ones(len(controls), dtype=float),
    )


def convert_body_curve(
    control_points: Sequence[Sequence[float]] | np.ndarray,
    source_method: BodyCurveMethod | str,
    target_method: BodyCurveMethod | str,
    *,
    delta: float = 0.01,
    knot_vector: Sequence[float] | None = None,
) -> BodyCurveResult:
    """Fit one curve method to another while keeping endpoints fixed."""
    controls = _controls_array(control_points, minimum=MIN_BODY_CONTROL_POINTS)
    source_method = _normalize_method(source_method)
    target_method = _normalize_method(target_method)
    if source_method == target_method:
        return evaluate_body_curve(
            controls,
            target_method,
            delta=delta,
            knot_vector=knot_vector,
        )

    sample_count = max(201, _sample_count(delta))
    if source_method == "nurbs":
        source_knots = _valid_or_default_knots(
            knot_vector,
            len(controls),
            NURBS_DEGREE,
        )
        source_points = _evaluate_nurbs(controls, source_knots, sample_count)
    else:
        source_points = _evaluate_bezier(controls, sample_count)

    target_knots = (
        list(utilities.generate_knot_vector(NURBS_DEGREE, len(controls)))
        if target_method == "nurbs"
        else None
    )
    basis = _curve_basis(
        target_method,
        len(controls),
        sample_count,
        target_knots,
    )
    fitted = _fit_controls_with_fixed_endpoints(source_points, basis)
    return evaluate_body_curve(
        fitted,
        target_method,
        delta=delta,
        knot_vector=target_knots,
    )


def resize_body_curve(
    control_points: Sequence[Sequence[float]] | np.ndarray,
    method: BodyCurveMethod | str,
    target_count: int,
    *,
    delta: float = 0.01,
    knot_vector: Sequence[float] | None = None,
) -> BodyCurveResult:
    """Resize a body control polygon using the selected curve's native operation."""
    controls = _controls_array(control_points, minimum=3)
    method = _normalize_method(method)
    count = int(target_count)
    if not MIN_BODY_CONTROL_POINTS <= count <= MAX_BODY_CONTROL_POINTS:
        raise ValueError(
            f"body control point count must be {MIN_BODY_CONTROL_POINTS}-{MAX_BODY_CONTROL_POINTS}"
        )

    if method == "bezier":
        resized = _resize_bezier(controls, count)
        return evaluate_body_curve(resized, method, delta=delta)

    if len(controls) < MIN_BODY_CONTROL_POINTS:
        controls = _resize_bezier(controls, MIN_BODY_CONTROL_POINTS)
        knot_vector = None
    knots = _valid_or_default_knots(knot_vector, len(controls), NURBS_DEGREE)
    if count > len(controls):
        controls, knots = _insert_nurbs_knots(controls, knots, count)
    elif count < len(controls):
        controls, knots = _remove_nurbs_knots(controls, knots, count)
    return evaluate_body_curve(
        controls,
        method,
        delta=delta,
        knot_vector=knots,
    )


def offset_body_curve_midpoint(
    control_points: Sequence[Sequence[float]] | np.ndarray,
    method: BodyCurveMethod | str,
    displacement: Sequence[float] | np.ndarray,
    *,
    delta: float = 0.01,
    knot_vector: Sequence[float] | None = None,
) -> BodyCurveResult:
    """Move C(0.5) by adjusting only the center control of a five-point curve."""
    controls = _controls_array(control_points, minimum=5)
    if len(controls) != 5:
        raise ValueError("midpoint offset requires exactly five control points")
    method = _normalize_method(method)
    shift = np.asarray(displacement, dtype=float)
    if shift.shape != (2,) or not np.all(np.isfinite(shift)):
        raise ValueError("midpoint displacement must be a finite 2D vector")

    knots = None
    if method == "bezier":
        center_weight = math.comb(4, 2) * 0.5**4
    else:
        from scipy.interpolate import BSpline as SciPyBSpline

        knots = _valid_or_default_knots(knot_vector, len(controls), NURBS_DEGREE)
        coefficient = np.zeros(len(controls), dtype=float)
        coefficient[2] = 1.0
        center_weight = float(
            SciPyBSpline(knots, coefficient, NURBS_DEGREE)(0.5)
        )
    if not math.isfinite(center_weight) or abs(center_weight) <= 1e-12:
        raise ValueError("curve center basis is degenerate at t=0.5")

    moved = controls.copy()
    moved[2] += shift / center_weight
    return evaluate_body_curve(
        moved,
        method,
        delta=delta,
        knot_vector=knots,
    )


def _normalize_method(method: BodyCurveMethod | str) -> BodyCurveMethod:
    value = str(method).strip().lower()
    if value not in BODY_CURVE_METHODS:
        raise ValueError(f"unknown body curve method: {method}")
    return value  # type: ignore[return-value]


def _controls_array(
    control_points: Sequence[Sequence[float]] | np.ndarray,
    *,
    minimum: int,
) -> np.ndarray:
    controls = np.asarray(control_points, dtype=float)
    if controls.ndim != 2 or controls.shape[1] != 2 or len(controls) < minimum:
        raise ValueError(f"control points must be an N×2 array with at least {minimum} rows")
    if not np.all(np.isfinite(controls)):
        raise ValueError("control points must be finite")
    return controls.copy()


def _sample_count(delta: float) -> int:
    value = float(delta)
    if not math.isfinite(value) or value <= 0.0:
        raise ValueError("curve delta must be finite and positive")
    return max(2, int(math.ceil(1.0 / value)) + 1)


def _evaluate_bezier(controls: np.ndarray, sample_count: int) -> np.ndarray:
    degree = len(controls) - 1
    t = np.linspace(0.0, 1.0, sample_count)
    result = np.zeros((sample_count, 2), dtype=float)
    for index, point in enumerate(controls):
        basis = (
            math.comb(degree, index)
            * (1.0 - t) ** (degree - index)
            * t**index
        )
        result += basis[:, None] * point
    return result


def _evaluate_bezier_at(controls: np.ndarray, parameters: np.ndarray) -> np.ndarray:
    degree = len(controls) - 1
    result = np.zeros((len(parameters), 2), dtype=float)
    for index, point in enumerate(controls):
        basis = (
            math.comb(degree, index)
            * (1.0 - parameters) ** (degree - index)
            * parameters**index
        )
        result += basis[:, None] * point
    return result


def _curve_basis(
    method: BodyCurveMethod,
    control_count: int,
    sample_count: int,
    knot_vector: Sequence[float] | None,
) -> np.ndarray:
    t = np.linspace(0.0, 1.0, sample_count)
    if method == "bezier":
        degree = control_count - 1
        return np.column_stack(
            [
                math.comb(degree, index)
                * (1.0 - t) ** (degree - index)
                * t**index
                for index in range(control_count)
            ]
        )

    from scipy.interpolate import BSpline as SciPyBSpline

    knots = _valid_or_default_knots(knot_vector, control_count, NURBS_DEGREE)
    return np.column_stack(
        [
            SciPyBSpline(knots, np.eye(control_count)[index], NURBS_DEGREE)(t)
            for index in range(control_count)
        ]
    )


def _fit_controls_with_fixed_endpoints(
    target_points: np.ndarray,
    basis: np.ndarray,
) -> np.ndarray:
    control_count = basis.shape[1]
    fitted = np.zeros((control_count, 2), dtype=float)
    fitted[0] = target_points[0]
    fitted[-1] = target_points[-1]
    free = list(range(1, control_count - 1))
    rhs = target_points - basis[:, [0, control_count - 1]] @ fitted[[0, -1]]
    solved, *_ = np.linalg.lstsq(basis[:, free], rhs, rcond=None)
    if solved.shape != (len(free), 2) or not np.all(np.isfinite(solved)):
        raise ValueError("curve conversion produced invalid control points")
    fitted[free] = solved
    return fitted


def _resize_bezier(controls: np.ndarray, target_count: int) -> np.ndarray:
    resized = controls.copy()
    while len(resized) < target_count:
        resized = _elevate_bezier_once(resized)
    if len(resized) > target_count:
        resized = _reduce_bezier(resized, target_count)
    return resized


def _elevate_bezier_once(controls: np.ndarray) -> np.ndarray:
    degree = len(controls) - 1
    elevated = np.empty((len(controls) + 1, 2), dtype=float)
    elevated[0] = controls[0]
    elevated[-1] = controls[-1]
    for index in range(1, degree + 1):
        alpha = index / (degree + 1)
        elevated[index] = alpha * controls[index - 1] + (1.0 - alpha) * controls[index]
    return elevated


def _reduce_bezier(controls: np.ndarray, target_count: int) -> np.ndarray:
    old_degree = len(controls) - 1
    new_degree = target_count - 1
    sample_count = max(120, len(controls) * 24)
    target = _evaluate_bezier(controls, sample_count)
    t = np.linspace(0.0, 1.0, sample_count)
    basis = np.column_stack(
        [
            math.comb(new_degree, index)
            * (1.0 - t) ** (new_degree - index)
            * t**index
            for index in range(target_count)
        ]
    )
    reduced = np.zeros((target_count, 2), dtype=float)
    reduced[0] = controls[0]
    reduced[-1] = controls[-1]
    reduced[1] = reduced[0] + (old_degree / new_degree) * (controls[1] - controls[0])
    reduced[-2] = reduced[-1] - (old_degree / new_degree) * (
        controls[-1] - controls[-2]
    )
    fixed = sorted({0, 1, target_count - 2, target_count - 1})
    free = [index for index in range(target_count) if index not in fixed]
    if free:
        rhs = target - basis[:, fixed] @ reduced[fixed]
        solved, *_ = np.linalg.lstsq(basis[:, free], rhs, rcond=None)
        reduced[free] = solved
    if not np.all(np.isfinite(reduced)):
        indices = np.linspace(0, sample_count - 1, target_count).round().astype(int)
        reduced = target[indices]
        reduced[0] = controls[0]
        reduced[-1] = controls[-1]
    return reduced


def _valid_or_default_knots(
    knot_vector: Sequence[float] | None,
    control_count: int,
    degree: int,
) -> list[float]:
    expected = control_count + degree + 1
    if knot_vector is not None:
        try:
            knots = [float(value) for value in knot_vector]
        except (TypeError, ValueError):
            knots = []
        if (
            len(knots) == expected
            and all(math.isfinite(value) for value in knots)
            and all(left <= right for left, right in zip(knots, knots[1:]))
            and knots[degree] < knots[-degree - 1]
            and all(value == knots[0] for value in knots[: degree + 1])
            and all(value == knots[-1] for value in knots[-degree - 1 :])
        ):
            low = knots[degree]
            span = knots[-degree - 1] - low
            return [(value - low) / span for value in knots]
    return list(utilities.generate_knot_vector(degree, control_count))


def _nurbs_curve(controls: np.ndarray, knots: Sequence[float]) -> BSpline.Curve:
    curve = BSpline.Curve()
    curve.degree = NURBS_DEGREE
    curve.ctrlpts = controls.tolist()
    curve.knotvector = list(knots)
    return curve


def _evaluate_nurbs(
    controls: np.ndarray,
    knots: Sequence[float],
    sample_count: int,
) -> np.ndarray:
    curve = _nurbs_curve(controls, knots)
    parameters = np.linspace(0.0, 1.0, sample_count).tolist()
    return np.asarray(curve.evaluate_list(parameters), dtype=float)


def _insert_nurbs_knots(
    controls: np.ndarray,
    knots: list[float],
    target_count: int,
) -> tuple[np.ndarray, list[float]]:
    curve = _nurbs_curve(controls, knots)
    while curve.ctrlpts_size < target_count:
        unique = sorted(set(float(value) for value in curve.knotvector))
        spans = [
            (right - left, (left + right) * 0.5)
            for left, right in zip(unique, unique[1:])
            if right - left > 1e-12
        ]
        _, parameter = min(
            spans,
            key=lambda item: (-item[0], abs(item[1] - 0.5), item[1]),
        )
        operations.insert_knot(curve, [parameter], [1])
    return np.asarray(curve.ctrlpts, dtype=float), list(curve.knotvector)


def _remove_nurbs_knots(
    controls: np.ndarray,
    knots: list[float],
    target_count: int,
) -> tuple[np.ndarray, list[float]]:
    current_controls = controls.copy()
    current_knots = list(knots)
    while len(current_controls) > target_count:
        source = _evaluate_nurbs(current_controls, current_knots, 201)
        internal = sorted(set(current_knots[NURBS_DEGREE + 1 : -NURBS_DEGREE - 1]))
        candidates: list[tuple[float, np.ndarray, list[float]]] = []
        for parameter in internal:
            try:
                candidate_controls, candidate_knots = _remove_knot_candidate(
                    current_controls,
                    current_knots,
                    parameter,
                )
                candidate_controls[0] = current_controls[0]
                candidate_controls[-1] = current_controls[-1]
                sampled = _evaluate_nurbs(candidate_controls, candidate_knots, 201)
                error = float(np.sqrt(np.mean((sampled - source) ** 2)))
                if math.isfinite(error) and np.all(np.isfinite(candidate_controls)):
                    candidates.append((error, candidate_controls, candidate_knots))
            except Exception:
                continue
        if not candidates:
            return _fit_nurbs_controls(current_controls, current_knots, target_count)
        _, current_controls, current_knots = min(candidates, key=lambda item: item[0])
    return current_controls, current_knots


def _remove_knot_candidate(
    controls: np.ndarray,
    knots: list[float],
    parameter: float,
) -> tuple[np.ndarray, list[float]]:
    candidate_knots = list(knots)
    remove_index = next(
        index
        for index in range(NURBS_DEGREE + 1, len(candidate_knots) - NURBS_DEGREE - 1)
        if math.isclose(candidate_knots[index], parameter, rel_tol=0.0, abs_tol=1e-12)
    )
    candidate_knots.pop(remove_index)
    candidate_count = len(controls) - 1

    insertion_basis = BSpline.Curve()
    insertion_basis.degree = NURBS_DEGREE
    insertion_basis.ctrlpts = np.eye(candidate_count, dtype=float).tolist()
    insertion_basis.knotvector = candidate_knots
    operations.insert_knot(insertion_basis, [parameter], [1])
    insertion_matrix = np.asarray(insertion_basis.ctrlpts, dtype=float)
    solved, *_ = np.linalg.lstsq(insertion_matrix, controls, rcond=None)
    if solved.shape != (candidate_count, 2) or not np.all(np.isfinite(solved)):
        raise ValueError("knot removal produced invalid control points")
    return solved, candidate_knots


def _fit_nurbs_controls(
    controls: np.ndarray,
    knots: list[float],
    target_count: int,
) -> tuple[np.ndarray, list[float]]:
    from scipy.interpolate import BSpline

    sample_count = max(160, len(controls) * 32)
    target = _evaluate_nurbs(controls, knots, sample_count)
    target_knots = list(utilities.generate_knot_vector(NURBS_DEGREE, target_count))
    t = np.linspace(0.0, 1.0, sample_count)
    basis = np.column_stack(
        [
            BSpline(target_knots, np.eye(target_count)[index], NURBS_DEGREE)(t)
            for index in range(target_count)
        ]
    )
    fitted = np.zeros((target_count, 2), dtype=float)
    fitted[0] = controls[0]
    fitted[-1] = controls[-1]
    free = list(range(1, target_count - 1))
    rhs = target - basis[:, [0, target_count - 1]] @ fitted[[0, target_count - 1]]
    solved, *_ = np.linalg.lstsq(basis[:, free], rhs, rcond=None)
    fitted[free] = solved
    if not np.all(np.isfinite(fitted)):
        indices = np.linspace(0, sample_count - 1, target_count).round().astype(int)
        fitted = target[indices]
        fitted[0] = controls[0]
        fitted[-1] = controls[-1]
    return fitted, target_knots
