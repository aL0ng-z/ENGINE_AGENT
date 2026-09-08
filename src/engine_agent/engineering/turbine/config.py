"""Project-local runtime settings for data-driven design and the CFD pipeline."""

from __future__ import annotations

from pathlib import Path
from typing import Any, ClassVar, Mapping

from pydantic import BaseModel, ConfigDict, Field, field_validator

from engine_agent.engineering.turbine._project_config import project_root, read_project_env

SUPPORTED_OPTIMIZATION_ALGORITHMS = (
    "pso",
    "ga",
    "de",
    "cmaes",
    "es",
    "g3pcx",
    "nelder_mead",
    "pattern_search",
    "sres",
    "isres",
)

_TURBINE_ENV_PREFIX = "ENGINE_AGENT_TURBINE_"
_DESIGN_ENV_PREFIX = f"{_TURBINE_ENV_PREFIX}DESIGN_"
_OPTIMIZATION_ENV_PREFIX = f"{_TURBINE_ENV_PREFIX}OPTIMIZATION_"


class _UnsetType:
    __slots__ = ()


_UNSET = _UnsetType()


def default_design_model_dir() -> Path:
    """Return the project-local turbine model asset directory."""

    return project_root() / "var" / "assets" / "turbine" / "models"


class PipelineSettings(BaseModel):
    """Machine settings resolved as explicit values > root .env > defaults.

    Executable paths are normalized but deliberately not checked for existence here.
    A stage reports a missing executable only when that stage is actually invoked.
    """

    model_config = ConfigDict(extra="forbid", frozen=True)

    runs_root: Path = Field(default_factory=lambda: project_root() / "var" / "runs")
    autogrid_executable: Path | None = None
    cfx_pre_executable: Path | None = None
    cfx_solver_executable: Path | None = None
    cfx_stop_executable: Path | None = None
    cfdpost_executable: Path | None = None
    cfx_mondata_executable: Path | None = None
    geometry_template_dir: Path | None = None
    mesh_template_dir: Path | None = None
    cfd_template_dir: Path | None = None

    design_outlet_static_pressure_pa: float | None = Field(default=None, gt=0.0)
    design_rotation_speed_rpm: float | None = Field(default=None, gt=0.0)
    characteristic_speed_percents: tuple[float, ...] = (100.0,)
    characteristic_pressure_offsets_pa: tuple[float, ...] = (
        0.0,
        -1000.0,
        2000.0,
    )
    convergence_rms_max: float = Field(default=0.01, ge=0.0)
    mass_imbalance_rel_max: float = Field(default=0.005, ge=0.0)
    performance_stability_window: int = Field(default=50, ge=2)
    mass_flow_rel_trend_max: float = Field(default=0.005, ge=0.0)
    expansion_ratio_rel_trend_max: float = Field(default=0.002, ge=0.0)
    efficiency_abs_trend_max: float = Field(default=0.002, ge=0.0)
    target_mass_flow_tolerance: float = Field(default=0.005, ge=0.0)
    target_expansion_ratio_tolerance: float = Field(default=0.005, ge=0.0)

    mesh_worker_count: int = Field(default=1, ge=1, le=64)
    cfx_pre_worker_count: int = Field(default=1, ge=1, le=64)
    solver_worker_count: int = Field(default=1, ge=1, le=64)
    postprocess_worker_count: int = Field(default=1, ge=1, le=64)
    solver_partitions: int = Field(default=40, ge=1)
    minimum_iterations: int = Field(default=30, ge=1)
    maximum_iterations: int = Field(default=30, ge=1)
    save_convergence: bool = True

    mesh_timeout_seconds: float = Field(default=3600.0, gt=0.0)
    cfx_pre_timeout_seconds: float = Field(default=1800.0, gt=0.0)
    solver_timeout_seconds: float = Field(default=86400.0, gt=0.0)
    postprocess_timeout_seconds: float = Field(default=3600.0, gt=0.0)

    _PATH_FIELDS: ClassVar[tuple[str, ...]] = (
        "runs_root",
        "autogrid_executable",
        "cfx_pre_executable",
        "cfx_solver_executable",
        "cfx_stop_executable",
        "cfdpost_executable",
        "cfx_mondata_executable",
        "geometry_template_dir",
        "mesh_template_dir",
        "cfd_template_dir",
    )

    def __init__(
        self,
        _env_file: str | Path | None = None,
        _environment: Mapping[str, str] | None = None,
        **explicit: Any,
    ) -> None:
        env_path = (
            Path(_env_file).expanduser().resolve()
            if _env_file is not None
            else project_root() / ".env"
        )
        values = _settings_from_sources(
            env_path, tuple(type(self).model_fields), environment=_environment
        )
        values.update(explicit)
        super().__init__(**values)

    @classmethod
    def load(
        cls,
        env_file: str | Path | None = None,
        **overrides: Any,
    ) -> "PipelineSettings":
        """Load settings, optionally using a non-default dotenv file."""

        return cls(_env_file=env_file, **overrides)

    @field_validator(*_PATH_FIELDS, mode="before")
    @classmethod
    def _resolve_path(cls, value: object) -> Path | None:
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        candidate = Path(str(value)).expanduser()
        if not candidate.is_absolute():
            candidate = project_root() / candidate
        return candidate.resolve()

    @field_validator(
        "characteristic_speed_percents",
        "characteristic_pressure_offsets_pa",
        mode="before",
    )
    @classmethod
    def _parse_float_tuple(cls, value: object) -> object:
        if isinstance(value, str):
            items = [item.strip() for item in value.split(",")]
            if not items or any(not item for item in items):
                raise ValueError("operating-condition tuples must be comma-separated numbers")
            return tuple(float(item) for item in items)
        return value

    @field_validator(
        "design_outlet_static_pressure_pa",
        "design_rotation_speed_rpm",
        mode="before",
    )
    @classmethod
    def _blank_optional_number(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("characteristic_speed_percents")
    @classmethod
    def _positive_speeds(cls, value: tuple[float, ...]) -> tuple[float, ...]:
        if not value or any(item <= 0.0 for item in value):
            raise ValueError("characteristic_speed_percents must be positive")
        return value

    @field_validator("characteristic_pressure_offsets_pa")
    @classmethod
    def _nonempty_pressure_offsets(cls, value: tuple[float, ...]) -> tuple[float, ...]:
        if not value:
            raise ValueError("characteristic_pressure_offsets_pa must not be empty")
        return value


class TurbineDesignSettings(BaseModel):
    """Runtime settings for turbine performance prediction and FM-CFG generation."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    model_dir: Path = Field(default_factory=default_design_model_dir)
    device: str | None = "gpu"
    batch_size: int = Field(default=200, ge=1, le=10000)
    sampling_steps: int | None = Field(default=200, ge=1, le=10000)
    guidance_scale: float | None = Field(default=None, ge=0.0)
    ranking_top_k: int = Field(default=1, ge=1)
    mass_flow_tolerance: float = Field(default=0.005, ge=0.0)
    expansion_ratio_tolerance: float = Field(default=0.005, ge=0.0)
    penalty_weight: float = Field(default=0.01, ge=0.0)
    random_seed: int | None = Field(default=None, ge=0)

    def __init__(
        self,
        _env_file: str | Path | None = None,
        _read_env: bool = True,
        **explicit: Any,
    ) -> None:
        values: dict[str, Any] = {}
        if _read_env:
            env_path = (
                Path(_env_file).expanduser().resolve()
                if _env_file is not None
                else project_root() / ".env"
            )
            values.update(
                _settings_from_sources(
                    env_path,
                    tuple(type(self).model_fields),
                    prefix=_DESIGN_ENV_PREFIX,
                )
            )
        values.update(explicit)
        super().__init__(**values)

    @classmethod
    def load(
        cls,
        env_file: str | Path | None = None,
        **overrides: Any,
    ) -> "TurbineDesignSettings":
        """Load design settings using explicit values > root dotenv > defaults."""

        return cls(_env_file=env_file, **overrides)

    @field_validator("model_dir", mode="before")
    @classmethod
    def _resolve_model_dir(cls, value: object) -> Path:
        candidate = Path(str(value)).expanduser()
        if not candidate.is_absolute():
            candidate = project_root() / candidate
        return candidate.resolve()

    @field_validator("device", mode="before")
    @classmethod
    def _normalize_device(cls, value: object) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        return text or None

    @field_validator("sampling_steps", "guidance_scale", "random_seed", mode="before")
    @classmethod
    def _blank_optional_number(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value


# Kept as a source-level convenience while the formal public API uses the
# machine-qualified name.
DesignSettings = TurbineDesignSettings


def normalize_optimization_algorithm(value: str) -> str:
    """Normalize one of the supported pymoo single-objective algorithms."""

    if not isinstance(value, str):
        choices = ", ".join(SUPPORTED_OPTIMIZATION_ALGORITHMS)
        raise ValueError(f"optimization algorithm must be one of: {choices}")
    normalized = value.strip().lower().replace("-", "_").replace(" ", "_")
    normalized = {
        "cma_es": "cmaes",
        "neldermead": "nelder_mead",
        "patternsearch": "pattern_search",
    }.get(normalized, normalized)
    if normalized not in SUPPORTED_OPTIMIZATION_ALGORITHMS:
        choices = ", ".join(SUPPORTED_OPTIMIZATION_ALGORITHMS)
        raise ValueError(f"optimization algorithm must be one of: {choices}")
    return normalized


class TurbineOptimizationSettings(BaseModel):
    """Runtime settings for 66D ViT surrogate optimization."""

    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)

    algorithm: str = "pso"
    population_size: int = Field(default=80, ge=4)
    generations: int = Field(default=100, ge=1)
    mass_flow_tolerance: float = Field(default=0.005, ge=0.0)
    expansion_ratio_tolerance: float = Field(default=0.005, ge=0.0)
    constraint_mode: str = "soft"
    penalty_weight: float = Field(default=0.01, ge=0.0)
    seed: int | None = Field(default=None, ge=0)
    device: str | None = "gpu"
    model_dir: Path = Field(default_factory=default_design_model_dir)

    def __init__(
        self,
        _env_file: str | Path | None = None,
        _read_env: bool = True,
        **explicit: Any,
    ) -> None:
        values: dict[str, Any] = {}
        if _read_env:
            env_path = (
                Path(_env_file).expanduser().resolve()
                if _env_file is not None
                else project_root() / ".env"
            )
            shared_fields = (
                "mass_flow_tolerance",
                "expansion_ratio_tolerance",
                "penalty_weight",
            )
            values.update(
                _settings_from_sources(
                    env_path,
                    shared_fields,
                    prefix=_DESIGN_ENV_PREFIX,
                )
            )
            values.update(
                _settings_from_sources(
                    env_path,
                    tuple(type(self).model_fields),
                    prefix=_OPTIMIZATION_ENV_PREFIX,
                )
            )
        values.update(explicit)
        super().__init__(**values)

    @classmethod
    def load(
        cls,
        env_file: str | Path | None = None,
        **overrides: Any,
    ) -> "TurbineOptimizationSettings":
        return cls(_env_file=env_file, **overrides)

    @field_validator("algorithm", mode="before")
    @classmethod
    def _normalize_algorithm(cls, value: object) -> str:
        return normalize_optimization_algorithm(value)  # type: ignore[arg-type]

    @field_validator("constraint_mode", mode="before")
    @classmethod
    def _normalize_constraint_mode(cls, value: object) -> str:
        normalized = str(value).strip().lower()
        if normalized not in {"soft", "hard"}:
            raise ValueError("constraint_mode must be 'soft' or 'hard'")
        return normalized

    @field_validator("model_dir", mode="before")
    @classmethod
    def _resolve_model_dir(cls, value: object) -> Path:
        candidate = Path(str(value)).expanduser()
        if not candidate.is_absolute():
            candidate = project_root() / candidate
        return candidate.resolve()

    @field_validator("device", mode="before")
    @classmethod
    def _normalize_device(cls, value: object) -> str | None:
        if value is None:
            return None
        text = str(value).strip()
        return text or None

    @field_validator("seed", mode="before")
    @classmethod
    def _blank_optional_number(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value


OptimizationSettings = TurbineOptimizationSettings


def load_design_settings(
    settings: TurbineDesignSettings | None = None,
    *,
    env_file: str | Path | None = None,
    model_dir: Path | str | _UnsetType = _UNSET,
    device: str | None | _UnsetType = _UNSET,
    batch_size: int | _UnsetType = _UNSET,
    sampling_steps: int | None | _UnsetType = _UNSET,
    guidance_scale: float | None | _UnsetType = _UNSET,
    ranking_top_k: int | _UnsetType = _UNSET,
    mass_flow_tolerance: float | _UnsetType = _UNSET,
    expansion_ratio_tolerance: float | _UnsetType = _UNSET,
    penalty_weight: float | _UnsetType = _UNSET,
    random_seed: int | None | _UnsetType = _UNSET,
) -> TurbineDesignSettings:
    """Resolve a design settings object with optional per-call overrides."""

    resolved = settings if settings is not None else TurbineDesignSettings.load(env_file)
    overrides = {
        "model_dir": model_dir,
        "device": device,
        "batch_size": batch_size,
        "sampling_steps": sampling_steps,
        "guidance_scale": guidance_scale,
        "ranking_top_k": ranking_top_k,
        "mass_flow_tolerance": mass_flow_tolerance,
        "expansion_ratio_tolerance": expansion_ratio_tolerance,
        "penalty_weight": penalty_weight,
        "random_seed": random_seed,
    }
    selected = {key: value for key, value in overrides.items() if value is not _UNSET}
    if not selected:
        return resolved
    return TurbineDesignSettings(
        _read_env=False,
        **{**resolved.model_dump(), **selected},
    )


def load_optimization_settings(
    settings: TurbineOptimizationSettings | None = None,
    *,
    env_file: str | Path | None = None,
    algorithm: str | _UnsetType = _UNSET,
    population_size: int | _UnsetType = _UNSET,
    generations: int | _UnsetType = _UNSET,
    mass_flow_tolerance: float | _UnsetType = _UNSET,
    expansion_ratio_tolerance: float | _UnsetType = _UNSET,
    constraint_mode: str | _UnsetType = _UNSET,
    penalty_weight: float | _UnsetType = _UNSET,
    seed: int | None | _UnsetType = _UNSET,
    device: str | None | _UnsetType = _UNSET,
    model_dir: Path | str | _UnsetType = _UNSET,
) -> TurbineOptimizationSettings:
    """Resolve optimization settings with optional per-call overrides."""

    resolved = settings if settings is not None else TurbineOptimizationSettings.load(env_file)
    overrides = {
        "algorithm": algorithm,
        "population_size": population_size,
        "generations": generations,
        "mass_flow_tolerance": mass_flow_tolerance,
        "expansion_ratio_tolerance": expansion_ratio_tolerance,
        "constraint_mode": constraint_mode,
        "penalty_weight": penalty_weight,
        "seed": seed,
        "device": device,
        "model_dir": model_dir,
    }
    selected = {key: value for key, value in overrides.items() if value is not _UNSET}
    if not selected:
        return resolved
    return TurbineOptimizationSettings(
        _read_env=False,
        **{**resolved.model_dump(), **selected},
    )


def _settings_from_sources(
    env_file: Path,
    fields: tuple[str, ...],
    *,
    prefix: str = _TURBINE_ENV_PREFIX,
    environment: Mapping[str, str] | None = None,
) -> dict[str, str]:
    dotenv = _read_dotenv(env_file) if environment is None else environment
    values: dict[str, str] = {}
    for field in fields:
        key = f"{prefix}{field.upper()}"
        if key in dotenv:
            values[field] = dotenv[key]
    return values


def _read_dotenv(path: Path) -> dict[str, str]:
    return read_project_env(path)


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        return value[1:-1]
    return value
