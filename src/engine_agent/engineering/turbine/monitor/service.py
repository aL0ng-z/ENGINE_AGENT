"""Persistent loopback-only HTTP service for pipeline monitoring.

The service stores run and case lifecycle events. It never launches CFX
utilities; optional browser opening belongs only to this long-lived service,
while pipelines report already validated paths and lifecycle events.
"""

from __future__ import annotations

import copy
import ipaddress
import json
import math
import os
import socket
import threading
import time
import uuid
from collections.abc import Mapping
from dataclasses import asdict, is_dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from .._project_config import read_project_env

from .cfx import dashboard_snapshot
from .dashboard import dashboard_html
from .performance import load_monitor_snapshot, snapshot_to_payload
from .sampling import PerformanceSamplingService

API_PREFIX = "/api/v1"
STATE_SCHEMA_VERSION = "engine_agent.turbine.monitor.state.v1"
SNAPSHOT_SCHEMA_VERSION = "engine_agent.turbine.monitor.snapshot.v1"
CASE_DETAIL_SCHEMA_VERSION = "engine_agent.turbine.monitor.case_detail.v1"
ARCHIVE_SCHEMA_VERSION = "engine_agent.turbine.monitor.archive.v1"
DEFAULT_STATE_DIR = Path("runs") / ".monitor"
_ACTIVE_CASE_STATUSES = {"pending", "running", "solving", "postprocessing"}
_TERMINAL_SAMPLING_STATUSES = {"complete", "error", "stale", "disabled"}
_TRANSIENT_PERFORMANCE_FIELDS = {"residual_records", "x", "series"}

MACHINE_PROFILES: dict[str, dict[str, str]] = {
    "compressor": {
        "ratio_metric": "pressure_ratio",
        "ratio_label": "Pressure ratio",
        "mass_in_metric": "mass_in",
        "mass_out_metric": "mass_out",
        "ratio_source_metric": "pressure_ratio",
        "efficiency_metric": "efficiency",
    },
    "turbine": {
        "ratio_metric": "expansion_ratio",
        "ratio_label": "Expansion ratio",
        "mass_in_metric": "mass_in",
        "mass_out_metric": "mass_ex",
        "ratio_source_metric": "er",
        "efficiency_metric": "eff_is",
    },
}


class MonitorContractError(ValueError):
    """A request violates the local monitor contract."""


class MonitorNotFoundError(MonitorContractError):
    """A requested run or case has not been registered."""


class MonitorConflictError(MonitorContractError):
    """An identity is already registered with incompatible immutable data."""


def validate_loopback_host(host: str) -> str:
    """Return a normalized host after rejecting non-loopback bindings."""

    normalized = str(host).strip()
    if not normalized:
        raise ValueError("dashboard host must not be empty")
    if normalized.casefold() == "localhost":
        return "localhost"
    candidate = normalized.strip("[]")
    try:
        address = ipaddress.ip_address(candidate)
    except ValueError as exc:
        raise ValueError(
            "dashboard host must be localhost or a loopback IP address"
        ) from exc
    if not address.is_loopback:
        raise ValueError("dashboard may bind only to a loopback address")
    return candidate


def _required_text(value: object, field: str) -> str:
    text = str(value).strip() if value is not None else ""
    if not text:
        raise MonitorContractError(f"{field} must not be empty")
    if len(text) > 256:
        raise MonitorContractError(f"{field} is too long")
    return text


def _machine_type(value: object) -> str:
    machine_type = _required_text(value, "machine_type").casefold()
    if machine_type not in MACHINE_PROFILES:
        choices = ", ".join(sorted(MACHINE_PROFILES))
        raise MonitorContractError(f"machine_type must be one of: {choices}")
    return machine_type


def _json_value(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return _json_value(asdict(value))
    if isinstance(value, Path):
        return str(value)
    if value is None or isinstance(value, (str, int, bool)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Mapping):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_value(item) for item in value]
    raise MonitorContractError(
        f"monitor payload contains a non-JSON value: {type(value).__name__}"
    )


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"non-standard JSON constant is not allowed: {value}")


def _compact_performance(value: object | None) -> dict[str, Any]:
    """Keep scalar sampling state while dropping transient curve arrays."""

    performance = _mapping(value, "performance")
    return {
        key: item
        for key, item in performance.items()
        if key not in _TRANSIENT_PERFORMANCE_FIELDS
    }


def _sampling_summary(value: Mapping[str, Any]) -> dict[str, Any]:
    """Reduce a live sampler payload to the fields allowed in snapshots/state."""

    summary = {
        key: _json_value(value.get(key))
        for key in (
            "status",
            "source",
            "csv_path",
            "png_path",
            "updated_at",
            "row_count",
            "sampled_count",
            "error",
            "csv_published",
            "png_published",
        )
        if key in value
    }
    latest: dict[str, dict[str, Any]] = {}
    raw_series = value.get("series")
    if isinstance(raw_series, list):
        for raw_item in raw_series:
            if not isinstance(raw_item, Mapping):
                continue
            name = str(raw_item.get("name") or raw_item.get("header") or "").strip()
            if not name:
                continue
            latest_value = raw_item.get("latest")
            if latest_value is None:
                values = raw_item.get("values")
                if isinstance(values, list):
                    latest_value = next(
                        (item for item in reversed(values) if item is not None),
                        None,
                    )
            latest[name] = {
                "value": _json_value(latest_value),
                "unit": str(raw_item.get("unit") or ""),
            }
    if latest:
        summary["latest"] = latest
    return summary


