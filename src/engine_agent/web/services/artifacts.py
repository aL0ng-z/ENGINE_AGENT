"""Manifest-backed artifact lookup and Viewer URL policy."""

from __future__ import annotations

import os
from pathlib import Path
import stat
from urllib.parse import quote, urlsplit

from engine_agent.tooling.adapters.agent_execution import current_tool_execution
from engine_agent.platform import RuntimePaths, Settings
from engine_agent.platform.run_manager import RunManager, validate_artifact_id

_USABLE_ARTIFACT_STATUSES = frozenset({"published", "ready", "available"})


def viewer_artifact_type(record) -> str | None:
    if record.get("is_directory"):
        kind = str(record.get("kind") or "")
        if kind in {"cfd", "structural"}:
            return kind
        if kind.endswith("_structural_results"):
            return "structural"
    return None


class ArtifactService:
    def __init__(
        self,
        settings: Settings,
        runtime_paths: RuntimePaths,
        repository,
        artifact_store,
    ) -> None:
        self.settings = settings
        self.runtime_paths = runtime_paths
        self.repository = repository
        self.artifact_store = artifact_store
        self.run_manager = RunManager(runtime_paths, repository)

    @staticmethod
    def _is_reparse(path: Path) -> bool:
        info = os.lstat(path)
        attributes = getattr(info, "st_file_attributes", 0)
        marker = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        return stat.S_ISLNK(info.st_mode) or bool(attributes & marker)

    def _contained(self, relative_path: str) -> Path:
        relative = Path(relative_path)
        if not relative.is_absolute() and (relative.drive or ".." in relative.parts):
            raise ValueError("artifact path is not runtime-relative")
        root = self.runtime_paths.data_dir.resolve()
        candidate = Path(os.path.abspath(relative if relative.is_absolute() else root / relative))
        try:
            parts = candidate.relative_to(root).parts
        except ValueError as exc:
            raise ValueError("artifact path escapes runtime") from exc
        cursor = root
        for part in parts:
            cursor = cursor / part
            if os.path.lexists(cursor) and self._is_reparse(cursor):
                raise ValueError("artifact path contains a symlink or reparse point")
        return candidate

    def resolve_artifact(self, artifact_id: str) -> tuple[Path, dict] | None:
        safe_id = validate_artifact_id(artifact_id)
        record = self.repository.get_artifact(safe_id)
        if record is None or str(record.get("status", "")).lower() not in _USABLE_ARTIFACT_STATUSES:
            return None
        try:
            path = self.run_manager.verify_artifact_record(record)
        except (OSError, TypeError, ValueError):
            return None
        return path, record

    def visualization_public_base_url(self) -> str:
        port = self.settings.viewer_port
        configured = (
            (
                self.settings.environment_value(
                    "ENGINE_AGENT_VIZ_PUBLIC_BASE_URL",
                    f"http://127.0.0.1:{port}",
                )
                or f"http://127.0.0.1:{port}"
            )
            .strip()
            .rstrip("/")
        )
        parsed = urlsplit(configured)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            return f"http://127.0.0.1:{port}"
        return configured

    def visualization_url(
        self,
        artifact_id: str,
        *,
        session_id: str | None = None,
    ) -> str:
        safe_id = validate_artifact_id(artifact_id)
        encoded_artifact = quote(safe_id, safe="")
        url = f"{self.visualization_public_base_url()}/" f"?artifact_id={encoded_artifact}"
        if session_id:
            encoded_session = quote(session_id, safe="")
            url += f"&session_id={encoded_session}"
        return url

    def validate_visualization_artifact(
        self,
        artifact_id: str,
        *,
        session_id: str,
    ) -> dict | None:
        resolved = self.resolve_artifact(artifact_id)
        if resolved is None:
            return None
        path, record = resolved
        if (
            record.get("session_id") != session_id
            or viewer_artifact_type(record) is None
        ):
            return None
        try:
            path.relative_to(self.runtime_paths.scenes_dir)
        except ValueError:
            return record
        return None

    def register_visualization_directory(
        self,
        path: str | os.PathLike[str],
        *,
        session_id: str,
        turn_id: str | None,
        viz_type: str,
    ):
        candidate = self._contained(os.fspath(path))
        if not candidate.is_dir():
            raise ValueError("visualization source must be a runtime directory")
        from engine_agent.engineering.compressor.context import current_engineering_context

        engineering = current_engineering_context(required=False)
        execution = current_tool_execution()
        execution_context = (
            engineering.execution
            if engineering is not None
            else execution.context if execution is not None else None
        )
        execution_id = (
            execution_context.execution_id
            if execution_context is not None
            else turn_id or session_id
        )
        run_context = execution_context.run_context if execution_context is not None else None
        artifact_turn_id = (
            execution_context.turn_id
            if run_context is not None and execution_context is not None
            else turn_id
        )
        if run_context is not None:
            raise RuntimeError(
                "managed visualization directories must be bound after result publication"
            )
        artifact = self.artifact_store.register_existing(
            candidate,
            session_id=session_id,
            turn_id=artifact_turn_id,
            execution_id=execution_id,
            run_context=run_context,
            role="result",
            kind=viz_type,
            retention_class="successful_result",
            status="ready",
        )
        key_suffixes = {
            ".csv",
            ".geomturbo",
            ".def",
            ".res",
            ".png",
            ".jpg",
            ".jpeg",
            ".webp",
            ".log",
        }
        for child in sorted(candidate.rglob("*"), key=lambda item: item.as_posix()):
            suffix = child.suffix.lower()
            if child.is_file() and suffix in key_suffixes:
                self.artifact_store.register_existing(
                    child,
                    session_id=session_id,
                    turn_id=artifact_turn_id,
                    execution_id=execution_id,
                    run_context=run_context,
                    role="log" if suffix == ".log" else "result",
                    kind=f"{viz_type}_file",
                    retention_class="successful_result",
                    status="ready",
                )
        return artifact


__all__ = ["ArtifactService"]
