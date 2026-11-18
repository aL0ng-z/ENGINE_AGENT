"""Typed, side-effect-free environment configuration for EngineAgent."""

from __future__ import annotations

from dataclasses import dataclass, field
import math
import os
from pathlib import Path
from types import MappingProxyType
from typing import Mapping, MutableMapping, Sequence
import warnings


class SettingsError(ValueError):
    """Raised when an environment variable contains an invalid value."""


class LegacyEnvironmentVariableWarning(FutureWarning):
    """A legacy variable was used or was ignored in favour of its replacement."""


_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
_FALSE_VALUES = frozenset({"0", "false", "no", "off", ""})


def _non_empty(value: str | None) -> bool:
    return value is not None and bool(value.strip())


def resolve_environment_value(
    canonical_name: str,
    aliases: Sequence[str] = (),
    *,
    environ: Mapping[str, str] | None = None,
    default: str | None = None,
    warn_legacy: bool = True,
) -> str | None:
    """Return a canonical environment value, falling back to deprecated aliases.

    A non-empty canonical value always wins.  Legacy variables remain accepted
    during the 0.1.x compatibility period and emit a dedicated warning.  If a
    canonical and a legacy variable are both set, the legacy value is ignored.
    """

    source = os.environ if environ is None else environ
    canonical_value = source.get(canonical_name)
    configured_aliases = [name for name in aliases if _non_empty(source.get(name))]

    if _non_empty(canonical_value):
        if configured_aliases and warn_legacy:
            warnings.warn(
                f"Legacy environment variable(s) {', '.join(configured_aliases)} "
                f"are ignored because {canonical_name} is configured.",
                LegacyEnvironmentVariableWarning,
                stacklevel=2,
            )
        return canonical_value

    if configured_aliases:
        alias = configured_aliases[0]
        if warn_legacy:
            warnings.warn(
                f"{alias} is deprecated; configure {canonical_name} instead.",
                LegacyEnvironmentVariableWarning,
                stacklevel=2,
            )
        return source[alias]

    return default


def _read_int(
    name: str,
    default: int,
    *,
    environ: Mapping[str, str],
    minimum: int | None = None,
    maximum: int | None = None,
) -> int:
    raw_value = resolve_environment_value(name, environ=environ, default=str(default))
    try:
        value = int(raw_value)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise SettingsError(f"{name} must be an integer, got {raw_value!r}") from exc
    if minimum is not None and value < minimum:
        raise SettingsError(f"{name} must be at least {minimum}, got {value}")
    if maximum is not None and value > maximum:
        raise SettingsError(f"{name} must be at most {maximum}, got {value}")
    return value


def _read_float(
    name: str,
    default: float,
    *,
    environ: Mapping[str, str],
    minimum: float | None = None,
    maximum: float | None = None,
    finite: bool = False,
) -> float:
    raw_value = resolve_environment_value(name, environ=environ, default=str(default))
    try:
        value = float(raw_value)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise SettingsError(f"{name} must be a number, got {raw_value!r}") from exc
    if finite and not math.isfinite(value):
        raise SettingsError(f"{name} must be finite, got {raw_value!r}")
    if minimum is not None and value < minimum:
        raise SettingsError(f"{name} must be at least {minimum}, got {value}")
    if maximum is not None and value > maximum:
        raise SettingsError(f"{name} must be at most {maximum}, got {value}")
    return value


def _read_bool(name: str, default: bool, *, environ: Mapping[str, str]) -> bool:
    raw_value = resolve_environment_value(
        name,
        environ=environ,
        default="true" if default else "false",
    )
    normalized = str(raw_value).strip().lower()
    if normalized in _TRUE_VALUES:
        return True
    if normalized in _FALSE_VALUES:
        return False
    raise SettingsError(
        f"{name} must be one of true/false, yes/no, on/off, or 1/0; got {raw_value!r}"
    )


def _read_cfx_option(
    name: str,
    default: str,
    *,
    environ: Mapping[str, str],
) -> str:
    raw_value = resolve_environment_value(name, environ=environ, default=default)
    value = str(raw_value).strip()
    if (
        not value
        or len(value) > 128
        or any(not character.isprintable() for character in value)
        or any(character in "\r\n#=:<>{}" for character in value)
    ):
        raise SettingsError(f"{name} must be a safe, non-empty CFX Option value")
    return value


