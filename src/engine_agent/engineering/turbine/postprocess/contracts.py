"""Strict local contracts for CFD-Post batch processing."""

from __future__ import annotations

from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ConvergenceStatus = Literal["residual_target", "maximum_iterations", "unknown"]
SolverQuality = Literal["normal", "low_risk", "error", "not_applicable"]


class _StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


def validate_relative_posix_path(value: str) -> str:
    """Return one safe run-root-relative POSIX path."""

    path = PurePosixPath(value)
    if (
        not value
        or "\\" in value
        or path.is_absolute()
        or PureWindowsPath(value).is_absolute()
        or any(part in {"", ".", ".."} for part in path.parts)
    ):
        raise ValueError("artifact paths must be safe run-root-relative POSIX paths")
    return value


class PostprocessInput(_StrictModel):
    """One completed local Solver result accepted by CFD-Post."""

    case_id: str = Field(pattern=r"^[A-Za-z0-9_-]+$")
    condition_id: str = Field(default="design", pattern=r"^[A-Za-z0-9-]+$")
    attempt_id: str = Field(pattern=r"^A[0-9]{4}$")
    exit_code: int
    convergence: ConvergenceStatus
    quality: SolverQuality
    result_path: str
    result_size_bytes: int = Field(gt=0)
    output_path: str
    output_size_bytes: int = Field(gt=0)

    _validate_paths = field_validator("result_path", "output_path")(
        validate_relative_posix_path
    )

    @model_validator(mode="after")
    def _validate_completed_result(self) -> "PostprocessInput":
        if self.exit_code != 0:
            raise ValueError("a postprocess input must have Solver exit code zero")
        if not self.result_path.lower().endswith(".res"):
            raise ValueError("result_path must name a .res file")
        if not self.output_path.lower().endswith(".out"):
            raise ValueError("output_path must name a .out file")
        if self.quality not in {"normal", "low_risk"}:
            raise ValueError("a completed Solver result cannot have error quality")
        return self

    def result_file(self, run_root: str | Path) -> Path:
        return resolve_run_artifact(run_root, self.result_path)

    def output_file(self, run_root: str | Path) -> Path:
        return resolve_run_artifact(run_root, self.output_path)

    @property
    def pair_id(self) -> tuple[str, str]:
        return self.case_id, self.condition_id


class PostprocessCaseManifest(_StrictModel):
    schema_version: Literal["engine_agent.engineering.turbine_postprocess_case.v3"] = (
        "engine_agent.engineering.turbine_postprocess_case.v3"
    )
    case_id: str = Field(pattern=r"^[A-Za-z0-9_-]+$")
    condition_id: str = Field(default="design", pattern=r"^[A-Za-z0-9-]+$")
    attempt_id: str = Field(pattern=r"^A[0-9]{4}$")
    status: Literal["success", "failed"]
    source_result_path: str
    source_result_size_bytes: int = Field(gt=0)
    raw_table_path: str | None = None
    elapsed_seconds: float = Field(ge=0)
    metrics: dict[str, float] = Field(default_factory=dict)
    units: dict[str, str | None] = Field(default_factory=dict)
    warning: str = ""
    error: str = ""

    @property
    def pair_id(self) -> tuple[str, str]:
        return self.case_id, self.condition_id

    @field_validator("source_result_path")
    @classmethod
    def _validate_source_path(cls, value: str) -> str:
        value = validate_relative_posix_path(value)
        if not value.lower().endswith(".res"):
            raise ValueError("source_result_path must name a .res file")
        return value

    @field_validator("raw_table_path")
    @classmethod
    def _validate_table_path(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = validate_relative_posix_path(value)
        if not value.lower().endswith(".csv"):
            raise ValueError("raw_table_path must name a CSV file")
        return value

    @model_validator(mode="after")
    def _validate_status_evidence(self) -> "PostprocessCaseManifest":
        if self.status == "success":
            if self.raw_table_path is None or not self.metrics:
                raise ValueError(
                    "successful postprocess requires a result table and metrics"
                )
            if set(self.metrics) != set(self.units):
                raise ValueError("successful postprocess metrics and units differ")
            if self.error:
                raise ValueError("successful postprocess cannot record an error")
        elif (
            self.raw_table_path is not None
            or self.metrics
            or self.units
            or not self.error
        ):
            raise ValueError("failed postprocess must contain only failure evidence")
        return self


def resolve_run_artifact(run_root: str | Path, relative_path: str) -> Path:
    """Resolve a validated relative path without permitting root escape."""

    relative_path = validate_relative_posix_path(relative_path)
    root = Path(run_root).expanduser().resolve()
    target = root.joinpath(*PurePosixPath(relative_path).parts).resolve()
    if target == root or root not in target.parents:
        raise ValueError(f"artifact path leaves the run root: {relative_path}")
    return target


__all__ = [
    "ConvergenceStatus",
    "PostprocessCaseManifest",
    "PostprocessInput",
    "SolverQuality",
    "resolve_run_artifact",
    "validate_relative_posix_path",
]
