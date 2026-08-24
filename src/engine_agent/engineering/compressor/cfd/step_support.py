"""Shared scope and low-level helpers for independently rerunnable CFD steps."""

from __future__ import annotations

from contextlib import contextmanager, nullcontext
import os
from pathlib import Path
import re
from typing import Any, Iterator, Tuple
from urllib.parse import urlsplit, urlunsplit

import h5py

from engine_agent.tooling.contracts import ExecutionCancelled

from .adapter import CfxRunner, cfx_pre_error_detail
from ..context import (
    current_compressor_runtime,
    current_engineering_context,
)

_CFX_PRE_ENGINE_ERROR_LOG = "cfxpre_engine_error.log"
_CFX_PRE_ATTEMPT_LOG_KINDS = ("stdout", "stderr", "engine_error")
_CFX_PRE_LOCK_ERROR_MARKERS = (
    "gtm.gmo.lck",
    "can not be opened as a lock file",
    "cannot be opened as a lock file",
)
_NUMECA_FATAL_ERROR_MARKERS = ("error: intersection problem",)
_NUMECA_OUTPUT_SUFFIXES = (
    "",
    ".bcs",
    ".cgns",
    ".config",
    ".geom",
    ".igg",
    ".x_t",
)
_NUMECA_BLOCK_COUNT_PATTERN = re.compile(
    r"^\s*NUMBER_OF_BLOCKS\s+(\d+)\s*$",
    re.IGNORECASE | re.MULTILINE,
)


@contextmanager
def step_scope(runtime: Any = None, context: Any = None) -> Iterator[Any]:
    """Bind explicit dependencies or reuse the already-bound tool invocation."""

    if runtime is None and context is None:
        scope = nullcontext(current_engineering_context(required=False))
    elif runtime is None or context is None:
        raise ValueError("runtime ? context ??????")
    else:
        scope = runtime.bind(context)
    with scope as execution:
        if execution is not None:
            execution.check_cancelled()
        yield execution
        if execution is not None:
            execution.check_cancelled()


def _clear_numeca_outputs(output_base: str | os.PathLike[str]) -> None:
    """Remove generated mesh artifacts so stale files cannot pass validation."""

    base = Path(output_base)
    for suffix in _NUMECA_OUTPUT_SUFFIXES:
        Path(f"{base}{suffix}").unlink(missing_ok=True)


def _write_numeca_log(path: Path, content: str | None) -> None:
    """Persist complete NUMECA output while keeping log failures diagnostic-only."""

    try:
        path.write_text(content or "", encoding="utf-8", errors="replace")
    except OSError as exc:
        print(f"[CFD] Warning: could not write NUMECA log {path}: {exc}")


def _numeca_fatal_error(stdout: str = "", stderr: str = "") -> str:
    """Extract fatal errors which NUMECA may report with a zero exit code."""

    for line in f"{stdout}\n{stderr}".splitlines():
        normalized = line.casefold()
        if any(marker in normalized for marker in _NUMECA_FATAL_ERROR_MARKERS):
            return line.strip()
    return ""


def _numeca_block_count(output_base: str | os.PathLike[str]) -> int | None:
    """Read NUMECA's generated mesh block count from its metadata artifacts."""

    base = Path(output_base)
    for suffix in (".igg", ".bcs"):
        metadata = Path(f"{base}{suffix}")
        try:
            content = metadata.read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            continue
        match = _NUMECA_BLOCK_COUNT_PATTERN.search(content)
        if match:
            return int(match.group(1))
    return None


def _cgns_hdf5_validation_error(cgns_file: Path) -> str:
    """Return why a CGNS/HDF5 file cannot be trusted by the next process."""

    def inspect_object(_name: str, node: h5py.Group | h5py.Dataset) -> None:
        tuple(node.attrs.items())
        if isinstance(node, h5py.Dataset):
            _ = node.shape, node.dtype

    try:
        with h5py.File(cgns_file, "r") as cgns:
            tuple(cgns.attrs.items())
            if "CGNSLibraryVersion" not in cgns:
                return f"CGNS文件缺少根节点CGNSLibraryVersion: {cgns_file}"
            cgns.visititems(inspect_object)
    except (KeyError, OSError, RuntimeError, ValueError) as exc:
        return f"CGNS/HDF5文件损坏或未完整写入: {cgns_file} ({exc})"
    return ""


