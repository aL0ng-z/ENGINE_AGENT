"""Canonical project-local runtime and machine-asset paths."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import re
import secrets
from typing import ClassVar, Iterator, Mapping

from engine_agent.core.identifiers import _DESIGN_ID_PATTERN, _RUN_ID_PATTERN
from engine_agent.core.identifiers import validate_design_id, validate_run_id

from .settings import Settings


def _generate_short_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(8)}"


def generate_design_id() -> str:
    """Return a short filesystem-safe design storage identifier."""

    return _generate_short_id("d")


def generate_run_id() -> str:
    """Return a short filesystem-safe run storage identifier."""

    return _generate_short_id("r")


@dataclass(frozen=True, slots=True)
class RuntimePaths:
    """Resolve component runtime data under ``var/runtime``.

    Legacy lookups are disabled by default for the 0.2 cutover. Migration and
    rollback tools can opt in explicitly while production code remains unable
    to fall back to the removed root-level layout.
    """

    project_root: Path
    data_dir: Path
    allow_legacy: bool = False
    owner: str | None = None

    _RUNTIME_AREAS: ClassVar[Mapping[str, Path]] = {
        "state": Path("state"),
        "designs": Path("designs"),
        "runs": Path("runs"),
        "cache": Path("cache"),
        "diagnostics": Path("diagnostics"),
        "trash": Path("trash"),
        # Temporary Viewer scenes are cache entries, not durable artifacts.
        "scenes": Path("cache") / "scenes",
        # Transitional aliases retained while callers move to manifests.
        "sessions": Path("sessions"),
        "outputs": Path("outputs"),
        "images": Path("outputs") / "images",
    }
    _LEGACY_AREAS: ClassVar[Mapping[str, Path]] = {
        "sessions": Path("sessions"),
        "outputs": Path("outputs"),
        "images": Path("static") / "images",
        "scenes": Path("Web_flow _visualization_V3") / "static",
    }

    def __post_init__(self) -> None:
        object.__setattr__(self, "project_root", Path(self.project_root).expanduser().resolve())
        object.__setattr__(self, "data_dir", Path(self.data_dir).expanduser().resolve())
        if not isinstance(self.allow_legacy, bool):
            raise TypeError("RuntimePaths.allow_legacy must be a bool")

    @classmethod
    def from_settings(cls, settings: Settings) -> "RuntimePaths":
        return cls(
            project_root=settings.project_root,
            data_dir=settings.data_dir,
            allow_legacy=settings.allow_legacy_paths,
        )

    @classmethod
    def for_agent(cls, settings: Settings) -> "RuntimePaths":
        return cls(settings.project_root, settings.data_dir / "agent", owner="agent")

    @classmethod
    def for_engineering(cls, settings: Settings) -> "RuntimePaths":
        return cls(settings.project_root, settings.data_dir / "engineering", owner="engineering")

    @classmethod
    def from_env(
        cls,
        environ: Mapping[str, str] | None = None,
        *,
        project_root: str | os.PathLike[str] | None = None,
    ) -> "RuntimePaths":
        return cls.from_settings(
            Settings.from_env(
                environ,
                project_root=project_root,
            )
        )

    @property
    def sessions_dir(self) -> Path:
        return self.write_path("sessions")

    @property
    def outputs_dir(self) -> Path:
        return self.write_path("outputs")

    @property
    def images_dir(self) -> Path:
        return self.write_path("images")

    @property
    def scenes_dir(self) -> Path:
        return self.write_path("scenes")

    @property
    def state_dir(self) -> Path:
        return self.data_dir if self.owner else self.write_path("state")

    @property
    def state_db(self) -> Path:
        return self.state_dir / ("state.sqlite3" if self.owner else "engine_agent.sqlite3")

    @property
    def graph_state_db(self) -> Path:
        return self.state_dir / ("graph.sqlite3" if self.owner else "agent_graph.sqlite3")

    @property
    def designs_dir(self) -> Path:
        return self.write_path("designs")

    @property
    def runs_dir(self) -> Path:
        return self.write_path("runs")

    @property
    def cache_dir(self) -> Path:
        return self.write_path("cache")

    @property
    def diagnostics_dir(self) -> Path:
        return self.write_path("diagnostics")

    @property
    def trash_dir(self) -> Path:
        return self.write_path("trash")

    def design_dir(
        self,
        design_id: str,
        *parts: str | os.PathLike[str],
    ) -> Path:
        """Derive a contained design path without creating it."""

        root = self.write_path("designs", validate_design_id(design_id))
        return self._contained_path(root, parts)

    def run_dir(
        self,
        run_id: str,
        *parts: str | os.PathLike[str],
    ) -> Path:
        """Derive a contained run path without creating it."""

        root = self.write_path("runs", validate_run_id(run_id))
        return self._contained_path(root, parts)

    def ensure_layout(self) -> None:
        """Create only the canonical runtime directories required at startup."""

        if self.owner == "agent":
            self.data_dir.mkdir(parents=True, exist_ok=True)
            return
        for directory in (
            self.state_dir,
            self.designs_dir,
            self.runs_dir,
            self.cache_dir,
            self.scenes_dir,
            self.diagnostics_dir,
            self.trash_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)

    def _area_root(self, area: str, *, legacy: bool) -> Path:
        mapping = self._LEGACY_AREAS if legacy else self._RUNTIME_AREAS
        try:
            relative = mapping[area]
        except KeyError as exc:
            allowed = ", ".join(sorted(mapping))
            raise ValueError(f"Unknown runtime area {area!r}; expected one of: {allowed}") from exc
        base = self.project_root if legacy else self.data_dir
        root = (base / relative).resolve()
        containment_root = self.project_root if legacy else self.data_dir
        try:
            root.relative_to(containment_root)
        except ValueError as exc:
            root_label = "project root" if legacy else "data root"
            area_label = "Legacy area" if legacy else "Runtime area"
            raise ValueError(
                f"{area_label} {area!r} resolves outside configured {root_label} "
                f"{containment_root}: {root}"
            ) from exc
        return root

    @staticmethod
    def _contained_path(root: Path, parts: tuple[str | os.PathLike[str], ...]) -> Path:
        candidate = root.joinpath(*(Path(part) for part in parts)).resolve()
        try:
            candidate.relative_to(root)
        except ValueError as exc:
            raise ValueError(f"Runtime path escapes configured root {root}") from exc
        return candidate

    def write_path(
        self,
        area: str,
        *parts: str | os.PathLike[str],
        create_parent: bool = False,
    ) -> Path:
        """Return a new-layout path, optionally creating only its parent."""

        root = self._area_root(area, legacy=False)
        candidate = self._contained_path(root, parts)
        if create_parent:
            candidate.parent.mkdir(parents=True, exist_ok=True)
        return candidate

    def read_candidates(
        self,
        area: str,
        *parts: str | os.PathLike[str],
    ) -> tuple[Path, ...]:
        """Return new then legacy candidates without creating or changing either."""

        current_root = self._area_root(area, legacy=False)
        current = self._contained_path(current_root, parts)
        if not self.allow_legacy or area not in self._LEGACY_AREAS:
            return (current,)
        legacy_root = self._area_root(area, legacy=True)
        legacy = self._contained_path(legacy_root, parts)
        if current == legacy:
            return (current,)
        return (current, legacy)

    def iter_existing(
        self,
        area: str,
        *parts: str | os.PathLike[str],
    ) -> Iterator[Path]:
        for candidate in self.read_candidates(area, *parts):
            if candidate.exists():
                yield candidate

    def find_existing(
        self,
        area: str,
        *parts: str | os.PathLike[str],
    ) -> Path | None:
        """Find an existing new or legacy path, preferring the new location."""

        return next(self.iter_existing(area, *parts), None)

    def legacy_root(self, area: str) -> Path:
        """Expose a legacy root only for migration diagnostics and rollback."""

        return self._area_root(area, legacy=True)


__all__ = [
    "RuntimePaths",
    "generate_design_id",
    "generate_run_id",
    "validate_design_id",
    "validate_run_id",
]
