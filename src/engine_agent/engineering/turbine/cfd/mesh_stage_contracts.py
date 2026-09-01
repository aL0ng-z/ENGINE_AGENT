"""Versioned contracts for single-project and DoE AutoGrid mesh stages."""

from __future__ import annotations

import copy
from dataclasses import dataclass
import json
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from engine_agent.engineering.turbine.cfd.mesh_profile import MeshProfileV2


class _FrozenStrictModel(BaseModel):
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
        raise ValueError("mesh stage paths must be relative POSIX paths")
    return value


class MeshAttemptRecordV3(_FrozenStrictModel):
    attempt_id: str = Field(pattern=r"^A[0-9]{4}$")
    status: Literal["completed", "failed"]
    attempt_path: str
    manifest_path: str
    reused: bool
    error: str | None = None

    _validate_attempt_path = field_validator("attempt_path")(_validate_relative_path)
    _validate_manifest_path = field_validator("manifest_path")(
        _validate_relative_path
    )

    @model_validator(mode="after")
    def _validate_status(self):
        if self.status == "completed" and self.error is not None:
            raise ValueError("completed mesh attempt cannot have an error")
        if self.status == "failed" and not self.error:
            raise ValueError("failed mesh attempt must have an error")
        if self.status == "failed" and self.reused:
            raise ValueError("failed mesh attempt cannot be reused")
        return self


class MeshCaseManifestV3(_FrozenStrictModel):
    schema_version: Literal["mesh_case_manifest_v3"] = "mesh_case_manifest_v3"
    case_id: str = Field(pattern=r"^[A-Za-z0-9_-]+$")
    status: Literal["pending", "completed", "failed", "stopped"]
    source_geomturbo_path: str
    attempts: tuple[MeshAttemptRecordV3, ...] = ()
    successful_attempt_id: str | None = Field(
        default=None,
        pattern=r"^A[0-9]{4}$",
    )
    updated_at_utc: str

    _validate_source_path = field_validator("source_geomturbo_path")(
        _validate_relative_path
    )

    @model_validator(mode="after")
    def _validate_attempts(self):
        expected_ids = tuple(
            f"A{index:04d}" for index in range(1, len(self.attempts) + 1)
        )
        actual_ids = tuple(attempt.attempt_id for attempt in self.attempts)
        if actual_ids != expected_ids:
            raise ValueError("mesh attempt IDs must be unique and consecutive")
        completed = tuple(
            attempt.attempt_id
            for attempt in self.attempts
            if attempt.status == "completed"
        )
        if self.status == "completed":
            if self.successful_attempt_id is None or completed != (
                self.successful_attempt_id,
            ):
                raise ValueError("completed mesh case must identify one successful attempt")
        elif self.successful_attempt_id is not None:
            raise ValueError("non-completed mesh case cannot identify a successful attempt")
        if self.status == "failed" and (
            not self.attempts or self.attempts[-1].status != "failed"
        ):
            raise ValueError("failed mesh case must end with a failed attempt")
        return self


class MeshCaseSummaryV3(_FrozenStrictModel):
    case_id: str = Field(pattern=r"^[A-Za-z0-9_-]+$")
    status: Literal["pending", "completed", "failed", "stopped"]
    case_manifest_path: str | None = None
    successful_attempt_id: str | None = Field(
        default=None,
        pattern=r"^A[0-9]{4}$",
    )
    reused: bool = False

    @field_validator("case_manifest_path")
    @classmethod
    def _validate_optional_path(cls, value: str | None) -> str | None:
        return _validate_relative_path(value) if value is not None else None

    @model_validator(mode="after")
    def _validate_manifest_reference(self):
        if self.status == "completed" and self.successful_attempt_id is None:
            raise ValueError("completed mesh summary needs a successful attempt")
        if self.status != "completed" and self.successful_attempt_id is not None:
            raise ValueError("non-completed mesh summary cannot have a successful attempt")
        if self.status != "completed" and self.reused:
            raise ValueError("only completed mesh cases can be reused")
        return self


