"""Public data contracts for WP100 design tables and pipeline stages."""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from engine_agent.engineering.turbine.cfd.cfx_pre import CFXOperatingConditionOverrides


class _FrozenModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class CFXOperatingCondition(_FrozenModel):
    """Optional batch-wide replacements for the four C002 CEL expressions."""

    schema_version: Literal["wp100_cfx_operating_condition_v1"] = (
        "wp100_cfx_operating_condition_v1"
    )
    inlet_total_temperature_k: float | None = Field(default=None, gt=0.0)
    inlet_total_pressure_pa: float | None = Field(default=None, gt=0.0)
    outlet_static_pressure_pa: float | None = Field(default=None, gt=0.0)
    rotation_speed_rpm: float | None = Field(default=None, gt=0.0)

    def to_cfx_overrides(
        self,
        *,
        minimum_iterations: int | None = None,
        maximum_iterations: int | None = None,
    ) -> CFXOperatingConditionOverrides:
        return CFXOperatingConditionOverrides(
            inlet_total_temperature_k=self.inlet_total_temperature_k,
            inlet_total_pressure_pa=self.inlet_total_pressure_pa,
            outlet_static_pressure_pa=self.outlet_static_pressure_pa,
            rotation_speed_rpm=self.rotation_speed_rpm,
            minimum_iterations=minimum_iterations,
            maximum_iterations=maximum_iterations,
        )


class TurbineCfdCondition(_FrozenModel):
    """One geometry/operating-condition pair in the formal turbine CFD matrix."""

    schema_version: Literal["engine_agent.engineering.turbine_cfd_condition.v1"] = (
        "engine_agent.engineering.turbine_cfd_condition.v1"
    )
    geometry_case_id: str = Field(pattern=r"^[A-Za-z0-9_-]+$")
    condition_id: str = Field(pattern=r"^[A-Za-z0-9-]+$")
    speed_percent: float = Field(gt=0.0)
    rotation_speed_rpm: float = Field(gt=0.0)
    outlet_pressure_offset_pa: float
    outlet_static_pressure_pa: float = Field(gt=0.0)
    inlet_total_temperature_k: float | None = Field(default=None, gt=0.0)
    inlet_total_pressure_pa: float | None = Field(default=None, gt=0.0)
    is_design_point: bool = False

    @property
    def pair_id(self) -> tuple[str, str]:
        return self.geometry_case_id, self.condition_id

    def to_cfx_overrides(
        self,
        *,
        minimum_iterations: int | None = None,
        maximum_iterations: int | None = None,
    ) -> CFXOperatingConditionOverrides:
        """Return the pair-local C002 replacements used by CFX-Pre."""

        return CFXOperatingConditionOverrides(
            inlet_total_temperature_k=self.inlet_total_temperature_k,
            inlet_total_pressure_pa=self.inlet_total_pressure_pa,
            outlet_static_pressure_pa=self.outlet_static_pressure_pa,
            rotation_speed_rpm=self.rotation_speed_rpm,
            minimum_iterations=minimum_iterations,
            maximum_iterations=maximum_iterations,
        )


DEFAULT_TURBINE_SPEED_PERCENTS = (100.0,)
DEFAULT_TURBINE_OUTLET_PRESSURE_OFFSETS_PA = (0.0, -1000.0, 2000.0)


