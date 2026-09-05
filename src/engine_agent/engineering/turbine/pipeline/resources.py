"""Resolve the immutable WP100 files consumed by the local pipeline."""

from __future__ import annotations

from dataclasses import dataclass
from importlib import resources
import json
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from engine_agent.engineering.turbine.config import PipelineSettings

_CFDPOST_TEMPLATE_NAME = "WP100_turb_110_exp.cst"


@dataclass(frozen=True)
class ResourceBundle:
    repository_root: Path
    profile_id: str
    design_parameter_contract: Path
    baseline_package: Path
    mesh_template: Path
    mesh_template_id: str
    cfx_template: Path
    cfx_template_id: str
    cfdpost_template: Path


def repository_root() -> Path:
    resource = resources.files("engine_agent.engineering.turbine").joinpath("resources")
    if not isinstance(resource, Path):
        raise RuntimeError("EngineAgent turbine resources require a filesystem install")
    return resource.resolve()


def load_resource_bundle(
    profile_path: str | Path | None = None,
    *,
    settings: PipelineSettings | None = None,
) -> ResourceBundle:
    root = repository_root()
    profile = (
        Path(profile_path).expanduser().resolve()
        if profile_path is not None
        else root / "configs" / "pipeline.wp100.v1.json"
    )
    if not profile.is_file():
        raise FileNotFoundError(f"pipeline resource profile is missing: {profile}")
    payload = json.loads(profile.read_text(encoding="utf-8-sig"))
    if not isinstance(payload, dict):
        raise ValueError("pipeline resource profile root must be an object")
    if payload.get("schema_version") != "wp100_pipeline_resource_profile_v1":
        raise ValueError("unsupported pipeline resource profile")

    def relative(field: str) -> PurePosixPath:
        raw = payload.get(field)
        if not isinstance(raw, str) or not raw:
            raise ValueError(f"pipeline resource path must be nonempty text: {field}")
        path = PurePosixPath(raw)
        if path.is_absolute() or ".." in path.parts:
            raise ValueError(
                f"pipeline resource path must be repository-relative: {field}"
            )
        return path

    def resolve(field: str, *, directory: bool = False) -> Path:
        path = root.joinpath(*relative(field).parts).resolve()
        if not path.is_relative_to(root):
            raise ValueError(f"pipeline resource path escapes repository: {field}")
        if directory and not path.is_dir():
            raise FileNotFoundError(f"pipeline resource directory is missing: {path}")
        if not directory and (not path.is_file() or path.stat().st_size == 0):
            raise FileNotFoundError(
                f"pipeline resource file is missing or empty: {path}"
            )
        return path

    def configured_directory(
        setting_name: str,
        profile_field: str,
    ) -> Path:
        configured_path = (
            getattr(settings, setting_name) if settings is not None else None
        )
        if configured_path is None:
            return resolve(profile_field, directory=True)
        path = Path(configured_path).expanduser().resolve()
        if not path.is_dir():
            raise FileNotFoundError(
                f"configured turbine resource directory is missing: {path}"
            )
        return path

    profile_id = payload.get("profile_id")
    if not isinstance(profile_id, str) or not profile_id:
        raise ValueError("pipeline resource profile_id must be nonempty text")
    baseline_package = configured_directory(
        "geometry_template_dir", "baseline_package"
    )
    mesh_template = configured_directory("mesh_template_dir", "mesh_template")
    cfx_template = configured_directory("cfd_template_dir", "cfx_template")
    if settings is not None and settings.cfd_template_dir is not None:
        cfdpost_template = cfx_template / _CFDPOST_TEMPLATE_NAME
        if (
            not cfdpost_template.is_file()
            or cfdpost_template.stat().st_size == 0
        ):
            raise FileNotFoundError(
                "configured turbine CFD-Post template is missing or empty: "
                f"{cfdpost_template}"
            )
    else:
        cfdpost_template = resolve("cfdpost_template")
    return ResourceBundle(
        repository_root=root,
        profile_id=profile_id,
        design_parameter_contract=resolve("design_parameter_contract"),
        baseline_package=baseline_package,
        mesh_template=mesh_template,
        mesh_template_id=relative("mesh_template").name,
        cfx_template=cfx_template,
        cfx_template_id=relative("cfx_template").name,
        cfdpost_template=cfdpost_template,
    )
