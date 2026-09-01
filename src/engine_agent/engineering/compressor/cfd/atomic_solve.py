"""
调用cfxsolver 进行仿真求解
========================

Run ANSYS CFX5 solver (.def files) in request-scoped concurrent batches.
支持通过Web页面实时监控收敛情况。
"""

import os
import shutil
import socket
from pathlib import Path

from engine_agent.engineering.compressor.cfd.adapter import (
    CfxRunner,
    cfx_solve_error_detail,
)
from engine_agent.engineering.compressor.cfd.convergence import (
    parse_out_file_direct as _parse_canonical_out_file,
)
from engine_agent.engineering.compressor.context import (
    current_compressor_runtime,
    current_engineering_context,
)

DEFAULT_MONITOR_HOST = "127.0.0.1"
MAX_MONITOR_PORT = 65535


class CfxSolveExecutionError(RuntimeError):
    """Raised when one CFX solve cannot start or complete successfully."""

    def __init__(
        self,
        def_file: str | os.PathLike[str],
        detail: str,
        *,
        missing_definition: bool = False,
    ) -> None:
        self.def_file = os.fspath(def_file)
        self.detail = detail
        self.missing_definition = missing_definition
        message = (
            f"DEF file not found: {self.def_file}"
            if missing_definition
            else f"Solver failed for {self.def_file}: {detail}"
        )
        super().__init__(message)


def _clear_stale_solver_outputs(
    output_directory: str | os.PathLike[str],
    case_name: str,
) -> None:
    """Remove only one run-local case's stale solver outputs."""

    root = Path(output_directory).resolve()
    for suffix in (".out", ".res"):
        target = root / f"{case_name}{suffix}"
        if target.exists() and target.resolve().parent != root:
            raise RuntimeError(f"拒绝清理求解目录之外的 CFX 输出: {target}")
        if target.is_dir():
            raise RuntimeError(f"CFX 输出路径应为文件: {target}")
        target.unlink(missing_ok=True)

    solver_directory = root / f"{case_name}.dir"
    if solver_directory.exists() and solver_directory.resolve().parent != root:
        raise RuntimeError(f"拒绝清理求解目录之外的 CFX Solver Directory: {solver_directory}")
    if solver_directory.is_dir():
        shutil.rmtree(solver_directory)
    elif solver_directory.exists():
        raise RuntimeError(f"CFX Solver Directory 路径不是目录: {solver_directory}")


def _path_is_within(path, root):
    """Return whether *path* resolves inside *root* (including the root itself)."""
    candidate = os.path.realpath(os.path.abspath(path))
    allowed_root = os.path.realpath(os.path.abspath(root))
    try:
        return os.path.commonpath([candidate, allowed_root]) == allowed_root
    except ValueError:
        # Different Windows drives have no common path.
        return False


def _normalise_monitor_roots(base_dir, allowed_roots=None):
    """Build the immutable directory allowlist used by the monitor API."""
    base_root = os.path.realpath(os.path.abspath(base_dir))
    configured_roots = list(allowed_roots or [])
    if not configured_roots:
        configured_roots = [base_root]
    elif not any(_path_is_within(base_root, root) for root in configured_roots):
        configured_roots.append(base_root)

    roots = []
    for root in configured_roots:
        resolved = os.path.realpath(os.path.abspath(os.path.expanduser(str(root))))
        if resolved not in roots:
            roots.append(resolved)
    return tuple(roots)


def _resolve_monitor_directory(directory, allowed_roots):
    """Resolve and validate a requested monitor directory against the allowlist."""
    if not isinstance(directory, str) or not directory.strip():
        raise ValueError("Directory path is empty.")
    resolved = os.path.realpath(os.path.abspath(os.path.expanduser(directory.strip())))
    if not os.path.isdir(resolved):
        raise ValueError(f"Directory not found: {resolved}")
    if not any(_path_is_within(resolved, root) for root in allowed_roots):
        raise ValueError("Directory is outside the configured monitor roots.")
    return resolved


def _validate_case_name(case_name):
    """Reject path separators and special path components in case lookups."""
    if not isinstance(case_name, str) or not case_name or len(case_name) > 255:
        raise ValueError("Invalid case name.")
    if case_name in {".", ".."} or "/" in case_name or "\\" in case_name:
        raise ValueError("Invalid case name.")
    return case_name


