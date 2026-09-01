"""Shared runtime adapter for generation, design-point and off-design models."""

from __future__ import annotations

import contextlib
import copy
import csv
import importlib
import importlib.abc
import importlib.util
import io
import json
import math
import os
import shutil
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Sequence

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F


PROJECT_ROOT = Path(__file__).resolve().parents[4]
ROOT_DIR = PROJECT_ROOT / "var" / "runs" / "performance"
ASSETS_DIR = PROJECT_ROOT / "var" / "assets" / "performance"
CHECKPOINT_PATH = ASSETS_DIR / "models" / "fm_cfg_local_5condition.pth"
PYD_DIR = ASSETS_DIR / "pyd"
PROPERTY_DATA_DIR = ASSETS_DIR / "property_data"
MAP_DIR = ASSETS_DIR / "maps"
TEMPLATE_DIR = ASSETS_DIR / "templates"
PACKAGED_WP100_MAP_DIR = Path(__file__).resolve().parent / "resources" / "maps"

CONDITION_NAMES = (
    "FlightInFlow_alt",
    "FlightInFlow_ma",
    "Burner_fhv",
    "Thrust",
    "Compressor_mfr_in",
)
CONDITION_BOUNDS = (
    (8000.0, 12000.0),
    (0.64, 0.96),
    (43080.0, 43080.0),
    (176.51290893554688, 557.0430908203125),
    (0.4739595651626587, 0.8857882022857666),
)
GENERATED_DESIGN_NAMES = (
    "Intake_mfr_cor_in",
    "Intake_tprc",
    "Compressor_pr",
    "Compressor_eff",
    "Compressor_bleed_ratio",
    "Burner_tt_ex",
    "Burner_eff",
    "Burner_tprc",
    "Turbine_eff",
    "Nozzle_tprc",
    "Shaft_eff",
)
DESIGN_NAMES = (
    "Intake_mfr_cor_in",
    "Intake_tprc",
    "Compressor_pr",
    "Compressor_eff",
    "Compressor_bleed_ratio",
    "Burner_tt_ex",
    "Burner_eff",
    "Burner_tprc",
    "Turbine_eff",
    "Nozzle_tprc",
    "Shaft_eff",
    "Shaft_offtake_ratio",
)
PERFORMANCE_NAMES = (
    "ExpanRatio_Turb",
    "Actual_Thrust",
    "SFC",
    "Thrust_Specific",
)

DESIGN_INPUT_NAMES = (
    "FlightInFlow_alt",
    "FlightInFlow_ma",
    "Intake_mfr_cor_in",
    "Intake_tprc",
    "Compressor_pr",
    "Compressor_eff",
    "Compressor_bleed_ratio",
    "Burner_tt_ex",
    "Burner_eff",
    "Burner_tprc",
    "Burner_fhv",
    "Turbine_eff",
    "Nozzle_tprc",
    "Shaft_eff",
    "Shaft_offtake_ratio",
)
DESIGN_INPUT_BOUNDS = (
    (0.0, 20000.0),
    (0.0, 2.0),
    (0.1, 100.0),
    (0.80, 1.00),
    (1.10, 20.0),
    (0.60, 0.95),
    (0.0, 0.20),
    (1000.0, 1800.0),
    (0.80, 1.00),
    (0.80, 1.00),
    (30000.0, 50000.0),
    (0.60, 0.95),
    (0.80, 1.00),
    (0.80, 1.00),
    (0.0, 20.0),
)

EXPECTED_PYDS = (
    "burner.cp311-win_amd64.pyd",
    "compressor.cp311-win_amd64.pyd",
    "convergentnozzle.cp311-win_amd64.pyd",
    "designsolve.cp311-win_amd64.pyd",
    "flightinflow.cp311-win_amd64.pyd",
    "GasProperty.cp311-win_amd64.pyd",
    "intake.cp311-win_amd64.pyd",
    "offdessolve.cp311-win_amd64.pyd",
    "shaft.cp311-win_amd64.pyd",
    "turbine1.cp311-win_amd64.pyd",
    "turbojet_descycle.cp311-win_amd64.pyd",
    "turbojet_offcycle.cp311-win_amd64.pyd",
    "TurboMap.cp311-win_amd64.pyd",
)