def _numeca_mesh_validation_error(
    output_base: str | os.PathLike[str],
    *,
    stdout: str = "",
    stderr: str = "",
) -> str:
    """Return why a NUMECA result is unusable, even when the process exits 0."""

    fatal_error = _numeca_fatal_error(stdout, stderr)
    if fatal_error:
        if "intersection problem" in fatal_error.casefold():
            return f"{fatal_error}；当前设计的叶片与流道在该跨高层相交，" "无法生成三维体网格"
        return fatal_error

    cgns_file = Path(f"{output_base}.cgns")
    if not cgns_file.is_file():
        return f"未生成cgns文件: {cgns_file}"

    cgns_error = _cgns_hdf5_validation_error(cgns_file)
    if cgns_error:
        return cgns_error

    block_count = _numeca_block_count(output_base)
    if block_count is None:
        return "未生成可验证的网格块元数据（.igg/.bcs）"
    if block_count <= 0:
        return "生成了空网格（NUMBER_OF_BLOCKS=0，无三维体单元）"
    return ""


def _clear_cfx_pre_engine_error(solve_dir: str | os.PathLike[str]) -> None:
    """Remove the previous attempt's engine log before starting CFX-Pre."""

    error_log = Path(solve_dir) / _CFX_PRE_ENGINE_ERROR_LOG
    try:
        error_log.unlink(missing_ok=True)
    except OSError as exc:
        print(f"[CFD] Warning: could not clear stale CFX-Pre log: {exc}")


def _clear_cfx_pre_definition(def_file: str | os.PathLike[str]) -> None:
    """Remove a stale or partially written definition before it can be reused."""

    try:
        Path(def_file).unlink(missing_ok=True)
    except OSError as exc:
        print(f"[CFD] Warning: could not clear invalid CFX definition: {exc}")


def _read_cfx_pre_engine_error(solve_dir: str | os.PathLike[str]) -> str:
    """Return the current CFX-Pre engine error without failing diagnostics."""

    error_log = Path(solve_dir) / _CFX_PRE_ENGINE_ERROR_LOG
    try:
        return error_log.read_text(encoding="utf-8", errors="replace").strip()
    except FileNotFoundError:
        return ""
    except OSError as exc:
        return f"could not read {_CFX_PRE_ENGINE_ERROR_LOG}: {exc}"


def _clear_cfx_pre_attempt_logs(solve_dir: str | os.PathLike[str]) -> None:
    """Remove diagnostics from a previous invocation without touching CFX lock files."""

    directory = Path(solve_dir)
    for kind in _CFX_PRE_ATTEMPT_LOG_KINDS:
        for log_path in directory.glob(f"cfxpre_attempt_*.{kind}.log"):
            try:
                log_path.unlink(missing_ok=True)
            except OSError as exc:
                print(f"[CFD] Warning: could not clear stale CFX-Pre attempt log {log_path}: {exc}")


def _write_cfx_pre_attempt_logs(
    solve_dir: str | os.PathLike[str],
    attempt: int,
    *,
    stdout: str,
    stderr: str,
    engine_error: str,
) -> None:
    """Preserve complete output from one CFX-Pre process for later diagnosis."""

    directory = Path(solve_dir)
    contents = {
        "stdout": stdout,
        "stderr": stderr,
        "engine_error": engine_error,
    }
    for kind, content in contents.items():
        log_path = directory / f"cfxpre_attempt_{attempt:02d}.{kind}.log"
        try:
            log_path.write_text(content or "", encoding="utf-8", errors="replace")
        except OSError as exc:
            print(f"[CFD] Warning: could not write CFX-Pre attempt log {log_path}: {exc}")


def _is_cfx_pre_lock_error(diagnostics: str) -> bool:
    normalized = diagnostics.casefold()
    return any(marker in normalized for marker in _CFX_PRE_LOCK_ERROR_MARKERS)


def _run_cfx_pre_with_lock_retry(
    *,
    executable: str | os.PathLike[str],
    pre_file: str | os.PathLike[str],
    solve_dir: str | os.PathLike[str],
    def_file: str | os.PathLike[str],
):
    """Serialize CFX-Pre and fail without restarting it after a GTM lock error."""

    runtime = current_compressor_runtime()
    with runtime.cfx_pre_lock:
        _clear_cfx_pre_attempt_logs(solve_dir)
        runner = CfxRunner(
            command_runner=runtime.command_runner,
            timeout_seconds=runtime.settings.command_timeout_seconds,
        )
        _clear_cfx_pre_engine_error(solve_dir)
        _clear_cfx_pre_definition(def_file)
        pre_result = runner.run_pre(
            executable,
            pre_file,
            cwd=solve_dir,
            expected_outputs=[def_file],
        )
        engine_error = _read_cfx_pre_engine_error(solve_dir)
        _write_cfx_pre_attempt_logs(
            solve_dir,
            1,
            stdout=pre_result.stdout,
            stderr=pre_result.stderr,
            engine_error=engine_error,
        )
        reported_error = cfx_pre_error_detail(pre_result)
        pre_error = engine_error or reported_error
        diagnostics = "\n".join(
            part for part in (engine_error, pre_result.stdout, pre_result.stderr) if part
        )
        lock_error = _is_cfx_pre_lock_error(diagnostics)
        if pre_result.succeeded and not pre_error and not lock_error:
            return pre_result, "", 1

        _clear_cfx_pre_definition(def_file)
        if (
            lock_error
            and not pre_result.timed_out
            and not pre_result.launch_error
            and not getattr(pre_result, "terminated", False)
        ):
            fail_fast = "CFX-Pre GTM lock detected; stopped without automatic retry"
            pre_error = "\n".join(part for part in (pre_error, fail_fast) if part)
        return pre_result, pre_error, 1