def _mapping(value: object | None, field: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise MonitorContractError(f"{field} must be a JSON object")
    resolved = _json_value(value)
    assert isinstance(resolved, dict)
    return resolved


def _resolved_root(value: str | os.PathLike[str]) -> Path:
    if not isinstance(value, (str, os.PathLike)):
        raise MonitorContractError("run_root must be a path")
    raw = Path(value).expanduser()
    return raw.resolve(strict=False)


def _path_within_root(
    run_root: Path,
    value: object,
    field: str,
) -> str | list[str] | None:
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        return [
            str(_path_within_root(run_root, item, field))
            for item in value
            if item is not None
        ]
    if not isinstance(value, (str, os.PathLike)):
        raise MonitorContractError(f"paths.{field} must be a path or path list")
    candidate = Path(value).expanduser()
    if not candidate.is_absolute():
        candidate = run_root / candidate
    candidate = candidate.resolve(strict=False)
    if not candidate.is_relative_to(run_root):
        raise MonitorContractError(
            f"reported path escapes run_root: paths.{field}={candidate}"
        )
    return str(candidate)


def _normalized_paths(
    run_root: Path,
    paths: object | None,
) -> dict[str, Any]:
    if paths is None:
        return {}
    if not isinstance(paths, Mapping):
        raise MonitorContractError("paths must be a JSON object")
    normalized: dict[str, Any] = {}
    for raw_name, value in paths.items():
        name = _required_text(raw_name, "path name")
        normalized[name] = _path_within_root(run_root, value, name)
    return normalized


class MonitorStateStore:
    """Thread-safe run registry with atomic JSON persistence."""

    def __init__(
        self,
        state_dir: str | os.PathLike[str] | None = None,
        *,
        clock: Any = time.time,
    ) -> None:
        self.state_dir = _resolved_root(state_dir or DEFAULT_STATE_DIR)
        self.state_file = self.state_dir / "state.json"
        self._clock = clock
        self._lock = threading.RLock()
        self._runs: dict[tuple[str, str], dict[str, Any]] = {}
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self._load()

    def register_run(
        self,
        *,
        machine_type: str,
        run_id: str,
        run_root: str | os.PathLike[str],
        metadata: Mapping[str, Any] | None = None,
        reset: bool = False,
    ) -> dict[str, Any]:
        machine = _machine_type(machine_type)
        normalized_run_id = _required_text(run_id, "run_id")
        if not isinstance(reset, bool):
            raise MonitorContractError("reset must be a boolean")
        root = _resolved_root(run_root)
        now = float(self._clock())
        key = (machine, normalized_run_id)
        with self._lock:
            current = self._runs.get(key)
            if current is not None:
                if Path(current["run_root"]) != root:
                    raise MonitorConflictError(
                        "run identity is already registered with a different run_root"
                    )
                if reset:
                    current.update(
                        {
                            "status": "running",
                            "message": "",
                            "metadata": _mapping(metadata, "metadata"),
                            "summary": {},
                            "registered_at": now,
                            "updated_at": now,
                            "finished_at": None,
                            "cases": {},
                        }
                    )
                elif metadata is not None:
                    current["metadata"].update(_mapping(metadata, "metadata"))
                current["updated_at"] = now
            else:
                current = {
                    "machine_type": machine,
                    "run_id": normalized_run_id,
                    "run_root": str(root),
                    "profile": copy.deepcopy(MACHINE_PROFILES[machine]),
                    "status": "running",
                    "message": "",
                    "metadata": _mapping(metadata, "metadata"),
                    "summary": {},
                    "registered_at": now,
                    "updated_at": now,
                    "finished_at": None,
                    "cases": {},
                }
                self._runs[key] = current
            self._persist_locked()
            return self._public_run_locked(current)

    def register_case(
        self,
        *,
        machine_type: str,
        run_id: str,
        geometry_case_id: str,
        condition_id: str,
        stage: str = "CFD",
        label: str | None = None,
        status: str = "pending",
        message: str = "",
        paths: Mapping[str, Any] | None = None,
        operating_condition: Mapping[str, Any] | None = None,
        performance: Mapping[str, Any] | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        machine, normalized_run_id, geometry_id, condition = self._case_identity(
            machine_type, run_id, geometry_case_id, condition_id
        )
        now = float(self._clock())
        with self._lock:
            run = self._require_run_locked(machine, normalized_run_id)
            run_root = Path(run["run_root"])
            case_key = (geometry_id, condition)
            current = run["cases"].get(case_key)
            if current is None:
                current = {
                    "machine_type": machine,
                    "run_id": normalized_run_id,
                    "geometry_case_id": geometry_id,
                    "condition_id": condition,
                    "label": str(label).strip() if label is not None else condition,
                    "stage": _required_text(stage, "stage"),
                    "status": _required_text(status, "status"),
                    "message": str(message),
                    "paths": _normalized_paths(run_root, paths),
                    "operating_condition": _mapping(
                        operating_condition, "operating_condition"
                    ),
                    "performance": _compact_performance(performance),
                    "metadata": _mapping(metadata, "metadata"),
                    "assessment": {},
                    "acceptance_status": "not_assessed",
                    "rejection_reason": None,
                    "registered_at": now,
                    "updated_at": now,
                }
                run["cases"][case_key] = current
            else:
                current["stage"] = _required_text(stage, "stage")
                current["status"] = _required_text(status, "status")
                current["message"] = str(message)
                if label is not None:
                    current["label"] = str(label).strip()
                if paths is not None:
                    current["paths"].update(_normalized_paths(run_root, paths))
                if operating_condition is not None:
                    current["operating_condition"].update(
                        _mapping(operating_condition, "operating_condition")
                    )
                if performance is not None:
                    current["performance"].update(_compact_performance(performance))
                if metadata is not None:
                    current["metadata"].update(_mapping(metadata, "metadata"))
                current["updated_at"] = now
            run["updated_at"] = now
            self._persist_locked()
            return copy.deepcopy(current)

    def update_case(
        self,
        *,
        machine_type: str,
        run_id: str,
        geometry_case_id: str,
        condition_id: str,
        status: str | None = None,
        message: str | None = None,
        stage: str | None = None,
        paths: Mapping[str, Any] | None = None,
        operating_condition: Mapping[str, Any] | None = None,
        performance: Mapping[str, Any] | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        machine, normalized_run_id, geometry_id, condition = self._case_identity(
            machine_type, run_id, geometry_case_id, condition_id
        )
        now = float(self._clock())
        with self._lock:
            run = self._require_run_locked(machine, normalized_run_id)
            case = self._require_case_locked(run, geometry_id, condition)
            if status is not None:
                case["status"] = _required_text(status, "status")
            if message is not None:
                case["message"] = str(message)
            if stage is not None:
                case["stage"] = _required_text(stage, "stage")
            if paths is not None:
                case["paths"].update(_normalized_paths(Path(run["run_root"]), paths))
            for field, value in (
                ("operating_condition", operating_condition),
                ("metadata", metadata),
            ):
                if value is not None:
                    case[field].update(_mapping(value, field))
            if performance is not None:
                case["performance"].update(_compact_performance(performance))
            case["updated_at"] = now
            run["updated_at"] = now
            self._persist_locked()
            return copy.deepcopy(case)

    def submit_assessment(
        self,
        *,
        machine_type: str,
        run_id: str,
        geometry_case_id: str,
        condition_id: str,
        assessment: Mapping[str, Any] | Any,
        accepted: bool | None = None,
        rejection_reason: str | None = None,
    ) -> dict[str, Any]:
        machine, normalized_run_id, geometry_id, condition = self._case_identity(
            machine_type, run_id, geometry_case_id, condition_id
        )
        assessment_data = _mapping(
            asdict(assessment) if is_dataclass(assessment) else assessment,
            "assessment",
        )
        inferred = accepted
        if inferred is None:
            candidate = assessment_data.get("accepted", assessment_data.get("passed"))
            if isinstance(candidate, bool):
                inferred = candidate
        if inferred is not None and not isinstance(inferred, bool):
            raise MonitorContractError("accepted must be true, false, or null")
        reason = rejection_reason
        if reason is None and inferred is False:
            candidate_reason = assessment_data.get("failure_reason")
            reason = str(candidate_reason) if candidate_reason else None
        now = float(self._clock())
        with self._lock:
            run = self._require_run_locked(machine, normalized_run_id)
            case = self._require_case_locked(run, geometry_id, condition)
            case["assessment"] = assessment_data
            case["acceptance_status"] = (
                "accepted"
                if inferred is True
                else "rejected" if inferred is False else "not_assessed"
            )
            case["rejection_reason"] = str(reason) if reason else None
            case["updated_at"] = now
            run["updated_at"] = now
            self._persist_locked()
            return copy.deepcopy(case)

    def finish_run(
        self,
        *,
        machine_type: str,
        run_id: str,
        status: str = "success",
        message: str = "",
        summary: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        machine = _machine_type(machine_type)
        normalized_run_id = _required_text(run_id, "run_id")
        now = float(self._clock())
        with self._lock:
            run = self._require_run_locked(machine, normalized_run_id)
            run["status"] = _required_text(status, "status")
            run["message"] = str(message)
            run["summary"] = _mapping(summary, "summary")
            run["updated_at"] = now
            run["finished_at"] = now
            self._persist_locked()
            return self._public_run_locked(run)

    def snapshot(
        self,
        *,
        machine_type: str | None = None,
        run_id: str | None = None,
    ) -> dict[str, Any]:
        machine_filter = _machine_type(machine_type) if machine_type else None
        run_filter = _required_text(run_id, "run_id") if run_id else None
        with self._lock:
            runs = [
                self._public_run_locked(run)
                for (machine, current_run_id), run in self._runs.items()
                if (machine_filter is None or machine == machine_filter)
                and (run_filter is None or current_run_id == run_filter)
            ]
        runs.sort(
            key=lambda item: (
                float(item.get("updated_at") or 0.0),
                float(item.get("registered_at") or 0.0),
            ),
            reverse=True,
        )
        machines: list[dict[str, Any]] = []
        for machine in MACHINE_PROFILES:
            machine_runs = [run for run in runs if run["machine_type"] == machine]
            if machine_runs:
                machines.append(
                    {
                        "machine_type": machine,
                        "profile": copy.deepcopy(MACHINE_PROFILES[machine]),
                        "runs": machine_runs,
                    }
                )
        flat_cases = [case for run in runs for case in run["cases"]]
        return {
            "schema_version": SNAPSHOT_SCHEMA_VERSION,
            "generated_at": float(self._clock()),
            "machines": machines,
            "runs": runs,
            "summary": {
                "run_count": len(runs),
                "case_count": len(flat_cases),
                "accepted_count": sum(
                    case["acceptance_status"] == "accepted" for case in flat_cases
                ),
                "rejected_count": sum(
                    case["acceptance_status"] == "rejected" for case in flat_cases
                ),
                "error_count": sum(case["status"] == "error" for case in flat_cases),
            },
        }

    def get_run(self, *, machine_type: str, run_id: str) -> dict[str, Any]:
        """Return one detached run after applying the public snapshot contract."""

        machine = _machine_type(machine_type)
        normalized_run_id = _required_text(run_id, "run_id")
        with self._lock:
            return self._public_run_locked(
                self._require_run_locked(machine, normalized_run_id)
            )

    def get_case(
        self,
        *,
        machine_type: str,
        run_id: str,
        geometry_case_id: str,
        condition_id: str,
    ) -> dict[str, Any]:
        """Return one detached case plus its validated run root."""

        machine, normalized_run_id, geometry_id, condition = self._case_identity(
            machine_type, run_id, geometry_case_id, condition_id
        )
        with self._lock:
            run = self._require_run_locked(machine, normalized_run_id)
            case = copy.deepcopy(self._require_case_locked(run, geometry_id, condition))
            return {
                "run_root": run["run_root"],
                "profile": copy.deepcopy(run["profile"]),
                "case": case,
            }

    @staticmethod
    def _case_identity(
        machine_type: object,
        run_id: object,
        geometry_case_id: object,
        condition_id: object,
    ) -> tuple[str, str, str, str]:
        return (
            _machine_type(machine_type),
            _required_text(run_id, "run_id"),
            _required_text(geometry_case_id, "geometry_case_id"),
            _required_text(condition_id, "condition_id"),
        )

    def _require_run_locked(
        self,
        machine_type: str,
        run_id: str,
    ) -> dict[str, Any]:
        run = self._runs.get((machine_type, run_id))
        if run is None:
            raise MonitorNotFoundError(
                f"monitor run is not registered: {machine_type}/{run_id}"
            )
        return run

    @staticmethod
    def _require_case_locked(
        run: dict[str, Any],
        geometry_case_id: str,
        condition_id: str,
    ) -> dict[str, Any]:
        case = run["cases"].get((geometry_case_id, condition_id))
        if case is None:
            raise MonitorNotFoundError(
                "monitor case is not registered: " f"{geometry_case_id}/{condition_id}"
            )
        return case

    def _public_run_locked(self, run: dict[str, Any]) -> dict[str, Any]:
        cases = [copy.deepcopy(case) for case in run["cases"].values()]
        for case in cases:
            case["performance"] = _compact_performance(case.get("performance"))
        stage_names = list(dict.fromkeys(case["stage"] for case in cases))
        public = {
            key: copy.deepcopy(value) for key, value in run.items() if key != "cases"
        }
        public["cases"] = cases
        public["stages"] = [
            {
                "stage": stage,
                "cases": [case for case in cases if case["stage"] == stage],
            }
            for stage in stage_names
        ]
        public["case_summary"] = {
            "total": len(cases),
            "accepted": sum(case["acceptance_status"] == "accepted" for case in cases),
            "rejected": sum(case["acceptance_status"] == "rejected" for case in cases),
            "errors": sum(case["status"] == "error" for case in cases),
        }
        return public

    def _state_payload_locked(self) -> dict[str, Any]:
        runs: list[dict[str, Any]] = []
        for run in self._runs.values():
            item = {
                key: copy.deepcopy(value)
                for key, value in run.items()
                if key != "cases"
            }
            item["cases"] = [
                {
                    **copy.deepcopy(case),
                    "performance": _compact_performance(case.get("performance")),
                }
                for case in run["cases"].values()
            ]
            runs.append(item)
        return {
            "schema_version": STATE_SCHEMA_VERSION,
            "saved_at": float(self._clock()),
            "runs": runs,
        }

    def _persist_locked(self) -> None:
        payload = self._state_payload_locked()
        temporary = self.state_file.with_name(
            f".{self.state_file.name}.{uuid.uuid4().hex}.tmp"
        )
        try:
            with temporary.open("x", encoding="utf-8", newline="\n") as handle:
                json.dump(
                    _json_value(payload),
                    handle,
                    ensure_ascii=False,
                    indent=2,
                    allow_nan=False,
                )
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.state_file)
        finally:
            if temporary.exists():
                temporary.unlink()

    def _load(self) -> None:
        if not self.state_file.is_file():
            return
        try:
            payload = json.loads(
                self.state_file.read_text(encoding="utf-8"),
                parse_constant=_reject_json_constant,
            )
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            raise MonitorContractError(
                f"monitor state is unreadable: {self.state_file}"
            ) from exc
        if (
            not isinstance(payload, dict)
            or payload.get("schema_version") != STATE_SCHEMA_VERSION
        ):
            raise MonitorContractError("unsupported monitor state schema")
        raw_runs = payload.get("runs")
        if not isinstance(raw_runs, list):
            raise MonitorContractError("monitor state runs must be a list")
        removed_transient_data = False
        for raw_run in raw_runs:
            if not isinstance(raw_run, dict):
                raise MonitorContractError("monitor state run must be an object")
            machine = _machine_type(raw_run.get("machine_type"))
            run_id = _required_text(raw_run.get("run_id"), "run_id")
            run_root = _resolved_root(raw_run.get("run_root"))
            key = (machine, run_id)
            if key in self._runs:
                raise MonitorContractError("monitor state contains duplicate runs")
            run = {
                "machine_type": machine,
                "run_id": run_id,
                "run_root": str(run_root),
                "profile": copy.deepcopy(MACHINE_PROFILES[machine]),
                "status": _required_text(raw_run.get("status", "running"), "status"),
                "message": str(raw_run.get("message") or ""),
                "metadata": _mapping(raw_run.get("metadata"), "metadata"),
                "summary": _mapping(raw_run.get("summary"), "summary"),
                "registered_at": float(raw_run.get("registered_at") or self._clock()),
                "updated_at": float(raw_run.get("updated_at") or self._clock()),
                "finished_at": raw_run.get("finished_at"),
                "cases": {},
            }
            raw_cases = raw_run.get("cases", [])
            if not isinstance(raw_cases, list):
                raise MonitorContractError("monitor state cases must be a list")
            for raw_case in raw_cases:
                if not isinstance(raw_case, dict):
                    raise MonitorContractError("monitor state case must be an object")
                geometry_id = _required_text(
                    raw_case.get("geometry_case_id"), "geometry_case_id"
                )
                condition = _required_text(raw_case.get("condition_id"), "condition_id")
                case_key = (geometry_id, condition)
                if case_key in run["cases"]:
                    raise MonitorContractError("monitor state contains duplicate cases")
                raw_performance = _mapping(raw_case.get("performance"), "performance")
                removed_transient_data = removed_transient_data or any(
                    key in raw_performance for key in _TRANSIENT_PERFORMANCE_FIELDS
                )
                case = {
                    "machine_type": machine,
                    "run_id": run_id,
                    "geometry_case_id": geometry_id,
                    "condition_id": condition,
                    "label": str(raw_case.get("label") or condition),
                    "stage": _required_text(raw_case.get("stage", "CFD"), "stage"),
                    "status": _required_text(
                        raw_case.get("status", "pending"), "status"
                    ),
                    "message": str(raw_case.get("message") or ""),
                    "paths": _normalized_paths(run_root, raw_case.get("paths")),
                    "operating_condition": _mapping(
                        raw_case.get("operating_condition"),
                        "operating_condition",
                    ),
                    "performance": _compact_performance(raw_performance),
                    "metadata": _mapping(raw_case.get("metadata"), "metadata"),
                    "assessment": _mapping(raw_case.get("assessment"), "assessment"),
                    "acceptance_status": str(
                        raw_case.get("acceptance_status") or "not_assessed"
                    ),
                    "rejection_reason": (
                        str(raw_case["rejection_reason"])
                        if raw_case.get("rejection_reason")
                        else None
                    ),
                    "registered_at": float(
                        raw_case.get("registered_at") or self._clock()
                    ),
                    "updated_at": float(raw_case.get("updated_at") or self._clock()),
                }
                run["cases"][(geometry_id, condition)] = case
            self._runs[key] = run
        if removed_transient_data:
            self._persist_locked()


class _DashboardHttpServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class _DashboardHttpServerV6(_DashboardHttpServer):
    address_family = socket.AF_INET6


class DashboardService:
    """Loopback HTTP façade over :class:`MonitorStateStore`."""

    def __init__(
        self,
        host: str = "127.0.0.1",
        port: int = 8765,
        *,
        state_dir: str | os.PathLike[str] | None = None,
        store: MonitorStateStore | None = None,
        open_browser: bool = False,
        sampler: PerformanceSamplingService | None = None,
    ) -> None:
        self.host = validate_loopback_host(host)
        self.port = int(port)
        if not 0 <= self.port <= 65535:
            raise ValueError("dashboard port must be in [0, 65535]")
        self.store = store or MonitorStateStore(state_dir)
        self.open_browser = bool(open_browser)
        self._browser_opened = False
        self.sampler = sampler
        self._sampling_registered: set[str] = set()
        self._sampling_lock = threading.RLock()
        self._archive_condition = threading.Condition(threading.RLock())
        self._viewer_last_seen: dict[str, float] = {}
        self._archives: dict[tuple[str, str], dict[str, Any]] = {}
        self._archive_pending_viewers: dict[tuple[str, str], set[str]] = {}
        self._archive_acknowledged_viewers: dict[tuple[str, str], set[str]] = {}
        handler = self._handler_type()
        server_type = (
            _DashboardHttpServerV6 if ":" in self.host else _DashboardHttpServer
        )
        self._server = server_type((self.host, self.port), handler)
        self._thread: threading.Thread | None = None

    @property
    def url(self) -> str:
        host = f"[{self.host}]" if ":" in self.host else self.host
        return f"http://{host}:{self._server.server_address[1]}"

    @property
    def is_alive(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def start(self) -> "DashboardService":
        if self.is_alive:
            return self
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name="engine-agent-dashboard",
            daemon=True,
        )
        self._thread.start()
        self._open_browser_once()
        return self

    def serve_forever(self) -> None:
        self._open_browser_once()
        self._server.serve_forever()

    def _open_browser_once(self) -> None:
        if not self.open_browser or self._browser_opened:
            return
        import webbrowser

        webbrowser.open(self.url)
        self._browser_opened = True

    def stop(self) -> None:
        thread = self._thread
        if thread is not None and thread.is_alive():
            self._server.shutdown()
            thread.join(timeout=3.0)
        self._server.server_close()
        if self.sampler is not None:
            self.sampler.stop(timeout=3.0)
        self._thread = None

    def sampling_warnings(self) -> list[str]:
        """Return terminal live-sampling errors without affecting run state."""

        sampler = self.sampler
        if sampler is None:
            return []
        warnings: list[str] = []
        for sampling_id in sorted(self._sampling_registered):
            snapshot = sampler.snapshot(sampling_id)
            status = str(snapshot.get("status") or "").casefold()
            if status not in {"error", "stale", "disabled"}:
                continue
            detail = str(snapshot.get("error") or "").strip()
            warnings.append(
                f"Dashboard sampling for {sampling_id} ended with {status}"
                + (f": {detail}" if detail else "")
            )
        return warnings

    def snapshot(
        self,
        *,
        machine_type: str | None = None,
        run_id: str | None = None,
    ) -> dict[str, Any]:
        """Return the lightweight registry with live sampling summaries overlaid."""

        snapshot = self.store.snapshot(
            machine_type=machine_type,
            run_id=run_id,
        )
        with self._archive_condition:
            snapshot["available_archives"] = [
                {
                    "machine_type": key[0],
                    "run_id": key[1],
                    "archived_at": archive.get("archived_at"),
                }
                for key, archive in sorted(
                    self._archives.items(),
                    key=lambda item: float(item[1].get("archived_at") or 0.0),
                    reverse=True,
                )
            ]
        sampler = self.sampler
        if sampler is None:
            return snapshot
        for run in snapshot.get("runs", []):
            for case in run.get("cases", []):
                sampling_id = self._sampling_id(case)
                if sampling_id not in self._sampling_registered:
                    continue
                performance = dict(case.get("performance") or {})
                performance.update(_sampling_summary(sampler.snapshot(sampling_id)))
                case["performance"] = performance
        return snapshot

    def case_detail(
        self,
        *,
        machine_type: str,
        run_id: str,
        geometry_case_id: str,
        condition_id: str,
    ) -> dict[str, Any]:
        """Load bounded residual, log, and performance detail for one case."""

        record = self.store.get_case(
            machine_type=machine_type,
            run_id=run_id,
            geometry_case_id=geometry_case_id,
            condition_id=condition_id,
        )
        case = record["case"]
        return {
            "schema_version": CASE_DETAIL_SCHEMA_VERSION,
            "generated_at": float(time.time()),
            "profile": record["profile"],
            "case": case,
            "residual": self._residual_detail(record),
            "performance": self._performance_detail(record),
        }

    def register_viewer(self, viewer_id: str | None) -> bool:
        """Record one browser heartbeat used by owned-service shutdown."""

        normalized = self._normalize_viewer_id(viewer_id)
        if normalized is None:
            return False
        with self._archive_condition:
            now = time.monotonic()
            self._viewer_last_seen[normalized] = now
            stale_before = now - 120.0
            self._viewer_last_seen = {
                key: seen
                for key, seen in self._viewer_last_seen.items()
                if seen >= stale_before
            }
        return True

    def publish_archive(
        self,
        *,
        machine_type: str,
        run_id: str,
        viewer_active_seconds: float = 10.0,
    ) -> dict[str, Any]:
        """Build one complete in-memory run archive for offline browser use."""

        machine = _machine_type(machine_type)
        normalized_run_id = _required_text(run_id, "run_id")
        key = (machine, normalized_run_id)
        with self._archive_condition:
            current = self._archives.get(key)
            if current is not None:
                return copy.deepcopy(current)

        run = self.store.get_run(machine_type=machine, run_id=normalized_run_id)
        details = [
            self.case_detail(
                machine_type=machine,
                run_id=normalized_run_id,
                geometry_case_id=case["geometry_case_id"],
                condition_id=case["condition_id"],
            )
            for case in run.get("cases", [])
        ]
        archived_at = time.time()
        archive = _json_value(
            {
                "schema_version": ARCHIVE_SCHEMA_VERSION,
                "archive": True,
                "archived_at": archived_at,
                "machine_type": machine,
                "run_id": normalized_run_id,
                "run": run,
                "cases": details,
            }
        )
        assert isinstance(archive, dict)
        with self._archive_condition:
            current = self._archives.get(key)
            if current is None:
                now = time.monotonic()
                recent_after = now - max(0.0, float(viewer_active_seconds))
                self._archive_pending_viewers[key] = {
                    viewer_id
                    for viewer_id, last_seen in self._viewer_last_seen.items()
                    if last_seen >= recent_after
                }
                self._archive_acknowledged_viewers[key] = set()
                self._archives[key] = copy.deepcopy(archive)
                self._archive_condition.notify_all()
                current = archive
            return copy.deepcopy(current)

    def archive(
        self,
        *,
        machine_type: str,
        run_id: str,
        viewer_id: str | None = None,
    ) -> dict[str, Any] | None:
        """Return a published archive without creating one implicitly."""

        key = (_machine_type(machine_type), _required_text(run_id, "run_id"))
        normalized_viewer = self._normalize_viewer_id(viewer_id)
        if normalized_viewer is not None:
            self.register_viewer(normalized_viewer)
        with self._archive_condition:
            archive = self._archives.get(key)
            if archive is None:
                return None
            if normalized_viewer is not None and normalized_viewer not in (
                self._archive_acknowledged_viewers.get(key) or set()
            ):
                self._archive_pending_viewers.setdefault(key, set()).add(
                    normalized_viewer
                )
            return copy.deepcopy(archive)

    def acknowledge_archive(
        self,
        *,
        machine_type: str,
        run_id: str,
        viewer_id: str | None,
    ) -> bool:
        """Confirm that one page cached the run archive."""

        key = (_machine_type(machine_type), _required_text(run_id, "run_id"))
        normalized_viewer = self._normalize_viewer_id(viewer_id)
        if normalized_viewer is None:
            return False
        with self._archive_condition:
            if key not in self._archives:
                return False
            self._archive_acknowledged_viewers.setdefault(key, set()).add(
                normalized_viewer
            )
            self._archive_condition.notify_all()
            return True

    def wait_for_archive_delivery(
        self,
        *,
        machine_type: str,
        run_id: str,
        timeout: float = 30.0,
    ) -> bool:
        """Wait until every viewer active at publication acknowledges."""

        key = (_machine_type(machine_type), _required_text(run_id, "run_id"))
        deadline = time.monotonic() + max(0.0, float(timeout))
        with self._archive_condition:
            while not self._archive_delivery_complete_locked(key):
                remaining = deadline - time.monotonic()
                if remaining <= 0.0:
                    return False
                self._archive_condition.wait(remaining)
            return True

    def pending_archive_viewer_ids(
        self,
        *,
        machine_type: str,
        run_id: str,
    ) -> tuple[str, ...]:
        key = (_machine_type(machine_type), _required_text(run_id, "run_id"))
        with self._archive_condition:
            return tuple(
                sorted(
                    self._archive_pending_viewers.get(key, set())
                    - self._archive_acknowledged_viewers.get(key, set())
                )
            )

    @staticmethod
    def _normalize_viewer_id(viewer_id: str | None) -> str | None:
        if viewer_id is None:
            return None
        normalized = str(viewer_id).strip()
        if not normalized or len(normalized) > 128:
            return None
        return normalized

    def _archive_delivery_complete_locked(self, key: tuple[str, str]) -> bool:
        return self._archive_pending_viewers.get(key, set()).issubset(
            self._archive_acknowledged_viewers.get(key, set())
        )

    @staticmethod
    def _registered_path(record: Mapping[str, Any], field: str) -> Path | None:
        case = record["case"]
        paths = case.get("paths") or {}
        value = paths.get(field) if isinstance(paths, Mapping) else None
        if not value:
            return None
        run_root = Path(record["run_root"]).resolve(strict=False)
        candidate = Path(value).resolve(strict=False)
        if not candidate.is_relative_to(run_root):
            raise MonitorContractError(
                f"stored path escapes run_root: paths.{field}={candidate}"
            )
        return candidate

    def _residual_detail(self, record: Mapping[str, Any]) -> dict[str, Any]:
        case = record["case"]
        active = str(case.get("status") or "").casefold() in _ACTIVE_CASE_STATUSES
        out_file = self._registered_path(record, "out_file")
        empty: dict[str, Any] = {
            "status": "waiting" if active else "unavailable",
            "path": str(out_file) if out_file is not None else None,
            "exists": False,
            "size": 0,
            "mtime": None,
            "start_position": 0,
            "record_count": 0,
            "records": [],
            "log_tail": "",
            "error": None,
        }
        if out_file is None:
            empty["error"] = "out_file is not registered"
            return empty
        if not out_file.is_file():
            empty["status"] = "waiting" if active else "missing"
            empty["error"] = f"registered out_file does not exist: {out_file}"
            return empty
        try:
            payload = dashboard_snapshot(out_file)
            records = payload.get("records")
            record_count = len(records) if isinstance(records, list) else 0
            payload["record_count"] = record_count
            payload["status"] = (
                "ready" if record_count else "waiting" if active else "empty"
            )
            return _json_value(payload)
        except Exception as exc:
            empty["status"] = "error"
            empty["exists"] = True
            empty["error"] = str(exc) or exc.__class__.__name__
            return empty

    def _performance_detail(self, record: Mapping[str, Any]) -> dict[str, Any]:
        case = record["case"]
        sampling_id = self._sampling_id(case)
        active = str(case.get("status") or "").casefold() in _ACTIVE_CASE_STATUSES
        summary = _compact_performance(case.get("performance"))
        live: dict[str, Any] | None = None
        if self.sampler is not None and sampling_id in self._sampling_registered:
            live = self.sampler.snapshot(sampling_id)
            if active:
                payload = copy.deepcopy(live)
                payload["summary"] = summary
                return _json_value(payload)

        csv_path = self._registered_path(record, "performance_history_csv")
        png_path = self._registered_path(record, "performance_history_png")
        if csv_path is not None and csv_path.is_file():
            try:
                payload = snapshot_to_payload(load_monitor_snapshot(csv_path))
                payload.update(
                    {
                        "status": "complete",
                        "source": str(csv_path),
                        "csv_path": str(csv_path),
                        "png_path": str(png_path) if png_path is not None else None,
                        "csv_published": True,
                        "png_published": bool(png_path and png_path.is_file()),
                        "updated_at": csv_path.stat().st_mtime,
                        "error": None,
                        "summary": summary,
                    }
                )
                return _json_value(payload)
            except Exception as exc:
                return self._empty_performance_detail(
                    status="error",
                    error=(
                        "performance_history.csv could not be parsed: "
                        + (str(exc) or exc.__class__.__name__)
                    ),
                    csv_path=csv_path,
                    png_path=png_path,
                    summary=summary,
                )

        if live is not None:
            payload = copy.deepcopy(live)
            payload["summary"] = summary
            if (
                csv_path is not None
                and not csv_path.is_file()
                and not payload.get("error")
            ):
                payload["error"] = (
                    f"registered performance history does not exist: {csv_path}"
                )
            return _json_value(payload)

        disabled = (case.get("metadata") or {}).get("performance_enabled") is False
        if disabled:
            return self._empty_performance_detail(
                status="disabled",
                error="performance sampling is disabled for this case",
                csv_path=csv_path,
                png_path=png_path,
                summary=summary,
            )
        if csv_path is not None:
            return self._empty_performance_detail(
                status="waiting" if active else "missing",
                error=f"registered performance history does not exist: {csv_path}",
                csv_path=csv_path,
                png_path=png_path,
                summary=summary,
            )
        return self._empty_performance_detail(
            status="waiting" if active else "unavailable",
            error=(
                "performance data is waiting for the live sampler"
                if active
                else "performance_history_csv is not registered"
            ),
            csv_path=None,
            png_path=png_path,
            summary=summary,
        )

    @staticmethod
    def _empty_performance_detail(
        *,
        status: str,
        error: str,
        csv_path: Path | None,
        png_path: Path | None,
        summary: Mapping[str, Any],
    ) -> dict[str, Any]:
        return {
            "status": status,
            "source": None,
            "csv_path": str(csv_path) if csv_path is not None else None,
            "png_path": str(png_path) if png_path is not None else None,
            "csv_published": bool(csv_path and csv_path.is_file()),
            "png_published": bool(png_path and png_path.is_file()),
            "updated_at": None,
            "row_count": 0,
            "sampled_count": 0,
            "x": {"name": "", "unit": "", "values": []},
            "series": [],
            "error": error,
            "summary": dict(summary),
        }

    def __enter__(self) -> "DashboardService":
        return self.start()

    def __exit__(self, *exc_info: object) -> None:
        self.stop()

    def _handler_type(self) -> type[BaseHTTPRequestHandler]:
        store = self.store
        service = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                return

            def do_GET(self) -> None:
                parsed = urlparse(self.path)
                if parsed.path in {"", "/"}:
                    viewer_id = uuid.uuid4().hex
                    service.register_viewer(viewer_id)
                    self._send_html(dashboard_html(viewer_id))
                    return
                if parsed.path in {"/health", f"{API_PREFIX}/health"}:
                    self._send_json({"ok": True, "service": "engine-agent-dashboard"})
                    return
                if parsed.path in {"/snapshot", f"{API_PREFIX}/snapshot"}:
                    query = parse_qs(parsed.query)
                    try:
                        service.register_viewer((query.get("viewer_id") or [None])[0])
                        snapshot = service.snapshot(
                            machine_type=(query.get("machine_type") or [None])[0],
                            run_id=(query.get("run_id") or [None])[0],
                        )
                    except MonitorContractError as exc:
                        self._contract_error(exc)
                        return
                    self._send_json({"ok": True, "snapshot": snapshot})
                    return
                if parsed.path in {
                    "/cases/detail",
                    f"{API_PREFIX}/cases/detail",
                }:
                    query = parse_qs(parsed.query)
                    try:
                        service.register_viewer((query.get("viewer_id") or [None])[0])
                        detail = service.case_detail(
                            machine_type=(query.get("machine_type") or [None])[0],
                            run_id=(query.get("run_id") or [None])[0],
                            geometry_case_id=(query.get("geometry_case_id") or [None])[
                                0
                            ],
                            condition_id=(query.get("condition_id") or [None])[0],
                        )
                    except (MonitorContractError, TypeError, ValueError) as exc:
                        self._contract_error(exc)
                        return
                    self._send_json({"ok": True, "detail": detail})
                    return
                if parsed.path in {"/archive", f"{API_PREFIX}/archive"}:
                    query = parse_qs(parsed.query)
                    try:
                        archive = service.archive(
                            machine_type=(query.get("machine_type") or [None])[0],
                            run_id=(query.get("run_id") or [None])[0],
                            viewer_id=(query.get("viewer_id") or [None])[0],
                        )
                    except (MonitorContractError, TypeError, ValueError) as exc:
                        self._contract_error(exc)
                        return
                    if archive is None:
                        self._send_json({"ok": True, "ready": False}, status=202)
                    else:
                        self._send_json({"ok": True, "ready": True, "archive": archive})
                    return
                self._send_json({"ok": False, "error": "not found"}, status=404)

            def do_POST(self) -> None:
                parsed = urlparse(self.path)
                if parsed.path in {
                    "/archive/ack",
                    f"{API_PREFIX}/archive/ack",
                }:
                    try:
                        payload = self._read_json(required=False)
                        query = parse_qs(parsed.query)
                        acknowledged = service.acknowledge_archive(
                            machine_type=(
                                payload.get("machine_type")
                                or (query.get("machine_type") or [None])[0]
                            ),
                            run_id=(
                                payload.get("run_id")
                                or (query.get("run_id") or [None])[0]
                            ),
                            viewer_id=(
                                payload.get("viewer_id")
                                or (query.get("viewer_id") or [None])[0]
                            ),
                        )
                    except (MonitorContractError, TypeError, ValueError) as exc:
                        self._contract_error(exc)
                        return
                    self._send_json(
                        {"ok": acknowledged, "acknowledged": acknowledged},
                        status=200 if acknowledged else 409,
                    )
                    return
                actions = {
                    "/runs/register": (store.register_run, "run"),
                    f"{API_PREFIX}/runs/register": (store.register_run, "run"),
                    "/cases/register": (store.register_case, "case"),
                    f"{API_PREFIX}/cases/register": (store.register_case, "case"),
                    "/cases/update": (store.update_case, "case"),
                    f"{API_PREFIX}/cases/update": (store.update_case, "case"),
                    "/cases/assessment": (store.submit_assessment, "case"),
                    f"{API_PREFIX}/cases/assessment": (
                        store.submit_assessment,
                        "case",
                    ),
                    "/runs/finish": (store.finish_run, "run"),
                    f"{API_PREFIX}/runs/finish": (store.finish_run, "run"),
                }
                action = actions.get(parsed.path)
                if action is None:
                    self._send_json({"ok": False, "error": "not found"}, status=404)
                    return
                try:
                    payload = self._read_json()
                    operation, result_name = action
                    result = operation(**payload)
                    if result_name == "case":
                        service._update_sampling(result)
                except (MonitorContractError, TypeError, ValueError) as exc:
                    self._contract_error(exc)
                    return
                self._send_json({"ok": True, result_name: result})

            def _read_json(self, *, required: bool = True) -> dict[str, Any]:
                try:
                    content_length = int(self.headers.get("Content-Length") or 0)
                except ValueError as exc:
                    raise MonitorContractError("invalid Content-Length") from exc
                if content_length <= 0:
                    if required:
                        raise MonitorContractError("JSON body size is invalid")
                    return {}
                if content_length > 1024 * 1024:
                    raise MonitorContractError("JSON body size is invalid")
                try:
                    payload = json.loads(
                        self.rfile.read(content_length),
                        parse_constant=_reject_json_constant,
                    )
                except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as exc:
                    raise MonitorContractError(
                        "request body must be valid JSON"
                    ) from exc
                if not isinstance(payload, dict):
                    raise MonitorContractError("request body must be a JSON object")
                return payload

            def _contract_error(self, exc: Exception) -> None:
                status = (
                    404
                    if isinstance(exc, MonitorNotFoundError)
                    else 409 if isinstance(exc, MonitorConflictError) else 400
                )
                self._send_json(
                    {"ok": False, "error": str(exc) or exc.__class__.__name__},
                    status=status,
                )

            def _send_html(self, html: str) -> None:
                data = html.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _send_json(self, payload: object, status: int = 200) -> None:
                data = json.dumps(
                    _json_value(payload),
                    ensure_ascii=False,
                    allow_nan=False,
                ).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        return Handler

    @staticmethod
    def _sampling_id(case: Mapping[str, Any]) -> str:
        return "|".join(
            str(case[key])
            for key in (
                "machine_type",
                "run_id",
                "geometry_case_id",
                "condition_id",
            )
        )

    def _update_sampling(self, case: Mapping[str, Any]) -> None:
        sampler = self.sampler
        if sampler is None:
            return
        sampling_id = self._sampling_id(case)
        paths = case.get("paths") or {}
        if not isinstance(paths, Mapping):
            return
        metadata = case.get("metadata") or {}
        if (
            isinstance(metadata, Mapping)
            and metadata.get("performance_enabled") is False
        ):
            return
        source = paths.get("performance_source")
        output_csv = paths.get("performance_history_csv")
        output_png = paths.get("performance_history_png")
        with self._sampling_lock:
            if (
                sampling_id not in self._sampling_registered
                and source
                and output_csv
                and output_png
            ):
                live_root = (
                    self.store.state_dir
                    / "live"
                    / uuid.uuid5(uuid.NAMESPACE_URL, sampling_id).hex
                )
                sampler.register(
                    sampling_id,
                    source,
                    live_root / "performance_history.csv",
                    live_root / "performance_history.png",
                    enabled=True,
                )
                self._sampling_registered.add(sampling_id)
            if sampling_id not in self._sampling_registered:
                return
            status = str(case.get("status") or "").casefold()
            if status in {"running", "solving"}:
                sampler.start_case(sampling_id)
            elif status in {
                "success",
                "error",
                "failed",
                "completed",
                "rejected",
                "accepted",
            }:
                sampler.finish_case(
                    sampling_id,
                    final_source=paths.get("res_file"),
                    wait=False,
                )


def serve_dashboard(
    host: str = "127.0.0.1",
    port: int = 8765,
    *,
    state_dir: str | os.PathLike[str] | None = None,
    open_browser: bool | None = None,
) -> None:
    """Run the persistent dashboard until interrupted by the caller."""

    env = read_project_env()
    tool = env.get("ENGINE_AGENT_TURBINE_MONITOR_CFX_MONDATA_EXE") or None
    if open_browser is None:
        open_browser = _env_bool(env, "ENGINE_AGENT_TURBINE_MONITOR_OPEN_BROWSER", False)
    sampler = (
        PerformanceSamplingService(
            tool,
            interval_seconds=_env_number(
                env,
                "ENGINE_AGENT_TURBINE_MONITOR_PERFORMANCE_INTERVAL_SECONDS",
                3.0,
            ),
            timeout_seconds=_env_number(
                env,
                "ENGINE_AGENT_TURBINE_MONITOR_COMMAND_TIMEOUT_SECONDS",
                30.0,
            ),
            max_dashboard_points=int(
                _env_number(
                    env,
                    "ENGINE_AGENT_TURBINE_MONITOR_MAX_DASHBOARD_POINTS",
                    1500,
                )
            ),
            plot_dpi=int(_env_number(env, "ENGINE_AGENT_TURBINE_MONITOR_PLOT_DPI", 150)),
        )
        if tool is not None
        else None
    )
    service = DashboardService(
        host=host,
        port=port,
        state_dir=state_dir,
        open_browser=open_browser,
        sampler=sampler,
    )
    print(f"EngineAgent turbine dashboard: {service.url}", flush=True)
    try:
        service.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        service.stop()


def _env_number(env: Mapping[str, str], key: str, default: float) -> float:
    raw = env.get(key)
    if raw is None or not raw.strip():
        return float(default)
    try:
        value = float(raw)
    except ValueError as exc:
        raise ValueError(f"{key} must be numeric") from exc
    if not math.isfinite(value) or value <= 0.0:
        raise ValueError(f"{key} must be positive and finite")
    return value


def _env_bool(env: Mapping[str, str], key: str, default: bool) -> bool:
    raw = env.get(key)
    if raw is None or not raw.strip():
        return default
    normalized = raw.strip().casefold()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"{key} must be a boolean")


__all__ = [
    "API_PREFIX",
    "ARCHIVE_SCHEMA_VERSION",
    "CASE_DETAIL_SCHEMA_VERSION",
    "DEFAULT_STATE_DIR",
    "DashboardService",
    "MACHINE_PROFILES",
    "MonitorConflictError",
    "MonitorContractError",
    "MonitorNotFoundError",
    "MonitorStateStore",
    "serve_dashboard",
    "validate_loopback_host",
]
