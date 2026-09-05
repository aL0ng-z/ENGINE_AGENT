"""Contracts for portable batch and explicit-single CFX stages."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from engine_agent.engineering.turbine.cfd.cfx_profile import CFXProfileV2
from engine_agent.engineering.turbine.cfd.cfx_pre import CFXOperatingConditionOverrides


class _FrozenModel(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


def _validate_relative_path(value: str) -> str:
    path = PurePosixPath(value)
    if (
        not value
        or "\\" in value
        or path.is_absolute()
        or PureWindowsPath(value).is_absolute()
        or ".." in path.parts
    ):
        raise ValueError("CFX stage paths must be relative POSIX paths")
    return value


class CFXAttemptRecordV3(_FrozenModel):
    attempt_id: str = Field(pattern=r"^A[0-9]{4}$")
    status: Literal["completed", "failed"]
    attempt_path: str
    manifest_path: str
    case_path: str | None = None
    definition_path: str | None = None
    error: str | None = None

    _validate_paths = field_validator(
        "attempt_path",
        "manifest_path",
    )(_validate_relative_path)

    @field_validator("case_path", "definition_path")
    @classmethod
    def _validate_optional_path(cls, value: str | None) -> str | None:
        return _validate_relative_path(value) if value is not None else None

    @model_validator(mode="after")
    def _validate_status(self):
        outputs = (self.case_path, self.definition_path)
        if self.status == "completed":
            if any(value is None for value in outputs):
                raise ValueError(
                    "completed CFX attempt must record CFX and DEF outputs"
                )
            if self.error is not None:
                raise ValueError("completed CFX attempt cannot have an error")
        elif any(value is not None for value in outputs) or not self.error:
            raise ValueError("failed CFX attempt must only record its error")
        return self


class CFXConditionManifestV3(_FrozenModel):
    schema_version: Literal["cfx_condition_manifest_v4"] = "cfx_condition_manifest_v4"
    case_id: str = Field(pattern=r"^[A-Za-z0-9_-]+$")
    condition_id: str = Field(pattern=r"^[A-Za-z0-9-]+$")
    status: Literal["completed", "failed"]
    source_cgns_path: str
    source_mesh_attempt_manifest: str | None = None
    profile_id: str = Field(min_length=1, pattern=r"^[A-Za-z0-9_.-]+$")
    template_condition_id: str = Field(
        default="design",
        pattern=r"^[A-Za-z0-9-]+$",
    )
    operating_condition_overrides_si: dict[str, float | int | None] = Field(
        default_factory=dict
    )
    attempts: tuple[CFXAttemptRecordV3, ...]
    successful_attempt_id: str | None = Field(
        default=None,
        pattern=r"^A[0-9]{4}$",
    )

    _validate_source_path = field_validator("source_cgns_path")(_validate_relative_path)

    @field_validator("source_mesh_attempt_manifest")
    @classmethod
    def _validate_optional_source_path(cls, value: str | None) -> str | None:
        return _validate_relative_path(value) if value is not None else None

    @model_validator(mode="after")
    def _validate_attempts(self):
        expected_ids = tuple(
            f"A{index:04d}" for index in range(1, len(self.attempts) + 1)
        )
        if tuple(item.attempt_id for item in self.attempts) != expected_ids:
            raise ValueError("CFX attempt IDs must be unique and consecutive")
        completed = tuple(
            item.attempt_id for item in self.attempts if item.status == "completed"
        )
        if self.status == "completed":
            if completed != (self.successful_attempt_id,):
                raise ValueError(
                    "completed CFX condition must identify one successful attempt"
                )
        elif self.successful_attempt_id is not None:
            raise ValueError(
                "failed CFX condition cannot identify a successful attempt"
            )
        if self.status == "failed" and (
            not self.attempts or self.attempts[-1].status != "failed"
        ):
            raise ValueError("failed CFX condition must end with a failed attempt")
        return self


class CFXConditionSummaryV3(_FrozenModel):
    case_id: str = Field(pattern=r"^[A-Za-z0-9_-]+$")
    condition_id: str = Field(pattern=r"^[A-Za-z0-9-]+$")
    status: Literal["pending", "completed", "failed", "stopped"]
    condition_manifest_path: str | None = None
    successful_attempt_id: str | None = Field(
        default=None,
        pattern=r"^A[0-9]{4}$",
    )
    case_path: str | None = None
    definition_path: str | None = None
    operating_condition_overrides_si: dict[str, float | int | None] = Field(
        default_factory=dict
    )
    reused: bool = False

    @field_validator(
        "condition_manifest_path",
        "case_path",
        "definition_path",
    )
    @classmethod
    def _validate_optional_path(cls, value: str | None) -> str | None:
        return _validate_relative_path(value) if value is not None else None

    @model_validator(mode="after")
    def _validate_status(self):
        outputs = (
            self.successful_attempt_id,
            self.case_path,
            self.definition_path,
        )
        if self.status == "completed" and any(value is None for value in outputs):
            raise ValueError("completed CFX summary must record its successful outputs")
        if self.status != "completed" and any(value is not None for value in outputs):
            raise ValueError(
                "non-completed CFX summary cannot record successful outputs"
            )
        if self.status != "completed" and self.reused:
            raise ValueError("only completed CFX summaries can be reused")
        return self


class CFXPairRef(_FrozenModel):
    case_id: str = Field(pattern=r"^[A-Za-z0-9_-]+$")
    condition_id: str = Field(pattern=r"^[A-Za-z0-9-]+$")


class CFXStageManifestV3(_FrozenModel):
    schema_version: Literal["cfx_stage_manifest_v4"] = "cfx_stage_manifest_v4"
    mode: Literal["batch", "single"]
    status: Literal["completed", "partial", "stopped"]
    profile_id: str = Field(min_length=1, pattern=r"^[A-Za-z0-9_.-]+$")
    profile_path: str
    template_package_id: str = Field(
        min_length=1,
        pattern=r"^[A-Za-z0-9_.-]+$",
    )
    template_root: str
    source_manifest: str | None = None
    operating_condition_overrides_si: dict[str, float | int | None] = Field(
        default_factory=dict
    )
    available_case_ids: tuple[str, ...]
    last_selected_case_ids: tuple[str, ...]
    last_selected_condition_ids: tuple[str, ...]
    last_selected_pairs: tuple[CFXPairRef, ...] = ()
    last_worker_count: int = Field(default=1, ge=1, le=64)
    conditions: tuple[CFXConditionSummaryV3, ...]
    case_table_path: str

    _validate_paths = field_validator(
        "profile_path",
        "template_root",
        "case_table_path",
    )(_validate_relative_path)

    @field_validator("source_manifest")
    @classmethod
    def _validate_optional_source_manifest(cls, value: str | None) -> str | None:
        return _validate_relative_path(value) if value is not None else None

    @model_validator(mode="after")
    def _validate_selection(self):
        if not self.available_case_ids:
            raise ValueError("CFX stage must expose at least one case")
        if not self.last_selected_case_ids:
            raise ValueError("CFX stage must select at least one case")
        if not set(self.last_selected_case_ids).issubset(self.available_case_ids):
            raise ValueError("CFX selected cases must be available")
        identities = tuple((item.case_id, item.condition_id) for item in self.conditions)
        if len(identities) != len(set(identities)):
            raise ValueError("CFX condition summaries must have unique pair identities")
        if self.last_selected_pairs:
            selected = tuple(
                (item.case_id, item.condition_id) for item in self.last_selected_pairs
            )
            if len(selected) != len(set(selected)):
                raise ValueError("CFX selected pairs must be unique")
            if not set(selected).issubset(identities):
                raise ValueError("CFX selected pairs must be present in summaries")
        return self


CFXAttemptRecordV2 = CFXAttemptRecordV3
CFXConditionManifestV2 = CFXConditionManifestV3
CFXConditionSummaryV2 = CFXConditionSummaryV3
CFXStageManifestV2 = CFXStageManifestV3


class CFXCaseUpdate(_FrozenModel):
    case_id: str = Field(pattern=r"^[A-Za-z0-9_-]+$")
    condition_id: str = Field(pattern=r"^[A-Za-z0-9-]+$")
    status: Literal["running", "completed", "failed", "stopped"]
    attempt_id: str | None = Field(default=None, pattern=r"^A[0-9]{4}$")
    reused: bool = False
    message: str = ""


@dataclass(frozen=True)
class CFXPairRequest:
    """One explicitly selected pair and its pair-local C002 overrides."""

    case_id: str
    condition_id: str
    operating_condition: CFXOperatingConditionOverrides | None = None
    template_condition_id: str = "design"
    output_dir: str | None = None

    def __post_init__(self) -> None:
        CFXPairRef(case_id=self.case_id, condition_id=self.condition_id)
        if not self.template_condition_id or not all(
            character.isalnum() or character == "-"
            for character in self.template_condition_id
        ):
            raise ValueError("template_condition_id contains unsupported characters")
        if self.output_dir is not None:
            _validate_relative_path(self.output_dir)


@dataclass(frozen=True)
class CFXStageRequest:
    executable: Path
    batch_root: Path | None = None
    inventory_case_ids: tuple[str, ...] = ()
    source_manifest: Path | None = None
    case_ids: tuple[str, ...] = ()
    condition_ids: tuple[str, ...] = ()
    pairs: tuple[CFXPairRequest, ...] = ()
    retry_failed: bool = False
    cgns_path: Path | None = None
    case_id: str | None = None
    output_root: Path | None = None
    template_root: Path | None = None
    profile: CFXProfileV2 | None = None
    operating_condition: CFXOperatingConditionOverrides | None = None
    worker_count: int = 1
    stage_dir: str = "cfd/pre"

    def __post_init__(self) -> None:
        if type(self.worker_count) is not int or not 1 <= self.worker_count <= 64:
            raise ValueError("CFX worker_count must be an integer within [1, 64]")
        _validate_relative_path(self.stage_dir)
        identities = tuple((item.case_id, item.condition_id) for item in self.pairs)
        if len(identities) != len(set(identities)):
            raise ValueError("CFX pair selection contains duplicates")


@dataclass(frozen=True)
class CFXStageResult:
    root: Path
    manifest_path: Path
    manifest: CFXStageManifestV3


def load_cfx_condition_manifest(path: str | Path) -> CFXConditionManifestV3:
    """Load only the current CFX condition-manifest schema."""

    return CFXConditionManifestV3.model_validate_json(
        Path(path).read_text(encoding="utf-8-sig")
    )


def load_cfx_stage_manifest(path: str | Path) -> CFXStageManifestV3:
    """Load only the current CFX stage-manifest schema."""

    return CFXStageManifestV3.model_validate_json(
        Path(path).read_text(encoding="utf-8-sig")
    )