_DLL_DIRECTORY_HANDLE = None
_ENGINE_MODULES: dict[str, Any] | None = None
_ENGINE_EXTENSION_FINDER: "_EngineAssetExtensionFinder | None" = None


@dataclass(frozen=True, slots=True)
class OffDesignModelProfile:
    """Map selection and optional off-design component correction factors."""

    name: str
    compressor_map_name: str
    turbine_map_name: str
    map_root: Path
    compressor_cor_mfr: float | None = None
    compressor_cor_pr: float | None = None
    compressor_cor_eff: float | None = None
    turbine_cor_mfr: float | None = None
    turbine_cor_er: float | None = None
    turbine_cor_eff: float | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "compressor_map_name": self.compressor_map_name,
            "turbine_map_name": self.turbine_map_name,
            "compressor_corrections": {
                "cor_mfr": self.compressor_cor_mfr,
                "cor_pr": self.compressor_cor_pr,
                "cor_eff": self.compressor_cor_eff,
            },
            "turbine_corrections": {
                "cor_mfr": self.turbine_cor_mfr,
                "cor_er": self.turbine_cor_er,
                "cor_eff": self.turbine_cor_eff,
            },
        }


STANDARD_OFFDESIGN_PROFILE = OffDesignModelProfile(
    name="baseline_0d",
    compressor_map_name="CompMap2",
    turbine_map_name="TurbMap2",
    map_root=MAP_DIR,
)

WP100_WEAK_COUPLING_PROFILE = OffDesignModelProfile(
    name="weak_coupling_cfd_maps",
    compressor_map_name="CompMap_WP100",
    turbine_map_name="TurbMap_WP100",
    map_root=PACKAGED_WP100_MAP_DIR,
    compressor_cor_mfr=1.0,
    compressor_cor_pr=1.0,
    compressor_cor_eff=1.0,
    turbine_cor_mfr=1.0,
    turbine_cor_er=1.0,
    turbine_cor_eff=1.0,
)


class _EngineAssetExtensionFinder(importlib.abc.MetaPathFinder):
    """Resolve only the allowlisted engine extensions from the asset directory."""

    def __init__(self, modules: dict[str, Path]) -> None:
        self._modules = modules

    def find_spec(self, fullname: str, path=None, target=None):
        del path, target
        source = self._modules.get(fullname)
        if source is None:
            return None
        return importlib.util.spec_from_file_location(fullname, source)


def _install_engine_extension_finder() -> None:
    global _ENGINE_EXTENSION_FINDER
    if _ENGINE_EXTENSION_FINDER is not None:
        return
    modules = {
        filename.split(".", 1)[0]: (PYD_DIR / filename).resolve()
        for filename in EXPECTED_PYDS
    }
    finder = _EngineAssetExtensionFinder(modules)
    sys.meta_path.insert(0, finder)
    _ENGINE_EXTENSION_FINDER = finder


def validate_runtime_assets(
    *,
    generation: bool = False,
    engine: bool = False,
    generation_checkpoint_path: str | Path | None = None,
) -> None:
    """Fail early when required immutable runtime assets are missing."""

    missing: list[Path] = []
    checkpoint_path = (
        Path(generation_checkpoint_path).expanduser().resolve()
        if generation_checkpoint_path is not None
        else CHECKPOINT_PATH
    )
    if generation and not checkpoint_path.is_file():
        missing.append(checkpoint_path)
    if engine:
        if os.name != "nt" or sys.version_info[:2] != (3, 11):
            raise RuntimeError(
                "Engine binary extensions require Windows x64 with CPython 3.11; "
                f"current platform={sys.platform}, Python={sys.version.split()[0]}."
            )
        missing.extend(path for path in (PYD_DIR / name for name in EXPECTED_PYDS) if not path.is_file())
        missing.extend(
            path
            for path in (
                PROPERTY_DATA_DIR / "RP3_DT.data",
                PROPERTY_DATA_DIR / "RP3_GP.data",
                MAP_DIR / "CompressorMap" / "CompMap2" / "CompMap2.data",
                MAP_DIR / "TurbineMap" / "TurbMap2" / "TurbMap2.data",
                TEMPLATE_DIR / "turbojet_dessolve_cfg.json",
                TEMPLATE_DIR / "turbojet_descycle_cfg.json",
                TEMPLATE_DIR / "turbojet_offsolve_cfg.json",
                TEMPLATE_DIR / "turbojet_offcycle_cfg.json",
            )
            if not path.is_file()
        )
    if missing:
        formatted = "\n".join(f"- {path}" for path in missing)
        raise FileNotFoundError(f"Missing runtime assets:\n{formatted}")


