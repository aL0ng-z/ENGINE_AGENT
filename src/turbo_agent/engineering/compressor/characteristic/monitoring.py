"""Bridge dynamic characteristic-point solves into the shared CFX monitor."""

from __future__ import annotations

from pathlib import Path
import threading
import time
from typing import Any, Mapping

from ..cfd.monitoring import (
    CfxPipelineMonitor,
    publish_convergence_artifact_reference,
    publish_performance_artifact_reference,
)


class CharacteristicMonitorBridge:
    """Non-fatal adapter between point-solve requests and monitor state."""

    def __init__(
        self,
        monitor: CfxPipelineMonitor,
        *,
        execution_context: Any,
        artifact_root: str | Path,
        convergence_gate: bool,
        performance_enabled: bool = True,
    ) -> None:
        self.monitor = monitor
        self.execution_context = execution_context
        self.artifact_root = Path(artifact_root)
        self.convergence_gate = bool(convergence_gate)
        self.performance_enabled = bool(performance_enabled)
        self._lock = threading.RLock()
        self._sequence = 0
        self._performance_final_sources: dict[str, Path] = {}

    def _identity(self, phase: str) -> str:
        with self._lock:
            self._sequence += 1
            sequence = self._sequence
        execution = getattr(
            self.execution_context,
            "execution",
            self.execution_context,
        )
        run_context = getattr(execution, "run_context", None)
        run_identity = (
            getattr(run_context, "run_id", None)
            or getattr(self.execution_context, "task_id", None)
            or getattr(execution, "execution_id", "characteristic")
        )
        return f"{run_identity}:" f"{phase}:{sequence}"

    def begin_case(
        self,
        *,
        pressure: int,
        speed_fraction: float | None,
        rpm: float | None,
        phase: str | None,
        out_file: str | Path,
        performance_source: str | Path | None = None,
        performance_final_source: str | Path | None = None,
    ) -> str:
        selected_phase = phase or "point"
        case_id = self.monitor.register_case(
            stage="characteristic",
            run_identity=self._identity(selected_phase),
            label=(
                f"{(float(speed_fraction or 0.0) * 100):.1f}% 转速 · "
                f"{pressure} Pa · {selected_phase}"
            ),
            out_file=out_file,
            speed_fraction=speed_fraction,
            rpm=rpm,
            back_pressure=pressure,
            status="pending",
            message="等待 CFX 启动",
            artifact_dir=self.artifact_root,
        )
        case_artifact_dir = self.artifact_root / case_id
        self.monitor.set_artifact_dir(case_id, case_artifact_dir)
        basename = Path(out_file).stem
        if performance_source is not None:
            self.monitor.configure_performance(
                case_id,
                live_source=performance_source,
                csv_path=case_artifact_dir / f"{basename}_performance_history.csv",
                png_path=case_artifact_dir / f"{basename}_performance_history.png",
                enabled=self.performance_enabled,
            )
        if performance_final_source is not None:
            self._performance_final_sources[case_id] = Path(performance_final_source)
        self.monitor.start_case(
            case_id,
            "特性工况求解中",
            started_ns=time.time_ns(),
        )
        return case_id

    def record_cached(
        self,
        *,
        pressure: int,
        speed_fraction: float,
        rpm: float,
        phase: str,
    ) -> str:
        return self.monitor.register_case(
            stage="characteristic",
            run_identity=self._identity(f"cached:{phase}"),
            label=f"{speed_fraction * 100:.1f}% 转速 · {pressure} Pa · 缓存",
            out_file=None,
            speed_fraction=speed_fraction,
            rpm=rpm,
            back_pressure=pressure,
            status="cached",
            message="复用可信已发布工况",
        )

    def _publish_artifacts(
        self,
        case_id: str,
        artifacts: Mapping[str, str],
    ) -> dict[str, str]:
        references: dict[str, str] = {}
        for kind, source in artifacts.items():
            try:
                references[kind] = publish_convergence_artifact_reference(
                    self.execution_context,
                    source,
                    monitor_id=self.monitor.monitor_id,
                    case_id=case_id,
                    artifact_kind=kind,
                )
            except Exception as exc:
                print(
                    "[Characteristic] 收敛制品发布失败，保留运行日志副本: " f"{type(exc).__name__}"
                )
        if references:
            self.monitor.set_artifact_references(case_id, references)
        return references

    def _publish_performance_artifacts(
        self,
        case_id: str,
    ) -> dict[str, str]:
        references: dict[str, str] = {}
        for kind, source in self.monitor.performance_artifact_paths(case_id).items():
            try:
                references[kind] = publish_performance_artifact_reference(
                    self.execution_context,
                    source,
                    monitor_id=self.monitor.monitor_id,
                    case_id=case_id,
                    artifact_kind=kind,
                )
            except Exception as exc:
                print(
                    "[Characteristic] 性能监控制品发布失败，保留运行日志副本: "
                    f"{type(exc).__name__}"
                )
        if references:
            self.monitor.set_performance_artifact_references(case_id, references)
        return references

    def solver_finished(self, case_id: str) -> dict[str, Any]:
        assessment, artifacts = self.monitor.finalize_case(
            case_id,
            status="postprocessing",
            message="CFX 已退出，正在后处理",
            performance_final_source=self._performance_final_sources.get(case_id),
        )
        references = self._publish_artifacts(case_id, artifacts)
        performance_references = self._publish_performance_artifacts(case_id)
        blocked = self.convergence_gate and assessment.get("status") in {"not_converged", "unknown"}
        if blocked:
            self.monitor.update_case(
                case_id,
                status="error",
                message="求解器正常退出，但工况未通过收敛门控",
            )
        return {
            "convergence_assessment": assessment,
            "convergence_artifacts": references,
            "convergence_gate_blocked": blocked,
            "performance_monitor_artifacts": performance_references,
        }

    def finish_case(
        self,
        case_id: str,
        *,
        status: str,
        message: str,
    ) -> dict[str, Any]:
        case = self.monitor.case(case_id)
        if case is None:
            return {}
        if case.assessment is None:
            assessment, artifacts = self.monitor.finalize_case(
                case_id,
                status=status,
                message=message,
                performance_final_source=self._performance_final_sources.get(case_id),
            )
            references = self._publish_artifacts(case_id, artifacts)
            performance_references = self._publish_performance_artifacts(case_id)
            return {
                "convergence_assessment": assessment,
                "convergence_artifacts": references,
                "performance_monitor_artifacts": performance_references,
            }
        self.monitor.update_case(case_id, status=status, message=message)
        return {
            "convergence_assessment": case.assessment,
            "convergence_artifacts": dict(case.artifact_references),
            "performance_monitor_artifacts": dict(case.performance_artifact_references),
        }

    def public_cases(
        self,
        *,
        include_replay_sources: bool = False,
    ) -> list[dict[str, Any]]:
        return self.monitor.convergence_cases(
            include_replay_sources=include_replay_sources,
        )


__all__ = ["CharacteristicMonitorBridge"]
