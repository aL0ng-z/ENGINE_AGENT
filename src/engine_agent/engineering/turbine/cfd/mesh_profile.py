"""Build one task-local mesh profile from a selected template package."""

from __future__ import annotations

import copy
from dataclasses import dataclass
import json
from pathlib import Path, PurePosixPath, PureWindowsPath
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class _FrozenStrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


def _validate_relative_path(value: str) -> str:
    posix = PurePosixPath(value)
    if (
        not value
        or "\\" in value
        or posix.is_absolute()
        or PureWindowsPath(value).is_absolute()
        or ".." in posix.parts
    ):
        raise ValueError("mesh template paths must be relative POSIX paths")
    return value


class MeshTemplateFileV2(_FrozenStrictModel):
    relative_path: str

    _validate_path = field_validator("relative_path")(_validate_relative_path)


class MeshTemplatePackageV2(_FrozenStrictModel):
    package_id: str = Field(min_length=1, pattern=r"^[A-Za-z0-9_.-]+$")
    trb: MeshTemplateFileV2
    reference_igg: MeshTemplateFileV2
    reference_geomturbo: MeshTemplateFileV2

    @model_validator(mode="after")
    def _validate_files(self):
        paths = (
            self.trb.relative_path,
            self.reference_igg.relative_path,
            self.reference_geomturbo.relative_path,
        )
        if len(set(paths)) != len(paths):
            raise ValueError("mesh template file paths must be unique")
        expected_suffixes = (".trb", ".igg", ".geomturbo")
        for path, suffix in zip(paths, expected_suffixes, strict=True):
            if PurePosixPath(path).suffix.lower() != suffix:
                raise ValueError(f"mesh template file must use {suffix}: {path}")
        return self


class MeshExecutionV1(_FrozenStrictModel):
    executable_env: str = Field(min_length=1, pattern=r"^[A-Z][A-Z0-9_]*$")
    timeout_seconds: float = Field(gt=0.0)


class MeshRowExpectationV1(_FrozenStrictModel):
    name: str = Field(min_length=1, pattern=r"^[a-z0-9_.-]+$")
    expected_point_count: int | None = Field(default=None, gt=0)


class MeshBoundaryRequirementV1(_FrozenStrictModel):
    requirement_id: str = Field(min_length=1, pattern=r"^[a-z0-9_.-]+$")
    all_of: tuple[str, ...] = ()
    any_of: tuple[str, ...] = ()

    @field_validator("all_of", "any_of")
    @classmethod
    def _validate_tokens(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if any(
            token != token.lower()
            or re.fullmatch(r"[a-z0-9_.()\-]+", token) is None
            for token in value
        ):
            raise ValueError(
                "mesh boundary tokens must be lowercase identifier fragments"
            )
        if len(set(value)) != len(value):
            raise ValueError("mesh boundary tokens must be unique")
        return value

    @model_validator(mode="after")
    def _validate_requirement(self):
        if not self.all_of and not self.any_of:
            raise ValueError("mesh boundary requirement must define all_of or any_of")
        return self


class MeshValidationV1(_FrozenStrictModel):
    require_mesh_valid: bool = True
    max_negative_cells: int = Field(default=0, ge=0)
    expected_total_points: int | None = Field(default=None, gt=0)
    expected_rows: tuple[MeshRowExpectationV1, ...] = Field(min_length=1)
    boundary_requirements: tuple[MeshBoundaryRequirementV1, ...] = ()

    @model_validator(mode="after")
    def _validate_unique_ids(self):
        row_names = [row.name for row in self.expected_rows]
        if len(row_names) != len(set(row_names)):
            raise ValueError("mesh expected row names must be unique")
        requirement_ids = [
            requirement.requirement_id for requirement in self.boundary_requirements
        ]
        if len(requirement_ids) != len(set(requirement_ids)):
            raise ValueError("mesh boundary requirement IDs must be unique")
        return self


class MeshProfileV2(_FrozenStrictModel):
    schema_version: Literal["mesh_profile_v2"] = "mesh_profile_v2"
    profile_id: str = Field(min_length=1, pattern=r"^[A-Za-z0-9_.-]+$")
    template_package: MeshTemplatePackageV2
    execution: MeshExecutionV1
    validation: MeshValidationV1


MeshTemplateFileV1 = MeshTemplateFileV2
MeshTemplatePackageV1 = MeshTemplatePackageV2
MeshProfileV1 = MeshProfileV2


@dataclass(frozen=True)
class ResolvedMeshTemplatePackage:
    root: Path
    trb_path: Path
    reference_igg_path: Path
    reference_geomturbo_path: Path


def build_mesh_profile(
    template_root: str | Path,
    *,
    package_id: str | None = None,
) -> MeshProfileV2:
    """Inspect one template directory and build its task-local profile."""

    root = Path(template_root).expanduser().resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"mesh template package does not exist: {root}")
    trb_files = sorted(
        path for path in root.iterdir() if path.is_file() and path.suffix.lower() == ".trb"
    )
    if len(trb_files) != 1:
        raise ValueError(
            "mesh template package must contain exactly one TRB file; "
            f"found {len(trb_files)} in {root}"
        )
    trb = trb_files[0]
    reference_igg = _find_companion(root, trb.stem, ".igg")
    reference_geomturbo = _find_companion(root, trb.stem, ".geomturbo")
    resolved_package_id = root.name if package_id is None else str(package_id).strip()
    if re.fullmatch(r"[A-Za-z0-9_.-]+", resolved_package_id) is None:
        raise ValueError(
            f"mesh template package ID is invalid: {resolved_package_id}"
        )
    return MeshProfileV2(
        profile_id=f"wp100_{resolved_package_id.lower()}",
        template_package=MeshTemplatePackageV2(
            package_id=resolved_package_id,
            trb=MeshTemplateFileV2(
                relative_path=trb.name,
            ),
            reference_igg=MeshTemplateFileV2(
                relative_path=reference_igg.name,
            ),
            reference_geomturbo=MeshTemplateFileV2(
                relative_path=reference_geomturbo.name,
            ),
        ),
        execution=MeshExecutionV1(
            executable_env="NUMECA_IGG_EXE",
            timeout_seconds=3600.0,
        ),
        validation=MeshValidationV1(
            require_mesh_valid=True,
            max_negative_cells=0,
            expected_total_points=None,
            expected_rows=(
                MeshRowExpectationV1(name="stator"),
                MeshRowExpectationV1(name="rotor"),
            ),
            boundary_requirements=(
                MeshBoundaryRequirementV1(
                    requirement_id="inlet",
                    all_of=("inlet",),
                ),
                MeshBoundaryRequirementV1(
                    requirement_id="outlet",
                    all_of=("outlet",),
                ),
                MeshBoundaryRequirementV1(
                    requirement_id="blade",
                    all_of=("blade",),
                ),
                MeshBoundaryRequirementV1(
                    requirement_id="rotor_tip_gap",
                    all_of=("rotor",),
                    any_of=("shroudgap", "tipgap"),
                ),
            ),
        ),
    )


