"""Fixed-input engineering results that require no commercial software."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import numpy as np
import pytest

GOLDEN_PATH = Path(__file__).resolve().parents[1] / "golden" / "engineering_results.json"
pytestmark = pytest.mark.static


def _golden(section: str) -> dict[str, Any]:
    document = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
    assert document["contract"] == "engine-agent-0.1-pure-engineering-results"
    return document[section]


def _clean(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _clean(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(item) for item in value]
    if isinstance(value, np.ndarray):
        return _clean(value.tolist())
    if isinstance(value, np.generic):
        return _clean(value.item())
    if isinstance(value, float):
        rounded = round(value, 12)
        return 0.0 if rounded == 0 else rounded
    return value


def _canonical_sha256(value: Any) -> str:
    payload = json.dumps(
        _clean(value),
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _command_record(spec: Any) -> dict[str, Any]:
    return {
        "argv": list(spec.argv),
        "timeout_seconds": spec.timeout,
        "capture_output": spec.capture_output,
        "check": spec.check,
        "expected_outputs": [Path(path).as_posix() for path in spec.expected_outputs],
    }


def test_optimization_math_and_seeded_search_match_golden(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from engine_agent.engineering.compressor.optimization import objective as objective_module
    from engine_agent.engineering.compressor.optimization.ga import run_ga
    from engine_agent.engineering.compressor.optimization.pso import run_pso

    contract = _golden("optimization")
    inputs = contract["input"]
    unit_parameters = objective_module.params_to_unit(inputs["actual_parameters"])
    search = inputs["search"]
    target = np.asarray(search["target_unit"])
    initial = np.asarray(search["initial_unit"])

    def objective(parameters: np.ndarray) -> float:
        return float(np.square(parameters - target).sum())

    def run_search(function: Any, seed: int) -> dict[str, Any]:
        best, reward, evaluation_count, history = function(
            objective,
            initial,
            max_gen=search["generations"],
            pop_size=search["population_size"],
            verbose=False,
            seed=seed,
            evaluator=lambda parameters: {
                "synthetic_objective": objective(parameters)
            },
        )
        return {
            "best_objective": objective(best),
            "best_params_sha256": _canonical_sha256(best),
            "evaluation_count": evaluation_count,
            "history_best_params_sha256": [
                _canonical_sha256(item["best_params"]) for item in history
            ],
            "history_best_rewards": [item["best_reward"] for item in history],
            "returned_reward": reward,
        }

    actual = {
        "unit_parameters": unit_parameters,
        "round_trip": objective_module.params_to_actual(unit_parameters),
        "normalized_metrics": {
            metric: objective_module.normalize_metric(value, metric)
            for metric, value in inputs["performance"].items()
        },
        "reward": objective_module.calculate_reward(
            inputs["performance"],
            inputs["objectives"],
            inputs["constraints"],
        ),
        "search": {
            "ga": run_search(run_ga, search["ga_seed"]),
            "pso": run_search(run_pso, search["pso_seed"]),
        },
    }

    assert _clean(actual) == contract["expected"]


def test_parameter_sweep_values_and_full_22d_variants_match_golden() -> None:
    from engine_agent.agents.compressor.design import (
        BLADE_22D_PARAMS,
        BLADE_22D_PARAMS_ORDER,
        _build_sweep_variants,
        _generate_sweep_values,
        _parse_sweep_configuration,
    )

    contract = _golden("parameter_sweep")
    inputs = contract["input"]
    parsed = _parse_sweep_configuration(
        inputs["text"],
        inputs["parameter_min"],
        inputs["parameter_max"],
    )
    values = _generate_sweep_values(*parsed[:3], inputs["base_value"])
    baseline = {key: BLADE_22D_PARAMS[key]["default"] for key in BLADE_22D_PARAMS_ORDER}
    variants = _build_sweep_variants(baseline, inputs["parameter"], values)
    swept_index = BLADE_22D_PARAMS_ORDER.index(inputs["parameter"])
    actual = {
        "parsed": parsed,
        "values": values,
        "variant_count": len(variants),
        "variant_dimension": len(variants[0]),
        "swept_index": swept_index,
        "swept_column": [variant[swept_index] for variant in variants],
        "variants_sha256": _canonical_sha256(variants),
    }

    assert _clean(actual) == contract["expected"]


def test_geometry_smoothing_and_rotation_match_golden() -> None:
    from engine_agent.engineering.compressor.geometry.plot import rotate_blade, smooth_blade

    contract = _golden("geometry")
    inputs = contract["input"]
    smooth = smooth_blade(
        np.asarray(inputs["x"]),
        np.asarray(inputs["y"]),
        np.asarray(inputs["z"]),
        new_sections=inputs["new_sections"],
        new_points_per_section=inputs["new_points_per_section"],
    )
    rotation = inputs["rotation"]
    rotated = rotate_blade(
        np.asarray(rotation["x"]),
        np.asarray(rotation["y"]),
        np.asarray(rotation["z"]),
        rotation["angle_deg"],
        rotation["axis"],
    )
    actual = {
        "smooth": {"x": smooth[0], "y": smooth[1], "z": smooth[2]},
        "rotated": {"x": rotated[0], "y": rotated[1], "z": rotated[2]},
    }

    assert _clean(actual) == contract["expected"]


def test_cfd_commands_and_monitor_parser_match_golden(tmp_path: Path) -> None:
    from engine_agent.engineering.compressor.cfd.adapter import CfxCommandFactory
    from engine_agent.engineering.compressor.cfd.atomic_solve import parse_out_file_direct

    contract = _golden("cfd")
    inputs = contract["input"]
    factory = CfxCommandFactory(timeout_seconds=inputs["timeout_seconds"])
    commands = {
        "pre": factory.batch(
            "cfx5pre",
            "case.pre",
            expected_outputs=("case.def",),
        ),
        "solve": factory.solve(
            "cfx5solve",
            "case.def",
            partitions=8,
            extra_arguments=("-double",),
            expected_outputs=("case.res",),
        ),
        "post": factory.batch(
            "cfx5post",
            "export.cse",
            expected_outputs=("performance.tsv",),
        ),
        "stop": factory.stop("cfx5stop", "case.dir"),
    }
    output = tmp_path / "case.out"
    output.write_text("\n".join(inputs["out_lines"]), encoding="utf-8")
    actual = {
        "commands": {name: _command_record(spec) for name, spec in commands.items()},
        "monitor": parse_out_file_direct(output),
    }

    assert _clean(actual) == contract["expected"]


def test_structural_paths_and_result_parser_match_golden(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for name in ("BASE_URL", "MODEL_NAME", "API_KEY"):
        monkeypatch.delenv(name, raising=False)

    from engine_agent.engineering.compressor.component import build_compressor_runtime
    from engine_agent.engineering.compressor.structural import StructuralPaths
    from engine_agent.platform import RuntimePaths, Settings
    from engine_agent.tooling import ExecutionContext
    from engine_agent.viewer.structural import StructuralStrengthProcessor

    contract = _golden("structural")
    inputs = contract["input"]
    settings = Settings.from_env({}, project_root=tmp_path, warn_legacy=False)
    runtime = build_compressor_runtime(settings, RuntimePaths.from_settings(settings))
    object.__setattr__(runtime.paths, "geometry_dir", tmp_path)
    with runtime.bind(
        ExecutionContext(
            session_id="structural-golden",
            task_id="task_20260720_160000",
        )
    ):
        task_dir = Path(StructuralPaths.get_task_dir(inputs["task_timestamp"]))
        scheme_dir = Path(
            StructuralPaths.get_scheme_dir(
                inputs["task_timestamp"],
                inputs["scheme_index"],
            )
        )
    case_dir = tmp_path / "case"
    case_dir.mkdir()
    (case_dir / "blade_50.plt").write_text(
        "\n".join(inputs["plt_lines"]),
        encoding="utf-8",
    )
    processor = StructuralStrengthProcessor(str(case_dir))
    mesh = processor.meshes["blade_50.plt"]
    actual = {
        "paths": {
            "task_dir": task_dir.relative_to(tmp_path).as_posix(),
            "scheme_dir": scheme_dir.relative_to(tmp_path).as_posix(),
            "default_rotation_speed_rpm": StructuralPaths.DEFAULT_ROTATION_SPEED_RPM,
            "default_rotation_speed_rad_s": StructuralPaths.DEFAULT_ROTATION_SPEED,
        },
        "parsed_result": {
            "height_keys": processor.height_keys,
            "default_height": processor.default_height,
            "default_variable": processor.default_variable,
            "scalar_variables": processor.scalar_variables,
            "global_ranges": processor.global_ranges,
            "n_points": mesh.n_points,
            "n_cells": mesh.n_cells,
            "smises": mesh["Smises"],
        },
    }

    assert _clean(actual) == contract["expected"]


def test_characteristic_parsing_and_statistics_match_golden() -> None:
    from engine_agent.engineering.compressor.characteristic import (
        build_characteristic_statistics,
        format_pressure,
        nearest_initial_field,
        parse_performance_lines,
    )

    contract = _golden("characteristic")
    inputs = contract["input"]
    fields = {int(pressure): path for pressure, path in inputs["available_fields"].items()}
    statistics = build_characteristic_statistics(inputs["data"])
    actual = {
        "formatted_negative_pressure": format_pressure(-1200),
        "nearest_5500": nearest_initial_field(5500, fields),
        "parsed_performance": parse_performance_lines(
            inputs["performance_lines"],
            inputs["pressure"],
        ),
        "statistics": {
            "mass_flows": statistics.mass_flows,
            "pressure_ratios": statistics.pressure_ratios,
            "efficiencies": statistics.efficiencies,
            "choke_index": statistics.choke_index,
            "peak_efficiency_index": statistics.peak_efficiency_index,
            "near_stall_index": statistics.near_stall_index,
        },
    }

    assert _clean(actual) == contract["expected"]


def test_viewer_flow_result_matches_golden(tmp_path: Path) -> None:
    from engine_agent.viewer.flow import FlowFieldProcessor

    contract = _golden("viewer")
    inputs = contract["input"]
    for filename, lines in inputs["files"].items():
        (tmp_path / filename).write_text("\n".join(lines), encoding="utf-8")
    (tmp_path / "performance.txt").write_text(
        "\n".join(inputs["performance_lines"]),
        encoding="utf-8",
    )
    processor = FlowFieldProcessor(str(tmp_path))
    actual = {
        "height_keys": processor.height_keys,
        "default_height": processor.default_height,
        "default_variable": processor.default_variable,
        "scalar_variables": processor.scalar_variables,
        "performance_data": processor.performance_data,
        "global_ranges": processor.global_ranges,
        "meshes": {
            key: {
                "n_points": mesh.n_points,
                "n_cells": mesh.n_cells,
                "mach": mesh["Mach Number"],
                "pressure": mesh["Pressure [ Pa ]"],
            }
            for key, mesh in processor.meshes.items()
        },
    }

    assert _clean(actual) == contract["expected"]
