"""Stable run and case paths shared by all pipeline stages."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import json
from pathlib import Path
import re
from typing import Literal

from .config import PipelineSettings

_IDENTIFIER = re.compile(r"^[A-Za-z0-9_-]+$")
_CONDITION_IDENTIFIER = re.compile(r"^[A-Za-z0-9-]+$")
StageName = Literal["geometry", "mesh", "cfx", "solve", "postprocess"]


def create_run_id(now: datetime | None = None) -> str:
    instant = now or datetime.now(timezone.utc)
    return "R" + instant.strftime("%Y%m%dT%H%M%S%fZ")


@dataclass(frozen=True)
class RunContext:
    """Canonical filesystem layout for one pipeline run."""

    run_id: str
    root: Path

    @classmethod
    def resolve(
        cls,
        run_dir: str | Path | None = None,
        *,
        settings: PipelineSettings | None = None,
        run_id: str | None = None,
        create: bool = True,
    ) -> "RunContext":
        active_settings = settings or PipelineSettings()
        requested = (
            Path(run_dir).expanduser().resolve() if run_dir is not None else None
        )
        active_id = run_id or _existing_run_id(requested) or create_run_id()
        if not _IDENTIFIER.fullmatch(active_id):
            raise ValueError("run_id may contain only letters, digits, '_' and '-'")
        root = requested or (active_settings.runs_root / active_id).resolve()
        context = cls(run_id=active_id, root=root)
        if create:
            context.ensure_layout()
        return context

    @classmethod
    def create(
        cls,
        run_dir: str | Path | None = None,
        *,
        settings: PipelineSettings | None = None,
        run_id: str | None = None,
    ) -> "RunContext":
        return cls.resolve(
            run_dir,
            settings=settings,
            run_id=run_id,
            create=True,
        )

    @property
    def design_dir(self) -> Path:
        return self.root / "design"

    @property
    def optimization_dir(self) -> Path:
        return self.root / "optimization"

    @property
    def geometry_dir(self) -> Path:
        return self.root / "geometry"

    @property
    def geometry_input_dir(self) -> Path:
        return self.geometry_dir / "input"

    @property
    def cfd_dir(self) -> Path:
        return self.root / "cfd"

    @property
    def mesh_dir(self) -> Path:
        return self.cfd_dir / "mesh"

    @property
    def cfx_dir(self) -> Path:
        return self.mesh_dir / "cfx"

    @property
    def solve_dir(self) -> Path:
        return self.cfd_dir / "solve"

    @property
    def postprocess_dir(self) -> Path:
        return self.cfd_dir / "post"

    @property
    def characteristic_dir(self) -> Path:
        return self.cfd_dir / "characteristic"

    @property
    def logs_dir(self) -> Path:
        return self.root / "logs"

    @property
    def log_path(self) -> Path:
        return self.logs_dir / "run.log"

    @property
    def case_status_path(self) -> Path:
        return self.characteristic_dir / "condition_status.csv"

    def case(self, case_id: str) -> "CaseContext":
        return CaseContext(run=self, case_id=case_id)

    def condition(
        self,
        geometry_case_id: str,
        condition_id: str,
    ) -> "ConditionContext":
        return ConditionContext(
            run=self,
            geometry_case_id=geometry_case_id,
            condition_id=condition_id,
        )

    def ensure_layout(self) -> None:
        for directory in (
            self.design_dir,
            self.optimization_dir,
            self.geometry_input_dir,
            self.mesh_dir,
            self.solve_dir,
            self.postprocess_dir,
            self.characteristic_dir,
            self.logs_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)


@dataclass(frozen=True)
class CaseContext:
    run: RunContext
    case_id: str

    def __post_init__(self) -> None:
        if not _IDENTIFIER.fullmatch(self.case_id):
            raise ValueError("case_id may contain only letters, digits, '_' and '-'")

    @property
    def root(self) -> Path:
        return self.run.geometry_dir / self.case_id

    @property
    def geometry_dir(self) -> Path:
        return self.root

    @property
    def mesh_dir(self) -> Path:
        return self.run.mesh_dir / self.case_id

    @property
    def cfx_dir(self) -> Path:
        return self.run.cfx_dir / self.case_id

    @property
    def solve_dir(self) -> Path:
        return self.run.solve_dir / self.case_id

    @property
    def postprocess_dir(self) -> Path:
        return self.run.postprocess_dir / self.case_id

    def stage_dir(self, stage: StageName) -> Path:
        return {
            "geometry": self.geometry_dir,
            "mesh": self.mesh_dir,
            "cfx": self.cfx_dir,
            "solve": self.solve_dir,
            "postprocess": self.postprocess_dir,
        }[stage]

    def solver_attempt_dir(self, attempt_number: int) -> Path:
        if type(attempt_number) is not int or attempt_number < 1:
            raise ValueError("attempt_number must be a positive integer")
        return self.solve_dir / f"attempt_{attempt_number:04d}"

    def condition(self, condition_id: str) -> "ConditionContext":
        return ConditionContext(
            run=self.run,
            geometry_case_id=self.case_id,
            condition_id=condition_id,
        )


@dataclass(frozen=True)
class ConditionContext:
    """Canonical paths for one geometry/operating-condition pair."""

    run: RunContext
    geometry_case_id: str
    condition_id: str

    def __post_init__(self) -> None:
        if not _IDENTIFIER.fullmatch(self.geometry_case_id):
            raise ValueError(
                "geometry_case_id may contain only letters, digits, '_' and '-'"
            )
        if not _CONDITION_IDENTIFIER.fullmatch(self.condition_id):
            raise ValueError(
                "condition_id may contain only letters, digits and '-'"
            )

    @property
    def pair_id(self) -> tuple[str, str]:
        return self.geometry_case_id, self.condition_id

    @property
    def cfx_dir(self) -> Path:
        return self.run.cfx_dir / self.geometry_case_id / self.condition_id

    @property
    def solve_dir(self) -> Path:
        return self.run.solve_dir / self.geometry_case_id / self.condition_id

    @property
    def postprocess_dir(self) -> Path:
        return self.run.postprocess_dir / self.geometry_case_id / self.condition_id

    def cfx_attempt_dir(self, attempt_number: int) -> Path:
        return self.cfx_dir / _attempt_name(attempt_number)

    def solver_attempt_dir(self, attempt_number: int) -> Path:
        return self.solve_dir / _attempt_name(attempt_number)

    def postprocess_attempt_dir(self, attempt_number: int) -> Path:
        return self.postprocess_dir / _attempt_name(attempt_number)


def _attempt_name(attempt_number: int) -> str:
    if type(attempt_number) is not int or attempt_number < 1:
        raise ValueError("attempt_number must be a positive integer")
    return f"attempt_{attempt_number:04d}"


def _existing_run_id(root: Path | None) -> str | None:
    if root is None or not root.is_dir():
        return None
    manifest = root / "geometry" / "geometry_stage_manifest.json"
    if not manifest.is_file():
        return None
    payload = json.loads(manifest.read_text(encoding="utf-8-sig"))
    value = payload.get("run_id")
    if isinstance(value, str) and value:
        return value
    return None