def _parse_monitor_port(port):
    if isinstance(port, bool):
        raise ValueError("Monitor port must be an integer from 1 to 65535.")
    try:
        parsed = int(port)
    except (TypeError, ValueError) as exc:
        raise ValueError("Monitor port must be an integer from 1 to 65535.") from exc
    if not 1 <= parsed <= MAX_MONITOR_PORT:
        raise ValueError("Monitor port must be an integer from 1 to 65535.")
    return parsed


def _port_is_available(host, port):
    """Best-effort preflight; the WSGI server remains the binding authority."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    try:
        with socket.socket(family, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((host, port))
        return True
    except OSError:
        return False


def _candidate_monitor_ports(host, requested_port, attempts=10):
    """Yield preferred available ports followed by port 0 (OS allocation)."""
    requested_port = _parse_monitor_port(requested_port)
    upper = min(MAX_MONITOR_PORT, requested_port + max(1, attempts) - 1)
    for candidate in range(requested_port, upper + 1):
        if _port_is_available(host, candidate):
            yield candidate
    yield 0


def parse_out_file_direct(out_file_path):
    """兼容旧调用方，统一委托给工程层 CFX 收敛内核。"""
    return _parse_canonical_out_file(out_file_path)


def run_cfx5solver(
    def_file,
    output_dir,
    solver_exe,
    partition=20,
    start_method="Intel MPI Local Parallel",
    plot_convergence=False,
):
    """Solve one authoritative DEF without applying implicit CCL overrides."""

    if not os.path.isfile(def_file):
        raise CfxSolveExecutionError(
            def_file,
            "definition file not found",
            missing_definition=True,
        )
    os.makedirs(output_dir, exist_ok=True)
    def_basename = os.path.splitext(os.path.basename(def_file))[0]
    _clear_stale_solver_outputs(output_dir, def_basename)
    out_file_path = os.path.join(output_dir, f"{def_basename}.out")
    res_file_path = os.path.join(output_dir, f"{def_basename}.res")
    if plot_convergence:
        print(f"Solving started: {def_basename}")
        print(f"  .out file: {out_file_path}")
        print("  Hint: Start web monitor server to view convergence in real-time")

    runtime = current_compressor_runtime()
    ccl_file = Path(def_file).with_suffix(".ccl")
    initial_file = Path(runtime.paths.cfx_seed_dir) / "initial.res"
    if not ccl_file.is_file():
        raise CfxSolveExecutionError(def_file, f"private CCL file not found: {ccl_file}")
    if not initial_file.is_file():
        raise CfxSolveExecutionError(def_file, f"initial field not found: {initial_file}")
    # 求解专用超时（ENGINE_AGENT_CFX_SOLVE_TIMEOUT_SECONDS）；0 配置为不限时。
    result = CfxRunner(
        command_runner=runtime.command_runner,
        timeout_seconds=runtime.settings.cfx_solve_timeout_seconds or None,
    ).run_solve_case(
        solver_exe,
        def_file,
        partitions=partition,
        output_directory=output_dir,
        fullname=def_basename,
        start_method=start_method,
        ccl_file=ccl_file,
        initial_file=initial_file,
        expected_outputs=[res_file_path],
    )
    if result.succeeded:
        if result.stdout:
            print(result.stdout)
        return
    solver_detail = cfx_solve_error_detail(out_file_path)
    if solver_detail and result.returncode is not None:
        solver_detail = f"{solver_detail} (cfx5solve exit code {result.returncode})"
    detail = (
        "timeout"
        if result.timed_out
        else result.launch_error
        or solver_detail
        or result.stderr.strip()
        or (
            "missing output: " + ", ".join(map(str, result.missing_outputs))
            if result.missing_outputs
            else f"exit code {result.returncode}"
        )
    )
    raise CfxSolveExecutionError(def_file, detail)


# ==================== Web监控服务器 ====================


def start_web_monitor(
    base_dir,
    port=5001,
    out_file_pattern=None,
    *,
    host=None,
    allowed_roots=None,
    ready_callback=None,
    stop_event=None,
    open_browser=False,
):
    """Compatibility wrapper through the pure monitor callback boundary."""

    return current_compressor_runtime().monitor_launcher(
        base_dir,
        port=port,
        session_id=current_engineering_context().session_id,
        out_file_pattern=out_file_pattern,
        host=host,
        allowed_roots=allowed_roots,
        ready_callback=ready_callback,
        stop_event=stop_event,
        open_browser=open_browser,
    )


__all__ = [
    "CfxSolveExecutionError",
    "parse_out_file_direct",
    "run_cfx5solver",
    "start_web_monitor",
]
