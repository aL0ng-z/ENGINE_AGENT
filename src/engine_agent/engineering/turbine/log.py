"""Small append-only run logger with stage timing helpers."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import threading
import time
from typing import Iterator, Literal

from .context import RunContext

StageStatus = Literal[
    "started",
    "completed",
    "partial",
    "failed",
    "stopped",
    "reused",
    "skipped",
]
_WRITE_LOCK = threading.Lock()


@dataclass
class StageOutcome:
    """Mutable outcome filled by a stage before its timing context exits."""

    status: StageStatus = "completed"
    message: str = ""


class RunLogger:
    """Write one JSON object per line to ``logs/run.log``."""

    def __init__(self, target: RunContext | str | Path) -> None:
        self.path = target.log_path if isinstance(target, RunContext) else Path(target)

    def stage(
        self,
        stage: str,
        status: StageStatus,
        *,
        case_id: str | None = None,
        elapsed_seconds: float | None = None,
        message: str = "",
    ) -> None:
        record: dict[str, object] = {
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "stage": stage,
            "status": status,
        }
        if case_id is not None:
            record["case_id"] = case_id
        if elapsed_seconds is not None:
            record["elapsed_seconds"] = round(float(elapsed_seconds), 6)
        if message:
            record["message"] = message
        self._append(record)

    def message(self, message: str, *, level: str = "INFO") -> None:
        self._append(
            {
                "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                "level": level.upper(),
                "message": message,
            }
        )

    @contextmanager
    def timed_stage(
        self,
        stage: str,
        *,
        case_id: str | None = None,
    ) -> Iterator[StageOutcome]:
        started = time.monotonic()
        outcome = StageOutcome()
        self.stage(stage, "started", case_id=case_id)
        try:
            yield outcome
        except Exception as exc:
            self.stage(
                stage,
                "failed",
                case_id=case_id,
                elapsed_seconds=time.monotonic() - started,
                message=f"{type(exc).__name__}: {exc}",
            )
            raise
        self.stage(
            stage,
            outcome.status,
            case_id=case_id,
            elapsed_seconds=time.monotonic() - started,
            message=outcome.message,
        )

    def _append(self, record: dict[str, object]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
        with _WRITE_LOCK, self.path.open("a", encoding="utf-8", newline="\n") as handle:
            handle.write(line)
