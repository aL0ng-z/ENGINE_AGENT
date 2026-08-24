"""Side-effect-free readiness checks for public compressor capabilities."""

from __future__ import annotations

from pathlib import Path
import shutil
from typing import Any

from engine_agent.platform.settings import Settings


_MODEL_ASSETS = (
    "best_model_in_testdataset.pth",
    "label_5200.npy",
    "parameter_geometry_5200.npy",
    "pre_guide_15200.pth",
    "prior_parameters_guide_15200.pth",
)
_GEOMETRY_ASSETS = ("Aerofoil_Con20190510.exe", "Rotor-BH13.TXT")
_STRUCTURAL_ASSETS = (
    "Blade_DTrans.exe",
    "Blade_mesh.exe",
    "Solve_3D20.exe",
    "Bladename.dat",
    "MeshPar.dat",
    "strBC.dat",
    "strmat.dat",
)
_CFX_SEED_ASSETS = (
    "0_4000.def",
    "1.cgns",
    "1.5.cgns",
    "1.5.geom",
    "1.5.igg",
    "1.5.geomTurbo",
    "1.5.trb",
    "1.5.bcs",
    "1.5.config",
    "1.5.qualityReport",
    "1.5.x_t",
    "1.5.info",
    "1.5_pre.txt",
    "liansuan1.ccl",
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
