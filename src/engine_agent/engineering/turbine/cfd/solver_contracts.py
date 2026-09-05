"""Typed contracts for resumable local CFX Solver execution."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Literal, Mapping

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

SolverConvergence = Literal[
    "residual_target",
    "maximum_iterations",
    "unknown",
]
SolverQuality = Literal["normal", "low_risk", "error", "not_applicable"]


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
        raise ValueError("Solver manifest paths must be safe relative POSIX paths")
    return value


class SolverPairRef(_FrozenModel):
    case_id: str = Field(pattern=r"^[A-Za-z0-9_-]+$")
    condition_id: str = Field(default="design", pattern=r"^[A-Za-z0-9-]+$")

    @property
    def pair_id(self) -> tuple[str, str]:
        return self.case_id, self.condition_id


class SolverInitialField(_FrozenModel):
    """Run-local accepted result selected to initialize a Solver pair."""

    result_path: str
    source_case_id: str = Field(pattern=r"^[A-Za-z0-9_-]+$")
    source_condition_id: str = Field(pattern=r"^[A-Za-z0-9-]+$")
    source_attempt_id: str = Field(pattern=r"^A[0-9]{4}$")
    acceptance_evidence_path: str | None = None

    _validate_result_path = field_validator("result_path")(_validate_relative_path)

    @field_validator("acceptance_evidence_path")
    @classmethod
    def _validate_optional_evidence_path(cls, value: str | None) -> str | None:
        return _validate_relative_path(value) if value is not None else None

    @model_validator(mode="after")
    def _validate_result_suffix(self):
        if PurePosixPath(self.result_path).suffix.lower() != ".res":
            raise ValueError("Solver initial field must reference a .res file")
        return self


class SolverPairRequest(_FrozenModel):
    case_id: str = Field(pattern=r"^[A-Za-z0-9_-]+$")
    condition_id: str = Field(default="design", pattern=r"^[A-Za-z0-9-]+$")
    initial_field: SolverInitialField | None = None
    output_dir: str | None = None

    @field_validator("output_dir")
    @classmethod
    def _validate_optional_output_dir(cls, value: str | None) -> str | None:
        return _validate_relative_path(value) if value is not None else None

    @property
    def pair_id(self) -> tuple[str, str]:
        return self.case_id, self.condition_id


class SolverAttemptRecordV1(_FrozenModel):
    attempt_id: str = Field(pattern=r"^A[0-9]{4}$")
    condition_id: str = Field(default="design", pattern=r"^[A-Za-z0-9-]+$")
    status: Literal["completed", "failed"]
    attempt_path: str
    source_definition_path: str
    source_definition_size_bytes: int = Field(gt=0)
    source_definition_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_cfx_condition_manifest: str | None = None
    initial_result_path: str | None = None
    initial_result_size_bytes: int | None = Field(default=None, gt=0)
    initial_result_sha256: str | None = Field(
        default=None,
        pattern=r"^[0-9a-f]{64}$",
    )
    initial_source_case_id: str | None = Field(
        default=None,
        pattern=r"^[A-Za-z0-9_-]+$",
    )
    initial_source_condition_id: str | None = Field(
        default=None,
        pattern=r"^[A-Za-z0-9-]+$",
    )
    initial_source_attempt_id: str | None = Field(
        default=None,
        pattern=r"^A[0-9]{4}$",
    )
    initial_acceptance_evidence_path: str | None = None
    command: tuple[str, ...] = Field(min_length=1)
    partition_count: int = Field(ge=1)
    exit_code: int | None = None
    timed_out: bool = False
    elapsed_seconds: float = Field(ge=0.0)
    stdout_path: str | None = None
    stderr_path: str | None = None
    result_path: str | None = None
    result_size_bytes: int | None = Field(default=None, gt=0)
    output_path: str | None = None
    output_size_bytes: int | None = Field(default=None, gt=0)
    convergence_csv_path: str | None = None
    convergence_png_path: str | None = None
    performance_history_csv_path: str | None = None
    performance_history_png_path: str | None = None
    final_max_rms: float | None = Field(default=None, ge=0.0)
    mass_imbalance_rel: float | None = Field(default=None, ge=0.0)
    performance_stability_status: Literal["available", "uncertain"] | None = None
    evidence_warning: str = ""
    convergence: SolverConvergence = "unknown"
    quality: SolverQuality
    stop_command: tuple[str, ...] = ()
    stop_exit_code: int | None = None
    stop_error: str = ""
    error: str = ""

    _validate_required_paths = field_validator(
        "attempt_path",
        "source_definition_path",
    )(_validate_relative_path)

    @field_validator(
        "stdout_path",
        "stderr_path",
        "result_path",
        "output_path",
        "convergence_csv_path",
        "convergence_png_path",
        "performance_history_csv_path",
        "performance_history_png_path",
    )
    @classmethod
    def _validate_optional_path(cls, value: str | None) -> str | None:
        return _validate_relative_path(value) if value is not None else None

    @field_validator(
        "source_cfx_condition_manifest",
        "initial_result_path",
        "initial_acceptance_evidence_path",
    )
    @classmethod
    def _validate_optional_evidence_paths(cls, value: str | None) -> str | None:
        return _validate_relative_path(value) if value is not None else None

    @model_validator(mode="after")
    def _validate_evidence(self):
        if (self.result_path is None) != (self.result_size_bytes is None):
            raise ValueError("Solver result path and size must be recorded together")
        if (self.output_path is None) != (self.output_size_bytes is None):
            raise ValueError("Solver output path and size must be recorded together")
        initial_values = (
            self.initial_result_path,
            self.initial_result_size_bytes,
            self.initial_result_sha256,
            self.initial_source_case_id,
            self.initial_source_condition_id,
            self.initial_source_attempt_id,
        )
        if any(value is not None for value in initial_values) and any(
            value is None for value in initial_values
        ):
            raise ValueError("Solver initial-field evidence must be complete")
        if (
            self.initial_result_path is not None
            and PurePosixPath(self.initial_result_path).suffix.lower() != ".res"
        ):
            raise ValueError("Solver initial field must reference a .res file")
        if self.status == "completed":
            if self.exit_code != 0 or self.timed_out:
                raise ValueError(
                    "completed Solver attempt needs a zero non-timeout exit"
                )
            if self.result_path is None or self.output_path is None:
                raise ValueError(
                    "completed Solver attempt needs result and output files"
                )
            if self.quality not in {"normal", "low_risk"} or self.error:
                raise ValueError(
                    "completed Solver attempt has inconsistent quality/error"
                )
        elif self.quality != "error" or not self.error:
            raise ValueError("failed Solver attempt needs error quality and a message")
        return self


class SolverCaseManifestV1(_FrozenModel):
    schema_version: Literal["engine_agent.engineering.turbine_solver_case.v3"] = (
        "engine_agent.engineering.turbine_solver_case.v3"
    )
    case_id: str = Field(pattern=r"^[A-Za-z0-9_-]+$")
    condition_id: str = Field(default="design", pattern=r"^[A-Za-z0-9-]+$")
    status: Literal["completed", "failed"]
    source_definition_path: str
    source_definition_size_bytes: int = Field(gt=0)
    source_definition_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_cfx_condition_manifest: str | None = None
    attempts: tuple[SolverAttemptRecordV1, ...] = Field(min_length=1)
    successful_attempt_id: str | None = Field(
        default=None,
        pattern=r"^A[0-9]{4}$",
    )
    updated_at_utc: str

    _validate_source_path = field_validator("source_definition_path")(
        _validate_relative_path
    )

    @field_validator("source_cfx_condition_manifest")
    @classmethod
    def _validate_optional_condition_manifest(cls, value: str | None) -> str | None:
        return _validate_relative_path(value) if value is not None else None

    @model_validator(mode="after")
    def _validate_attempts(self):
        expected = tuple(f"A{index:04d}" for index in range(1, len(self.attempts) + 1))
        if tuple(item.attempt_id for item in self.attempts) != expected:
            raise ValueError("Solver attempt IDs must be unique and consecutive")
        if any(item.condition_id != self.condition_id for item in self.attempts):
            raise ValueError("Solver attempts must match the manifest condition")
        completed = tuple(
            item.attempt_id for item in self.attempts if item.status == "completed"
        )
        if self.status == "completed":
            if completed != (self.successful_attempt_id,):
                raise ValueError(
                    "completed Solver case must identify one successful attempt"
                )
        elif self.successful_attempt_id is not None:
            raise ValueError("failed Solver case cannot identify a successful attempt")
        if self.status == "failed" and self.attempts[-1].status != "failed":
            raise ValueError("failed Solver case must end with a failed attempt")
        return self


class SolverCaseSummaryV1(_FrozenModel):
    case_id: str = Field(pattern=r"^[A-Za-z0-9_-]+$")
    condition_id: str = Field(default="design", pattern=r"^[A-Za-z0-9-]+$")
    status: Literal["pending", "completed", "failed", "stopped"]
    attempt_id: str | None = Field(default=None, pattern=r"^A[0-9]{4}$")
    exit_code: int | None = None
    convergence: SolverConvergence = "unknown"
    quality: SolverQuality = "not_applicable"
    result_path: str | None = None
    output_path: str | None = None
    convergence_csv_path: str | None = None
    convergence_png_path: str | None = None
    performance_history_csv_path: str | None = None
    performance_history_png_path: str | None = None
    final_max_rms: float | None = Field(default=None, ge=0.0)
    mass_imbalance_rel: float | None = Field(default=None, ge=0.0)
    performance_stability_status: Literal["available", "uncertain"] | None = None
    evidence_warning: str = ""
    error: str = ""
    reused: bool = False
    case_manifest_path: str | None = None

    @property
    def pair_id(self) -> tuple[str, str]:
        return self.case_id, self.condition_id

    @field_validator(
        "result_path",
        "output_path",
        "case_manifest_path",
        "convergence_csv_path",
        "convergence_png_path",
        "performance_history_csv_path",
        "performance_history_png_path",
    )
    @classmethod
    def _validate_optional_path(cls, value: str | None) -> str | None:
        return _validate_relative_path(value) if value is not None else None

    @model_validator(mode="after")
    def _validate_status(self):
        if self.status == "completed":
            if (
                self.attempt_id is None
                or self.exit_code != 0
                or self.result_path is None
                or self.output_path is None
                or self.case_manifest_path is None
                or self.quality not in {"normal", "low_risk"}
                or self.error
            ):
                raise ValueError("completed Solver summary lacks successful evidence")
        elif self.status == "failed":
            if (
                self.attempt_id is None
                or self.case_manifest_path is None
                or self.quality != "error"
                or not self.error
            ):
                raise ValueError("failed Solver summary lacks failure evidence")
            if self.reused:
                raise ValueError("failed Solver summary cannot be reused")
        elif (
            any(
                value is not None
                for value in (
                    self.attempt_id,
                    self.exit_code,
                    self.result_path,
                    self.output_path,
                    self.case_manifest_path,
                    self.convergence_csv_path,
                    self.convergence_png_path,
                    self.performance_history_csv_path,
                    self.performance_history_png_path,
                    self.final_max_rms,
                    self.mass_imbalance_rel,
                    self.performance_stability_status,
                )
            )
            or self.quality != "not_applicable"
            or self.evidence_warning
            or self.reused
        ):
            raise ValueError(
                "pending/stopped Solver summary cannot expose attempt evidence"
            )
        return self


class SolverStageManifestV1(_FrozenModel):
    schema_version: Literal["engine_agent.engineering.turbine_solver_stage.v3"] = (
        "engine_agent.engineering.turbine_solver_stage.v3"
    )
    status: Literal["completed", "partial", "stopped"]
    source_cfx_manifest: str
    available_case_ids: tuple[str, ...] = Field(min_length=1)
    last_selected_case_ids: tuple[str, ...] = Field(min_length=1)
    available_pairs: tuple[SolverPairRef, ...] = ()
    last_selected_pairs: tuple[SolverPairRef, ...] = ()
    worker_count: int = Field(ge=1, le=64)
    partition_count: int = Field(ge=1)
    timeout_seconds: float = Field(gt=0.0)
    cases: tuple[SolverCaseSummaryV1, ...] = Field(min_length=1)
    started_at_utc: str
    updated_at_utc: str

    _validate_source_manifest = field_validator("source_cfx_manifest")(
        _validate_relative_path
    )

    @model_validator(mode="after")
    def _validate_selection(self):
        if len(set(self.available_case_ids)) != len(self.available_case_ids):
            raise ValueError("Solver available case IDs must be unique")
        if len(set(self.last_selected_case_ids)) != len(self.last_selected_case_ids):
            raise ValueError("Solver selected case IDs must be unique")
        if not set(self.last_selected_case_ids).issubset(self.available_case_ids):
            raise ValueError("Solver selected cases must be available")
        case_pairs = tuple(
            SolverPairRef(
                case_id=item.case_id,
                condition_id=item.condition_id,
            )
            for item in self.cases
        )
        if len({item.pair_id for item in case_pairs}) != len(case_pairs):
            raise ValueError("Solver summaries must have unique pair identities")
        if self.available_pairs:
            if tuple(item.pair_id for item in case_pairs) != tuple(
                item.pair_id for item in self.available_pairs
            ):
                raise ValueError("Solver summaries must follow available pair order")
            selected_pairs = self.last_selected_pairs or self.available_pairs
            if not {item.pair_id for item in selected_pairs}.issubset(
                {item.pair_id for item in self.available_pairs}
            ):
                raise ValueError("Solver selected pairs must be available")
            selected_ids = {item.pair_id for item in selected_pairs}
            selected = {
                item.status for item in self.cases if item.pair_id in selected_ids
            }
        else:
            if tuple(item.case_id for item in self.cases) != self.available_case_ids:
                raise ValueError("Solver summaries must follow available case order")
            selected = {
                item.status
                for item in self.cases
                if item.case_id in self.last_selected_case_ids
            }
        if self.status == "completed" and selected != {"completed"}:
            raise ValueError("completed Solver stage selection is not fully completed")
        if self.status == "partial" and (
            "failed" not in selected or "stopped" in selected
        ):
            raise ValueError("partial Solver stage selection must contain a failure")
        if self.status == "stopped" and "stopped" not in selected:
            raise ValueError(
                "stopped Solver stage selection must contain a stopped case"
            )
        return self


class SolverCaseUpdate(_FrozenModel):
    case_id: str = Field(pattern=r"^[A-Za-z0-9_-]+$")
    condition_id: str = Field(default="design", pattern=r"^[A-Za-z0-9-]+$")
    status: Literal["running", "completed", "failed", "stopped"]
    attempt_id: str | None = Field(default=None, pattern=r"^A[0-9]{4}$")
    reused: bool = False
    message: str = ""


@dataclass(frozen=True)
class SolverStageRequest:
    executable: str | Path
    run_root: str | Path
    source_manifest: str | Path | None = None
    case_ids: tuple[str, ...] = ()
    pairs: tuple[SolverPairRequest, ...] = ()
    retry_failed: bool = False
    worker_count: int = 1
    partition_count: int = 1
    timeout_seconds: float = 86_400.0
    cfx_stop_executable: str | Path | None = None
    environment: Mapping[str, str] | None = None
    termination_grace_seconds: float = 30.0

    def __post_init__(self) -> None:
        if type(self.worker_count) is not int or not 1 <= self.worker_count <= 64:
            raise ValueError("Solver worker_count must be an integer within [1, 64]")
        if type(self.partition_count) is not int or self.partition_count < 1:
            raise ValueError("Solver partition_count must be a positive integer")
        if self.timeout_seconds <= 0.0:
            raise ValueError("Solver timeout_seconds must be positive")
        if self.termination_grace_seconds < 0.0:
            raise ValueError("Solver termination_grace_seconds must be nonnegative")
        identities = tuple(item.pair_id for item in self.pairs)
        if len(identities) != len(set(identities)):
            raise ValueError("Solver pair selection contains duplicates")


@dataclass(frozen=True)
class SolverStageResult:
    run_root: Path
    stage_root: Path
    manifest_path: Path
    manifest: SolverStageManifestV1


def load_solver_case_manifest(path: str | Path) -> SolverCaseManifestV1:
    return SolverCaseManifestV1.model_validate_json(
        Path(path).read_text(encoding="utf-8-sig")
    )


def load_solver_stage_manifest(path: str | Path) -> SolverStageManifestV1:
    return SolverStageManifestV1.model_validate_json(
        Path(path).read_text(encoding="utf-8-sig")
    )
