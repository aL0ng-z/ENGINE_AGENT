"""涡轮组件的运行时、装配结果类型与 settings/运行目录路径助手。"""

from __future__ import annotations

from dataclasses import dataclass, field
from threading import RLock
from pathlib import Path
from typing import Any, Callable, Mapping

from engine_agent.engineering.turbine.config import (
    PipelineSettings,
    TurbineDesignSettings,
    TurbineOptimizationSettings,
)
from engine_agent.platform.paths import RuntimePaths
from engine_agent.platform.settings import Settings
from engine_agent.tooling.contracts import ComponentModule, ToolSpec
from engine_agent.engineering.turbine.application.ports import TurbineEngineeringIO


@dataclass(frozen=True, slots=True)
class TurbineRuntime:
    settings: Settings
    runtime_paths: RuntimePaths
    assets_root: Path
    monitor_launcher: Callable[..., Any]
    viewer_launcher: Callable[..., Any]
    engineering_io: TurbineEngineeringIO
    run_controls: dict = field(default_factory=dict, compare=False)
    control_lock: Any = field(default_factory=RLock, compare=False)

    @property
    def model_dir(self) -> Path:
        return self.assets_root / "models"


@dataclass(frozen=True, slots=True)
class BuiltTurbineComponent:
    module: ComponentModule
    runtime: TurbineRuntime
    tool_specs: tuple[ToolSpec, ...]
    operations: Mapping[str, Callable[..., Any]]


def _path(value: str | None, fallback: str) -> Path:
    return Path(value or fallback).expanduser().resolve()


def _pipeline_settings(
    runtime: TurbineRuntime,
    bundle_parent: Path,
    *,
    maximum_iterations: int | None = None,
    solver_partitions: int | None = None,
) -> PipelineSettings:
    settings = runtime.settings
    maximum_iterations = settings.cfx_max_iterations if maximum_iterations is None else maximum_iterations
    solver_partitions = settings.cfx_solve_partitions if solver_partitions is None else solver_partitions
    return PipelineSettings(
        _environment=settings.environment,
        runs_root=bundle_parent,
        autogrid_executable=_path(
            settings.numeca_executable,
            r"D:\NUMECA_SOFTWARE\fine171\bin64\iggx86_64.exe",
        ),
        cfx_pre_executable=_path(
            settings.cfx_pre_executable,
            r"C:\Program Files\ANSYS Inc\v212\CFX\bin\cfx5pre.exe",
        ),
        cfx_solver_executable=_path(
            settings.cfx_solve_executable,
            r"C:\Program Files\ANSYS Inc\v212\CFX\bin\cfx5solve.exe",
        ),
        cfx_stop_executable=_path(
            settings.cfx_stop_executable,
            r"C:\Program Files\ANSYS Inc\v212\CFX\bin\cfx5stop.exe",
        ),
        cfdpost_executable=_path(
            settings.cfx_post_executable,
            r"C:\Program Files\ANSYS Inc\v212\CFX\bin\cfx5post.exe",
        ),
        cfx_mondata_executable=_path(
            settings.cfx_mondata_executable,
            r"C:\Program Files\ANSYS Inc\v212\CFX\bin\cfx5mondata.exe",
        ),
        geometry_template_dir=runtime.assets_root / "geometry",
        mesh_template_dir=runtime.assets_root / "mesh",
        cfd_template_dir=runtime.assets_root / "cfx",
        mesh_worker_count=1,
        cfx_pre_worker_count=1,
        solver_worker_count=1,
        postprocess_worker_count=1,
        solver_partitions=solver_partitions,
        minimum_iterations=min(settings.cfx_min_iterations, maximum_iterations),
        maximum_iterations=maximum_iterations,
        mesh_timeout_seconds=3600.0,
        cfx_pre_timeout_seconds=1800.0,
        solver_timeout_seconds=settings.cfx_solve_timeout_seconds,
        postprocess_timeout_seconds=3600.0,
    )


def _design_settings(
    runtime: TurbineRuntime,
    *,
    seed: int,
    candidate_count: int = 10,
    batch_size: int = 200,
    sampling_steps: int = 200,
) -> TurbineDesignSettings:
    return TurbineDesignSettings(
        _read_env=False,
        model_dir=runtime.model_dir,
        device=runtime.settings.environment_value("ENGINE_AGENT_TURBINE_DEVICE", "gpu"),
        batch_size=max(batch_size, candidate_count),
        sampling_steps=sampling_steps,
        ranking_top_k=candidate_count,
        random_seed=seed,
    )


def _optimization_settings(
    runtime: TurbineRuntime,
    *,
    seed: int,
    algorithm: str,
    population_size: int,
    generations: int,
    relative_error_tolerance: float | None = None,
) -> TurbineOptimizationSettings:
    overrides: dict[str, Any] = {}
    if relative_error_tolerance is not None:
        overrides.update(
            mass_flow_tolerance=relative_error_tolerance,
            expansion_ratio_tolerance=relative_error_tolerance,
        )
    return TurbineOptimizationSettings(
        _read_env=False,
        model_dir=runtime.model_dir,
        device=runtime.settings.environment_value("ENGINE_AGENT_TURBINE_DEVICE", "gpu"),
        algorithm=algorithm,
        population_size=population_size,
        generations=generations,
        seed=seed,
        **overrides,
    )


def _run_root(runtime: TurbineRuntime, run_id: str) -> Path:
    result_root = runtime.runtime_paths.run_dir(run_id, "result")
    for result_name in (
        "turbine_simulation",
        "turbine_characteristic_line",
        "turbine_geometry",
    ):
        published = result_root / result_name
        if published.is_dir():
            return published
    return runtime.runtime_paths.run_dir(run_id, "work", "bundle")
