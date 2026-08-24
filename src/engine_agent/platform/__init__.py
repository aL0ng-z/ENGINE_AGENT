"""Shared configuration, paths, process, artifact, and console primitives."""

from .artifacts import ArtifactCategory, ArtifactConflictError, RuntimeArtifactStore
from .console import harden_console_streams
from .chat_models import ConfiguredChatModelFactory
from .paths import (
    RuntimePaths,
    generate_design_id,
    generate_run_id,
    validate_design_id,
    validate_run_id,
)
from .maintenance import RetentionPolicy, StorageMaintenance, StorageSafetyError
from .run_manager import (
    ArtifactRecord,
    RunManager,
    RunStateError,
    generate_artifact_id,
    validate_artifact_id,
)
from .session_trash import SessionTrashError, SessionTrashManager
from .process import (
    CommandExecutionError,
    CommandResult,
    CommandRunner,
    CommandSpec,
    RunningCommand,
)
from .settings import (
    LegacyEnvironmentVariableWarning,
    Settings,
    SettingsError,
    discover_project_root,
    load_settings,
    resolve_environment_value,
)

__all__ = [
    "ArtifactCategory",
    "ArtifactConflictError",
    "ArtifactRecord",
    "CommandExecutionError",
    "CommandResult",
    "CommandRunner",
    "CommandSpec",
    "ConfiguredChatModelFactory",
    "LegacyEnvironmentVariableWarning",
    "RunningCommand",
    "RuntimeArtifactStore",
    "RuntimePaths",
    "RunManager",
    "RunStateError",
    "Settings",
    "SettingsError",
    "SessionTrashError",
    "SessionTrashManager",
    "StorageMaintenance",
    "StorageSafetyError",
    "RetentionPolicy",
    "discover_project_root",
    "generate_design_id",
    "generate_artifact_id",
    "generate_run_id",
    "harden_console_streams",
    "load_settings",
    "resolve_environment_value",
    "validate_design_id",
    "validate_artifact_id",
    "validate_run_id",
]