def make_run_dir(run_dir: str | Path | None = None) -> Path:
    """Create an explicit run directory or a collision-free timestamped one."""

    if run_dir is not None:
        result = Path(run_dir).expanduser().resolve()
        result.mkdir(parents=True, exist_ok=True)
        return result
    output_root = ROOT_DIR / "outputs"
    output_root.mkdir(parents=True, exist_ok=True)
    stem = datetime.now().strftime("run_%Y%m%d_%H%M%S")
    result = output_root / stem
    suffix = 1
    while result.exists():
        result = output_root / f"{stem}_{suffix:02d}"
        suffix += 1
    result.mkdir(parents=True)
    return result.resolve()


def resolve_run_dir(run_dir: str | Path) -> Path:
    result = Path(run_dir).expanduser().resolve()
    if not result.is_dir():
        raise FileNotFoundError(f"Run directory not found: {result}")
    return result


def reset_outputs(run_dir: str | Path, relative_paths: Iterable[str | Path]) -> None:
    """Remove only explicitly named stage outputs contained by ``run_dir``."""

    base = Path(run_dir).resolve()
    for relative_path in relative_paths:
        target = (base / relative_path).resolve()
        if target == base or base not in target.parents:
            raise ValueError(f"Unsafe output reset target: {target}")
        if target.is_dir():
            shutil.rmtree(target)
        elif target.exists():
            target.unlink()


