'''Manifest-backed publication for immutable runtime artifacts.'''

from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import re
import shutil
import tempfile
from types import MappingProxyType
from typing import Any, Mapping

from engine_agent.tooling.contracts import RunContext

from .paths import RuntimePaths
from .run_manager import ArtifactRecord, RunManager

_SAFE_COMPONENT = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$')
_COPY_BUFFER_BYTES = 1024 * 1024


class ArtifactConflictError(FileExistsError):
    '''Compatibility exception retained for callers of the former store.'''


@dataclass(frozen=True, slots=True)
class ArtifactCategory:
    '''Transitional category metadata for engineering components.'''

    root: Path
    url_prefix: str = ''

    def __post_init__(self) -> None:
        object.__setattr__(self, 'root', Path(self.root).expanduser().resolve())


@dataclass(slots=True)
class RuntimeArtifactStore:
    '''Copy, verify, register, and expose artifacts solely through artifact IDs.'''

    runtime_paths: RuntimePaths
    repository: Any
    run_manager: RunManager | None = None
    component_categories: Mapping[str, ArtifactCategory] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.runtime_paths.ensure_layout()
        if self.run_manager is None:
            self.run_manager = RunManager(self.runtime_paths, self.repository)
        categories = dict(self.component_categories)
        for category in categories.values():
            if not isinstance(category, ArtifactCategory):
                raise TypeError('component artifact categories must be ArtifactCategory values')
        self.component_categories = MappingProxyType(categories)

    @staticmethod
    def _validate_component(value: str, label: str) -> str:
        if not isinstance(value, str) or _SAFE_COMPONENT.fullmatch(value) is None:
            raise ValueError(f'invalid artifact {label}: {value!r}')
        return value

    @staticmethod
    def _validate_name(value: str) -> str:
        if (
            not isinstance(value, str)
            or not value
            or len(value) > 255
            or value in {'.', '..'}
            or Path(value).name != value
            or any(ord(character) < 32 for character in value)
        ):
            raise ValueError(f'invalid artifact name: {value!r}')
        return value

    @staticmethod
    def _role_for_category(category: str) -> str:
        return 'cache' if category == 'scenes' else 'result'

    @staticmethod
    def _retention_for_category(category: str) -> str:
        return 'scene' if category == 'scenes' else 'successful_result'

    def _copy_file(self, source: Path, destination: Path) -> None:
        destination.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary_name = tempfile.mkstemp(
            prefix=f'.{destination.name}.',
            suffix='.tmp',
            dir=destination.parent,
        )
        temporary = Path(temporary_name)
        try:
            with source.open('rb') as source_stream, os.fdopen(descriptor, 'wb') as target_stream:
                descriptor = -1
                shutil.copyfileobj(source_stream, target_stream, _COPY_BUFFER_BYTES)
                target_stream.flush()
                os.fsync(target_stream.fileno())
            os.replace(temporary, destination)
        finally:
            if descriptor >= 0:
                os.close(descriptor)
            temporary.unlink(missing_ok=True)

    def register_existing(
        self,
        source: Path,
        *,
        session_id: str,
        execution_id: str,
        turn_id: str | None = None,
        run_context: RunContext | None = None,
        role: str = 'result',
        kind: str = 'file',
        retention_class: str = 'successful_result',
        status: str = 'ready',
        metadata: Mapping[str, Any] | None = None,
    ) -> ArtifactRecord:
        '''Register an already-contained file or logical directory.'''

        self._validate_component(session_id, 'session_id')
        self._validate_component(execution_id, 'execution_id')
        if turn_id is not None:
            self._validate_component(turn_id, 'turn_id')
        assert self.run_manager is not None
        return self.run_manager.register_existing(
            Path(source),
            session_id=session_id,
            turn_id=turn_id,
            execution_id=execution_id,
            run_context=run_context,
            role=role,
            kind=kind,
            retention=retention_class,
            status=status,
            metadata=metadata,
        )

    def publish(
        self,
        source: Path,
        *,
        session_id: str,
        task_id: str | None = None,
        execution_id: str | None = None,
        turn_id: str | None = None,
        category: str,
        name: str | None = None,
        run_context: RunContext | None = None,
        design_task_id: str | None = None,
    ) -> str:
        '''Publish one file and return /api/artifacts/<artifact_id>.'''

        source_path = Path(source).expanduser()
        if source_path.is_symlink() or not source_path.is_file():
            raise ValueError(f'artifact source must be a regular non-symlink file: {source}')
        source_path = source_path.resolve()
        execution = execution_id or task_id
        if execution is None:
            raise ValueError('execution_id must be provided')
        if task_id is not None and execution_id is not None and task_id != execution_id:
            raise ValueError('task_id compatibility alias must equal execution_id')
        session = self._validate_component(session_id, 'session_id')
        execution = self._validate_component(execution, 'execution_id')
        turn = (
            self._validate_component(turn_id, 'turn_id')
            if turn_id is not None
            else None
        )
        target_name = self._validate_name(name or source_path.name)
        role = self._role_for_category(category)
        retention = self._retention_for_category(category)
        assert self.run_manager is not None

        if category == 'scenes':
            scene_root = self.runtime_paths.scenes_dir / execution
            destination = scene_root / target_name
            if destination.exists():
                destination = (
                    scene_root
                    / f'{Path(target_name).stem}-{os.urandom(4).hex()}{Path(target_name).suffix}'
                )
            self._copy_file(source_path, destination)
            record = self.register_existing(
                destination,
                session_id=session,
                turn_id=turn,
                execution_id=execution,
                role=role,
                kind=category,
                retention_class=retention,
            )
            return record.download_url

        if run_context is None:
            run_context = self.run_manager.start(
                session_id=session,
                turn_id=turn,
                execution_id=execution,
                design_task_id=self._validate_component(
                    design_task_id or execution,
                    'design_task_id',
                ),
                scheme_index=1,
                design_version=1,
                kind=category,
            )
        try:
            work_target = run_context.work_path(self.runtime_paths, target_name)
            self._copy_file(source_path, work_target)
            records = self.run_manager.publish_from_work(
                run_context,
                work_target,
                session_id=session,
                turn_id=turn,
                execution_id=execution,
                kind=category,
                name=target_name,
                retention=retention,
                include_key_files=False,
            )
        except Exception as exc:
            from datetime import datetime, timezone

            recoverable = self.run_manager.completion_marker_path(run_context.run_id).is_file()
            self.run_manager.repository.update_run(
                run_context.run_id,
                status="interrupted" if recoverable else "failed",
                error=str(exc),
                finished_at=datetime.now(timezone.utc).isoformat(),
            )
            if not recoverable:
                self.run_manager.clear_publication_lock(run_context.run_id)
            raise
        return records[0].download_url


__all__ = ['ArtifactCategory', 'ArtifactConflictError', 'RuntimeArtifactStore']
