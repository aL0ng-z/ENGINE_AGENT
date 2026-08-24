"""Request-scoped adapters from Agents and engineering presentation events to Web."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
import re
from typing import Any

from engine_agent.agents.session import SessionRegistry
from engine_agent.agents.shared.callbacks import bind_task_result_callback
from engine_agent.agents.state import bind_agent_status_callback

from .artifacts import ArtifactService
from .progress import ProgressBroker


@dataclass(frozen=True, slots=True)
class SessionPresentationSink:
    """Record trusted engineering presentation payloads for one Web session."""

    owner: "EngineeringCallbackBinder"
    session_id: str
    turn_id: str | None = None

    def record(self, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        return self.owner._record_visualization_result(self.session_id, self.turn_id, payload)

    def finalize(self, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        return self.owner._finalize_visualization_result(self.session_id, payload)


class EngineeringCallbackBinder:
    """Bind request-local Agent callbacks and construct presentation sinks.

    Engineering progress is delivered by ``ExecutionContext.progress_sink``. The
    binder therefore owns no engineering callback registration and changes no
    process-global state.
    """

    def __init__(
        self,
        progress: ProgressBroker,
        session_registry: SessionRegistry | None = None,
        artifacts: ArtifactService | None = None,
    ) -> None:
        self.progress = progress
        self.session_registry = session_registry
        self.artifacts = artifacts

    @staticmethod
    def _validated_identity(payload: Mapping[str, Any]) -> tuple[str, int, int, str]:
        viz_type = payload.get("viz_type")
        if viz_type not in {"cfd", "structural"}:
            raise ValueError("可视化类型无效")
        scheme_index = payload.get("scheme_index", 1)
        version = payload.get("version", 1)
        if (
            isinstance(scheme_index, bool)
            or isinstance(version, bool)
            or not isinstance(scheme_index, int)
            or not isinstance(version, int)
            or not 1 <= scheme_index <= 9999
            or not 1 <= version <= 9999
        ):
            raise ValueError("方案与版本编号格式无效")
        task_id = payload.get("task_id", "")
        if not isinstance(task_id, str) or (
            task_id
            and not re.fullmatch(
                r"task_\d{8}_\d{6}(?:_[A-Za-z0-9_-]+)?",
                task_id,
            )
        ):
            raise ValueError("task_id 格式无效")
        return str(viz_type), scheme_index, version, task_id

    def _record_visualization_result(
        self,
        session_id: str,
        turn_id: str | None,
        payload: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        """Register a staged directory without exposing it in session history."""

        if self.session_registry is None or self.artifacts is None:
            raise RuntimeError("可视化结果记录器未配置")
        if not isinstance(payload, Mapping):
            raise ValueError("可视化结果必须是对象")
        viz_type, _, _, _ = self._validated_identity(payload)
        raw_folder = payload.get("folder_path")
        if not isinstance(raw_folder, str) or not raw_folder.strip():
            raise ValueError("可视化结果目录不能为空")
        artifact = self.artifacts.register_visualization_directory(
            raw_folder,
            session_id=session_id,
            turn_id=turn_id,
            viz_type=viz_type,
        )
        return {
            "artifact_id": artifact.artifact_id,
            "visualization_url": self.artifacts.visualization_url(
                artifact.artifact_id,
                session_id=session_id,
            ),
        }

    def _finalize_visualization_result(
        self,
        session_id: str,
        payload: Mapping[str, Any],
    ) -> Mapping[str, Any]:
        """Publish one history item only after its directory Artifact is ready."""

        if self.session_registry is None or self.artifacts is None:
            raise RuntimeError("可视化结果记录器未配置")
        if not isinstance(payload, Mapping):
            raise ValueError("可视化结果必须是对象")
        artifact_id = payload.get("artifact_id")
        if not isinstance(artifact_id, str):
            raise ValueError("artifact_id 无效")
        artifact = self.artifacts.validate_visualization_artifact(
            artifact_id,
            session_id=session_id,
        )
        if artifact is None:
            raise ValueError("可视化 Artifact 尚未发布或不属于当前会话")
        normalized = {
            **dict(payload),
            "viz_type": payload.get("viz_type") or artifact.get("kind"),
            "scheme_index": payload.get("scheme_index") or artifact.get("scheme_index"),
            "version": payload.get("version") or artifact.get("design_version"),
        }
        viz_type, scheme_index, version, task_id = self._validated_identity(normalized)
        visualization_url = self.artifacts.visualization_url(
            artifact_id,
            session_id=session_id,
        )
        viewer_status = str(payload.get("viewer_status") or "unavailable")
        memory = self.session_registry.get(session_id)
        memory.add_visualization_result(
            viz_type=viz_type,
            artifact_id=artifact_id,
            scheme_index=scheme_index,
            version=version,
            task_id=task_id,
            visualization_url=visualization_url,
            run_id=str(payload.get("run_id") or artifact.get("run_id") or ""),
            viewer_status=viewer_status,
            retryable=bool(payload.get("retryable")),
        )
        self.session_registry.save(session_id)
        return {
            "artifact_id": artifact_id,
            "visualization_url": visualization_url,
            "viewer_status": viewer_status,
        }

    def presentation_sink(
        self,
        session_id: str,
        turn_id: str | None = None,
    ) -> SessionPresentationSink:
        return SessionPresentationSink(self, session_id, turn_id)

    @contextmanager
    def bind(self, session_id: str, turn_id: str | None = None) -> Iterator[None]:
        def callback(payload: Mapping[str, Any]) -> None:
            if (
                self.session_registry is not None
                and payload.get("stage") == "thinking"
            ):
                try:
                    self.session_registry.get(session_id).add_agent_update(
                        str(payload.get("message") or ""),
                        str(payload.get("thinking_type") or "info"),
                        turn_id=turn_id,
                    )
                except Exception as exc:
                    # 展示事件的持久化不能破坏工程任务或 SSE 主链路。
                    print(
                        "[AgentUpdate] 持久化失败: "
                        f"{type(exc).__name__}"
                    )
            self.progress.forward_engineering_event(
                session_id,
                payload,
                turn_id=turn_id,
            )

        with ExitStack() as stack:
            stack.enter_context(bind_task_result_callback(callback))
            stack.enter_context(bind_agent_status_callback(callback))
            yield


__all__ = ["EngineeringCallbackBinder", "SessionPresentationSink"]