def json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(item) for item in value]
    if isinstance(value, np.ndarray):
        return json_safe(value.tolist())
    if isinstance(value, torch.Tensor):
        return json_safe(value.detach().cpu().tolist())
    if isinstance(value, np.generic):
        return json_safe(value.item())
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def write_json(path: str | Path, value: Any) -> Path:
    output = Path(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(output.name + ".tmp")
    temporary.write_text(
        json.dumps(json_safe(value), indent=2, ensure_ascii=False),
        encoding="utf-8",
    )
    temporary.replace(output)
    return output


def read_json(path: str | Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def write_csv_rows(
    path: str | Path,
    fieldnames: Sequence[str],
    rows: Iterable[dict[str, Any]],
) -> Path:
    output = Path(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(output.name + ".tmp")
    with temporary.open("w", newline="", encoding="utf-8-sig") as file:
        writer = csv.DictWriter(file, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow({name: row.get(name, "") for name in fieldnames})
    temporary.replace(output)
    return output


def read_csv_rows(path: str | Path) -> tuple[list[str], list[dict[str, str]]]:
    source = Path(path)
    if not source.is_file():
        raise FileNotFoundError(f"CSV file not found: {source}")
    with source.open("r", newline="", encoding="utf-8-sig") as file:
        reader = csv.DictReader(file)
        if reader.fieldnames is None:
            raise ValueError(f"CSV has no header: {source}")
        return list(reader.fieldnames), list(reader)


def require_columns(fieldnames: Sequence[str], required: Iterable[str], source: str | Path) -> None:
    missing = [name for name in required if name not in fieldnames]
    if missing:
        raise ValueError(f"{source} is missing required columns: {missing}")


def parse_float(value: Any, name: str) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be a number, got {value!r}.") from exc
    if not math.isfinite(result):
        raise ValueError(f"{name} must be finite, got {value!r}.")
    return result


def parse_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "y"}


def normalise_offdesign_case(case: Sequence[float]) -> tuple[float, float, float]:
    if len(case) != 3:
        raise ValueError("Each off-design case must contain (altitude_m, mach, shaft_speed_rpm).")
    altitude, mach, shaft_speed = (
        parse_float(case[0], "altitude_m"),
        parse_float(case[1], "mach"),
        parse_float(case[2], "shaft_speed_rpm"),
    )
    if altitude < 0:
        raise ValueError("altitude_m must be non-negative.")
    if mach < 0:
        raise ValueError("mach must be non-negative.")
    if shaft_speed <= 0:
        raise ValueError("shaft_speed_rpm must be positive.")
    return altitude, mach, shaft_speed


class SinusoidalTimeEmbedding(nn.Module):
    def __init__(self, dim: int):
        super().__init__()
        self.dim = dim
        self.mlp = nn.Sequential(
            nn.Linear(dim, dim * 4),
            nn.GELU(),
            nn.Linear(dim * 4, dim),
        )

    def forward(self, time: torch.Tensor) -> torch.Tensor:
        half = self.dim // 2
        frequencies = torch.exp(
            -math.log(10000) * torch.arange(half, device=time.device) / half
        )
        embedding = torch.cat(
            (
                torch.cos(time[:, None] * frequencies),
                torch.sin(time[:, None] * frequencies),
            ),
            dim=1,
        )
        if embedding.shape[1] < self.dim:
            embedding = F.pad(embedding, (0, 1))
        return self.mlp(embedding)


class FiLMResBlock(nn.Module):
    def __init__(self, dim: int, condition_dim: int, dropout: float):
        super().__init__()
        self.norm = nn.LayerNorm(dim)
        self.condition_projection = nn.Linear(condition_dim, dim * 2)
        self.net = nn.Sequential(
            nn.Linear(dim, dim * 4),
            nn.GELU(),
            nn.Dropout(dropout),
            nn.Linear(dim * 4, dim),
            nn.Dropout(dropout),
        )

    def forward(self, x: torch.Tensor, condition: torch.Tensor) -> torch.Tensor:
        scale, shift = self.condition_projection(condition).chunk(2, dim=1)
        return x + self.net(self.norm(x) * (1 + scale) + shift)


class ConditionalFlowMatching(nn.Module):
    def __init__(
        self,
        design_dim: int,
        condition_dim: int,
        hidden_dim: int = 512,
        n_blocks: int = 5,
        p_uncond: float = 0.1,
        guidance_scale: float = 1.5,
        sampling_steps: int = 200,
        dropout: float = 0.1,
    ):
        super().__init__()
        self.design_dim = design_dim
        self.condition_dim = condition_dim
        self.p_uncond = p_uncond
        self.guidance_scale = guidance_scale
        self.sampling_steps = sampling_steps
        time_dim = min(256, hidden_dim)
        self.time_embedding = SinusoidalTimeEmbedding(time_dim)
        self.condition_embedding = nn.Sequential(
            nn.Linear(condition_dim, time_dim),
            nn.GELU(),
            nn.Linear(time_dim, time_dim),
        )
        self.input_projection = nn.Linear(design_dim, hidden_dim)
        self.blocks = nn.ModuleList(
            FiLMResBlock(hidden_dim, time_dim, dropout) for _ in range(n_blocks)
        )
        self.output_projection = nn.Sequential(
            nn.LayerNorm(hidden_dim),
            nn.Linear(hidden_dim, design_dim),
        )

    def velocity(
        self,
        x: torch.Tensor,
        time: torch.Tensor,
        condition: torch.Tensor,
    ) -> torch.Tensor:
        hidden = self.input_projection(x)
        embedded_condition = self.time_embedding(time) + self.condition_embedding(condition)
        for block in self.blocks:
            hidden = block(hidden, embedded_condition)
        return self.output_projection(hidden)

    @torch.inference_mode()
    def sample_tensor(
        self,
        condition: torch.Tensor,
        n_samples: int = 1,
        guidance_scale: float | None = None,
        steps: int | None = None,
        generator: torch.Generator | None = None,
    ) -> torch.Tensor:
        guidance_scale = self.guidance_scale if guidance_scale is None else guidance_scale
        steps = self.sampling_steps if steps is None else steps
        if n_samples <= 0 or steps <= 0:
            raise ValueError("n_samples and steps must be positive.")
        device = next(self.parameters()).device
        condition = torch.as_tensor(condition, dtype=torch.float32, device=device)
        if condition.ndim == 1:
            condition = condition[None, :]
        if condition.ndim != 2 or condition.shape[1] != self.condition_dim:
            raise ValueError(f"condition must have shape (N, {self.condition_dim}).")
        n_conditions = len(condition)
        condition = condition.repeat_interleave(n_samples, dim=0)
        design = torch.randn(
            n_conditions * n_samples,
            self.design_dim,
            device=device,
            generator=generator,
        )
        dt = 1.0 / steps
        for step in range(steps):
            time = torch.full((len(design),), step * dt, device=device)
            conditional = self.velocity(design, time, condition)
            unconditional = self.velocity(design, time, torch.zeros_like(condition))
            design = design + (
                unconditional + guidance_scale * (conditional - unconditional)
            ) * dt
        return design.clamp(0, 1).reshape(n_conditions, n_samples, self.design_dim)


class DesignGenerator:
    """Load the FM-CFG checkpoint once and generate physical design candidates."""

    def __init__(
        self,
        device: str | None = None,
        checkpoint_path: str | Path | None = None,
    ):
        self.checkpoint_path = (
            Path(checkpoint_path).expanduser().resolve()
            if checkpoint_path is not None
            else CHECKPOINT_PATH
        )
        validate_runtime_assets(
            generation=True,
            generation_checkpoint_path=self.checkpoint_path,
        )
        self.device = torch.device(device or ("cuda" if torch.cuda.is_available() else "cpu"))
        payload = torch.load(
            self.checkpoint_path,
            map_location=self.device,
            weights_only=True,
        )
        required = {
            "state_dict",
            "model_config",
            "normalisation",
            "local_metadata",
            "training_summary",
        }
        missing = required - payload.keys()
        if missing:
            raise ValueError(f"Checkpoint is missing required fields: {sorted(missing)}")
        metadata = payload["local_metadata"]
        checkpoint_condition_names = tuple(metadata["condition_names"])[
            : len(CONDITION_NAMES)
        ]
        if checkpoint_condition_names != CONDITION_NAMES:
            raise ValueError("Checkpoint condition field order is incompatible.")
        checkpoint_generated_names = tuple(
            payload.get("generated_design_names")
            or metadata["generated_design_names"]
        )
        if checkpoint_generated_names != GENERATED_DESIGN_NAMES:
            raise ValueError("Checkpoint generated-design field order is incompatible.")
        if tuple(metadata["full_design_names"]) != DESIGN_NAMES:
            raise ValueError("Checkpoint full-design field order is incompatible.")
        stats = payload["normalisation"]
        expected_lengths = {
            "condition_lower": len(CONDITION_NAMES),
            "condition_upper": len(CONDITION_NAMES),
            "design_lower": len(GENERATED_DESIGN_NAMES),
            "design_upper": len(GENERATED_DESIGN_NAMES),
        }
        invalid_lengths = {
            name: len(stats.get(name, ()))
            for name, expected in expected_lengths.items()
            if len(stats.get(name, ())) != expected
        }
        if invalid_lengths:
            raise ValueError(
                "Checkpoint normalisation dimensions are incompatible: "
                f"{invalid_lengths}"
            )
        self.condition_lower = torch.tensor(stats["condition_lower"], dtype=torch.float32, device=self.device)
        self.condition_upper = torch.tensor(stats["condition_upper"], dtype=torch.float32, device=self.device)
        self.design_lower = torch.tensor(stats["design_lower"], dtype=torch.float32, device=self.device)
        self.design_upper = torch.tensor(stats["design_upper"], dtype=torch.float32, device=self.device)
        self.model = ConditionalFlowMatching(
            len(GENERATED_DESIGN_NAMES),
            len(CONDITION_NAMES),
            **payload["model_config"],
        ).to(self.device)
        self.model.load_state_dict(payload["state_dict"], strict=True)
        self.model.eval()

    def generate(
        self,
        target: Sequence[float],
        n_schemes: int = 200,
        seed: int = 42,
        guidance_scale: float | None = None,
        steps: int | None = 200,
    ) -> torch.Tensor:
        if len(target) != len(CONDITION_NAMES):
            raise ValueError(f"target must contain {len(CONDITION_NAMES)} values in order {CONDITION_NAMES}.")
        raw = torch.tensor([parse_float(value, name) for name, value in zip(CONDITION_NAMES, target)],
                           dtype=torch.float32, device=self.device)
        input_lower = torch.tensor(
            [bounds[0] for bounds in CONDITION_BOUNDS],
            dtype=torch.float32,
            device=self.device,
        )
        input_upper = torch.tensor(
            [bounds[1] for bounds in CONDITION_BOUNDS],
            dtype=torch.float32,
            device=self.device,
        )
        outside = (raw < input_lower) | (raw > input_upper)
        if outside.any():
            violations = [
                f"{CONDITION_NAMES[index]}={raw[index].item():g} not in "
                f"[{input_lower[index].item():g}, {input_upper[index].item():g}]"
                for index in torch.nonzero(outside).flatten().tolist()
            ]
            raise ValueError("Target is outside training bounds: " + "; ".join(violations))
        if n_schemes <= 0:
            raise ValueError("n_schemes must be positive.")
        condition = (raw - self.condition_lower) / (self.condition_upper - self.condition_lower)
        random_generator = torch.Generator(device=self.device).manual_seed(int(seed))
        generated = self.model.sample_tensor(
            condition,
            n_samples=int(n_schemes),
            guidance_scale=guidance_scale,
            steps=steps,
            generator=random_generator,
        )[0]
        physical = generated * (self.design_upper - self.design_lower) + self.design_lower
        generated_by_name = {
            name: physical[:, index]
            for index, name in enumerate(GENERATED_DESIGN_NAMES)
        }
        full_design = torch.empty(
            (len(physical), len(DESIGN_NAMES)),
            dtype=physical.dtype,
            device=physical.device,
        )
        for index, name in enumerate(DESIGN_NAMES):
            if name == "Shaft_offtake_ratio":
                full_design[:, index] = 0.0
            else:
                full_design[:, index] = generated_by_name[name]
        return full_design.cpu()


def _load_template(name: str) -> dict[str, Any]:
    return read_json(TEMPLATE_DIR / name)


def _prepare_engine_environment() -> dict[str, Any]:
    global _DLL_DIRECTORY_HANDLE, _ENGINE_MODULES
    if _ENGINE_MODULES is not None:
        return _ENGINE_MODULES
    validate_runtime_assets(engine=True)
    if hasattr(os, "add_dll_directory") and _DLL_DIRECTORY_HANDLE is None:
        _DLL_DIRECTORY_HANDLE = os.add_dll_directory(str(PYD_DIR))
    _install_engine_extension_finder()
    from scipy import integrate

    if not hasattr(integrate, "cumtrapz"):
        integrate.cumtrapz = integrate.cumulative_trapezoid
    modules = {
        "designsolve": importlib.import_module("designsolve"),
        "offdessolve": importlib.import_module("offdessolve"),
        "descycle": importlib.import_module("turbojet_descycle"),
        "offcycle": importlib.import_module("turbojet_offcycle"),
    }
    modules["designsolve"].import_descycle = lambda _: modules["descycle"].designcycle
    modules["offdessolve"].import_offcycle = lambda _: modules["offcycle"].offcycle
    _ENGINE_MODULES = modules
    return modules


def _validated_design_inputs(target: Sequence[float], design: Sequence[float]) -> dict[str, float]:
    if len(target) != len(CONDITION_NAMES):
        raise ValueError(
            f"target must contain {len(CONDITION_NAMES)} values in order {CONDITION_NAMES}."
        )
    if len(design) != len(DESIGN_NAMES):
        raise ValueError(f"design must contain twelve values in order {DESIGN_NAMES}.")
    named = dict(zip(CONDITION_NAMES, (parse_float(v, n) for n, v in zip(CONDITION_NAMES, target))))
    named.update(zip(DESIGN_NAMES, (parse_float(v, n) for n, v in zip(DESIGN_NAMES, design))))
    result: dict[str, float] = {}
    for name, bounds in zip(DESIGN_INPUT_NAMES, DESIGN_INPUT_BOUNDS):
        value = named[name]
        lower, upper = bounds
        tolerance = 1e-7 * max(1.0, abs(lower), abs(upper))
        if value < lower - tolerance or value > upper + tolerance:
            raise ValueError(f"{name}={value} is outside [{lower}, {upper}].")
        result[name] = min(max(value, lower), upper)
    return result


def _apply_design_inputs(config: dict[str, Any], values: dict[str, float]) -> dict[str, Any]:
    updated = copy.deepcopy(config)
    updated["FlightInFlow"]["inflow_inputs"]["alt"] = values["FlightInFlow_alt"]
    updated["FlightInFlow"]["inflow_inputs"]["ma"] = values["FlightInFlow_ma"]
    updated["Intake"]["perf_configs_des"]["mfr_cor_in"] = values["Intake_mfr_cor_in"]
    updated["Intake"]["perf_configs_des"]["tprc"] = values["Intake_tprc"]
    updated["Compressor"]["perf_configs_des"]["pr"] = values["Compressor_pr"]
    updated["Compressor"]["perf_configs_des"]["eff"] = values["Compressor_eff"]
    updated["Compressor"]["bleed_configs_des"]["bleed_configs"][0][2] = values["Compressor_bleed_ratio"]
    updated["Burner"]["perf_configs_des"]["tt_ex"] = values["Burner_tt_ex"]
    updated["Burner"]["perf_configs_des"]["eff"] = values["Burner_eff"]
    updated["Burner"]["perf_configs_des"]["tprc"] = values["Burner_tprc"]
    updated["Burner"]["perf_configs_des"]["fhv"] = values["Burner_fhv"]
    updated["Turbine"]["perf_configs_des"]["eff"] = values["Turbine_eff"]
    updated["ConvergentNozzle"]["perf_configs_des"]["tprc"] = values["Nozzle_tprc"]
    updated["Shaft"]["perf_configs"]["eff"] = values["Shaft_eff"]
    updated["Shaft"]["perf_configs"]["offtake_rel"] = values["Shaft_offtake_ratio"]
    return updated


def _apply_offdesign_corrections(
    config: dict[str, Any], profile: OffDesignModelProfile
) -> None:
    compressor = config["Compressor"]["perf_configs_off"]
    turbine = config["Turbine"]["perf_configs_off"]
    for key, value in (
        ("cor_mfr", profile.compressor_cor_mfr),
        ("cor_pr", profile.compressor_cor_pr),
        ("cor_eff", profile.compressor_cor_eff),
    ):
        if value is not None:
            compressor[key] = float(value)
    for key, value in (
        ("cor_mfr", profile.turbine_cor_mfr),
        ("cor_er", profile.turbine_cor_er),
        ("cor_eff", profile.turbine_cor_eff),
    ):
        if value is not None:
            turbine[key] = float(value)


def run_design_point(
    target: Sequence[float],
    design: Sequence[float],
    *,
    quiet: bool = True,
) -> tuple[Any, Any, bool]:
    """Run one design point and return ``(result, history, converged)``."""

    values = _validated_design_inputs(target, design)
    modules = _prepare_engine_environment()
    cycle_config = _apply_design_inputs(
        _load_template("turbojet_descycle_cfg.json"), values
    )
    solver_config = _load_template("turbojet_dessolve_cfg.json")
    with tempfile.TemporaryDirectory(prefix="turbojet_design_") as temporary_dir:
        temporary = Path(temporary_dir)
        cycle_path = write_json(temporary / "design_cycle.json", cycle_config)
        solver_config["descycle"]["module"] = str(PYD_DIR / "turbojet_descycle.cp311-win_amd64.pyd")
        solver_config["gas_property"]["data_path"] = str(PROPERTY_DATA_DIR)
        solver_config["component_config_path"] = str(cycle_path)
        solver_config["output"]["save_to_json"] = False
        solver_config["output"]["stream_history"] = False
        solver_config["output"]["output_dir"] = str(temporary)
        solver_path = write_json(temporary / "design_solver.json", solver_config)
        if quiet:
            with contextlib.redirect_stdout(io.StringIO()):
                result, history, converged = modules["designsolve"].designsolve(str(solver_path))
        else:
            result, history, converged = modules["designsolve"].designsolve(str(solver_path))
    return result, history, bool(converged)


def run_offdesign_point(
    design_result: dict[str, Any],
    case: Sequence[float],
    *,
    control_steps: int = 5,
    quiet: bool = True,
    profile: OffDesignModelProfile = STANDARD_OFFDESIGN_PROFILE,
) -> tuple[Any, Any, bool]:
    """Run one off-design condition from a converged design-point result."""

    if not isinstance(design_result, dict) or not {"ref_params", "ind_vars"} <= design_result.keys():
        raise ValueError("design_result must contain ref_params and ind_vars.")
    altitude, mach, shaft_speed = normalise_offdesign_case(case)
    if int(control_steps) != control_steps or control_steps < 0:
        raise ValueError("control_steps must be a non-negative integer.")
    modules = _prepare_engine_environment()
    cycle_config = _load_template("turbojet_offcycle_cfg.json")
    _apply_offdesign_corrections(cycle_config, profile)
    shaft_reference = design_result.get("ref_params", {}).get("Shaft", {}).get("rs_phy_des")
    if shaft_reference is not None:
        cycle_config["Shaft"]["perf_configs"]["rs_phy_des"] = float(shaft_reference)
    solver_config = _load_template("turbojet_offsolve_cfg.json")
    inflow = solver_config["target_control"]["inflow"]
    inflow["alt"] = altitude
    inflow["ma"] = mach
    solver_config["target_control"]["primary_control_variables"]["control_val1"]["target_value"] = shaft_speed
    solver_config["solver"]["control_steps"] = int(control_steps)
    solver_config["maps"]["map1"]["params"]["map_name"] = profile.compressor_map_name
    solver_config["maps"]["map2"]["params"]["map_name"] = profile.turbine_map_name
    required_maps = (
        profile.map_root
        / "CompressorMap"
        / profile.compressor_map_name
        / f"{profile.compressor_map_name}.data",
        profile.map_root
        / "TurbineMap"
        / profile.turbine_map_name
        / f"{profile.turbine_map_name}.data",
        profile.map_root
        / "CompressorMap"
        / profile.compressor_map_name
        / f"{profile.compressor_map_name}_betatable.csv",
        profile.map_root
        / "TurbineMap"
        / profile.turbine_map_name
        / f"{profile.turbine_map_name}_betatable.csv",
    )
    missing_maps = [path for path in required_maps if not path.is_file()]
    if missing_maps:
        formatted = "\n".join(f"- {path}" for path in missing_maps)
        raise FileNotFoundError(f"Missing off-design map files:\n{formatted}")
    for map_config in solver_config["maps"].values():
        map_config["params"]["file_path"] = str(profile.map_root)
    with tempfile.TemporaryDirectory(prefix="turbojet_offdesign_") as temporary_dir:
        temporary = Path(temporary_dir)
        cycle_path = write_json(temporary / "offdesign_cycle.json", cycle_config)
        design_path = write_json(temporary / "design_result.json", design_result)
        solver_config["offcycle"]["module"] = str(PYD_DIR / "turbojet_offcycle.cp311-win_amd64.pyd")
        solver_config["gas_property"]["data_path"] = str(PROPERTY_DATA_DIR)
        solver_config["component_config_path"] = str(cycle_path)
        solver_config["design_result_path"] = str(design_path)
        solver_config["output"]["save_to_json"] = False
        solver_config["output"]["stream_history"] = False
        solver_config["output"]["result_save_mode"] = "final_only"
        solver_config["output"]["output_dir"] = str(temporary)
        solver_path = write_json(temporary / "offdesign_solver.json", solver_config)
        if quiet:
            with contextlib.redirect_stdout(io.StringIO()):
                result, history, converged = modules["offdessolve"].offdessolve(str(solver_path))
        else:
            result, history, converged = modules["offdessolve"].offdessolve(str(solver_path))
    return result, history, bool(converged)


def extract_performance(result: Any) -> dict[str, float]:
    if not isinstance(result, dict):
        raise TypeError("Solver result must be a dictionary.")
    overall = result["overall_perf"]
    performance = {
        "ExpanRatio_Turb": float(result["component_perf"]["Turbine"]["er"]),
        "Actual_Thrust": float(overall["thrust"][0]),
        "SFC": float(overall["sfc"][0]),
        "Thrust_Specific": float(overall["thrust_specific"][0]),
    }
    if not all(math.isfinite(value) for value in performance.values()):
        raise ValueError("Solver performance contains NaN or Inf.")
    return performance


def extract_compressor_inlet_mass_flow(result: Any) -> float:
    """Return the actual compressor inlet mass flow from one raw 0D result."""

    if not isinstance(result, dict):
        raise TypeError("Solver result must be a dictionary.")
    try:
        value = float(result["port_and_bleed"]["port_ex_intake"]["mfr"])
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(
            "Solver result is missing compressor inlet actual mass flow."
        ) from exc
    if not math.isfinite(value) or value <= 0.0:
        raise ValueError(
            "Compressor inlet actual mass flow must be positive and finite."
        )
    return value


def result_error_total(result: Any) -> float | None:
    if not isinstance(result, dict):
        return None
    try:
        value = float(result["error_total"])
    except (KeyError, TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None
