"""Build one task-local CFX profile from a selected template package."""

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


def _relative_path(value: str) -> str:
    posix = PurePosixPath(value)
    if (
        not value
        or "\\" in value
        or posix.is_absolute()
        or PureWindowsPath(value).is_absolute()
        or ".." in posix.parts
    ):
        raise ValueError("CFX template paths must be relative POSIX paths")
    return value


class CFXTemplateFileV2(_FrozenStrictModel):
    relative_path: str

    _validate_path = field_validator("relative_path")(_relative_path)


class CFXConditionV1(_FrozenStrictModel):
    condition_id: str = Field(min_length=1, pattern=r"^[A-Za-z0-9-]+$")
    ccl: CFXTemplateFileV2


class CFXTemplatePackageV2(_FrozenStrictModel):
    package_id: str = Field(min_length=1, pattern=r"^[A-Za-z0-9_.-]+$")
    build_pre: CFXTemplateFileV2
    reopen_pre: CFXTemplateFileV2
    conditions: tuple[CFXConditionV1, ...] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_files(self):
        ids = [item.condition_id for item in self.conditions]
        if len(ids) != len(set(ids)):
            raise ValueError("CFX condition IDs must be unique")
        paths = [
            self.build_pre.relative_path,
            self.reopen_pre.relative_path,
            *(item.ccl.relative_path for item in self.conditions),
        ]
        if len(paths) != len(set(paths)):
            raise ValueError("CFX template file paths must be unique")
        if PurePosixPath(self.build_pre.relative_path).suffix.lower() != ".pre":
            raise ValueError("CFX build template must use .pre")
        if PurePosixPath(self.reopen_pre.relative_path).suffix.lower() != ".pre":
            raise ValueError("CFX reopen template must use .pre")
        if any(
            PurePosixPath(item.ccl.relative_path).suffix.lower() != ".ccl"
            for item in self.conditions
        ):
            raise ValueError("CFX condition templates must use .ccl")
        return self


class CFXMeshImportV1(_FrozenStrictModel):
    units: Literal["m", "mm"] = "mm"


class CFXExecutionV1(_FrozenStrictModel):
    executable_env: str = Field(min_length=1, pattern=r"^[A-Z][A-Z0-9_]*$")
    timeout_seconds: float = Field(gt=0.0)
    environment_overrides: dict[str, str] = Field(default_factory=dict)

    @field_validator("environment_overrides")
    @classmethod
    def _validate_environment(cls, value: dict[str, str]) -> dict[str, str]:
        if any(not key or "=" in key or "\x00" in key for key in value):
            raise ValueError("CFX environment override names are invalid")
        if any("\x00" in item for item in value.values()):
            raise ValueError("CFX environment override values are invalid")
        return value


