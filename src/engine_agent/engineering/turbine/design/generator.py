"""Generate 66D turbine designs from target performance with the FM-CFG model."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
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

from .contracts import PERFORMANCE_KEYS, validate_performance_target
from .model_paths import validate_model_files
from .parameter_space import (
    ParameterSpace,
    design_table_row,
    load_parameter_space,
    params_by_name,
    validate_model_parameter_ranges,
)
from .torch_utils import (
    import_torch,
    load_checkpoint,
    load_state_dict_compatible,
    resolve_device,
)

_DESIGN_ID_PREFIX = re.compile(r"^[A-Za-z0-9_-]+$")


def _array(value: Any, *, name: str, dimension: int) -> np.ndarray:
    # The legacy inference path performs normalization in NumPy float64 before
    # converting conditions to torch.float32.  Preserve that numerical contract.
    array = np.asarray(value, dtype=np.float64)
    if array.shape != (dimension,) or not np.isfinite(array).all():
        raise ValueError(f"checkpoint {name} must contain {dimension} finite values")
    return array


@dataclass
class GenerativeDesigner:
    """Lazy-loading wrapper around the delivered turbine FM-CFG checkpoint."""

    model_dir: Path | str | None = None
    device: str | None = None
    _loaded: bool = field(default=False, init=False)
    _model: Any = field(default=None, init=False, repr=False)
    _space: ParameterSpace | None = field(default=None, init=False, repr=False)
    _geometry_min: np.ndarray | None = field(default=None, init=False, repr=False)
    _geometry_max: np.ndarray | None = field(default=None, init=False, repr=False)
    _condition_min: np.ndarray | None = field(default=None, init=False, repr=False)
    _condition_max: np.ndarray | None = field(default=None, init=False, repr=False)

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        import_torch()
        from engine_agent.engineering.turbine.design.networks.flow_matching import ConditionalFlowMatching

        paths = validate_model_files(self.model_dir)
        space = load_parameter_space()
        validate_model_parameter_ranges(paths["parameter_ranges"], space)
        device = resolve_device(self.device)
        checkpoint = load_checkpoint(paths["generator_checkpoint"], device=device)
        if not isinstance(checkpoint, Mapping):
            raise ValueError("FM-CFG checkpoint root must be a mapping")
        dimensions = checkpoint.get("dimensions")
        model_config = checkpoint.get("model_config")
        normalization = checkpoint.get("normalisation")
        state_dict = checkpoint.get("state_dict")
        if not all(
            isinstance(value, Mapping)
            for value in (dimensions, model_config, normalization, state_dict)
        ):
            raise ValueError("FM-CFG checkpoint is missing model metadata")
        if (
            dimensions.get("geom_dim") != space.dimension
            or dimensions.get("cond_dim") != 3
        ):
            raise ValueError(
                f"FM-CFG checkpoint dimensions are incompatible: {dimensions}"
            )
        geometry_min = _array(
            normalization.get("geometry_min"),
            name="geometry_min",
            dimension=space.dimension,
        )
        geometry_max = _array(
            normalization.get("geometry_max"),
            name="geometry_max",
            dimension=space.dimension,
        )
        condition_min = _array(
            normalization.get("condition_min"),
            name="condition_min",
            dimension=3,
        )
        condition_max = _array(
            normalization.get("condition_max"),
            name="condition_max",
            dimension=3,
        )
        if np.any(geometry_max <= geometry_min) or np.any(
            condition_max <= condition_min
        ):
            raise ValueError("FM-CFG checkpoint normalization ranges must be positive")
        model = ConditionalFlowMatching(
            space.dimension,
            3,
            **dict(model_config),
        ).to(device)
        load_state_dict_compatible(model, state_dict)
        model.eval()
        for parameter in model.parameters():
            parameter.requires_grad_(False)
        self._model = model
        self._space = space
        self._geometry_min = geometry_min
        self._geometry_max = geometry_max
        self._condition_min = condition_min
        self._condition_max = condition_max
        self.device = str(device)
        self._loaded = True

    @property
    def condition_minimum(self) -> np.ndarray:
        self._ensure_loaded()
        assert self._condition_min is not None
        return self._condition_min.astype(np.float64, copy=True)

    @property
    def condition_maximum(self) -> np.ndarray:
        self._ensure_loaded()
        assert self._condition_max is not None
        return self._condition_max.astype(np.float64, copy=True)

    def generate(
        self,
        *,
        mass_flow: float,
        expansion_ratio: float,
        efficiency: float,
        batch_size: int = 200,
        sampling_steps: int | None = None,
        guidance_scale: float | None = None,
        random_seed: int | None = None,
        design_id_prefix: str = "FM_CFG",
        progress_callback: Callable[..., None] | None = None,
    ) -> dict[str, Any]:
        if batch_size < 1:
            raise ValueError("batch_size must be >= 1")
        if not _DESIGN_ID_PREFIX.fullmatch(design_id_prefix):
            raise ValueError(
                "design_id_prefix may contain only letters, digits, '_' and '-'"
            )
        target = validate_performance_target(mass_flow, expansion_ratio, efficiency)
        self._ensure_loaded()
        assert self._space is not None
        assert self._geometry_min is not None and self._geometry_max is not None
        assert self._condition_min is not None and self._condition_max is not None
        target_array = np.asarray(
            [[target[key] for key in PERFORMANCE_KEYS]], dtype=np.float32
        )
        warnings: list[str] = []
        for index, key in enumerate(PERFORMANCE_KEYS):
            value = float(target_array[0, index])
            lower = float(self._condition_min[index])
            upper = float(self._condition_max[index])
            if value < lower or value > upper:
                warnings.append(
                    f"target {key}={value:g} is outside FM-CFG training range "
                    f"[{lower:g}, {upper:g}]"
                )
        normalized_target = (target_array - self._condition_min) / (
            self._condition_max - self._condition_min
        )
        torch = import_torch()
        device = next(self._model.parameters()).device
        generator = torch.Generator(device=device)
        if random_seed is None:
            generator.seed()
        else:
            generator.manual_seed(int(random_seed))
        generated = (
            self._model.sample_tensor(
                normalized_target,
                n_samples=batch_size,
                guidance_scale=guidance_scale,
                steps=sampling_steps,
                progress_callback=progress_callback,
                generator=generator,
            )[0]
            .detach()
            .cpu()
            .numpy()
        )
        raw = generated * (self._geometry_max - self._geometry_min) + self._geometry_min
        raw = np.clip(raw, self._space.lower_array(), self._space.upper_array())
        actual_guidance = (
            float(self._model.guidance_scale)
            if guidance_scale is None
            else float(guidance_scale)
        )
        actual_steps = (
            int(self._model.sampling_steps)
            if sampling_steps is None
            else int(sampling_steps)
        )
        candidates: list[dict[str, Any]] = []
        for candidate_id, values in enumerate(raw, start=1):
            params = [float(value) for value in values]
            design_id = f"{design_id_prefix}_{candidate_id:04d}"
            candidates.append(
                {
                    "candidate_id": candidate_id,
                    "design_id": design_id,
                    "params_66d": params,
                    "params_by_name": params_by_name(params, self._space),
                    "design_row": design_table_row(
                        design_id,
                        params,
                        target=target,
                        space=self._space,
                    ),
                }
            )
        return {
            "target": target,
            "feature_names": list(self._space.names),
            "generation_settings": {
                "batch_size": int(batch_size),
                "sampling_steps": actual_steps,
                "guidance_scale": actual_guidance,
                "random_seed": random_seed,
            },
            "warnings": warnings,
            "candidates": candidates,
        }


def generate_params_from_performance(
    *,
    mass_flow: float,
    expansion_ratio: float,
    efficiency: float,
    settings: TurbineDesignSettings | None = None,
    env_file: str | Path | None = None,
    batch_size: int | _UnsetType = _UNSET,
    sampling_steps: int | None | _UnsetType = _UNSET,
    guidance_scale: float | None | _UnsetType = _UNSET,
    random_seed: int | None | _UnsetType = _UNSET,
    design_id_prefix: str = "FM_CFG",
    designer: Any | None = None,
    device: str | None | _UnsetType = _UNSET,
    model_dir: str | Path | _UnsetType = _UNSET,
    progress_callback: Callable[..., None] | None = None,
) -> dict[str, Any]:
    """Generate a batch of named 66D turbine candidates from target performance."""

    resolved = load_design_settings(
        settings,
        env_file=env_file,
        batch_size=batch_size,
        sampling_steps=sampling_steps,
        guidance_scale=guidance_scale,
        random_seed=random_seed,
        device=device,
        model_dir=model_dir,
    )
    active_designer = designer or GenerativeDesigner(
        model_dir=resolved.model_dir,
        device=resolved.device,
    )
    return active_designer.generate(
        mass_flow=mass_flow,
        expansion_ratio=expansion_ratio,
        efficiency=efficiency,
        batch_size=resolved.batch_size,
        sampling_steps=resolved.sampling_steps,
        guidance_scale=resolved.guidance_scale,
        random_seed=resolved.random_seed,
        design_id_prefix=design_id_prefix,
        progress_callback=progress_callback,
    )


__all__ = ["GenerativeDesigner", "generate_params_from_performance"]
