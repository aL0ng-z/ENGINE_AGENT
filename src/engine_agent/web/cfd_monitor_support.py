"""Path and port policy for the CFD monitor presentation layer."""

from __future__ import annotations

import os
import socket
from typing import Iterable

from engine_agent.engineering.compressor.cfd.convergence import (
    parse_out_file_direct,
)


DEFAULT_MONITOR_HOST = "127.0.0.1"
MAX_MONITOR_PORT = 65535


def path_is_within(path: str, root: str) -> bool:
    candidate = os.path.realpath(os.path.abspath(path))
    allowed_root = os.path.realpath(os.path.abspath(root))
    try:
        return os.path.commonpath([candidate, allowed_root]) == allowed_root
    except ValueError:
        return False


def normalise_monitor_roots(
    base_dir: str,
    allowed_roots: Iterable[str] | None = None,
) -> tuple[str, ...]:
    base_root = os.path.realpath(os.path.abspath(base_dir))
    configured_roots = list(allowed_roots or ())
    if not configured_roots:
        configured_roots = [base_root]
    elif not any(path_is_within(base_root, root) for root in configured_roots):
        configured_roots.append(base_root)

    roots: list[str] = []
    for root in configured_roots:
        resolved = os.path.realpath(os.path.abspath(os.path.expanduser(str(root))))
        if resolved not in roots:
            roots.append(resolved)
    return tuple(roots)


def resolve_monitor_directory(directory: str, allowed_roots: Iterable[str]) -> str:
    if not isinstance(directory, str) or not directory.strip():
        raise ValueError("Directory path is empty.")
    resolved = os.path.realpath(
        os.path.abspath(os.path.expanduser(directory.strip()))
    )
    if not os.path.isdir(resolved):
        raise ValueError(f"Directory not found: {resolved}")
    if not any(path_is_within(resolved, root) for root in allowed_roots):
        raise ValueError("Directory is outside the configured monitor roots.")
    return resolved


def validate_case_name(case_name: str) -> str:
    if not isinstance(case_name, str) or not case_name or len(case_name) > 255:
        raise ValueError("Invalid case name.")
    if case_name in {".", ".."} or "/" in case_name or "\\" in case_name:
        raise ValueError("Invalid case name.")
    return case_name


def parse_monitor_port(port: object) -> int:
    if isinstance(port, bool):
        raise ValueError("Monitor port must be an integer from 1 to 65535.")
    try:
        parsed = int(port)
    except (TypeError, ValueError) as exc:
        raise ValueError("Monitor port must be an integer from 1 to 65535.") from exc
    if not 1 <= parsed <= MAX_MONITOR_PORT:
        raise ValueError("Monitor port must be an integer from 1 to 65535.")
    return parsed


def _port_is_available(host: str, port: int) -> bool:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    try:
        with socket.socket(family, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((host, port))
        return True
    except OSError:
        return False


def candidate_monitor_ports(
    host: str,
    requested_port: object,
    attempts: int = 10,
):
    parsed_port = parse_monitor_port(requested_port)
    upper = min(MAX_MONITOR_PORT, parsed_port + max(1, attempts) - 1)
    for candidate in range(parsed_port, upper + 1):
        if _port_is_available(host, candidate):
            yield candidate
    yield 0


__all__ = [
    "DEFAULT_MONITOR_HOST",
    "candidate_monitor_ports",
    "normalise_monitor_roots",
    "parse_monitor_port",
    "parse_out_file_direct",
    "path_is_within",
    "resolve_monitor_directory",
    "validate_case_name",
]
