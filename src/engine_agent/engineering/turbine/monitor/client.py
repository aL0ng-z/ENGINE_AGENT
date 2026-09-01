"""Best-effort local HTTP client for the persistent dashboard service."""

from __future__ import annotations

import json
import math
import time
import warnings
from collections.abc import Callable, Mapping
from dataclasses import asdict, is_dataclass
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

from .service import API_PREFIX, validate_loopback_host

WarningCallback = Callable[[str], None]


def _default_warning(message: str) -> None:
    warnings.warn(message, RuntimeWarning, stacklevel=3)


def _json_default(value: object) -> object:
    if isinstance(value, Path):
        return str(value)
    if is_dataclass(value) and not isinstance(value, type):
        return asdict(value)
    raise TypeError(f"{type(value).__name__} is not JSON serializable")


def _json_safe(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return _json_safe(asdict(value))
    if isinstance(value, Path):
        return str(value)
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, Mapping):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


class NullMonitorClient:
    """No-op implementation used when monitoring is disabled or unavailable."""

    def __init__(self, reason: str | None = None) -> None:
        self.reason = reason or "monitoring is disabled"
        self.available = False
        self.disabled = True
        self.base_url: str | None = None

    def health(self) -> dict[str, Any]:
        return self._result()

    def register_run(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._result()

    def register_case(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._result()

    def update_case(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._result()

    def submit_assessment(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._result()

    def finish_run(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._result()

    def snapshot(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._result()

    def case_detail(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._result()

    def archive(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._result()

    def acknowledge_archive(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return self._result()

    def _result(self) -> dict[str, Any]:
        return {"ok": False, "disabled": True, "reason": self.reason}


class MonitorClient:
    """Non-blocking-by-policy HTTP client with one-warning degradation.

    A connection failure disables the instance after emitting one warning.
    Later lifecycle calls become local no-ops, so monitoring cannot alter CFD
    execution semantics.
    """

    def __init__(
        self,
        base_url: str,
        *,
        timeout_seconds: float = 1.0,
        warning_callback: WarningCallback | None = None,
        opener: Callable[..., Any] = urlopen,
    ) -> None:
        parsed = urlparse(str(base_url).strip())
        if parsed.scheme != "http" or not parsed.hostname:
            raise ValueError("monitor URL must be a local http:// URL")
        validate_loopback_host(parsed.hostname)
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError(
                "monitor URL must not contain credentials, query, or fragment"
            )
        if timeout_seconds <= 0:
            raise ValueError("monitor timeout must be positive")
        self.base_url = str(base_url).strip().rstrip("/")
        self.timeout_seconds = float(timeout_seconds)
        self._warn = warning_callback or _default_warning
        self._opener = opener
        self._warning_emitted = False
        self.available = True
        self.disabled = False
        self.last_error: str | None = None

    def health(self) -> dict[str, Any]:
        return self._request("GET", f"{API_PREFIX}/health")

    def register_run(
        self,
        *,
        machine_type: str,
        run_id: str,
        run_root: str | Path,
        metadata: Mapping[str, Any] | None = None,
        reset: bool = False,
    ) -> dict[str, Any]:
        return self._post(
            "/runs/register",
            {
                "machine_type": machine_type,
                "run_id": run_id,
                "run_root": str(run_root),
                "metadata": dict(metadata or {}),
                "reset": bool(reset),
            },
        )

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
        return self._post(
            "/cases/register",
            {
                "machine_type": machine_type,
                "run_id": run_id,
                "geometry_case_id": geometry_case_id,
                "condition_id": condition_id,
                "stage": stage,
                "label": label,
                "status": status,
                "message": message,
                "paths": dict(paths or {}),
                "operating_condition": dict(operating_condition or {}),
                "performance": dict(performance or {}),
                "metadata": dict(metadata or {}),
            },
        )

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
        payload: dict[str, Any] = {
            "machine_type": machine_type,
            "run_id": run_id,
            "geometry_case_id": geometry_case_id,
            "condition_id": condition_id,
        }
        for key, value in (
            ("status", status),
            ("message", message),
            ("stage", stage),
            ("paths", paths),
            ("operating_condition", operating_condition),
            ("performance", performance),
            ("metadata", metadata),
        ):
            if value is not None:
                payload[key] = dict(value) if isinstance(value, Mapping) else value
        return self._post("/cases/update", payload)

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
        return self._post(
            "/cases/assessment",
            {
                "machine_type": machine_type,
                "run_id": run_id,
                "geometry_case_id": geometry_case_id,
                "condition_id": condition_id,
                "assessment": (
                    asdict(assessment) if is_dataclass(assessment) else dict(assessment)
                ),
                "accepted": accepted,
                "rejection_reason": rejection_reason,
            },
        )

    def finish_run(
        self,
        *,
        machine_type: str,
        run_id: str,
        status: str = "success",
        message: str = "",
        summary: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        return self._post(
            "/runs/finish",
            {
                "machine_type": machine_type,
                "run_id": run_id,
                "status": status,
                "message": message,
                "summary": dict(summary or {}),
            },
        )

    def snapshot(
        self,
        *,
        machine_type: str | None = None,
        run_id: str | None = None,
    ) -> dict[str, Any]:
        query = {
            key: value
            for key, value in (
                ("machine_type", machine_type),
                ("run_id", run_id),
            )
            if value is not None
        }
        suffix = f"?{urlencode(query)}" if query else ""
        return self._request("GET", f"{API_PREFIX}/snapshot{suffix}")

    def case_detail(
        self,
        *,
        machine_type: str,
        run_id: str,
        geometry_case_id: str,
        condition_id: str,
        viewer_id: str | None = None,
    ) -> dict[str, Any]:
        query = {
            "machine_type": machine_type,
            "run_id": run_id,
            "geometry_case_id": geometry_case_id,
            "condition_id": condition_id,
        }
        if viewer_id is not None:
            query["viewer_id"] = viewer_id
        return self._request("GET", f"{API_PREFIX}/cases/detail?{urlencode(query)}")

    def archive(
        self,
        *,
        machine_type: str,
        run_id: str,
        viewer_id: str | None = None,
    ) -> dict[str, Any]:
        query = {"machine_type": machine_type, "run_id": run_id}
        if viewer_id is not None:
            query["viewer_id"] = viewer_id
        return self._request("GET", f"{API_PREFIX}/archive?{urlencode(query)}")

    def acknowledge_archive(
        self,
        *,
        machine_type: str,
        run_id: str,
        viewer_id: str,
    ) -> dict[str, Any]:
        return self._post(
            "/archive/ack",
            {
                "machine_type": machine_type,
                "run_id": run_id,
                "viewer_id": viewer_id,
            },
        )

    def _post(self, path: str, payload: Mapping[str, Any]) -> dict[str, Any]:
        return self._request("POST", f"{API_PREFIX}{path}", payload)

    def _request(
        self,
        method: str,
        path: str,
        payload: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        if self.disabled:
            return {
                "ok": False,
                "disabled": True,
                "reason": self.last_error or "monitoring is unavailable",
            }
        try:
            data = None
            headers = {"Accept": "application/json"}
            if payload is not None:
                data = json.dumps(
                    _json_safe(payload),
                    ensure_ascii=False,
                    allow_nan=False,
                    default=_json_default,
                ).encode("utf-8")
                headers["Content-Type"] = "application/json; charset=utf-8"
            request = Request(
                self.base_url + path,
                data=data,
                headers=headers,
                method=method,
            )
            response = self._opener(request, timeout=self.timeout_seconds)
            with response:
                raw = response.read().decode("utf-8")
            result = json.loads(raw)
            if not isinstance(result, dict):
                raise ValueError("monitor response root is not an object")
            return result
        except HTTPError as exc:
            try:
                result = json.loads(exc.read().decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                result = {"ok": False, "error": str(exc)}
            if not isinstance(result, dict):
                result = {"ok": False, "error": str(exc)}
            result["http_status"] = exc.code
            return result
        except (
            OSError,
            URLError,
            TimeoutError,
            TypeError,
            UnicodeDecodeError,
            json.JSONDecodeError,
            ValueError,
        ) as exc:
            self._disable(exc)
            return {
                "ok": False,
                "disabled": True,
                "reason": self.last_error,
            }

    def _disable(self, error: BaseException) -> None:
        self.available = False
        self.disabled = True
        self.last_error = str(error) or error.__class__.__name__
        if not self._warning_emitted:
            self._warning_emitted = True
            self._warn(
                "EngineAgent monitor service is unavailable; continuing without "
                f"monitoring: {self.last_error}"
            )


def create_monitor_client(
    base_url: str | None,
    *,
    timeout_seconds: float = 1.0,
    warning_callback: WarningCallback | None = None,
    opener: Callable[..., Any] = urlopen,
) -> MonitorClient | NullMonitorClient:
    """Create a live client or a no-op client after one bounded health probe."""

    if base_url is None or not str(base_url).strip():
        return NullMonitorClient()
    client = MonitorClient(
        str(base_url),
        timeout_seconds=timeout_seconds,
        warning_callback=warning_callback,
        opener=opener,
    )
    result = client.health()
    if client.disabled:
        return NullMonitorClient(client.last_error)
    if result.get("ok") is not True:
        client._disable(
            RuntimeError(str(result.get("error") or "monitor health check failed"))
        )
        return NullMonitorClient(client.last_error)
    return client


class PipelineMonitor:
    """Solver lifecycle adapter backed exclusively by ``MonitorClient``.

    It never starts or stops an HTTP server.  An optional callback can open the
    prepared Dashboard when the first Solver case enters ``running``.  Legacy
    solver case IDs become condition IDs beneath one registered geometry.
    """

    def __init__(
        self,
        client: MonitorClient | NullMonitorClient,
        *,
        machine_type: str,
        run_id: str,
        geometry_case_id: str,
        run_root: str | Path,
        sampling_wait_seconds: float = 225.0,
        warning_callback: WarningCallback | None = None,
        on_first_case_start: Callable[[], None] | None = None,
        run_metadata: Mapping[str, Any] | None = None,
    ) -> None:
        self.client = client
        self.machine_type = machine_type
        self.run_id = run_id
        self.geometry_case_id = geometry_case_id
        self.run_root = Path(run_root).resolve()
        self.sampling_wait_seconds = max(0.0, float(sampling_wait_seconds))
        self._warning_callback = warning_callback
        self._on_first_case_start = on_first_case_start
        self._first_case_start_notified = False
        self.dashboard_url = client.base_url
        self.dashboard_error = getattr(client, "last_error", None)
        self._finished = False
        self.final_status = "success"
        self.final_message = ""
        self.final_summary: dict[str, Any] = {}
        self.client.register_run(
            machine_type=machine_type,
            run_id=run_id,
            run_root=self.run_root,
            metadata=run_metadata,
            reset=True,
        )

    def start_dashboard(self) -> str | None:
        return self.dashboard_url

    def register_case(
        self,
        case_id: str,
        *,
        label: str,
        stage: str,
        status: str = "pending",
        message: str = "",
        speed_percent: float | None = None,
        back_pressure: int | float | None = None,
        rotation_speed_rpm: float | None = None,
        paths: Mapping[str, Any] | None = None,
        operating_condition: Mapping[str, Any] | None = None,
        performance: Mapping[str, Any] | None = None,
        metadata: Mapping[str, Any] | None = None,
        **values: Any,
    ) -> Any:
        path_fields = {
            "out_file",
            "def_file",
            "res_file",
            "performance_file",
            "performance_source",
            "performance_history_csv",
            "performance_history_png",
            "convergence_csv",
            "convergence_png",
        }
        path_payload = dict(paths or {})
        path_payload.update(
            {
                key: value
                for key, value in values.items()
                if value is not None and key in path_fields
            }
        )
        operating = dict(operating_condition or {})
        operating.update(
            {
                key: value
                for key, value in {
                    "speed_percent": speed_percent,
                    "outlet_pressure_pa": back_pressure,
                    "rotation_speed_rpm": rotation_speed_rpm,
                    "search_direction": values.get("search_direction"),
                }.items()
                if value is not None
            }
        )
        metadata_payload = dict(metadata or {})
        if "performance_enabled" in values:
            metadata_payload["performance_enabled"] = bool(
                values["performance_enabled"]
            )
        return self.client.register_case(
            machine_type=self.machine_type,
            run_id=self.run_id,
            geometry_case_id=self.geometry_case_id,
            condition_id=case_id,
            label=label,
            stage=stage,
            status=status,
            message=message,
            paths=path_payload,
            operating_condition=operating,
            performance=performance,
            metadata=metadata_payload,
        )

    def start_case(self, case_id: str, message: str = "") -> None:
        self.client.update_case(
            **self._identity(case_id),
            status="running",
            message=message or "running",
        )
        if self._first_case_start_notified or self._on_first_case_start is None:
            return
        if isinstance(self.client, NullMonitorClient) or self.client.disabled:
            return
        self._first_case_start_notified = True
        try:
            self._on_first_case_start()
        except Exception as exc:
            (self._warning_callback or _default_warning)(
                "EngineAgent monitor browser could not be opened at Solver start: "
                + (str(exc) or exc.__class__.__name__)
            )

    def update_case(
        self,
        case_id: str,
        status: str | None = None,
        message: str | None = None,
        paths: Mapping[str, Any] | None = None,
        operating_condition: Mapping[str, Any] | None = None,
        performance: Mapping[str, Any] | None = None,
        metadata: Mapping[str, Any] | None = None,
        **path_values: Any,
    ) -> None:
        path_payload = dict(paths or {})
        path_payload.update(
            {key: value for key, value in path_values.items() if value is not None}
        )
        self.client.update_case(
            **self._identity(case_id),
            status=status,
            message=message,
            paths=path_payload,
            operating_condition=operating_condition,
            performance=performance,
            metadata=metadata,
        )

    def update_assessment(self, case_id: str, assessment: Any) -> None:
        self.client.submit_assessment(
            **self._identity(case_id),
            assessment=assessment,
            accepted=bool(getattr(assessment, "passed", False)),
            rejection_reason=getattr(assessment, "failure_reason", None),
        )

    def submit_assessment_bundle(
        self,
        case_id: str,
        *,
        assessment: Mapping[str, Any],
        accepted: bool,
        rejection_reason: str | None = None,
    ) -> None:
        self.client.submit_assessment(
            **self._identity(case_id),
            assessment=assessment,
            accepted=accepted,
            rejection_reason=rejection_reason,
        )

    def finish_case(
        self,
        case_id: str,
        status: str,
        message: str = "",
        **paths: Any,
    ) -> dict[str, Any]:
        self.update_case(case_id, status=status, message=message, **paths)
        if isinstance(self.client, NullMonitorClient) or self.client.disabled:
            return {}
        deadline = time.monotonic() + self.sampling_wait_seconds
        latest: dict[str, Any] = {}
        while True:
            payload = self.client.snapshot(
                machine_type=self.machine_type,
                run_id=self.run_id,
            )
            snapshot = payload.get("snapshot") if isinstance(payload, Mapping) else None
            if not isinstance(snapshot, Mapping):
                return latest
            selected = next(
                (
                    item
                    for run in snapshot.get("runs", [])
                    for item in run.get("cases", [])
                    if item.get("geometry_case_id") == self.geometry_case_id
                    and item.get("condition_id") == case_id
                ),
                None,
            )
            if selected is None:
                return latest
            latest = dict(selected.get("performance") or {})
            sampling_status = str(latest.get("status") or "").casefold()
            if not sampling_status or sampling_status in {
                "complete",
                "error",
                "stale",
                "disabled",
            }:
                self._warn_sampling(case_id, latest)
                return latest
            if time.monotonic() >= deadline:
                if self._warning_callback is not None:
                    self._warning_callback(
                        f"Dashboard sampling did not finish for {case_id} within "
                        f"{self.sampling_wait_seconds:g} seconds"
                    )
                return latest
            time.sleep(0.1)

    def snapshot(self, selected_case_id: str | None = None) -> dict[str, Any]:
        return self.client.snapshot(
            machine_type=self.machine_type,
            run_id=self.run_id,
        )

    def stop(self) -> None:
        if self._finished:
            return
        self._finished = True
        self.client.finish_run(
            machine_type=self.machine_type,
            run_id=self.run_id,
            status=self.final_status,
            message=self.final_message,
            summary=self.final_summary,
        )

    def _identity(self, case_id: str) -> dict[str, str]:
        return {
            "machine_type": self.machine_type,
            "run_id": self.run_id,
            "geometry_case_id": self.geometry_case_id,
            "condition_id": case_id,
        }

    def _warn_sampling(self, case_id: str, payload: Mapping[str, Any]) -> None:
        status = str(payload.get("status") or "").casefold()
        error = str(payload.get("error") or "").strip()
        if self._warning_callback is None or status not in {
            "error",
            "stale",
            "disabled",
        }:
            return
        detail = f": {error}" if error else ""
        self._warning_callback(
            f"Dashboard sampling for {case_id} ended with {status}{detail}"
        )


__all__ = [
    "MonitorClient",
    "NullMonitorClient",
    "PipelineMonitor",
    "create_monitor_client",
]