def discover_project_root(start: Path | None = None) -> Path:
    """Find a source checkout root, otherwise use the current working directory."""

    if start is None:
        package_candidate = Path(__file__).resolve().parents[3]
        if (package_candidate / "pyproject.toml").is_file():
            return package_candidate
        start = Path.cwd()

    current = Path(start).expanduser().resolve()
    if current.is_file():
        current = current.parent
    for candidate in (current, *current.parents):
        if (candidate / "pyproject.toml").is_file():
            return candidate
    return current


def _resolve_configured_path(raw_path: str, project_root: Path) -> Path:
    configured = Path(raw_path).expanduser()
    if not configured.is_absolute():
        configured = project_root / configured
    return configured.resolve()


@dataclass(frozen=True, slots=True)
class Settings:
    """Canonical process configuration.

    Loading settings does not create directories or mutate ``os.environ``.
    Call :meth:`export_canonical_environment` only when a compatibility module
    needs canonical values materialised in its process environment.
    """

    project_root: Path
    data_dir: Path
    asset_dir: Path
    overall_model_path: Path
    migration_dir: Path
    releases_dir: Path
    openai_api_key: str | None = field(repr=False)
    openai_base_url: str | None
    openai_model_name: str | None
    web_host: str
    web_port: int
    web_debug: bool
    viewer_host: str
    viewer_port: int
    viewer_debug: bool
    overall_design_candidate_count: int
    overall_design_top_k: int
    overall_design_batch_size: int
    overall_design_sampling_steps: int
    turbine_design_candidate_count: int
    turbine_design_batch_size: int
    turbine_design_sampling_steps: int
    fluent_solve_cores: int
    fluent_iterations: int
    design_top_k: int
    design_batch_size: int
    design_timesteps: int
    geometry_dry_run: bool
    cfd_dry_run: bool
    structural_dry_run: bool
    geometry_timeout_seconds: float
    matlab_runtime_dir: Path | None
    cfd_max_concurrency: int
    cfx_solve_partitions: int
    cfx_min_iterations: int
    cfx_max_iterations: int
    cfx_turbulence_model: str
    cfx_inlet_total_pressure_atm: float
    cfx_inlet_total_temperature_k: float
    cfx_outlet_pressure_atm: float
    compressor_rotation_speed_rpm: float
    cfd_monitor_refresh_interval_ms: int
    cfd_monitor_idle_ttl_seconds: int
    cfd_monitor_log_tail_chars: int
    cfx_convergence_rms_limit: float
    cfx_convergence_max_limit: float
    cfx_convergence_gate: bool
    demo_performance_projection: bool
    structural_max_concurrency: int
    context_window_tokens: int
    model_dir: Path
    geometry_asset_dir: Path
    cfx_seed_dir: Path
    structural_asset_dir: Path
    allow_legacy_paths: bool
    command_timeout_seconds: float
    cfx_solve_timeout_seconds: float
    fluent_solve_timeout_seconds: float
    fluent_probe_timeout_seconds: float
    cfx_stop_confirm_timeout_seconds: float
    cfx_pre_executable: str | None
    cfx_solve_executable: str | None
    cfx_post_executable: str | None
    cfx_stop_executable: str | None
    cfx_mondata_executable: str | None
    numeca_executable: str | None
    environment: Mapping[str, str] = field(repr=False)

    @classmethod
    def from_env(
        cls,
        environ: Mapping[str, str] | None = None,
        *,
        project_root: str | os.PathLike[str] | None = None,
        warn_legacy: bool = True,
    ) -> "Settings":
        source = dict(os.environ if environ is None else environ)
        # The 0.2 cutover is permanent for production configuration.  Keep the
        # low-level migration readers explicit; never expose an environment
        # switch that can silently re-enable root-level runtime fallback.
        source.pop("ENGINE_AGENT_ALLOW_LEGACY_PATHS", None)
        source.pop("ENGINE_AGENT_DISABLE_LEGACY_FALLBACK", None)
        root = (
            discover_project_root()
            if project_root is None
            else Path(project_root).expanduser().resolve()
        )

        def value(
            name: str,
            aliases: Sequence[str] = (),
            default: str | None = None,
        ) -> str | None:
            return resolve_environment_value(
                name,
                aliases,
                environ=source,
                default=default,
                warn_legacy=warn_legacy,
            )

        data_dir = _resolve_configured_path(
            value("ENGINE_AGENT_DATA_DIR", default="var/runtime") or "var/runtime",
            root,
        )
        asset_dir = _resolve_configured_path(
            value("ENGINE_AGENT_ASSET_DIR", default="var/assets") or "var/assets",
            root,
        )
        overall_model_raw = value("ENGINE_AGENT_OVERALL_MODEL_PATH")
        overall_model_path = (
            _resolve_configured_path(overall_model_raw, root)
            if overall_model_raw
            else (asset_dir / "performance" / "models" / "fm_cfg_local_5condition.pth").resolve()
        )
        compressor_asset_dir = asset_dir / "compressor"

        def component_asset_path(variable: str, child: str) -> Path:
            configured = value(variable)
            if configured:
                return _resolve_configured_path(configured, root)
            return (compressor_asset_dir / child).resolve()

        model_dir = component_asset_path("ENGINE_AGENT_MODEL_DIR", "models")
        geometry_asset_dir = component_asset_path("ENGINE_AGENT_GEOMETRY_ASSET_DIR", "geometry")
        cfx_seed_dir = component_asset_path("ENGINE_AGENT_CFX_SEED_DIR", "cfx")
        structural_asset_dir = component_asset_path(
            "ENGINE_AGENT_STRUCTURAL_ASSET_DIR", "structural"
        )
        matlab_runtime_raw = value("ENGINE_AGENT_MATLAB_RUNTIME_DIR")
        matlab_runtime_dir = (
            _resolve_configured_path(matlab_runtime_raw, root) if matlab_runtime_raw else None
        )
        return cls(
            project_root=root,
            data_dir=data_dir,
            asset_dir=asset_dir,
            overall_model_path=overall_model_path,
            migration_dir=(root / "var" / "migration").resolve(),
            releases_dir=(root / "var" / "releases").resolve(),
            openai_api_key=value("OPENAI_API_KEY", ("API_KEY",)),
            openai_base_url=value(
                "OPENAI_BASE_URL",
                ("OPENAI_API_BASE", "BASE_URL"),
            ),
            openai_model_name=value(
                "OPENAI_MODEL_NAME",
                ("MODEL_NAME", "LLM_MODEL"),
            ),
            web_host=value("ENGINE_AGENT_HOST", default="127.0.0.1") or "127.0.0.1",
            web_port=_read_int(
                "ENGINE_AGENT_PORT",
                5002,
                environ=source,
                minimum=1,
                maximum=65535,
            ),
            web_debug=_read_bool("ENGINE_AGENT_DEBUG", False, environ=source),
            viewer_host=value("ENGINE_AGENT_VIZ_HOST", default="127.0.0.1") or "127.0.0.1",
            viewer_port=_read_int(
                "ENGINE_AGENT_VIZ_PORT",
                9000,
                environ=source,
                minimum=1,
                maximum=65535,
            ),
            viewer_debug=_read_bool("ENGINE_AGENT_VIZ_DEBUG", False, environ=source),
            overall_design_candidate_count=_read_int(
                "ENGINE_AGENT_OVERALL_DESIGN_CANDIDATE_COUNT", 1, environ=source,
                minimum=1, maximum=100,
            ),
            overall_design_top_k=_read_int(
                "ENGINE_AGENT_OVERALL_DESIGN_TOP_K", 1, environ=source,
                minimum=1, maximum=20,
            ),
            overall_design_batch_size=_read_int(
                "ENGINE_AGENT_OVERALL_DESIGN_BATCH_SIZE", 50, environ=source,
                minimum=1, maximum=10000,
            ),
            overall_design_sampling_steps=_read_int(
                "ENGINE_AGENT_OVERALL_DESIGN_SAMPLING_STEPS", 100, environ=source,
                minimum=1, maximum=10000,
            ),
            turbine_design_candidate_count=_read_int(
                "ENGINE_AGENT_TURBINE_DESIGN_CANDIDATE_COUNT", 1, environ=source,
                minimum=1, maximum=100,
            ),
            turbine_design_batch_size=_read_int(
                "ENGINE_AGENT_TURBINE_DESIGN_BATCH_SIZE", 50, environ=source,
                minimum=1, maximum=10000,
            ),
            turbine_design_sampling_steps=_read_int(
                "ENGINE_AGENT_TURBINE_DESIGN_SAMPLING_STEPS", 100, environ=source,
                minimum=1, maximum=10000,
            ),
            fluent_solve_cores=_read_int(
                "ENGINE_AGENT_FLUENT_SOLVE_CORES", 24, environ=source,
                minimum=1, maximum=256,
            ),
            fluent_iterations=_read_int(
                "ENGINE_AGENT_FLUENT_ITERATIONS", 10, environ=source,
                minimum=1, maximum=10000,
            ),
            design_top_k=_read_int(
                "ENGINE_AGENT_DESIGN_TOP_K",
                1,
                environ=source,
                minimum=1,
                maximum=20,
            ),
            design_batch_size=_read_int(
                "ENGINE_AGENT_DESIGN_BATCH_SIZE",
                50,
                environ=source,
                minimum=10,
                maximum=500,
            ),
            design_timesteps=_read_int(
                "ENGINE_AGENT_DESIGN_TIMESTEPS",
                100,
                environ=source,
                minimum=10,
                maximum=500,
            ),
            geometry_dry_run=_read_bool("ENGINE_AGENT_GEOMETRY_DRY_RUN", False, environ=source),
            cfd_dry_run=_read_bool("ENGINE_AGENT_CFD_DRY_RUN", False, environ=source),
            structural_dry_run=_read_bool("ENGINE_AGENT_STRUCTURAL_DRY_RUN", False, environ=source),
            geometry_timeout_seconds=_read_float(
                "ENGINE_AGENT_GEOMETRY_TIMEOUT_SECONDS",
                3600.0,
                environ=source,
                minimum=0.001,
                finite=True,
            ),
            matlab_runtime_dir=matlab_runtime_dir,
            cfd_max_concurrency=_read_int(
                "ENGINE_AGENT_CFD_MAX_CONCURRENCY",
                2,
                environ=source,
                minimum=1,
                maximum=20,
            ),
            cfx_solve_partitions=_read_int(
                "ENGINE_AGENT_CFX_SOLVE_PARTITIONS",
                20,
                environ=source,
                minimum=1,
                maximum=256,
            ),
            cfx_min_iterations=_read_int(
                "ENGINE_AGENT_CFX_MIN_ITERATIONS",
                30,
                environ=source,
                minimum=1,
                maximum=1_000_000,
            ),
            cfx_max_iterations=_read_int(
                "ENGINE_AGENT_CFX_MAX_ITERATIONS",
                30,
                environ=source,
                minimum=1,
                maximum=1_000_000,
            ),
            cfx_turbulence_model=_read_cfx_option(
                "ENGINE_AGENT_CFX_TURBULENCE_MODEL",
                "k epsilon",
                environ=source,
            ),
            cfx_inlet_total_pressure_atm=_read_float(
                "ENGINE_AGENT_CFX_INLET_TOTAL_PRESSURE_ATM",
                0.39382363,
                environ=source,
                minimum=0.0,
                finite=True,
            ),
            cfx_inlet_total_temperature_k=_read_float(
                "ENGINE_AGENT_CFX_INLET_TOTAL_TEMPERATURE_K",
                251.78288707,
                environ=source,
                minimum=0.0,
                finite=True,
            ),
            cfx_outlet_pressure_atm=_read_float(
                "ENGINE_AGENT_CFX_OUTLET_PRESSURE_ATM",
                1.8010919,
                environ=source,
                minimum=0.0,
                finite=True,
            ),
            compressor_rotation_speed_rpm=_read_float(
                "ENGINE_AGENT_COMPRESSOR_ROTATION_SPEED_RPM",
                61000.0,
                environ=source,
                minimum=0.0,
                finite=True,
            ),
            cfd_monitor_refresh_interval_ms=_read_int(
                "ENGINE_AGENT_CFD_MONITOR_REFRESH_INTERVAL_MS",
                2000,
                environ=source,
                minimum=250,
                maximum=60000,
            ),
            cfd_monitor_idle_ttl_seconds=_read_int(
                "ENGINE_AGENT_CFD_MONITOR_IDLE_TTL_SECONDS",
                1800,
                environ=source,
                minimum=1,
                maximum=86400,
            ),
            cfd_monitor_log_tail_chars=_read_int(
                "ENGINE_AGENT_CFD_MONITOR_LOG_TAIL_CHARS",
                120000,
                environ=source,
                minimum=0,
                maximum=2_000_000,
            ),
            cfx_convergence_rms_limit=_read_float(
                "ENGINE_AGENT_CFX_CONVERGENCE_RMS_LIMIT",
                1.0e-2,
                environ=source,
                minimum=1.0e-300,
                finite=True,
            ),
            cfx_convergence_max_limit=_read_float(
                "ENGINE_AGENT_CFX_CONVERGENCE_MAX_LIMIT",
                1.0,
                environ=source,
                minimum=1.0e-300,
                finite=True,
            ),
            cfx_convergence_gate=_read_bool(
                "ENGINE_AGENT_CFX_CONVERGENCE_GATE",
                False,
                environ=source,
            ),
            demo_performance_projection=_read_bool(
                "ENGINE_AGENT_DEMO_PERFORMANCE_PROJECTION",
                False,
                environ=source,
            ),
            structural_max_concurrency=_read_int(
                "ENGINE_AGENT_STRUCTURAL_MAX_CONCURRENCY",
                2,
                environ=source,
                minimum=1,
                maximum=20,
            ),
            context_window_tokens=_read_int(
                "ENGINE_AGENT_CONTEXT_WINDOW_TOKENS",
                200_000,
                environ=source,
                minimum=1_000,
                maximum=10_000_000,
            ),
            model_dir=model_dir,
            geometry_asset_dir=geometry_asset_dir,
            cfx_seed_dir=cfx_seed_dir,
            structural_asset_dir=structural_asset_dir,
            allow_legacy_paths=False,
            command_timeout_seconds=_read_float(
                "ENGINE_AGENT_COMMAND_TIMEOUT_SECONDS",
                300.0,
                environ=source,
                minimum=0.001,
            ),
            # CFX 求解合法运行时间以小时计，必须独立于短命令的全局超时；0 表示不限时。
            cfx_solve_timeout_seconds=_read_float(
                "ENGINE_AGENT_CFX_SOLVE_TIMEOUT_SECONDS",
                14400.0,
                environ=source,
                minimum=0.0,
            ),
            cfx_stop_confirm_timeout_seconds=_read_float(
                "ENGINE_AGENT_CFX_STOP_CONFIRM_TIMEOUT_SECONDS",
                60.0,
                environ=source,
                minimum=1.0,
                finite=True,
            ),
            fluent_solve_timeout_seconds=_read_float(
                "ENGINE_AGENT_FLUENT_SOLVE_TIMEOUT_SECONDS",
                14400.0,
                environ=source,
                minimum=0.001,
                finite=True,
            ),
            fluent_probe_timeout_seconds=_read_float(
                "ENGINE_AGENT_FLUENT_PROBE_TIMEOUT_SECONDS",
                300.0,
                environ=source,
                minimum=0.001,
                finite=True,
            ),
            cfx_pre_executable=value(
                "ENGINE_AGENT_CFX_PRE_EXE",
                ("CFX_PRE_EXE",),
            ),
            cfx_solve_executable=value(
                "ENGINE_AGENT_CFX_SOLVE_EXE",
                ("CFX_SOLVER_EXE", "CFX_SOLVE_EXE"),
            ),
            cfx_post_executable=value(
                "ENGINE_AGENT_CFX_POST_EXE",
                ("CFX_POST_EXE",),
            ),
            cfx_stop_executable=value(
                "ENGINE_AGENT_CFX_STOP_EXE",
                ("CFX_STOP_EXE",),
            ),
            cfx_mondata_executable=value(
                "ENGINE_AGENT_CFX_MONDATA_EXE",
                ("CFX_MONDATA_EXE",),
            ),
            numeca_executable=value(
                "ENGINE_AGENT_NUMECA_EXE",
                ("NUMECA_EXE",),
            ),
            environment=MappingProxyType(source),
        )

    def environment_value(self, name: str, default: str | None = None) -> str | None:
        """Read one value from the immutable environment snapshot used to build this object."""

        value = self.environment.get(name)
        return value if value is not None else default

    def canonical_environment(self) -> dict[str, str]:
        """Return configured values using canonical variable names."""

        optional_values = {
            "OPENAI_API_KEY": self.openai_api_key,
            "OPENAI_BASE_URL": self.openai_base_url,
            "OPENAI_MODEL_NAME": self.openai_model_name,
            "ENGINE_AGENT_CFX_PRE_EXE": self.cfx_pre_executable,
            "ENGINE_AGENT_CFX_SOLVE_EXE": self.cfx_solve_executable,
            "ENGINE_AGENT_CFX_POST_EXE": self.cfx_post_executable,
            "ENGINE_AGENT_CFX_STOP_EXE": self.cfx_stop_executable,
            "ENGINE_AGENT_CFX_MONDATA_EXE": self.cfx_mondata_executable,
            "ENGINE_AGENT_NUMECA_EXE": self.numeca_executable,
            "ENGINE_AGENT_OVERALL_MODEL_PATH": str(self.overall_model_path),
            "ENGINE_AGENT_MATLAB_RUNTIME_DIR": (
                str(self.matlab_runtime_dir) if self.matlab_runtime_dir else None
            ),
        }
        configured = {name: value for name, value in optional_values.items() if value is not None}
        configured.update(
            {
                "ENGINE_AGENT_DATA_DIR": str(self.data_dir),
                "ENGINE_AGENT_ASSET_DIR": str(self.asset_dir),
                "ENGINE_AGENT_MODEL_DIR": str(self.model_dir),
                "ENGINE_AGENT_GEOMETRY_ASSET_DIR": str(self.geometry_asset_dir),
                "ENGINE_AGENT_CFX_SEED_DIR": str(self.cfx_seed_dir),
                "ENGINE_AGENT_STRUCTURAL_ASSET_DIR": str(self.structural_asset_dir),
                "ENGINE_AGENT_HOST": self.web_host,
                "ENGINE_AGENT_PORT": str(self.web_port),
                "ENGINE_AGENT_DEBUG": str(self.web_debug).lower(),
                "ENGINE_AGENT_VIZ_HOST": self.viewer_host,
                "ENGINE_AGENT_VIZ_PORT": str(self.viewer_port),
                "ENGINE_AGENT_VIZ_DEBUG": str(self.viewer_debug).lower(),
                "ENGINE_AGENT_OVERALL_DESIGN_CANDIDATE_COUNT": str(self.overall_design_candidate_count),
                "ENGINE_AGENT_OVERALL_DESIGN_TOP_K": str(self.overall_design_top_k),
                "ENGINE_AGENT_OVERALL_DESIGN_BATCH_SIZE": str(self.overall_design_batch_size),
                "ENGINE_AGENT_OVERALL_DESIGN_SAMPLING_STEPS": str(self.overall_design_sampling_steps),
                "ENGINE_AGENT_TURBINE_DESIGN_CANDIDATE_COUNT": str(self.turbine_design_candidate_count),
                "ENGINE_AGENT_TURBINE_DESIGN_BATCH_SIZE": str(self.turbine_design_batch_size),
                "ENGINE_AGENT_TURBINE_DESIGN_SAMPLING_STEPS": str(self.turbine_design_sampling_steps),
                "ENGINE_AGENT_FLUENT_SOLVE_CORES": str(self.fluent_solve_cores),
                "ENGINE_AGENT_FLUENT_ITERATIONS": str(self.fluent_iterations),
                "ENGINE_AGENT_DESIGN_TOP_K": str(self.design_top_k),
                "ENGINE_AGENT_DESIGN_BATCH_SIZE": str(self.design_batch_size),
                "ENGINE_AGENT_DESIGN_TIMESTEPS": str(self.design_timesteps),
                "ENGINE_AGENT_GEOMETRY_DRY_RUN": str(self.geometry_dry_run).lower(),
                "ENGINE_AGENT_CFD_DRY_RUN": str(self.cfd_dry_run).lower(),
                "ENGINE_AGENT_STRUCTURAL_DRY_RUN": str(self.structural_dry_run).lower(),
                "ENGINE_AGENT_GEOMETRY_TIMEOUT_SECONDS": str(self.geometry_timeout_seconds),
                "ENGINE_AGENT_CFD_MAX_CONCURRENCY": str(self.cfd_max_concurrency),
                "ENGINE_AGENT_CFX_SOLVE_PARTITIONS": str(self.cfx_solve_partitions),
                "ENGINE_AGENT_CFX_MIN_ITERATIONS": str(self.cfx_min_iterations),
                "ENGINE_AGENT_CFX_MAX_ITERATIONS": str(self.cfx_max_iterations),
                "ENGINE_AGENT_CFX_TURBULENCE_MODEL": self.cfx_turbulence_model,
                "ENGINE_AGENT_CFX_INLET_TOTAL_PRESSURE_ATM": str(self.cfx_inlet_total_pressure_atm),
                "ENGINE_AGENT_CFX_INLET_TOTAL_TEMPERATURE_K": str(
                    self.cfx_inlet_total_temperature_k
                ),
                "ENGINE_AGENT_CFX_OUTLET_PRESSURE_ATM": str(self.cfx_outlet_pressure_atm),
                "ENGINE_AGENT_COMPRESSOR_ROTATION_SPEED_RPM": str(
                    self.compressor_rotation_speed_rpm
                ),
                "ENGINE_AGENT_CFD_MONITOR_REFRESH_INTERVAL_MS": str(
                    self.cfd_monitor_refresh_interval_ms
                ),
                "ENGINE_AGENT_CFD_MONITOR_IDLE_TTL_SECONDS": str(self.cfd_monitor_idle_ttl_seconds),
                "ENGINE_AGENT_CFD_MONITOR_LOG_TAIL_CHARS": str(self.cfd_monitor_log_tail_chars),
                "ENGINE_AGENT_CFX_CONVERGENCE_RMS_LIMIT": str(self.cfx_convergence_rms_limit),
                "ENGINE_AGENT_CFX_CONVERGENCE_MAX_LIMIT": str(self.cfx_convergence_max_limit),
                "ENGINE_AGENT_CFX_CONVERGENCE_GATE": str(self.cfx_convergence_gate).lower(),
                "ENGINE_AGENT_DEMO_PERFORMANCE_PROJECTION": str(
                    self.demo_performance_projection
                ).lower(),
                "ENGINE_AGENT_STRUCTURAL_MAX_CONCURRENCY": str(self.structural_max_concurrency),
                "ENGINE_AGENT_CONTEXT_WINDOW_TOKENS": str(self.context_window_tokens),
                "ENGINE_AGENT_COMMAND_TIMEOUT_SECONDS": str(self.command_timeout_seconds),
                "ENGINE_AGENT_CFX_SOLVE_TIMEOUT_SECONDS": str(self.cfx_solve_timeout_seconds),
                "ENGINE_AGENT_FLUENT_SOLVE_TIMEOUT_SECONDS": str(self.fluent_solve_timeout_seconds),
                "ENGINE_AGENT_FLUENT_PROBE_TIMEOUT_SECONDS": str(self.fluent_probe_timeout_seconds),
                "ENGINE_AGENT_CFX_STOP_CONFIRM_TIMEOUT_SECONDS": str(
                    self.cfx_stop_confirm_timeout_seconds
                ),
            }
        )
        return configured

    def export_canonical_environment(
        self,
        environ: MutableMapping[str, str] | None = None,
        *,
        overwrite: bool = False,
    ) -> MutableMapping[str, str]:
        """Materialise canonical values for an explicitly selected process map."""

        target = os.environ if environ is None else environ
        for name, value in self.canonical_environment().items():
            if overwrite or not _non_empty(target.get(name)):
                target[name] = value
        return target


def load_settings(
    environ: Mapping[str, str] | None = None,
    *,
    project_root: str | os.PathLike[str] | None = None,
    warn_legacy: bool = True,
) -> Settings:
    """Load a fresh settings snapshot (intentionally not process-global cached)."""

    return Settings.from_env(
        environ,
        project_root=project_root,
        warn_legacy=warn_legacy,
    )


def load_project_settings(
    environ: Mapping[str, str] | None = None,
    *,
    project_root: str | os.PathLike[str] | None = None,
) -> Settings:
    """Load project settings, with process variables taking precedence over .env."""
    root = (
        discover_project_root()
        if project_root is None
        else Path(project_root).expanduser().resolve()
    )
    if environ is None:
        from dotenv import dotenv_values

        source = dict(os.environ)
        for name, value in dotenv_values(root / ".env").items():
            if name not in source and value is not None:
                source[name] = value
        environ = source
    return Settings.from_env(environ, project_root=root)


__all__ = [
    "LegacyEnvironmentVariableWarning",
    "Settings",
    "SettingsError",
    "discover_project_root",
    "load_project_settings",
    "load_settings",
    "resolve_environment_value",
]
