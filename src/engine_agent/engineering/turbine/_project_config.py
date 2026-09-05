"""Shared project-root configuration helpers."""

from __future__ import annotations

from pathlib import Path
import re

_ENV_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def project_root() -> Path:
    """Return the project root used for ``.env`` and run directories."""

    return Path.cwd().resolve()


def project_env_path() -> Path:
    return project_root() / ".env"


def read_project_env(path: str | Path | None = None) -> dict[str, str]:
    """Read one dotenv file without consulting unrelated user directories."""

    source = project_env_path() if path is None else Path(path).expanduser().resolve()
    if not source.is_file():
        return {}
    values: dict[str, str] = {}
    for line_number, raw_line in enumerate(
        source.read_text(encoding="utf-8-sig").splitlines(), start=1
    ):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        if "=" not in line:
            raise ValueError(f"invalid .env entry at {source}:{line_number}")
        key, raw_value = line.split("=", 1)
        key = key.strip()
        if not _ENV_KEY.fullmatch(key):
            raise ValueError(f"invalid .env key at {source}:{line_number}: {key!r}")
        value = raw_value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        values[key] = value
    return values


__all__ = ["project_env_path", "project_root", "read_project_env"]