class CFXValidationV1(_FrozenStrictModel):
    required_domains: tuple[str, ...] = Field(min_length=1)
    required_boundaries: tuple[str, ...] = Field(min_length=1)
    required_interfaces: tuple[str, ...] = Field(min_length=1)
    required_location_tokens: tuple[str, ...] = Field(min_length=1)
    required_physics_tokens: tuple[str, ...] = Field(min_length=1)

    @field_validator(
        "required_domains",
        "required_boundaries",
        "required_interfaces",
        "required_location_tokens",
        "required_physics_tokens",
    )
    @classmethod
    def _validate_unique(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if any(not item for item in value):
            raise ValueError("CFX validation tokens must be non-empty")
        if len(value) != len(set(value)):
            raise ValueError("CFX validation tokens must be unique")
        return value


class CFXProfileV2(_FrozenStrictModel):
    schema_version: Literal["cfx_profile_v2"] = "cfx_profile_v2"
    profile_id: str = Field(min_length=1, pattern=r"^[A-Za-z0-9_.-]+$")
    template_package: CFXTemplatePackageV2
    mesh_import: CFXMeshImportV1
    execution: CFXExecutionV1
    validation: CFXValidationV1


CFXTemplateFileV1 = CFXTemplateFileV2
CFXTemplatePackageV1 = CFXTemplatePackageV2
CFXProfileV1 = CFXProfileV2


@dataclass(frozen=True)
class ResolvedCFXTemplatePackage:
    root: Path
    build_pre_path: Path
    reopen_pre_path: Path
    condition_id: str
    ccl_path: Path


def build_cfx_profile(
    template_root: str | Path,
    *,
    package_id: str | None = None,
) -> CFXProfileV2:
    """Inspect one template directory and build its task-local profile."""

    root = Path(template_root).expanduser().resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"CFX template package does not exist: {root}")
    build_pre = _find_named_file(root, "cfx_build.pre")
    reopen_pre = _find_named_file(root, "cfx_reopen.pre")
    ccl_files = sorted(
        path for path in root.iterdir() if path.is_file() and path.suffix.lower() == ".ccl"
    )
    if len(ccl_files) != 1:
        raise ValueError(
            "CFX template package must contain exactly one design CCL file; "
            f"found {len(ccl_files)} in {root}"
        )
    ccl = ccl_files[0]
    resolved_package_id = root.name if package_id is None else str(package_id).strip()
    if re.fullmatch(r"[A-Za-z0-9_.-]+", resolved_package_id) is None:
        raise ValueError(
            f"CFX template package ID is invalid: {resolved_package_id}"
        )
    return CFXProfileV2(
        profile_id=f"wp100_{resolved_package_id.lower()}",
        template_package=CFXTemplatePackageV2(
            package_id=resolved_package_id,
            build_pre=CFXTemplateFileV2(
                relative_path=build_pre.name,
            ),
            reopen_pre=CFXTemplateFileV2(
                relative_path=reopen_pre.name,
            ),
            conditions=(
                CFXConditionV1(
                    condition_id="design",
                    ccl=CFXTemplateFileV2(
                        relative_path=ccl.name,
                    ),
                ),
            ),
        ),
        mesh_import=CFXMeshImportV1(units="mm"),
        execution=CFXExecutionV1(
            executable_env="CFX_PRE_EXE",
            timeout_seconds=1800.0,
            environment_overrides={"LC_ALL": "", "LANG": ""},
        ),
        validation=CFXValidationV1(
            required_domains=("rotor", "stator"),
            required_boundaries=(
                "inlet",
                "outlet",
                "r_blade",
                "r_gap Side 1",
                "r_gap Side 2",
                "r_hub",
                "r_per Side 1",
                "r_per Side 2",
                "r_shroud",
                "s2r Side 1",
                "s2r Side 2",
                "s_blade",
                "s_hub",
                "s_per Side 1",
                "s_per Side 2",
                "s_shroud",
            ),
            required_interfaces=("r_gap", "r_per", "s2r", "s_per"),
            required_location_tokens=(
                "rotor_OUTFLOW",
                "rotor_rotor_blade",
                "rotor_HUB",
                "rotor_PER1",
                "rotor_PER2",
                "rotor_SHROUD",
                "Rotor_stator_10_left",
                "Rotor_stator_10_right",
                "stator_INFLOW",
                "stator_stator_blade",
                "stator_HUB",
                "stator_PER1",
                "stator_PER2",
                "stator_SHROUD",
                "bc_1",
                "bc_1 2",
            ),
            required_physics_tokens=(
                "BCRotSpeed",
                "BCTtIn",
                "BCPtIn",
                "BCPsOut",
                "Material = TurbInGas",
            ),
        ),
    )


def load_cfx_profile(path: str | Path) -> CFXProfileV2:
    """Load a current profile or migrate one frozen v1 profile without digests."""

    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if payload.get("schema_version") == "cfx_profile_v1":
        payload = _migrate_v1_profile(payload)
    return CFXProfileV2.model_validate_json(json.dumps(payload))


def resolve_cfx_template_package(
    profile: CFXProfileV2,
    template_root: str | Path,
    condition_id: str,
) -> ResolvedCFXTemplatePackage:
    root = Path(template_root).expanduser().resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"CFX template package does not exist: {root}")
    try:
        condition = next(
            item
            for item in profile.template_package.conditions
            if item.condition_id == condition_id
        )
    except StopIteration as error:
        raise ValueError(f"CFX profile has no condition: {condition_id}") from error
    contracts = (
        ("build PRE", profile.template_package.build_pre),
        ("reopen PRE", profile.template_package.reopen_pre),
        ("condition CCL", condition.ccl),
    )
    resolved: list[Path] = []
    for label, contract in contracts:
        path = (root / PurePosixPath(contract.relative_path)).resolve()
        if not path.is_relative_to(root):
            raise ValueError(f"{label} escapes the CFX template package")
        if not path.is_file() or path.stat().st_size == 0:
            raise FileNotFoundError(f"{label} does not exist or is empty: {path}")
        resolved.append(path)
    return ResolvedCFXTemplatePackage(
        root=root,
        build_pre_path=resolved[0],
        reopen_pre_path=resolved[1],
        condition_id=condition_id,
        ccl_path=resolved[2],
    )


def _migrate_v1_profile(payload: dict[str, object]) -> dict[str, object]:
    migrated = copy.deepcopy(payload)
    migrated["schema_version"] = "cfx_profile_v2"
    package = migrated.get("template_package")
    if isinstance(package, dict):
        for key in ("build_pre", "reopen_pre"):
            contract = package.get(key)
            if isinstance(contract, dict):
                contract.pop("sha256", None)
        conditions = package.get("conditions")
        if isinstance(conditions, list):
            for condition in conditions:
                if isinstance(condition, dict) and isinstance(condition.get("ccl"), dict):
                    condition["ccl"].pop("sha256", None)
    return migrated


def _find_named_file(root: Path, name: str) -> Path:
    matches = [
        path for path in root.iterdir() if path.is_file() and path.name.lower() == name.lower()
    ]
    if len(matches) != 1:
        raise FileNotFoundError(f"CFX template file is missing or ambiguous: {root / name}")
    return matches[0]
