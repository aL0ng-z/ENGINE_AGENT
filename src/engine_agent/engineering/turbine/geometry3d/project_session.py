"""In-memory per-cascade state for the desktop 3D design workflow."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from .advanced_contracts import Blade3DBuildRequest
from .contracts import Blade3DSectionsData


Cascade3DStatus = Literal["not_generated", "ready", "stale", "saved", "failed"]


@dataclass(frozen=True)
class Cascade3DFormDraft:
    """Unvalidated widget values captured without importing Qt."""

    values: dict[str, object]

    def copy(self) -> Cascade3DFormDraft:
        return Cascade3DFormDraft(values=deepcopy(self.values))


@dataclass
class Cascade3DSessionState:
    """Draft, last valid geometry and lifecycle state for one cascade."""

    cascade_idx: int
    status: Cascade3DStatus = "not_generated"
    draft: Cascade3DFormDraft | None = None
    request: Blade3DBuildRequest | None = None
    result: Blade3DSectionsData | None = None
    saved_path: Path | None = None
    last_error: str | None = None
    engineering_result: object | None = None
    draft_dirty: bool = False
    stale_reason: str | None = None

    @property
    def can_output(self) -> bool:
        return self.result is not None and self.status in {"ready", "saved"}


@dataclass
class Blade3DProjectSession:
    """Own all cascade editor states for one loaded 2D project/source pair."""

    cascade_indices: tuple[int, ...]
    _states: dict[int, Cascade3DSessionState] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        if not self.cascade_indices:
            raise ValueError("3D project session requires at least one cascade")
        if len(set(self.cascade_indices)) != len(self.cascade_indices):
            raise ValueError("3D project session cascade indexes must be unique")
        self._states = {
            index: Cascade3DSessionState(cascade_idx=index)
            for index in self.cascade_indices
        }

    def state(self, cascade_idx: int) -> Cascade3DSessionState:
        try:
            return self._states[int(cascade_idx)]
        except KeyError as exc:
            raise ValueError(f"3D project session has no cascade {cascade_idx}") from exc

    def states(self) -> tuple[Cascade3DSessionState, ...]:
        return tuple(self._states[index] for index in self.cascade_indices)

    def capture_draft(
        self,
        cascade_idx: int,
        draft: Cascade3DFormDraft,
        *,
        dirty: bool | None = None,
    ) -> None:
        state = self.state(cascade_idx)
        state.draft = draft.copy()
        if dirty is not None:
            state.draft_dirty = bool(dirty)

    def record_success(
        self,
        cascade_idx: int,
        request: Blade3DBuildRequest,
        result: Blade3DSectionsData,
    ) -> None:
        state = self.state(cascade_idx)
        state.request = request.model_copy(deep=True)
        state.result = result.model_copy(deep=True)
        state.status = "ready"
        state.saved_path = None
        state.last_error = None
        state.stale_reason = None
        state.draft_dirty = False

    def restore_saved(
        self,
        cascade_idx: int,
        result: Blade3DSectionsData,
        saved_path: str | Path,
        *,
        request: Blade3DBuildRequest | None = None,
        current: bool,
        stale_reason: str | None = None,
    ) -> None:
        state = self.state(cascade_idx)
        state.request = request.model_copy(deep=True) if request is not None else None
        state.result = result.model_copy(deep=True)
        state.saved_path = Path(saved_path).resolve()
        state.status = "saved" if current else "stale"
        state.stale_reason = None if current else (stale_reason or "saved inputs changed")
        state.last_error = None
        state.draft_dirty = False

    def record_failure(self, cascade_idx: int, message: str) -> None:
        state = self.state(cascade_idx)
        state.last_error = str(message)
        state.draft_dirty = True
        if state.result is None:
            state.status = "failed"
        else:
            state.status = "stale"
            state.stale_reason = "generation failed after inputs changed"

    def mark_stale(self, cascade_idx: int, reason: str = "inputs changed") -> None:
        state = self.state(cascade_idx)
        state.draft_dirty = True
        if state.result is not None:
            state.status = "stale"
            state.stale_reason = reason

    def mark_saved(self, cascade_idx: int, path: str | Path) -> None:
        state = self.state(cascade_idx)
        if state.result is None or state.status != "ready":
            raise ValueError(f"cascade {cascade_idx} has no ready result to save")
        state.status = "saved"
        state.saved_path = Path(path).resolve()
        state.draft_dirty = False
        state.stale_reason = None

    def record_engineering_result(self, cascade_idx: int, result: object) -> None:
        self.state(cascade_idx).engineering_result = result

    def valid_results(self) -> dict[int, Blade3DSectionsData]:
        return {
            state.cascade_idx: state.result.model_copy(deep=True)
            for state in self.states()
            if state.can_output and state.result is not None
        }

    def has_unsaved_changes(self) -> bool:
        return any(
            state.draft_dirty or state.status == "ready"
            for state in self.states()
        )