class MeshStageManifestV3(_FrozenStrictModel):
    schema_version: Literal["mesh_stage_manifest_v3"] = "mesh_stage_manifest_v3"
    mode: Literal["batch", "single"]
    status: Literal["completed", "partial", "stopped"]
    profile_id: str = Field(min_length=1, pattern=r"^[A-Za-z0-9_.-]+$")
    profile_path: str
    template_package_id: str = Field(
        min_length=1,
        pattern=r"^[A-Za-z0-9_.-]+$",
    )
    template_root: str
    source_batch_manifest: str | None = None
    available_case_ids: tuple[str, ...]
    last_selected_case_ids: tuple[str, ...]
    last_worker_count: int = Field(default=1, ge=1, le=64)
    cases: tuple[MeshCaseSummaryV3, ...]
    started_at_utc: str
    updated_at_utc: str

    _validate_profile_path = field_validator("profile_path")(_validate_relative_path)
    _validate_template_root = field_validator("template_root")(
        _validate_relative_path
    )

    @field_validator("source_batch_manifest")
    @classmethod
    def _validate_batch_path(cls, value: str | None) -> str | None:
        return _validate_relative_path(value) if value is not None else None

    @model_validator(mode="after")
    def _validate_stage(self):
        if self.mode == "batch" and self.source_batch_manifest is None:
            raise ValueError("batch mesh stage requires its source batch manifest")
        if self.mode == "single" and self.source_batch_manifest is not None:
            raise ValueError("single mesh stage cannot reference a batch manifest")
        if not self.available_case_ids:
            raise ValueError("mesh stage must expose at least one case")
        if len(set(self.available_case_ids)) != len(self.available_case_ids):
            raise ValueError("mesh stage available case IDs must be unique")
        if not self.last_selected_case_ids:
            raise ValueError("mesh stage must select at least one case")
        if not set(self.last_selected_case_ids).issubset(self.available_case_ids):
            raise ValueError("mesh stage selected cases must be available")
        if tuple(summary.case_id for summary in self.cases) != self.available_case_ids:
            raise ValueError("mesh stage summaries must follow all available cases")
        selected_statuses = {
            summary.status
            for summary in self.cases
            if summary.case_id in self.last_selected_case_ids
        }
        if self.status == "completed" and selected_statuses != {"completed"}:
            raise ValueError("completed mesh stage selection must be fully completed")
        if self.status == "partial" and (
            "failed" not in selected_statuses or "stopped" in selected_statuses
        ):
            raise ValueError("partial mesh stage selection must contain a failure")
        if self.status == "stopped" and "stopped" not in selected_statuses:
            raise ValueError("stopped mesh stage selection must contain a stopped case")
        return self


class MeshCaseUpdate(_FrozenStrictModel):
    case_id: str = Field(pattern=r"^[A-Za-z0-9_-]+$")
    status: Literal["completed", "failed", "stopped"]
    attempt_id: str | None = Field(default=None, pattern=r"^A[0-9]{4}$")
    reused: bool = False
    output_path: str | None = None
    message: str = ""

    @field_validator("output_path")
    @classmethod
    def _validate_output_path(cls, value: str | None) -> str | None:
        return _validate_relative_path(value) if value is not None else None


@dataclass(frozen=True)
class MeshStageRequest:
    executable: str | Path
    batch_root: str | Path | None = None
    case_ids: tuple[str, ...] = ()
    geomturbo_path: str | Path | None = None
    case_id: str | None = None
    output_root: str | Path | None = None
    geomturbo_cases: tuple[tuple[str, str | Path], ...] = ()
    source_manifest: str | Path | None = None
    template_root: str | Path | None = None
    retry_failed: bool = False
    profile: MeshProfileV2 | None = None
    worker_count: int = 1

    def __post_init__(self) -> None:
        if type(self.worker_count) is not int or not 1 <= self.worker_count <= 64:
            raise ValueError("mesh worker_count must be an integer within [1, 64]")


@dataclass(frozen=True)
class MeshStageResult:
    project_root: Path
    stage_root: Path
    manifest_path: Path
    manifest: MeshStageManifestV3


def load_mesh_case_manifest(path: str | Path) -> MeshCaseManifestV3:
    """Load a current or legacy case manifest and discard retired digests."""

    payload = _load_payload(path)
    if payload.get("schema_version") == "mesh_case_manifest_v2":
        payload = _migrate_case_v2(payload)
    return MeshCaseManifestV3.model_validate_json(json.dumps(payload))


def load_mesh_stage_manifest(path: str | Path) -> MeshStageManifestV3:
    """Load a current or legacy stage manifest and discard retired digests."""

    payload = _load_payload(path)
    if payload.get("schema_version") == "mesh_stage_manifest_v2":
        payload = _migrate_stage_v2(payload)
    return MeshStageManifestV3.model_validate_json(json.dumps(payload))


def _load_payload(path: str | Path) -> dict:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError("mesh manifest root must be a JSON object")
    return payload


def _migrate_case_v2(payload: dict) -> dict:
    migrated = copy.deepcopy(payload)
    migrated["schema_version"] = "mesh_case_manifest_v3"
    for field in (
        "source_geomturbo_sha256",
        "profile_sha256",
        "template_sha256",
    ):
        migrated.pop(field, None)
    attempts = migrated.get("attempts")
    if isinstance(attempts, list):
        for attempt in attempts:
            if isinstance(attempt, dict):
                attempt.pop("manifest_sha256", None)
    return migrated


def _migrate_stage_v2(payload: dict) -> dict:
    migrated = copy.deepcopy(payload)
    migrated["schema_version"] = "mesh_stage_manifest_v3"
    for field in (
        "profile_sha256",
        "template_sha256",
        "source_batch_manifest_sha256",
    ):
        migrated.pop(field, None)
    cases = migrated.get("cases")
    if isinstance(cases, list):
        for case in cases:
            if isinstance(case, dict):
                case.pop("case_manifest_sha256", None)
    return migrated


# Keep imports from older callers working while all newly serialized contracts are v3.
MeshAttemptRecordV2 = MeshAttemptRecordV3
MeshCaseManifestV2 = MeshCaseManifestV3
MeshCaseSummaryV2 = MeshCaseSummaryV3
MeshStageManifestV2 = MeshStageManifestV3
