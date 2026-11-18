"""Recoverable movement of session-owned runtime artifacts into trash."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import stat
import uuid
from typing import Any, Mapping

from engine_agent.core.identifiers import validate_session_id

from .paths import RuntimePaths
from .native_checkpoints import delete_native_thread


class SessionTrashError(RuntimeError):
    """A trash operation could not preserve containment or reversibility."""


@dataclass(frozen=True, slots=True)
class _Move:
    source: Path
    destination: Path


class SessionTrashManager:
    """Move manifests and files together while retaining original paths."""

    def __init__(self, runtime_paths: RuntimePaths, repository: Any) -> None:
        self.runtime_paths = runtime_paths
        self.repository = repository
        self.root = runtime_paths.data_dir.resolve()

    @staticmethod
    def _is_reparse(path: Path) -> bool:
        info = os.lstat(path)
        attributes = getattr(info, "st_file_attributes", 0)
        marker = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        return stat.S_ISLNK(info.st_mode) or bool(attributes & marker)

    def _contained(self, value: str | os.PathLike[str]) -> Path:
        supplied = Path(value)
        candidate = supplied if supplied.is_absolute() else self.root / supplied
        candidate = Path(os.path.abspath(candidate))
        try:
            relative = candidate.relative_to(self.root)
        except ValueError as exc:
            raise SessionTrashError(f"path is outside runtime: {candidate}") from exc
        if relative == Path("."):
            raise SessionTrashError("runtime root cannot be moved")
        cursor = self.root
        for part in relative.parts:
            cursor = cursor / part
            if os.path.lexists(cursor) and self._is_reparse(cursor):
                raise SessionTrashError(f"symlink/reparse point is forbidden: {cursor}")
        return candidate

    def _relative(self, path: Path) -> str:
        return self._contained(path).relative_to(self.root).as_posix()

    @staticmethod
    def _under(path: Path, root: Path) -> bool:
        try:
            path.relative_to(root)
        except ValueError:
            return False
        return True

    @staticmethod
    def _move(source: Path, destination: Path) -> _Move | None:
        if not source.exists():
            return None
        if destination.exists():
            raise SessionTrashError(f"trash destination already exists: {destination}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        os.replace(source, destination)
        return _Move(source, destination)

    @staticmethod
    def _rollback(moves: list[_Move]) -> None:
        for move in reversed(moves):
            if move.destination.exists() and not move.source.exists():
                move.source.parent.mkdir(parents=True, exist_ok=True)
                os.replace(move.destination, move.source)

    def _remove(self, path: Path) -> None:
        safe = self._contained(path)
        if not os.path.lexists(safe):
            return
        if self._is_reparse(safe):
            raise SessionTrashError("trash cleanup refuses symlink/reparse points")
        if safe.is_dir():
            for child in list(safe.iterdir()):
                self._remove(child)
            safe.rmdir()
        else:
            safe.unlink()

    def _validate_tree(self, path: Path) -> int:
        """拒绝链接，并统计这次实际删除树的文件字节（含未登记日志）。"""
        safe = self._contained(path)
        if not os.path.lexists(safe):
            return 0
        if self._is_reparse(safe):
            raise SessionTrashError("trash cleanup refuses symlink/reparse points")
        if safe.is_dir():
            return sum(self._validate_tree(child) for child in safe.iterdir())
        return safe.stat().st_size

    def trash(self, session_id: str) -> bool:
        safe_session = validate_session_id(session_id)
        runs = self.repository.list_runs(session_id=safe_session)
        artifacts = self.repository.list_artifacts(session_id=safe_session)
        moves: list[_Move] = []
        mappings: list[tuple[Path, Path]] = []
        trash_root = self._contained(self.runtime_paths.trash_dir / safe_session)
        try:
            for run in runs:
                run_id = str(run["run_id"])
                source = self._contained(self.runtime_paths.runs_dir / run_id)
                destination = self._contained(trash_root / "runs" / run_id)
                move = self._move(source, destination)
                if move is not None:
                    moves.append(move)
                    mappings.append((source, destination))

            ordered = sorted(
                artifacts,
                key=lambda item: len(Path(str(item["relative_path"])).parts),
            )
            for artifact in ordered:
                source = self._contained(str(artifact["relative_path"]))
                if any(self._under(source, mapped_source) for mapped_source, _ in mappings):
                    continue
                destination = self._contained(
                    trash_root / "artifacts" / str(artifact["artifact_id"]) / source.name
                )
                move = self._move(source, destination)
                if move is not None:
                    moves.append(move)
                    mappings.append((source, destination))

            with self.repository.unit_of_work() as uow:
                changed = uow.trash_session(safe_session)
                if not changed:
                    raise SessionTrashError(f"session is absent or already trashed: {safe_session}")
                for artifact in artifacts:
                    original = self._contained(str(artifact["relative_path"]))
                    replacement = original
                    for source, destination in mappings:
                        if self._under(original, source):
                            replacement = destination / original.relative_to(source)
                            break
                    metadata = dict(artifact.get("metadata") or {})
                    metadata["trash_original_relative_path"] = self._relative(original)
                    metadata["trash_previous_status"] = artifact.get("status") or "ready"
                    metadata["trash_previous_retention_class"] = (
                        artifact.get("retention_class") or "session"
                    )
                    uow.save_artifact(
                        artifact_id=artifact["artifact_id"],
                        relative_path=self._relative(replacement),
                        status="trashed",
                        retention_class="trash",
                        metadata=metadata,
                    )
            return True
        except Exception:
            self._rollback(moves)
            raise

    def untrash(self, session_id: str) -> bool:
        safe_session = validate_session_id(session_id)
        artifacts = self.repository.list_artifacts(session_id=safe_session)
        moves: list[_Move] = []
        mappings: list[tuple[Path, Path]] = []
        trash_root = self._contained(self.runtime_paths.trash_dir / safe_session)
        try:
            for run in self.repository.list_runs(session_id=safe_session):
                run_id = str(run["run_id"])
                source = self._contained(trash_root / "runs" / run_id)
                destination = self._contained(self.runtime_paths.runs_dir / run_id)
                move = self._move(source, destination)
                if move is not None:
                    moves.append(move)
                    mappings.append((source, destination))

            ordered = sorted(
                artifacts,
                key=lambda item: len(Path(str(item["relative_path"])).parts),
            )
            for artifact in ordered:
                metadata = artifact.get("metadata") or {}
                original_relative = metadata.get("trash_original_relative_path")
                if not isinstance(original_relative, str):
                    continue
                source = self._contained(str(artifact["relative_path"]))
                if any(self._under(source, mapped_source) for mapped_source, _ in mappings):
                    continue
                destination = self._contained(original_relative)
                move = self._move(source, destination)
                if move is not None:
                    moves.append(move)
                    mappings.append((source, destination))

            with self.repository.unit_of_work() as uow:
                changed = uow.untrash_session(safe_session)
                if not changed:
                    raise SessionTrashError(f"session is not trashed: {safe_session}")
                for artifact in artifacts:
                    metadata = dict(artifact.get("metadata") or {})
                    original_relative = metadata.pop("trash_original_relative_path", None)
                    previous_status = metadata.pop("trash_previous_status", "ready")
                    previous_retention = metadata.pop(
                        "trash_previous_retention_class",
                        "session",
                    )
                    if not isinstance(original_relative, str):
                        continue
                    uow.save_artifact(
                        artifact_id=artifact["artifact_id"],
                        relative_path=original_relative,
                        status=str(previous_status),
                        retention_class=str(previous_retention),
                        metadata=metadata,
                    )
            return True
        except Exception:
            self._rollback(moves)
            raise

    def purge(self, session_id: str) -> dict[str, Any]:
        """Permanently remove one trashed session through a contained staging path."""

        safe_session = validate_session_id(session_id)
        summary = next(
            (
                item
                for item in self.repository.list_sessions(
                    include_archived=True,
                    include_trashed=True,
                )
                if item.get("session_id") == safe_session
            ),
            None,
        )
        if summary is None or summary.get("status") != "trashed":
            raise SessionTrashError(f"session is not trashed: {safe_session}")

        trash_root = self._contained(self.runtime_paths.trash_dir / safe_session)
        reclaimed_bytes = self._validate_tree(trash_root)
        staging = self._contained(
            self.runtime_paths.trash_dir / f".purging-{safe_session}-{uuid.uuid4().hex}"
        )
        move = self._move(trash_root, staging)
        try:
            if self.runtime_paths.owner != "engineering":
                delete_native_thread(
                    self._contained(self.runtime_paths.graph_state_db), safe_session
                )
                for task in self.repository.list_tasks(session_id=safe_session):
                    delete_native_thread(
                        self._contained(self.runtime_paths.graph_state_db), task["run_id"]
                    )
            if not self.repository.purge_trashed_session(safe_session):
                raise SessionTrashError(f"session purge was rejected: {safe_session}")
        except Exception:
            if move is not None:
                self._rollback([move])
            raise

        warning = ""
        if move is not None:
            try:
                self._remove(staging)
            except Exception as exc:
                # 数据库记录已完成永久删除；遗留项仍严格位于 runtime/trash。
                warning = f"暂存目录清理失败（{type(exc).__name__}）"
        return {
            "session_id": safe_session,
            "reclaimed_bytes": reclaimed_bytes if not warning else 0,
            "warning": warning,
        }


__all__ = ["SessionTrashError", "SessionTrashManager"]
