"""Local file discovery for the turbine surrogate and FM-CFG checkpoints."""

from __future__ import annotations

from pathlib import Path

from engine_agent.engineering.turbine.config import default_design_model_dir


class MissingModelFilesError(FileNotFoundError):
    """Raised when the configured turbine model bundle is incomplete."""


REQUIRED_MODEL_FILES: dict[str, Path] = {
    "predictor_checkpoint": Path("best_model_in_validation.pth"),
    "generator_checkpoint": Path("fm_cfg.pth"),
    "reference_data": Path("design_parameters_results_delivery.csv"),
    "parameter_ranges": Path("model_input_parameter_ranges.csv"),
}


def resolve_model_dir(model_dir: str | Path | None = None) -> Path:
    return (
        (default_design_model_dir() if model_dir is None else Path(model_dir))
        .expanduser()
        .resolve()
    )


def validate_model_files(model_dir: str | Path | None = None) -> dict[str, Path]:
    root = resolve_model_dir(model_dir)
    paths = {name: root / relative for name, relative in REQUIRED_MODEL_FILES.items()}
    missing = [
        str(path)
        for path in paths.values()
        if not path.is_file() or path.stat().st_size == 0
    ]
    if missing:
        raise MissingModelFilesError(
            "missing required turbine design model files: " + "; ".join(missing)
        )
    return paths


__all__ = [
    "MissingModelFilesError",
    "REQUIRED_MODEL_FILES",
    "resolve_model_dir",
    "validate_model_files",
]
