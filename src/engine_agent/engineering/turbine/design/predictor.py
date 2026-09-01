"""Predict three turbine performance quantities from one or more 66D designs."""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from engine_agent.engineering.turbine.config import (
    TurbineDesignSettings,
    _UNSET,
    _UnsetType,
    load_design_settings,
)

from .contracts import PERFORMANCE_COLUMNS, format_performance_row
from .model_paths import validate_model_files
from .parameter_space import (
    ParameterSpace,
    coerce_parameter_matrix,
    load_parameter_space,
    validate_model_parameter_ranges,
)
from .torch_utils import (
    import_torch,
    load_checkpoint,
    load_state_dict_compatible,
    resolve_device,
)


def _read_target_ranges(path: Path) -> tuple[np.ndarray, np.ndarray]:
    values: list[list[float]] = []
    with path.open(encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        if reader.fieldnames is None or not set(PERFORMANCE_COLUMNS).issubset(
            reader.fieldnames
        ):
            raise ValueError(
                f"predictor reference data is missing performance columns: {path}"
            )
        for row in reader:
            values.append([float(row[column]) for column in PERFORMANCE_COLUMNS])
    array = np.asarray(values, dtype=np.float32)
    if array.ndim != 2 or array.shape[1] != 3 or not len(array):
        raise ValueError(
            f"predictor reference data has an invalid shape: {array.shape}"
        )
    if not np.isfinite(array).all():
        raise ValueError("predictor reference performance contains NaN or Infinity")
    minimum = array.min(axis=0)
    maximum = array.max(axis=0)
    if np.any(maximum <= minimum):
        raise ValueError("each predictor output must vary in the reference data")
    return minimum, maximum


@dataclass
class PerformancePredictor:
    """Lazy-loading wrapper around the delivered 66-input turbine ViT."""

    model_dir: Path | str | None = None
    device: str | None = None
    _loaded: bool = field(default=False, init=False)
    _model: Any = field(default=None, init=False, repr=False)
    _space: ParameterSpace | None = field(default=None, init=False, repr=False)
    _target_min: np.ndarray | None = field(default=None, init=False, repr=False)
    _target_max: np.ndarray | None = field(default=None, init=False, repr=False)

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        import_torch()
        from engine_agent.engineering.turbine.design.networks.vit import ViT

        paths = validate_model_files(self.model_dir)
        space = load_parameter_space()
        validate_model_parameter_ranges(paths["parameter_ranges"], space)
        target_min, target_max = _read_target_ranges(paths["reference_data"])
        device = resolve_device(self.device)
        model = ViT(channels=space.dimension)
        state_dict = load_checkpoint(paths["predictor_checkpoint"], device=device)
        load_state_dict_compatible(model, state_dict)
        model.to(device)
        model.eval()
        for parameter in model.parameters():
            parameter.requires_grad_(False)
        self._model = model
        self._space = space
        self._target_min = target_min
        self._target_max = target_max
        self.device = str(device)
        self._loaded = True

    @property
    def parameter_space(self) -> ParameterSpace:
        self._ensure_loaded()
        assert self._space is not None
        return self._space

    @property
    def performance_range(self) -> np.ndarray:
        self._ensure_loaded()
        assert self._target_min is not None and self._target_max is not None
        return (self._target_max - self._target_min).astype(np.float64, copy=True)

    @property
    def performance_minimum(self) -> np.ndarray:
        self._ensure_loaded()
        assert self._target_min is not None
        return self._target_min.astype(np.float64, copy=True)

    @property
    def performance_maximum(self) -> np.ndarray:
        self._ensure_loaded()
        assert self._target_max is not None
        return self._target_max.astype(np.float64, copy=True)

    def predict_batch(self, params_batch: Any) -> list[dict[str, float]]:
        self._ensure_loaded()
        assert self._space is not None
        assert self._target_min is not None and self._target_max is not None
        matrix, _ = coerce_parameter_matrix(params_batch, space=self._space)
        lower = self._space.lower_array().astype(np.float32)
        upper = self._space.upper_array().astype(np.float32)
        normalized = (matrix.astype(np.float32) - lower) / (upper - lower)
        torch = import_torch()
        device = next(self._model.parameters()).device
        tensor = torch.as_tensor(
            normalized, dtype=torch.float32, device=device
        ).unsqueeze(-1)
        with torch.no_grad():
            predicted_normalized = self._model(tensor).detach().cpu().numpy()
        predicted = (
            predicted_normalized * (self._target_max - self._target_min)
            + self._target_min
        )
        return [format_performance_row(row) for row in predicted]


def _predict_with_custom_predictor(
    matrix: np.ndarray, predictor: Any
) -> list[dict[str, float]]:
    if hasattr(predictor, "predict_batch"):
        values = predictor.predict_batch(matrix.tolist())
    else:
        values = predictor(matrix.tolist())
    return [
        format_performance_row(
            tuple(row[key] for key in ("mass_flow", "expansion_ratio", "efficiency"))
        )
        for row in values
    ]


def predict_performance_from_params(
    params_66d: Any,
    *,
    settings: TurbineDesignSettings | None = None,
    env_file: str | Path | None = None,
    predictor: Any | None = None,
    device: str | None | _UnsetType = _UNSET,
    model_dir: str | Path | _UnsetType = _UNSET,
) -> dict[str, float] | list[dict[str, float]]:
    """Predict performance for a named/ordered 66D design or a batch of designs."""

    resolved = load_design_settings(
        settings,
        env_file=env_file,
        device=device,
        model_dir=model_dir,
    )
    matrix, single = coerce_parameter_matrix(params_66d)
    active_predictor = predictor or PerformancePredictor(
        model_dir=resolved.model_dir,
        device=resolved.device,
    )
    results = _predict_with_custom_predictor(matrix, active_predictor)
    if len(results) != len(matrix):
        raise ValueError(
            "predictor returned a different number of rows than the input designs"
        )
    return results[0] if single else results


__all__ = ["PerformancePredictor", "predict_performance_from_params"]