def build_turbine_condition_matrix(
    geometry_case_id: str,
    *,
    design_rotation_speed_rpm: float,
    design_outlet_static_pressure_pa: float,
    inlet_total_temperature_k: float | None = None,
    inlet_total_pressure_pa: float | None = None,
    speed_percents: tuple[float, ...] = DEFAULT_TURBINE_SPEED_PERCENTS,
    outlet_pressure_offsets_pa: tuple[float, ...] = (
        DEFAULT_TURBINE_OUTLET_PRESSURE_OFFSETS_PA
    ),
) -> tuple[TurbineCfdCondition, ...]:
    """Build a deterministic, de-duplicated matrix with the design point first."""

    if not geometry_case_id or not all(
        character.isalnum() or character in "_-" for character in geometry_case_id
    ):
        raise ValueError("geometry_case_id contains unsupported characters")
    design_speed = _finite_positive(
        design_rotation_speed_rpm,
        "design_rotation_speed_rpm",
    )
    design_pressure = _finite_positive(
        design_outlet_static_pressure_pa,
        "design_outlet_static_pressure_pa",
    )
    if not speed_percents:
        raise ValueError("speed_percents must not be empty")
    if not outlet_pressure_offsets_pa:
        raise ValueError("outlet_pressure_offsets_pa must not be empty")

    conditions = [
        TurbineCfdCondition(
            geometry_case_id=geometry_case_id,
            condition_id="design",
            speed_percent=100.0,
            rotation_speed_rpm=design_speed,
            outlet_pressure_offset_pa=0.0,
            outlet_static_pressure_pa=design_pressure,
            inlet_total_temperature_k=inlet_total_temperature_k,
            inlet_total_pressure_pa=inlet_total_pressure_pa,
            is_design_point=True,
        )
    ]
    seen = {(100.0, 0.0)}
    used_ids = {"design"}
    for raw_speed in speed_percents:
        speed = _finite_positive(raw_speed, "speed_percent")
        for raw_offset in outlet_pressure_offsets_pa:
            offset = _finite(raw_offset, "outlet_pressure_offset_pa")
            key = (speed, 0.0 if offset == 0.0 else offset)
            if key in seen:
                continue
            seen.add(key)
            pressure = design_pressure + offset
            if not math.isfinite(pressure) or pressure <= 0.0:
                raise ValueError(
                    "outlet pressure offset produces a non-positive absolute pressure"
                )
            condition_id = _condition_id(speed, offset)
            if condition_id in used_ids:
                raise ValueError(
                    f"operating conditions produce duplicate ID: {condition_id}"
                )
            used_ids.add(condition_id)
            conditions.append(
            TurbineCfdCondition(
                    geometry_case_id=geometry_case_id,
                    condition_id=condition_id,
                    speed_percent=speed,
                    rotation_speed_rpm=design_speed * speed / 100.0,
                    outlet_pressure_offset_pa=offset,
                outlet_static_pressure_pa=pressure,
                inlet_total_temperature_k=inlet_total_temperature_k,
                inlet_total_pressure_pa=inlet_total_pressure_pa,
                )
            )
    return tuple(conditions)


def _finite(value: float, name: str) -> float:
    try:
        resolved = float(value)
    except (TypeError, ValueError) as error:
        raise ValueError(f"{name} must be finite") from error
    if not math.isfinite(resolved):
        raise ValueError(f"{name} must be finite")
    return resolved


def _finite_positive(value: float, name: str) -> float:
    resolved = _finite(value, name)
    if resolved <= 0.0:
        raise ValueError(f"{name} must be positive")
    return resolved


def _condition_id(speed_percent: float, pressure_offset_pa: float) -> str:
    return (
        f"speed-{_number_token(speed_percent)}-"
        f"pressure-{_number_token(pressure_offset_pa)}"
    )


def _number_token(value: float) -> str:
    text = format(float(value), ".12g")
    if text.startswith("-"):
        text = "m" + text[1:]
    return text.replace("+", "").replace(".", "p")


@dataclass(frozen=True)
class SectionParameterContract:
    cascade_index: int
    section_index: int
    shape_generation_mode: Literal[
        "parametric_rebuild",
        "preserve_edited_residuals",
    ]
    ranges: dict[str, tuple[float, float]]

    @property
    def prefix(self) -> str:
        return f"cascade_{self.cascade_index}_section_{self.section_index}"


@dataclass(frozen=True)
class DesignParameterContract:
    schema_version: str
    contract_id: str
    value_mode: Literal["absolute_engineering_values"]
    identifier_column: str
    section_order: tuple[str, ...]
    parameter_order: tuple[str, ...]
    parameter_units: dict[str, str]
    unit_suffixes: dict[str, str]
    optional_trace_columns: tuple[str, ...]
    sections: tuple[SectionParameterContract, ...]

    @property
    def independent_columns(self) -> tuple[str, ...]:
        columns: list[str] = []
        by_prefix = {section.prefix: section for section in self.sections}
        for prefix in self.section_order:
            if prefix not in by_prefix:
                raise ValueError(f"design parameter contract has no section {prefix!r}")
            columns.extend(
                f"{prefix}_{parameter}_{self.unit_suffixes[parameter]}"
                for parameter in self.parameter_order
            )
        return tuple(columns)

    @property
    def required_columns(self) -> tuple[str, ...]:
        return (self.identifier_column, *self.independent_columns)


