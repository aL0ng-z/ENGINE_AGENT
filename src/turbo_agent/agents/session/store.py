"""Injectable persistence boundary for JSON session documents."""

from __future__ import annotations

from collections import OrderedDict
from datetime import datetime
import json
import os
from pathlib import Path
import tempfile
from typing import Any, Dict, List, Mapping, Optional, Protocol, runtime_checkable

from .context import validate_session_id


def atomic_write_json(path: str | os.PathLike[str], payload: Mapping[str, Any]) -> str:
    """Publish UTF-8 JSON with a same-directory temporary and safe replace."""

    target = Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=".session-",
        suffix=".tmp",
        dir=target.parent,
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            descriptor = -1
            json.dump(
                payload,
                stream,
                ensure_ascii=False,
                indent=2,
                allow_nan=False,
            )
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
    return str(target)


def load_json_file(path: str | os.PathLike[str]) -> Optional[Dict[str, Any]]:
    """Load one JSON object; return ``None`` when the file is absent."""

    source = Path(path)
    if not source.is_file():
        return None
    with source.open("r", encoding="utf-8") as stream:
        payload = json.load(stream)
    if not isinstance(payload, dict):
        raise ValueError("会话 JSON 根节点必须是对象")
    return payload


@runtime_checkable
class SessionStore(Protocol):
    """Persistence interface consumed by :class:`SessionRegistry`."""

    def save(self, session_id: str, payload: Mapping[str, Any]) -> str: ...

    def load(self, session_id: str) -> Optional[Dict[str, Any]]: ...

    def list(self) -> List[Dict[str, Any]]: ...

    def delete(self, session_id: str) -> bool: ...

    def legacy_exists(self, session_id: str) -> bool: ...


class JsonSessionStore:
    """Manual JSON export compatibility store; production uses SQLite."""

    def __init__(
        self,
        sessions_dir: str | os.PathLike[str],
        legacy_sessions_dir: str | os.PathLike[str] | None = None,
    ) -> None:
        self.sessions_dir = Path(sessions_dir).expanduser()
        self.legacy_sessions_dir = (
            Path(legacy_sessions_dir).expanduser() if legacy_sessions_dir is not None else None
        )

    @staticmethod
    def _real_root(root: Path) -> Path:
        return Path(os.path.realpath(os.path.abspath(os.fspath(root))))

    def _contained_path(self, root: Path, session_id: str) -> Path:
        safe_id = validate_session_id(session_id)
        real_root = self._real_root(root)
        candidate = Path(os.path.realpath(real_root / f"{safe_id}.json"))
        try:
            candidate.relative_to(real_root)
        except ValueError as exc:
            raise ValueError("非法会话文件路径") from exc
        return candidate

    def _read_candidates(self, session_id: str) -> tuple[Path, ...]:
        candidates = [self._contained_path(self.sessions_dir, session_id)]
        if self.legacy_sessions_dir is not None:
            legacy = self._contained_path(self.legacy_sessions_dir, session_id)
            if legacy not in candidates:
                candidates.append(legacy)
        return tuple(candidates)

    def save(self, session_id: str, payload: Mapping[str, Any]) -> str:
        target = self._contained_path(self.sessions_dir, session_id)
        document = dict(payload)
        document["_save_time"] = datetime.now().isoformat()
        return atomic_write_json(target, document)

    def load(self, session_id: str) -> Optional[Dict[str, Any]]:
        for candidate in self._read_candidates(session_id):
            try:
                payload = load_json_file(candidate)
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                print(f"[Memory] load failed {candidate}: {exc}")
                continue
            if payload is not None:
                return payload
        return None

    def list(self) -> List[Dict[str, Any]]:
        session_files: "OrderedDict[str, Path]" = OrderedDict()
        roots = [self.sessions_dir]
        if self.legacy_sessions_dir is not None:
            roots.append(self.legacy_sessions_dir)
        for configured_root in roots:
            root = self._real_root(configured_root)
            if not root.is_dir():
                continue
            for candidate in sorted(root.iterdir(), key=lambda item: item.name):
                if not candidate.is_file() or candidate.suffix.lower() != ".json":
                    continue
                try:
                    session_id = validate_session_id(candidate.stem)
                    safe_candidate = self._contained_path(configured_root, session_id)
                except ValueError:
                    continue
                if safe_candidate != Path(os.path.realpath(candidate)):
                    continue
                session_files.setdefault(candidate.name, candidate)

        sessions_list = []
        for filename, filepath in session_files.items():
            try:
                data = load_json_file(filepath)
                if data is None:
                    continue
                conversation_history = data.get("conversation_history", [])
                last_user_message = ""
                for message in reversed(conversation_history):
                    if isinstance(message, dict) and message.get("role") == "user":
                        last_user_message = str(message.get("content", ""))[:80]
                        break
                sessions_list.append(
                    {
                        "session_id": filename[:-5],
                        "session_start_time": data.get("session_start_time", ""),
                        "save_time": data.get("_save_time", ""),
                        "conversation_count": len(conversation_history),
                        "task_count": len(data.get("task_executions", [])),
                        "design_count": len(data.get("current_state", {}).get("design_tasks", {})),
                        "last_message": last_user_message,
                        "file_size_kb": round(filepath.stat().st_size / 1024, 1),
                    }
                )
            except (OSError, ValueError, json.JSONDecodeError, TypeError) as exc:
                print(f"[Memory] read session info failed {filename}: {exc}")
        sessions_list.sort(key=lambda item: item.get("save_time", ""), reverse=True)
        return sessions_list

    def legacy_exists(self, session_id: str) -> bool:
        candidates = self._read_candidates(session_id)
        return len(candidates) > 1 and candidates[-1].is_file()

    def delete(self, session_id: str) -> bool:
        target = self._contained_path(self.sessions_dir, session_id)
        if not target.exists():
            return False
        if not target.is_file() or target.is_symlink():
            raise ValueError("会话目标不是普通文件")
        target.unlink()
        return True


__all__ = [
    "JsonSessionStore",
    "SessionStore",
    "atomic_write_json",
    "load_json_file",
]
