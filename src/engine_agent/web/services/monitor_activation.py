"""Artifact-backed activation and projection for recoverable CFD monitors."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import json
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import quote

from engine_agent.agents.session import validate_session_id
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from engine_agent.engineering.compressor.cfd.monitoring import MonitorGroupKey
from engine_agent.platform.run_manager import validate_run_id

_MONITOR_RUN_KINDS = frozenset(
    {"cfd", "characteristic", "turbine_simulation", "turbine_characteristic"}
)
_CONVERGENCE_SUFFIXES = frozenset({".csv", ".json", ".png"})
_PERFORMANCE_SUFFIXES = frozenset({".csv", ".png"})


class MonitorActivationError(RuntimeError):
    """Base class carrying the intended public HTTP status."""

    status_code = 500


class MonitorResourceNotFound(MonitorActivationError):
    """The requested ownership boundary or required Artifact is unavailable."""

    status_code = 404


class MonitorReplayUnavailable(MonitorActivationError):
    """A valid run exists but has no published solver output to replay."""

    status_code = 409


class MonitorDashboardUnavailable(MonitorActivationError):
    """The process-local Dashboard could not be started or allocated."""

    status_code = 503


@dataclass(frozen=True, slots=True)
class _ReplayCase:
    artifact_id: str
    out_file: Path
    monitor_case_id: str | None
    assessment: Mapping[str, Any] | None
    artifact_references: Mapping[str, str]
    performance_csv: Path | None
    performance_artifact_references: Mapping[str, str]


@dataclass(frozen=True, slots=True)
class _ReplayBundle:
    run: Mapping[str, Any]
    cases: tuple[_ReplayCase, ...]


def _timestamp(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return datetime.fromisoformat(value.strip().replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


class MonitorActivationService:
    """Rebuild a process-local Dashboard solely from verified run Artifacts."""

    def __init__(self, services: Any) -> None:
        self.services = services

    @property
    def _repository(self) -> Any:
        return self.services.container.session_repository

    @property
    def _hub(self) -> Any:
        runtime = self.services.container.component_runtime("compressor")
        return getattr(runtime, "monitor_launcher", None)

    @staticmethod
    def activation_url(session_id: str, run_id: str) -> str:
        return (
            f"/api/sessions/{quote(session_id, safe='')}/simulation-runs/"
            f"{quote(run_id, safe='')}/monitor/activate"
        )

    def _session_status(self, session_id: str) -> str:
        get_status = getattr(self._repository, "get_session_status", None)
        if callable(get_status):
            status = get_status(session_id)
            if status is None or status == "trashed":
                raise MonitorResourceNotFound("会话或监控制品不存在")
            return str(status)
        summaries = self._repository.list_sessions(
            include_archived=True,
            include_trashed=True,
        )
        summary = next(
            (item for item in summaries if item.get("session_id") == session_id),
            None,
        )
        if summary is None or summary.get("status") == "trashed":
            raise MonitorResourceNotFound("会话或监控制品不存在")
        return str(summary.get("status") or "")

    def _validated_run(self, session_id: str, run_id: str) -> Mapping[str, Any]:
        try:
            safe_session_id = validate_session_id(session_id)
            safe_run_id = validate_run_id(run_id)
        except ValueError as exc:
            raise MonitorResourceNotFound("会话或运行不存在") from exc
        self._session_status(safe_session_id)
        run = self._repository.get_run(safe_run_id)
        if (
            run is None
            or run.get("session_id") != safe_session_id
            or run.get("kind") not in _MONITOR_RUN_KINDS
        ):
            raise MonitorResourceNotFound("会话或运行不存在")
        return run

    @staticmethod
    def _record_name(record: Mapping[str, Any]) -> str:
        return str(record.get("name") or record.get("relative_path") or "")

    def _resolve_record(
        self,
        record: Mapping[str, Any],
        *,
        session_id: str,
        run_id: str,
    ) -> tuple[Path, Mapping[str, Any]] | None:
        if (
            record.get("session_id") != session_id
            or record.get("run_id") != run_id
            or record.get("is_directory")
        ):
            return None
        artifact_id = record.get("artifact_id")
        if not isinstance(artifact_id, str):
            return None
        resolved = self.services.artifacts.resolve_artifact(artifact_id)
        if resolved is None:
            return None
        path, verified_record = resolved
        if (
            verified_record.get("session_id") != session_id
            or verified_record.get("run_id") != run_id
            or not path.is_file()
        ):
            return None
        return path, verified_record

    @staticmethod
    def _read_assessment(path: Path, record: Mapping[str, Any]) -> Mapping[str, Any] | None:
        name = str(record.get("name") or path.name).lower()
        if path.suffix.lower() != ".json" or "convergence" not in name:
            return None
        size = record.get("size_bytes")
        if not isinstance(size, int) or size < 0 or size > 5 * 1024 * 1024:
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return None
        if not isinstance(payload, Mapping):
            return None
        if not any(key in payload for key in ("converged", "status", "record_count")):
            return None
        return dict(payload)

    @staticmethod
    def _monitor_case_id(record: Mapping[str, Any]) -> str | None:
        metadata = record.get("metadata")
        if not isinstance(metadata, Mapping):
            return None
        value = metadata.get("monitor_case_id")
        return value if isinstance(value, str) and value else None

    def _replay_bundle(self, session_id: str, run_id: str) -> _ReplayBundle:
        run = self._validated_run(session_id, run_id)
        artifacts = self._repository.list_artifacts(run_id=run_id)
        out_records = [
            record
            for record in artifacts
            if Path(self._record_name(record)).suffix.lower() == ".out"
        ]
        if not out_records:
            self._invalidate_terminal_monitor(run)
            raise MonitorReplayUnavailable("该运行尚未形成可回放的 .out Artifact")

        resolved_outputs: list[tuple[str, Path, str | None]] = []
        seen_paths: set[Path] = set()
        for record in out_records:
            resolved = self._resolve_record(
                record,
                session_id=session_id,
                run_id=run_id,
            )
            if resolved is None:
                continue
            path, verified_record = resolved
            canonical = path.resolve()
            if canonical in seen_paths:
                continue
            seen_paths.add(canonical)
            resolved_outputs.append(
                (
                    str(verified_record["artifact_id"]),
                    path,
                    self._monitor_case_id(verified_record),
                )
            )
        if not resolved_outputs:
            self._invalidate_terminal_monitor(run)
            raise MonitorResourceNotFound("求解监控 Artifact 已不可访问")

        references_by_case: dict[str | None, dict[str, str]] = {}
        assessments_by_case: dict[str | None, Mapping[str, Any]] = {}
        performance_references_by_case: dict[str | None, dict[str, str]] = {}
        performance_csv_by_case: dict[str | None, Path] = {}
        for record in artifacts:
            suffix = Path(self._record_name(record)).suffix.lower()
            metadata = record.get("metadata")
            performance_kind = (
                metadata.get("performance_artifact") if isinstance(metadata, Mapping) else None
            )
            if suffix in _PERFORMANCE_SUFFIXES and (
                str(record.get("kind") or "").lower() == "performance_monitor"
                or performance_kind in {"csv", "png"}
            ):
                resolved = self._resolve_record(
                    record,
                    session_id=session_id,
                    run_id=run_id,
                )
                if resolved is not None:
                    path, verified_record = resolved
                    case_id = self._monitor_case_id(verified_record)
                    key = (
                        performance_kind
                        if performance_kind in {"csv", "png"}
                        else suffix.removeprefix(".")
                    )
                    performance_references_by_case.setdefault(
                        case_id,
                        {},
                    ).setdefault(
                        key,
                        f"/api/artifacts/{verified_record['artifact_id']}",
                    )
                    if key == "csv":
                        performance_csv_by_case.setdefault(case_id, path)
                continue
            if suffix not in _CONVERGENCE_SUFFIXES:
                continue
            name = self._record_name(record).lower()
            kind = str(record.get("kind") or "").lower()
            if "convergence" not in name and "convergence" not in kind:
                continue
            resolved = self._resolve_record(
                record,
                session_id=session_id,
                run_id=run_id,
            )
            if resolved is None:
                continue
            path, verified_record = resolved
            case_id = self._monitor_case_id(verified_record)
            metadata = verified_record.get("metadata")
            artifact_kind = (
                metadata.get("convergence_artifact") if isinstance(metadata, Mapping) else None
            )
            key = (
                artifact_kind
                if artifact_kind in {"csv", "json", "png"}
                else suffix.removeprefix(".")
            )
            references_by_case.setdefault(case_id, {}).setdefault(
                key,
                f"/api/artifacts/{verified_record['artifact_id']}",
            )
            if case_id not in assessments_by_case:
                assessment = self._read_assessment(path, verified_record)
                if assessment is not None:
                    assessments_by_case[case_id] = assessment

        cases: list[_ReplayCase] = []
        multiple_outputs = len(resolved_outputs) > 1

        def binding_key_for(
            case_id: str | None,
            values: Mapping[str | None, Any],
        ) -> str | None:
            if multiple_outputs and case_id is None:
                return ""
            if not multiple_outputs:
                if case_id not in values and None in values:
                    return None
                if case_id not in values and len(values) == 1:
                    return next(iter(values))
            return case_id

        for artifact_id, path, case_id in resolved_outputs:
            binding_key = binding_key_for(case_id, references_by_case)
            performance_binding_key = binding_key_for(
                case_id,
                performance_references_by_case,
            )
            cases.append(
                _ReplayCase(
                    artifact_id=artifact_id,
                    out_file=path,
                    monitor_case_id=case_id,
                    assessment=assessments_by_case.get(binding_key),
                    artifact_references=references_by_case.get(binding_key, {}),
                    performance_csv=performance_csv_by_case.get(performance_binding_key),
                    performance_artifact_references=(
                        performance_references_by_case.get(
                            performance_binding_key,
                            {},
                        )
                    ),
                )
            )

        return _ReplayBundle(
            run=run,
            cases=tuple(cases),
        )

    @staticmethod
    def _monitor_key(run: Mapping[str, Any]) -> MonitorGroupKey:
        from engine_agent.engineering.compressor.cfd.monitoring import MonitorGroupKey

        try:
            return MonitorGroupKey(
                session_id=str(run["session_id"]),
                design_task_id=str(run["design_task_id"]),
                scheme_index=int(run["scheme_index"]),
                version=int(run["design_version"]),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise MonitorResourceNotFound("运行身份不完整，无法恢复监控") from exc

    def _invalidate_terminal_monitor(self, run: Mapping[str, Any]) -> None:
        if str(run.get("status") or "") == "running":
            return
        try:
            key = self._monitor_key(run)
            close = getattr(self._hub, "close", None)
            if callable(close):
                close(key)
        except Exception:
            pass

    def replay_available(self, session_id: str, run_id: str) -> bool:
        try:
            self._replay_bundle(session_id, run_id)
        except MonitorActivationError:
            return False
        return True

    def describe_live(self, run: Mapping[str, Any]) -> Mapping[str, Any] | None:
        try:
            key = self._monitor_key(run)
        except MonitorActivationError:
            return None
        describe = getattr(self._hub, "describe", None)
        if not callable(describe):
            return None
        try:
            value = describe(key)
        except Exception:
            return None
        return value if isinstance(value, Mapping) else None

    def project(
        self,
        run: Mapping[str, Any],
        monitor_detail: Mapping[str, Any],
    ) -> dict[str, Any]:
        if run.get("kind") not in _MONITOR_RUN_KINDS:
            return {
                "status": "stopped",
                "url": "",
                "port": None,
                "solve_status": monitor_detail.get("solve_status"),
                "activate_url": "",
                "replay_available": False,
                "monitor_id": "",
            }
        session_id = str(run.get("session_id") or "")
        run_id = str(run.get("run_id") or "")
        try:
            self._session_status(session_id)
        except MonitorActivationError:
            session_accessible = False
        else:
            session_accessible = True
        replay_available = self.replay_available(session_id, run_id)
        live = self.describe_live(run) if session_accessible else None
        if live is not None and not replay_available and str(run.get("status") or "") != "running":
            try:
                key = self._monitor_key(run)
                close = getattr(self._hub, "close", None)
                if callable(close):
                    close(key)
            except Exception:
                pass
            live = None
        try:
            key_monitor_id = self._monitor_key(run).monitor_id
        except MonitorActivationError:
            key_monitor_id = ""
        monitor_id = str(
            (live or {}).get("monitor_id") or monitor_detail.get("monitor_id") or key_monitor_id
        )
        if live is not None:
            monitor_status = "running" if str(run.get("status") or "") == "running" else "ready"
        elif replay_available:
            monitor_status = "replay_available"
        else:
            monitor_status = "stopped"
        return {
            "status": monitor_status,
            "url": str((live or {}).get("url") or ""),
            "port": (live or {}).get("port"),
            "solve_status": monitor_detail.get("solve_status"),
            "activate_url": (self.activation_url(session_id, run_id) if replay_available else ""),
            "replay_available": replay_available,
            "monitor_id": monitor_id,
        }

    def close_session(self, session_id: str) -> None:
        close_session = getattr(self._hub, "close_session", None)
        if callable(close_session):
            close_session(session_id)

    def activate(self, session_id: str, run_id: str) -> dict[str, Any]:
        bundle = self._replay_bundle(session_id, run_id)
        key = self._monitor_key(bundle.run)
        hub = self._hub
        acquire = getattr(hub, "acquire", None)
        find = getattr(hub, "find", None)
        if not callable(acquire):
            raise MonitorDashboardUnavailable("求解监控 Dashboard 不可用")
        existing = find(key) if callable(find) else None
        try:
            lease = acquire(
                key,
                base_dir=str(bundle.cases[0].out_file.parent),
                port=5001,
                open_browser=False,
            )
        except Exception as exc:
            raise MonitorDashboardUnavailable("求解监控 Dashboard 启动失败") from exc

        replayed = existing is None
        try:
            monitor = lease.monitor
            before = {item.case_id for item in monitor.cases()}
            multiple = len(bundle.cases) > 1
            for index, replay_case in enumerate(bundle.cases, start=1):
                run_identity = (
                    f"design:{run_id}"
                    if not multiple
                    and bundle.run.get("kind") in {"cfd", "turbine_simulation"}
                    else (
                        f"history:{run_id}:"
                        f"{replay_case.monitor_case_id or replay_case.artifact_id}"
                    )
                )
                label = (
                    f"设计点 CFD · 方案 {key.scheme_index}"
                    if not multiple
                    else f"历史工况 {index} · 方案 {key.scheme_index}"
                )
                case_id = monitor.register_history(
                    stage=str(bundle.run.get("kind") or "cfd"),
                    run_identity=run_identity,
                    label=label,
                    out_file=replay_case.out_file,
                    assessment=replay_case.assessment,
                    artifact_references=replay_case.artifact_references,
                    performance_csv=replay_case.performance_csv,
                    performance_artifact_references=(replay_case.performance_artifact_references),
                    started_at=_timestamp(bundle.run.get("started_at")),
                    finished_at=_timestamp(bundle.run.get("finished_at")),
                )
                replayed = replayed or case_id not in before
            url = lease.url
            port = lease.port
            if not url or port <= 0:
                raise MonitorDashboardUnavailable("求解监控 Dashboard 未返回可用地址")
            return {
                "session_id": session_id,
                "run_id": run_id,
                "monitor_id": monitor.monitor_id,
                "web_monitor_url": url,
                "web_monitor_port": port,
                "activate_url": self.activation_url(session_id, run_id),
                "replayed": replayed,
            }
        except MonitorActivationError:
            raise
        except Exception as exc:
            raise MonitorDashboardUnavailable("求解监控历史回放失败") from exc
        finally:
            lease.release()


__all__ = [
    "MonitorActivationError",
    "MonitorActivationService",
    "MonitorDashboardUnavailable",
    "MonitorReplayUnavailable",
    "MonitorResourceNotFound",
]