def _cfx_pre_failure_detail(pre_result, engine_error: str) -> str:
    if pre_result.timed_out:
        return "timeout"
    if pre_result.launch_error:
        return pre_result.launch_error
    if engine_error:
        return engine_error
    if pre_result.stderr.strip():
        return pre_result.stderr.strip()
    if pre_result.missing_outputs:
        return "missing output: " + ", ".join(map(str, pre_result.missing_outputs))
    return f"exit code {pre_result.returncode}"


def _configured_environment(name: str, default: str | None = None) -> str | None:
    """Read optional policy values from the injected immutable snapshot."""

    return current_compressor_runtime().settings.environment_value(name, default)


def _build_monitor_public_url(base_url: str, port: int) -> str:
    """Attach the actual monitor port to a validated HTTP(S) public base URL."""

    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        raise ValueError(f"非法监控端口: {port!r}")
    parsed = urlsplit((base_url or "").strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("ENGINE_AGENT_CFD_MONITOR_PUBLIC_BASE_URL 必须是有效的 HTTP(S) URL")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("监控公开地址不能包含凭据、查询参数或片段")
    host = parsed.hostname
    rendered_host = f"[{host}]" if ":" in host else host
    netloc = f"{rendered_host}:{port}"
    path = parsed.path.rstrip("/")
    return urlunsplit((parsed.scheme, netloc, path, "", ""))


def _get_visualization_endpoint() -> Tuple[int, str]:
    """返回 V3 服务监听端口和浏览器可访问的基础 URL。"""
    try:
        port = int(_configured_environment("ENGINE_AGENT_VIZ_PORT", "9000") or "9000")
    except ValueError as exc:
        raise ValueError("ENGINE_AGENT_VIZ_PORT 必须是整数") from exc
    if not 1 <= port <= 65535:
        raise ValueError("ENGINE_AGENT_VIZ_PORT 必须位于 1-65535")
    public_base_url = (
        (
            _configured_environment("ENGINE_AGENT_VIZ_PUBLIC_BASE_URL", f"http://127.0.0.1:{port}")
            or f"http://127.0.0.1:{port}"
        )
        .strip()
        .rstrip("/")
    )
    if not re.fullmatch(r"https?://[^\s/]+(?::\d+)?(?:/[^\s]*)?", public_base_url):
        raise ValueError("ENGINE_AGENT_VIZ_PUBLIC_BASE_URL 必须是有效的 HTTP(S) URL")
    return port, public_base_url


def _report_progress(stage: str, progress: int, message: str, **kwargs):
    """报告仿真进度到前端"""
    context = current_engineering_context(required=False)
    if context is None:
        return
    try:
        context.report(stage=stage, progress=progress, message=message, **kwargs)
        print(f"[CFD进度] {stage}: {message}")
    except ExecutionCancelled:
        raise
    except Exception as exc:
        print(f"[CFD进度] 推送失败: {exc}")


def _record_visualization_result(
    viz_type: str,
    folder_path: str,
    scheme_index: int,
    version: int,
    task_id: str,
) -> dict[str, str]:
    """通过调用级 presentation sink 记录可视化结果。"""

    context = current_engineering_context(required=False)
    if context is None:
        raise RuntimeError("visualization artifact registration requires an execution context")
    payload = {
        "viz_type": viz_type,
        "folder_path": folder_path,
        "scheme_index": scheme_index,
        "version": version,
        "task_id": task_id,
    }
    recorded = context.record_presentation(payload)
    artifact_id = recorded.get("artifact_id")
    if not isinstance(artifact_id, str) or re.fullmatch(r"a_[0-9a-f]{16}", artifact_id) is None:
        raise RuntimeError("presentation sink did not return a valid directory artifact_id")
    visualization_url = recorded.get("visualization_url", "")
    if not isinstance(visualization_url, str):
        raise RuntimeError("presentation sink returned an invalid visualization_url")
    print(f"[Viz] 可视化 Artifact 已登记: 方案{scheme_index} v{version} ({viz_type})")
    return {
        "artifact_id": artifact_id,
        "visualization_url": visualization_url,
    }


__all__ = [
    "step_scope",
]
