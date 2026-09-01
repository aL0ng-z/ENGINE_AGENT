"""Side-effect-free readiness checks for public compressor capabilities."""

from __future__ import annotations

from pathlib import Path
import shutil
from typing import Any

from engine_agent.platform.settings import Settings


_MODEL_ASSETS = (
    "fm_cfg.pth",
    "best_model_in_validation.pth",
    "model_input_parameter_ranges.csv",
)
_GEOMETRY_ASSETS = (
    "blade3d_cen.exe",
    "design_para2d_span.json",
    "design3d_input.json",
    "WP100_comp.geomTurbo",
)
_STRUCTURAL_ASSETS = (
    "Blade_DTrans.exe",
    "Blade_mesh.exe",
    "Solve_3D20.exe",
    "Bladename.dat",
    "MeshPar.dat",
    "strBC.dat",
    "strmat.dat",
    "TBc.dat",
    "Tmat.dat",
    "libiomp5md.dll",
    "WP100_comp.geomTurbo",
)
_CFX_SEED_ASSETS = (
    "WP100_Comp_170W.trb",
    "WP100_Comp_base.def",
    "initial.res",
    "centrifugal_template.ccl",
    "whole_flowpath_multispan.cse",
)
CFD_EXECUTABLE_CONFIGURATION = (
    ("ENGINE_AGENT_NUMECA_EXE", "numeca_executable"),
    ("ENGINE_AGENT_CFX_PRE_EXE", "cfx_pre_executable"),
    ("ENGINE_AGENT_CFX_SOLVE_EXE", "cfx_solve_executable"),
    ("ENGINE_AGENT_CFX_POST_EXE", "cfx_post_executable"),
    ("ENGINE_AGENT_CFX_STOP_EXE", "cfx_stop_executable"),
)


def _has_assets(directory: Path, names: tuple[str, ...]) -> bool:
    return directory.is_dir() and all((directory / name).is_file() for name in names)


def _executable_ready(value: str | None) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    raw = value.strip()
    candidate = Path(raw).expanduser()
    if candidate.is_absolute() or any(separator in raw for separator in ("/", "\\")):
        return candidate.is_file()
    return shutil.which(raw) is not None


def missing_cfd_configuration(settings: Settings) -> list[str]:
    """Return canonical keys without exposing configured local paths."""

    return [
        variable
        for variable, _attribute in CFD_EXECUTABLE_CONFIGURATION
        if not _executable_ready(settings.environment_value(variable))
    ]


def capability_status(settings: Settings, *, llm_initialized: bool) -> dict[str, Any]:
    """Describe public readiness without probing licenses or launching software."""

    model_ready = _has_assets(settings.model_dir, _MODEL_ASSETS)
    geometry_ready = _has_assets(settings.geometry_asset_dir, _GEOMETRY_ASSETS)
    structural_ready = _has_assets(settings.structural_asset_dir, _STRUCTURAL_ASSETS)
    seed_ready = _has_assets(settings.cfx_seed_dir, _CFX_SEED_ASSETS)
    cfd_missing = missing_cfd_configuration(settings)
    if not geometry_ready:
        cfd_missing.append("ENGINE_AGENT_GEOMETRY_ASSET_DIR")
    if not seed_ready:
        cfd_missing.append("ENGINE_AGENT_CFX_SEED_DIR")

    characteristic_missing = list(cfd_missing)

    def item(ready: bool, missing: list[str] | tuple[str, ...] = ()) -> dict[str, Any]:
        return {
            "ready": bool(ready),
            "missing_configuration": list(dict.fromkeys(missing)),
        }

    llm_missing = []
    if not settings.openai_api_key:
        llm_missing.append("OPENAI_API_KEY")
    if not settings.openai_model_name:
        llm_missing.append("OPENAI_MODEL_NAME")
    return {
        "llm": item(llm_initialized, llm_missing if not llm_initialized else []),
        "design": item(model_ready, [] if model_ready else ["ENGINE_AGENT_MODEL_DIR"]),
        "quick_visualization": item(True),
        "geometry": item(
            geometry_ready,
            [] if geometry_ready else ["ENGINE_AGENT_GEOMETRY_ASSET_DIR"],
        ),
        "cfd": item(not cfd_missing, cfd_missing),
        "structural": item(
            geometry_ready and structural_ready,
            [
                *([] if geometry_ready else ["ENGINE_AGENT_GEOMETRY_ASSET_DIR"]),
                *([] if structural_ready else ["ENGINE_AGENT_STRUCTURAL_ASSET_DIR"]),
            ],
        ),
        "characteristic": item(not characteristic_missing, characteristic_missing),
    }


__all__ = [
    "CFD_EXECUTABLE_CONFIGURATION",
    "capability_status",
    "missing_cfd_configuration",
]
