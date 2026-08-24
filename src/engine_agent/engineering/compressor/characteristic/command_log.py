"""Run-scoped command logs for characteristic CFX Solve/Post invocations."""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import threading
from typing import Any
import uuid

from ..context import current_engineering_context

_LOG_LOCK = threading.RLock()
_SAFE_STEM = re.compile(r"[^A-Za-z0-9_.-]+")
_SECRET_ASSIGNMENT = re.compile(
    r"(?i)\b(api[_-]?key|authorization|access[_-]?token|secret|password)" r"(\s*[:=]\s*)([^\s,;]+)"
)
_BEARER_TOKEN = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+")
_OPENAI_TOKEN = re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b")


def _redact(text: Any) -> str:
    value = "" if text is None else str(text)
    value = _SECRET_ASSIGNMENT.sub(r"\1\2<redacted>", value)
    value = _BEARER_TOKEN.sub("Bearer <redacted>", value)
    return _OPENAI_TOKEN.sub("<redacted>", value)


def redact_characteristic_output(text: Any) -> str:
    """Redact common credential forms before persisting legacy command output."""

    return _redact(text)


def _write_text_atomic(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.parent / f".{path.name}.{uuid.uuid4().hex}.tmp"
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _load_manifest(path: Path, *, run_id: str) -> dict[str, Any]:
    if not path.is_file():
        return {
            "schema": "engine-agent-command-log",
            "version": 1,
            "run_id": run_id,
            "kind": "characteristic",
            "commands": [],
        }
    payload = json.loads(path.read_text(encoding="utf-8"))
    if (
        payload.get("schema") != "engine-agent-command-log"
        or payload.get("version") != 1
        or payload.get("run_id") != run_id
        or not isinstance(payload.get("commands"), list)
    ):
        raise ValueError(f"invalid characteristic command manifest: {path}")
    return payload


def _command_status(
    command: Any | None,
    *,
    error: Any | None,
    status: str | None,
) -> str:
    if status is not None:
        return status
    if command is None:
        return "failed"
    if bool(getattr(command, "timed_out", False)):
        return "timed_out"
    if (
        bool(getattr(command, "terminated", False))
        or getattr(command, "launch_error", None)
        or getattr(command, "returncode", None) != 0
        or bool(getattr(command, "missing_outputs", ()))
        or error is not None
    ):
        return "failed"
    return "succeeded"


def record_characteristic_command(
    operation: str,
    command: Any | None,
    *,
    executable: str,
    pressure: int,
    timeout_seconds: float | None,
    case_id: int | None = None,
    angular_velocity: float | None = None,
    error: Any | None = None,
    status: str | None = None,
    duration_seconds: float | None = None,
    timed_out: bool | None = None,
    terminated: bool | None = None,
) -> Path | None:
    """Append one redacted command record without changing solver behavior."""

    try:
        context = current_engineering_context(required=False)
        if context is None or context.execution.run_context is None:
            return None
        logs_root = context.metadata.get("run_logs_root")
        if logs_root is None:
            return None
        run_id = context.execution.run_context.run_id
        log_dir = Path(logs_root) / "characteristic"
        manifest_path = log_dir / "commands.json"
        with _LOG_LOCK:
            payload = _load_manifest(manifest_path, run_id=run_id)
            sequence = len(payload["commands"]) + 1
            operation_stem = _SAFE_STEM.sub("-", operation).strip("-") or "command"
            pressure_stem = str(pressure).replace("-", "m")
            stem = f"{sequence:04d}-{operation_stem}-p{pressure_stem}"
            stdout_name = f"{stem}.stdout.log"
            stderr_name = f"{stem}.stderr.log"
            stdout = _redact(getattr(command, "stdout", ""))
            stderr = _redact(
                getattr(command, "stderr", "")
                or getattr(command, "launch_error", "")
                or error
                or ""
            )
            command_duration = getattr(command, "duration_seconds", None)
            if duration_seconds is None:
                duration_seconds = command_duration
            command_timed_out = (
                bool(getattr(command, "timed_out", False)) if timed_out is None else bool(timed_out)
            )
            command_terminated = (
                bool(getattr(command, "terminated", False))
                if terminated is None
                else bool(terminated)
            )
            _write_text_atomic(log_dir / stdout_name, stdout)
            _write_text_atomic(log_dir / stderr_name, stderr)
            missing_outputs = [
                Path(path).name for path in getattr(command, "missing_outputs", ()) or ()
            ]
            payload["commands"].append(
                {
                    "sequence": sequence,
                    "name": operation,
                    "operation": operation,
                    "case_id": case_id,
                    "back_pressure": pressure,
                    "angular_velocity_rpm": angular_velocity,
                    "executable": Path(executable).name,
                    "returncode": getattr(command, "returncode", None),
                    "duration_seconds": float(duration_seconds or 0.0),
                    "timeout_seconds": timeout_seconds,
                    "timed_out": command_timed_out,
                    "terminated": command_terminated,
                    "launch_error": _redact(getattr(command, "launch_error", "") or error or ""),
                    "missing_outputs": missing_outputs,
                    "status": _command_status(
                        command,
                        error=error,
                        status=status,
                    ),
                    "stdout_log": stdout_name,
                    "stderr_log": stderr_name,
                    "recorded_at": datetime.now(timezone.utc).isoformat(),
                }
            )
            _write_text_atomic(
                manifest_path,
                json.dumps(
                    payload,
                    ensure_ascii=False,
                    sort_keys=True,
                    indent=2,
                    allow_nan=False,
                )
                + "\n",
            )
        return manifest_path
    except Exception as exc:
        print("[Characteristic] command log warning: " f"{type(exc).__name__}: {_redact(exc)}")
        return None


__all__ = ["record_characteristic_command", "redact_characteristic_output"]