@dataclass(frozen=True)
class DesignRecord:
    case_id: str
    design_id: str
    input_row_number: int
    parameter_values: dict[str, float]
    trace_values: dict[str, float]


@dataclass(frozen=True)
class DesignTable:
    source_path: Path
    source_sheet: str | None
    contract: DesignParameterContract
    records: tuple[DesignRecord, ...]


@dataclass(frozen=True)
class GeometryStageResult:
    run_root: Path
    manifest_path: Path
    case_ids: tuple[str, ...]
    downstream_case_ids: tuple[str, ...]


@dataclass(frozen=True)
class PipelineResult:
    run_root: Path
    manifest_path: Path
    status: Literal["completed", "partial"]
    final_stage: str

    @property
    def run_dir(self) -> Path:
        return self.run_root


@dataclass(frozen=True)
class DesignStageManifest:
    """Minimal downstream view of a portable DoE design manifest."""

    status: Literal["completed", "exhausted", "stopped"]
    baseline_case_id: str | None
    accepted_sample_ids: tuple[str, ...]

    @property
    def downstream_case_ids(self) -> tuple[str, ...]:
        baseline = (self.baseline_case_id,) if self.baseline_case_id else ()
        return baseline + self.accepted_sample_ids


@dataclass(frozen=True)
class BatchManifest:
    """Minimal downstream view of a portable turbine batch manifest."""

    status: Literal["completed", "exhausted", "stopped"]
    design_stage_manifest: str


_DESIGN_STAGE_SCHEMAS = {
    "design_stage_manifest_v2",
    "design_stage_manifest_v3",
    "design_stage_manifest_v4",
    "design_stage_manifest_v5",
    "design_stage_manifest_v6",
}
_BATCH_SCHEMAS = {
    "turbine_sim_batch_manifest_v2",
    "turbine_sim_batch_manifest_v3",
    "turbine_sim_batch_manifest_v4",
    "turbine_sim_batch_manifest_v5",
}
_BATCH_STATUSES = {"completed", "exhausted", "stopped"}


def _load_manifest_payload(path: str | Path) -> dict[str, object]:
    source = Path(path)
    payload = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise ValueError(f"manifest root must be a JSON object: {source}")
    return payload


def _batch_status(payload: dict[str, object], *, source: str | Path) -> str:
    status = payload.get("status")
    if status not in _BATCH_STATUSES:
        raise ValueError(f"unsupported turbine batch status in {source}: {status!r}")
    return str(status)


def _relative_manifest_path(value: object) -> str:
    text = str(value or "").strip()
    posix = PurePosixPath(text)
    if (
        not text
        or "\\" in text
        or posix.is_absolute()
        or PureWindowsPath(text).is_absolute()
        or ".." in posix.parts
    ):
        raise ValueError("batch manifest path must be a relative POSIX path")
    return text


def load_design_stage_manifest(path: str | Path) -> DesignStageManifest:
    payload = _load_manifest_payload(path)
    schema = payload.get("schema_version")
    if schema not in _DESIGN_STAGE_SCHEMAS:
        raise ValueError(f"unsupported design-stage manifest schema: {schema!r}")
    raw_accepted = payload.get("accepted_sample_ids")
    if not isinstance(raw_accepted, list) or not all(
        isinstance(value, str) and value for value in raw_accepted
    ):
        raise ValueError("accepted_sample_ids must be a list of non-empty strings")
    accepted = tuple(raw_accepted)
    if len(set(accepted)) != len(accepted):
        raise ValueError("accepted_sample_ids must be unique")
    baseline = payload.get("baseline_case_id")
    if baseline is not None and (not isinstance(baseline, str) or not baseline):
        raise ValueError("baseline_case_id must be null or a non-empty string")
    if baseline in accepted:
        raise ValueError("baseline case cannot also be an accepted sample")
    return DesignStageManifest(
        status=_batch_status(payload, source=path),
        baseline_case_id=baseline,
        accepted_sample_ids=accepted,
    )


def load_batch_manifest(path: str | Path) -> BatchManifest:
    payload = _load_manifest_payload(path)
    schema = payload.get("schema_version")
    if schema not in _BATCH_SCHEMAS:
        raise ValueError(f"unsupported batch manifest schema: {schema!r}")
    return BatchManifest(
        status=_batch_status(payload, source=path),
        design_stage_manifest=_relative_manifest_path(
            payload.get("design_stage_manifest", "design_stage_manifest.json")
        ),
    )