def load_mesh_profile(path: str | Path) -> MeshProfileV2:
    """Load a current profile or migrate one frozen v1 profile without digests."""

    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if payload.get("schema_version") == "mesh_profile_v1":
        payload = _migrate_v1_profile(payload)
    return MeshProfileV2.model_validate_json(json.dumps(payload))


def resolve_mesh_template_package(
    profile: MeshProfileV2,
    template_root: str | Path,
) -> ResolvedMeshTemplatePackage:
    """Resolve all declared files in one immutable mesh template package."""

    root = Path(template_root).expanduser().resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"mesh template package does not exist: {root}")
    package = profile.template_package
    files = (
        ("TRB template", package.trb, ".trb"),
        ("reference IGG", package.reference_igg, ".igg"),
        ("reference geomTurbo", package.reference_geomturbo, ".geomturbo"),
    )
    resolved: list[Path] = []
    for label, contract, suffix in files:
        path = (root / PurePosixPath(contract.relative_path)).resolve()
        if not path.is_relative_to(root):
            raise ValueError(f"{label} escapes the mesh template package: {path}")
        if not path.is_file():
            raise FileNotFoundError(f"{label} does not exist: {path}")
        if path.stat().st_size == 0:
            raise ValueError(f"{label} is empty: {path}")
        if path.suffix.lower() != suffix:
            raise ValueError(f"{label} must use {suffix}: {path}")
        resolved.append(path)
    return ResolvedMeshTemplatePackage(
        root=root,
        trb_path=resolved[0],
        reference_igg_path=resolved[1],
        reference_geomturbo_path=resolved[2],
    )


def _migrate_v1_profile(payload: dict[str, object]) -> dict[str, object]:
    migrated = copy.deepcopy(payload)
    migrated["schema_version"] = "mesh_profile_v2"
    package = migrated.get("template_package")
    if isinstance(package, dict):
        for key in ("trb", "reference_igg", "reference_geomturbo"):
            contract = package.get(key)
            if isinstance(contract, dict):
                contract.pop("sha256", None)
    return migrated


def _find_companion(root: Path, stem: str, suffix: str) -> Path:
    matches = [
        path
        for path in root.iterdir()
        if path.is_file()
        and path.stem.lower() == stem.lower()
        and path.suffix.lower() == suffix
    ]
    if len(matches) != 1:
        raise ValueError(
            f"mesh template package must contain exactly one {stem}{suffix} companion"
        )
    return matches[0]
