"""Rerunnable CFX solve step."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import threading
from typing import Any, Dict

from engine_agent.tooling.contracts import ExecutionCancelled

from ..context import current_compressor_runtime, current_engineering_context
from ..paths import current_cfd_paths as CFDPaths
from ..paths import current_versioned_paths as VersionedPaths
from .adapter import CfxRunner, cfx_solve_error_detail
from .centrifugal import read_centrifugal_ccl_config, render_centrifugal_ccl
from .solver_settings import apply_cfx_solver_settings, resolve_iteration_limits
from .atomic_solve import _clear_stale_solver_outputs
from .atomic_stop import start_cfx5_stop
from .control import stop_request_started_at
from .monitoring import (
    CfxPipelineMonitor,
    MonitorGroupKey,
    publish_convergence_artifact_reference,
    publish_performance_artifact_reference,
)
from .result_validation import (
    capture_result_fingerprint,
    validate_result_file,
)
from .shutdown import (
    SolverDirectoryFingerprint,
    capture_solver_directory_fingerprint,
    solver_directory_is_ready_for_run,
    stop_cfx_process,
)
from .step_support import (
    _build_monitor_public_url,
    _configured_environment,
    _report_progress,
    step_scope,
)


def _execute_cfx5stop(
    dir_folder: str,
    *,
    timeout_seconds: float = 60.0,
    directory_fingerprint_before: SolverDirectoryFingerprint | None = None,
) -> Any | None:
    if not dir_folder or not solver_directory_is_ready_for_run(
        dir_folder,
        before=directory_fingerprint_before,
    ):
        # ``None`` means the solver directory is not ready yet.  The shared
        # shutdown policy will retry without losing the user's request.  A
        # pre-existing stale ``.dir`` must change before it can receive a stop.
        return None
    runtime = current_compressor_runtime()
    stop_executable = (
        runtime.settings.cfx_stop_executable or CFDPaths.CFX_STOP_EXE
    )
    return start_cfx5_stop(
        dir_folder,
        stop_executable,
        timeout_seconds=timeout_seconds,
    )


def _run_id_for_execution(execution: Any, scheme_index: int) -> str:
    run_context = getattr(execution.execution, "run_context", None)
    persisted = getattr(run_context, "run_id", None)
    if isinstance(persisted, str) and persisted:
        return persisted
    execution_id = getattr(execution.execution, "execution_id", None) or getattr(
        execution,
        "task_id",
        "anonymous",
    )
    return (
        f"unmanaged_cfd_{execution_id}_"
        f"{scheme_index}_{id(execution.execution)}"
    )


def _stop_event_sink(execution: Any, run_id: str):
    metadata = getattr(execution, "metadata", {}) or {}
    manager = metadata.get("run_manager")
    repository = getattr(manager, "repository", None)
    if repository is None:
        return None

    def persist(event_type: str, detail: dict[str, Any]) -> None:
        repository.add_run_event(
            run_id,
            event_type,
            session_id=execution.session_id,
            stage="stop",
            status=str(detail.get("stop_state") or "unknown"),
            detail=dict(detail),
        )

    return persist


def _validate_cfx_post_load(result_path: Path, solve_dir: str, runtime: Any) -> bool:
    """Load one result in CFX-Post without publishing post-processing outputs."""

    executable = (
        getattr(runtime.settings, "cfx_post_executable", None)
        or getattr(CFDPaths, "CFX_POST_EXE", None)
    )
    if not executable:
        return False
    script_path = Path(solve_dir) / ".engine_agent_validate_result.cse"
    state_path = Path(solve_dir) / ".engine_agent_validate_result.cst"
    normalized_result_path = result_path.as_posix()
    normalized_state_path = state_path.as_posix()
    try:
        state_path.unlink()
    except OSError:
        pass
    script_path.write_text(
        "COMMAND FILE:\n"
        "  CFX Post Version = 21.2\n"
        "END\n"
        f">load filename={normalized_result_path}, force_reload=true\n"
        f">savestate mode=overwrite, filename={normalized_state_path}\n"
        ">quit\n",
        encoding="utf-8",
        newline="\n",
    )
    try:
        command = CfxRunner(
            command_runner=runtime.command_runner,
            timeout_seconds=runtime.settings.command_timeout_seconds,
        ).run_batch(
            executable,
            str(script_path),
            cwd=solve_dir,
            expected_outputs=[state_path],
        )
        return bool(
            command.succeeded
            and state_path.is_file()
            and state_path.stat().st_size > 0
        )
    finally:
        for temporary in (script_path, state_path):
            try:
                temporary.unlink()
            except OSError:
                pass


def _run_cfd_solve(
    def_path: str,
    scheme_index: int,
    task_timestamp: str,
    partition: int = 20,
    enable_web_monitor: bool = True,
    web_port: int = 5001,
    task_id: str = None,
    version: int = None,
    *,
    outlet_pressure: float | None = None,
    max_iterations: int | None = None,
) -> Dict[str, Any]:
    """
    执行CFD求解

    支持版本化路径管理

    Args:
        def_path: .def文件路径
        scheme_index: 方案索引
        task_timestamp: 任务时间戳（兼容旧版）
        partition: 并行分区数
        enable_web_monitor: 是否启用Web监控
        web_port: Web监控端口
        task_id: 设计任务ID（版本化路径管理）
        version: 方案版本号（版本化路径管理）

    Returns:
        {
            "status": "success" | "partial" | "stopped" | "error",
            "res_path": str,
            "out_path": str,
            "message": str,
            "web_monitor_url": str
        }
    """
    CFDPaths.validate_scheme_index(scheme_index)
    runtime = current_compressor_runtime()
    execution = current_engineering_context()
    controller = runtime.simulation_controller
    run_id = _run_id_for_execution(execution, scheme_index)
    solve_handle = controller.register(
        session_id=execution.session_id,
        run_id=run_id,
        scheme_index=scheme_index,
        analysis_type="cfd",
        event_sink=_stop_event_sink(execution, run_id),
    )
    stop_event = solve_handle.stop_event

    version_str = f" v{version}" if version else ""
    monitor_public_url = None
    monitor_actual_port = None
    monitor_stop_event = None
    monitor_thread = None
    monitor_lease = None
    monitor_group: CfxPipelineMonitor | None = None
    monitor_case_id: str | None = None
    dir_folder = None
    using_monitor_hub = False

    result = {
        "status": "error",
        "res_path": None,
        "out_path": None,
        "message": "",
        "stop_mode": None,
        "usable": False,
        "termination_reason": None,
        "result_file_valid": False,
        "publish_partial": False,
        "stop_confirm_timeout_seconds": (
            runtime.settings.cfx_stop_confirm_timeout_seconds
        ),
        "web_monitor_url": None,
        "monitor_id": None,
        "convergence_assessment": None,
        "convergence_cases": [],
        "convergence_artifacts": {},
        "convergence_gate_blocked": False,
        "performance_monitor": None,
        "performance_monitor_artifacts": {},
    }

    try:
        import subprocess
        import platform
        import queue as queue_module

        # 根据是否使用版本化路径选择目录
        use_versioned_paths = task_id is not None and version is not None
        if use_versioned_paths:
            solve_dir = VersionedPaths.get_versioned_cfd_solve_dir(task_id, scheme_index, version)
        else:
            solve_dir = CFDPaths.get_solve_dir(task_timestamp)
            os.makedirs(solve_dir, exist_ok=True)

        source_def = Path(def_path).resolve()
        if not source_def.is_file():
            result["message"] = f"CFD 求解定义文件不存在: {source_def}"
            return result
        solve_root = Path(solve_dir)
        solve_root.mkdir(parents=True, exist_ok=True)
        private_def = solve_root / source_def.name
        if source_def != private_def.resolve():
            shutil.copy2(source_def, private_def)
        def_path = str(private_def)
        result["def_path"] = def_path
        def_basename = private_def.stem
        out_file = os.path.join(solve_dir, f"{def_basename}.out")
        res_file = os.path.join(solve_dir, f"{def_basename}.res")
        dir_folder = os.path.join(solve_dir, f"{def_basename}.dir")

        result["out_path"] = out_file
        result["res_path"] = res_file

        private_ccl = private_def.with_suffix(".ccl")
        if outlet_pressure is not None or max_iterations is not None:
            minimum, maximum = resolve_iteration_limits(runtime.settings, max_iterations)
            pressure = 1.8010919 if outlet_pressure is None else outlet_pressure
            private_ccl.write_text(
                apply_cfx_solver_settings(render_centrifugal_ccl(
                    Path(runtime.paths.cfx_seed_dir) / "centrifugal_template.ccl",
                    outlet_pressure_atm=pressure,
                    rotation_speed_rpm=runtime.settings.compressor_rotation_speed_rpm,
                    inlet_total_pressure_atm=runtime.settings.cfx_inlet_total_pressure_atm,
                    inlet_total_temperature_k=runtime.settings.cfx_inlet_total_temperature_k,
                    minimum_iterations=minimum,
                    maximum_iterations=maximum,
                ), min_iterations=minimum, max_iterations=maximum,
                    turbulence_model=runtime.settings.cfx_turbulence_model),
                encoding="utf-8",
            )
        else:
            # 直接调用低层 solve 时，原有 CCL 仍是明确指定的求解条件。
            source_ccl = source_def.with_suffix(".ccl")
            if source_ccl != private_ccl.resolve() and source_ccl.is_file():
                shutil.copy2(source_ccl, private_ccl)
        result["config"] = {**read_centrifugal_ccl_config(private_ccl), "partition": partition}
        initial_file = Path(runtime.paths.cfx_seed_dir) / "initial.res"
        result["ccl_path"] = str(private_ccl)
        result["initial_file"] = str(initial_file)

        if runtime.settings.cfd_dry_run:
            if not Path(def_path).is_file():
                result["message"] = f"CFD dry-run definition file does not exist: {def_path}"
                return result
            if not private_ccl.is_file():
                result["message"] = f"CFD dry-run CCL file does not exist: {private_ccl}"
                return result
            if not initial_file.is_file():
                result["message"] = f"CFD dry-run initial field does not exist: {initial_file}"
                return result
            Path(out_file).write_text(
                "ENGINE_AGENT_CENTRIFUGAL_CFD_DRY_RUN\n"
                f"-ccl {private_ccl}\n-initial-file {initial_file}\n",
                encoding="utf-8",
            )
            Path(res_file).write_text(
                "ENGINE_AGENT_CENTRIFUGAL_CFD_DRY_RUN\n", encoding="utf-8"
            )
            result.update(
                status="success",
                message="离心压气机 CFX dry-run 完成",
                usable=True,
                termination_reason="dry_run",
                result_file_valid=True,
            )
            return result

        if platform.system() == "Windows":
            _clear_stale_solver_outputs(solve_dir, def_basename)
            # 目录可在 CFX 启动后才出现；这里只登记目标路径，绝不清除
            # 已经到达的提前结束请求。
            controller.set_directory(run_id, dir_folder)
            monitor_key = MonitorGroupKey(
                session_id=execution.session_id,
                design_task_id=str(
                    task_id
                    or getattr(execution, "task_id", None)
                    or f"legacy:{task_timestamp}"
                ),
                scheme_index=scheme_index,
                version=int(version or 1),
            )
            execution_metadata = getattr(execution, "metadata", {}) or {}
            convergence_root = execution_metadata.get("run_logs_root")
            if convergence_root is None:
                convergence_root = Path(solve_dir) / "convergence"
            else:
                convergence_root = Path(convergence_root) / "cfd" / "convergence"
            if enable_web_monitor:
                acquire_monitor = getattr(runtime.monitor_launcher, "acquire", None)
                if callable(acquire_monitor):
                    monitor_open_browser = (
                        runtime.settings.environment_value(
                            "ENGINE_AGENT_CFD_MONITOR_OPEN_BROWSER",
                            "",
                        )
                        or ""
                    ).strip().lower() in {"1", "true", "yes", "on"}
                    try:
                        monitor_lease = acquire_monitor(
                            monitor_key,
                            base_dir=solve_dir,
                            port=web_port,
                            open_browser=monitor_open_browser,
                        )
                        monitor_group = monitor_lease.monitor
                        using_monitor_hub = True
                        monitor_actual_port = monitor_lease.port
                        monitor_public_url = monitor_lease.url
                    except Exception as exc:
                        print(f"[CFD] 统一监控不可用，继续执行求解: {exc}")
                        if monitor_lease is not None:
                            monitor_lease.release()
                            monitor_lease = None
                        monitor_group = None
                        monitor_case_id = None

            # 收敛判据和诊断制品不依赖网页是否启用。Dashboard 不可用时
            # 仍建立本地内核，确保门控和求解结果合同保持一致。
            if monitor_group is None:
                try:
                    monitor_group = CfxPipelineMonitor(
                        monitor_key,
                        log_tail_chars=getattr(
                            runtime.settings,
                            "cfd_monitor_log_tail_chars",
                            120000,
                        ),
                        rms_limit=getattr(
                            runtime.settings,
                            "cfx_convergence_rms_limit",
                            1.0e-2,
                        ),
                        max_limit=getattr(
                            runtime.settings,
                            "cfx_convergence_max_limit",
                            1.0,
                        ),
                        cfx_mondata_executable=getattr(
                            runtime.settings,
                            "cfx_mondata_executable",
                            None,
                        ),
                        cfx_solve_executable=getattr(
                            runtime.settings,
                            "cfx_solve_executable",
                            None,
                        ),
                        performance_environ=getattr(
                            runtime.settings,
                            "environment",
                            None,
                        ),
                    )
                except Exception as exc:
                    print(
                        "[CFD] 收敛内核初始化失败，继续执行求解: "
                        f"{type(exc).__name__}"
                    )
                    monitor_group = None
            if monitor_group is not None:
                try:
                    run_context = getattr(execution.execution, "run_context", None)
                    solve_run_identity = (
                        getattr(run_context, "run_id", None)
                        or getattr(execution, "task_id", None)
                        or task_timestamp
                    )
                    monitor_case_id = monitor_group.register_case(
                        stage="cfd",
                        run_identity=f"design:{solve_run_identity}",
                        label=f"设计点 CFD · 方案 {scheme_index}",
                        out_file=out_file,
                        status="pending",
                        message="等待 CFX 启动",
                        artifact_dir=Path(convergence_root) / monitor_group.monitor_id,
                    )
                    monitor_case_dir = (
                        Path(convergence_root)
                        / monitor_group.monitor_id
                        / monitor_case_id
                    )
                    monitor_group.set_artifact_dir(monitor_case_id, monitor_case_dir)
                    monitor_group.configure_performance(
                        monitor_case_id,
                        live_source=Path(dir_folder) / "mon",
                        csv_path=(
                            monitor_case_dir
                            / f"{def_basename}_performance_history.csv"
                        ),
                        png_path=(
                            monitor_case_dir
                            / f"{def_basename}_performance_history.png"
                        ),
                        enabled=not bool(
                            getattr(runtime.command_runner, "dry_run", False)
                        ),
                    )
                    result["monitor_id"] = monitor_group.monitor_id
                    result["web_monitor_url"] = monitor_public_url
                except Exception as exc:
                    print(
                        "[CFD] 收敛工况登记失败，继续执行求解: "
                        f"{type(exc).__name__}"
                    )
                    monitor_case_id = None
            if using_monitor_hub and monitor_group is not None:
                _report_progress(
                    "solver_monitor_ready",
                    55,
                    "CFD 统一求解监控已就绪",
                    run_id=run_id,
                    monitor_id=monitor_group.monitor_id,
                    analysis_type="cfd",
                    scheme_index=scheme_index,
                    version=int(version or 1),
                    web_monitor_port=monitor_actual_port,
                    web_monitor_url=monitor_public_url,
                )
            print(f"[CFD] 方案{scheme_index} 求解 .dir 目录: {dir_folder}")

            # 启动Web监控服务器（在后台线程）
            if enable_web_monitor and not using_monitor_hub:
                monitor_stop_event = threading.Event()
                ready_queue = queue_module.Queue(maxsize=1)

                def monitor_ready(server_info):
                    try:
                        ready_queue.put_nowait(("ready", server_info))
                    except queue_module.Full:
                        pass

                monitor_open_browser = (
                    runtime.settings.environment_value("ENGINE_AGENT_CFD_MONITOR_OPEN_BROWSER", "")
                    or ""
                ).strip().lower() in {"1", "true", "yes", "on"}

                def run_web_server():
                    try:
                        runtime.monitor_launcher(
                            solve_dir,
                            port=web_port,
                            session_id=execution.session_id,
                            scheme_index=scheme_index,
                            ready_callback=monitor_ready,
                            stop_event=monitor_stop_event,
                            open_browser=monitor_open_browser,
                        )
                    except Exception as exc:
                        try:
                            ready_queue.put_nowait(("error", exc))
                        except queue_module.Full:
                            pass
                        print(f"[CFD] Web监控服务器启动失败: {exc}")

                web_thread = threading.Thread(target=run_web_server, daemon=True)
                monitor_thread = web_thread
                monitor_thread.start()

                try:
                    ready_timeout = float(
                        _configured_environment("ENGINE_AGENT_CFD_MONITOR_READY_TIMEOUT", "5") or "5"
                    )
                except ValueError:
                    ready_timeout = 5.0
                ready_timeout = min(30.0, max(0.1, ready_timeout))

                try:
                    ready_status, ready_payload = ready_queue.get(timeout=ready_timeout)
                except queue_module.Empty:
                    ready_status, ready_payload = (
                        "error",
                        TimeoutError("Web监控服务启动超时"),
                    )

                if ready_status == "ready":
                    monitor_actual_port = int(ready_payload["port"])
                    monitor_public_base = (
                        _configured_environment(
                            "ENGINE_AGENT_CFD_MONITOR_PUBLIC_BASE_URL",
                            "http://127.0.0.1",
                        )
                        or "http://127.0.0.1"
                    )
                    try:
                        monitor_public_url = _build_monitor_public_url(
                            monitor_public_base, monitor_actual_port
                        )
                    except ValueError as exc:
                        print(f"[CFD] 监控公开地址配置无效，使用本地地址: {exc}")
                        monitor_public_url = ready_payload.get("url")
                    result["web_monitor_url"] = monitor_public_url
                    print(f"[CFD] Web监控服务器已启动: {monitor_public_url}")
                    if monitor_group is not None:
                        _report_progress(
                            "solver_monitor_ready",
                            55,
                            "CFX 求解监控已就绪",
                            run_id=run_id,
                            monitor_id=monitor_group.monitor_id,
                            analysis_type="cfd",
                            scheme_index=scheme_index,
                            version=int(version or 1),
                            web_monitor_port=monitor_actual_port,
                            web_monitor_url=monitor_public_url,
                        )
                else:
                    print(f"[CFD] Web监控不可用，继续执行求解: {ready_payload}")
                    monitor_stop_event.set()

            _report_progress(
                "simulation_step",
                55,
                f"开始CFD求解（方案{scheme_index}{version_str}）...",
            )
            _report_progress(
                "simulation_solve_start",
                55,
                f"CFD求解开始（方案{scheme_index}）",
                run_id=run_id,
                web_monitor_port=monitor_actual_port,
                web_monitor_url=monitor_public_url,
                monitor_id=result.get("monitor_id"),
                scheme_index=scheme_index,
            )

            # 执行求解
            # 注意：不使用 PIPE 捕获输出！
            # 如果使用 PIPE 但不读取，缓冲区会满导致 cfx5solve 阻塞
            # 阻塞的 cfx5solve 无法响应 cfx5stop 的停止请求
            running_command = None
            try:
                # Restore the polling clock used by the original working CFD chain.
                import time as time_module

                # 求解专用超时（ENGINE_AGENT_CFX_SOLVE_TIMEOUT_SECONDS）；0 配置为不限时。
                solve_runner = CfxRunner(
                    command_runner=runtime.command_runner,
                    timeout_seconds=runtime.settings.cfx_solve_timeout_seconds or None,
                )
                if monitor_group is not None and monitor_case_id is not None:
                    monitor_group.start_case(
                        monitor_case_id,
                        "设计点 CFD 求解中",
                        started_ns=time_module.time_ns(),
                    )
                result_fingerprint_before = capture_result_fingerprint(res_file)
                directory_fingerprint_before = capture_solver_directory_fingerprint(
                    dir_folder
                )
                running_command = solve_runner.start_solve_case(
                    CFDPaths.CFX_SOLVE_EXE,
                    def_path,
                    partitions=partition,
                    output_directory=solve_dir,
                    fullname=def_basename,
                    ccl_file=private_ccl,
                    initial_file=initial_file,
                    expected_outputs=[res_file],
                    capture_output=False,
                )

                stop_requested = False
                cancelled_by_context = False
                solve_command_result = None
                stop_confirm_timeout = (
                    runtime.settings.cfx_stop_confirm_timeout_seconds
                )

                def update_stop_state(state: str, error: str | None) -> None:
                    if state == "graceful_signal_pending":
                        controller.transition(run_id, state)
                    elif state == "graceful_stopping":
                        controller.transition(
                            run_id,
                            state,
                            event_type=(
                                "stop_signal_sent" if error is None else "stop_failed"
                            ),
                            error=error,
                        )

                def apply_graceful_result() -> None:
                    validation = validate_result_file(
                        res_file,
                        before=result_fingerprint_before,
                        load_with_cfx_post=lambda path: _validate_cfx_post_load(
                            path,
                            solve_dir,
                            runtime,
                        ),
                    )
                    result["result_file_valid"] = validation.valid
                    result["termination_reason"] = "user_requested"
                    result["stop_mode"] = "graceful"
                    if validation.valid:
                        result.update(
                            status="partial",
                            usable=True,
                            publish_partial=True,
                            message=(
                                f"方案{scheme_index}已提前结束，"
                                "CFX 结果有效，将继续后处理"
                            ),
                        )
                        controller.transition(
                            run_id,
                            "partial_usable",
                            event_type="stop_confirmed",
                            stop_mode="graceful",
                            usable=True,
                            result_file_valid=True,
                            stop_confirm_timeout_seconds=stop_confirm_timeout,
                            message=result["message"],
                        )
                    else:
                        result.update(
                            status="stopped",
                            usable=False,
                            publish_partial=False,
                            message=(
                                f"方案{scheme_index}已安全停止，但结果不可用："
                                f"{validation.error or '未知原因'}"
                            ),
                        )
                        controller.transition(
                            run_id,
                            "stopped_unusable",
                            event_type="stop_confirmed",
                            stop_mode="graceful",
                            usable=False,
                            result_file_valid=False,
                            error=validation.error,
                            stop_confirm_timeout_seconds=stop_confirm_timeout,
                            message=result["message"],
                        )

                while running_command.running:
                    if running_command.timed_out:
                        solve_command_result = running_command.terminate_tree(timed_out=True)
                        result["status"] = "error"
                        result["message"] = "CFD solver timed out"
                        break

                    context_cancelled = execution.execution.cancellation_token.is_cancelled
                    if stop_event.is_set() or context_cancelled:
                        stop_requested = True
                        cancelled_by_context = cancelled_by_context or context_cancelled
                        print(f"[CFD] ========== scheme {scheme_index} stop requested ==========")
                        shutdown = stop_cfx_process(
                            running_command,
                            lambda: _execute_cfx5stop(
                                dir_folder,
                                timeout_seconds=stop_confirm_timeout,
                                directory_fingerprint_before=(
                                    directory_fingerprint_before
                                ),
                            ),
                            requested_at=(
                                stop_request_started_at(stop_event) if stop_event.is_set() else None
                            ),
                            confirm_timeout_seconds=stop_confirm_timeout,
                            on_state=update_stop_state,
                        )
                        solve_command_result = shutdown.command_result
                        result["stop_mode"] = shutdown.mode
                        if shutdown.mode == "error":
                            result["status"] = "error"
                            result["termination_reason"] = "user_requested"
                            result["message"] = (
                                f"方案{scheme_index}停止失败，无法确认 CFX 已终止："
                                f"{shutdown.error or '未知错误'}"
                            )
                            _report_progress(
                                "simulation_error",
                                0,
                                result["message"],
                                scheme_index=scheme_index,
                            )
                            controller.transition(
                                run_id,
                                "stop_error",
                                event_type="stop_failed",
                                error=shutdown.error,
                                stop_mode="error",
                                usable=False,
                                result_file_valid=False,
                                stop_confirm_timeout_seconds=stop_confirm_timeout,
                                message=result["message"],
                            )
                            break
                        if shutdown.mode == "normal":
                            # 停止信号真正送达前 CFX 已自然完成。
                            stop_requested = False
                            result["stop_mode"] = None
                            break
                        if shutdown.mode == "forced":
                            result["status"] = "stopped"
                            result["stop_mode"] = "forced"
                            result["termination_reason"] = "user_requested"
                            result["usable"] = False
                            result["publish_partial"] = False
                            result["result_file_valid"] = False
                            result["message"] = (
                                f"CFX 未在 {stop_confirm_timeout:g} 秒内安全退出，"
                                "已自动强制终止"
                            )
                            controller.transition(
                                run_id,
                                "forced_stopped",
                                event_type="stop_confirmed",
                                stop_mode="forced",
                                usable=False,
                                result_file_valid=False,
                                stop_confirm_timeout_seconds=stop_confirm_timeout,
                                message=result["message"],
                            )
                            if not cancelled_by_context:
                                _report_progress("simulation_step", 70, result["message"])
                            break
                        if shutdown.mode == "graceful":
                            apply_graceful_result()
                            if not cancelled_by_context:
                                _report_progress("simulation_step", 70, result["message"])
                            break

                    time_module.sleep(1)

                if not stop_requested and solve_command_result is None:
                    solve_command_result = running_command.result()

                if stop_requested:
                    pass
                elif solve_command_result is None:
                    result["message"] = "CFD solver produced no command result"
                elif solve_command_result.succeeded:
                    result["status"] = "success"
                    result["usable"] = True
                    result["termination_reason"] = "normal"
                    result["result_file_valid"] = (
                        os.path.isfile(res_file) and os.path.getsize(res_file) > 0
                    )
                    result["message"] = "求解完成"
                    _report_progress(
                        "simulation_step",
                        75,
                        f"CFD solve completed (scheme {scheme_index})",
                    )
                elif solve_command_result.timed_out:
                    result["message"] = "CFD solver timed out"
                elif solve_command_result.returncode == 0 and solve_command_result.missing_outputs:
                    result["message"] = (
                        "CFD solver exited normally but did not create result file: " f"{res_file}"
                    )
                else:
                    solver_detail = cfx_solve_error_detail(out_file)
                    if solver_detail and solve_command_result.returncode is not None:
                        solver_detail = (
                            f"{solver_detail} "
                            f"(cfx5solve exit code {solve_command_result.returncode})"
                        )
                    detail = (
                        solve_command_result.launch_error
                        or solver_detail
                        or solve_command_result.stderr.strip()
                        or f"exit code {solve_command_result.returncode}"
                    )
                    result["message"] = f"CFD solver failed: {detail}"

            except ExecutionCancelled:
                raise
            except Exception as exc:
                if running_command is not None:
                    try:
                        if running_command.running:
                            stop_cfx_process(
                                running_command,
                                lambda: _execute_cfx5stop(
                                    dir_folder,
                                    timeout_seconds=(
                                        runtime.settings.cfx_stop_confirm_timeout_seconds
                                    ),
                                    directory_fingerprint_before=(
                                        directory_fingerprint_before
                                    ),
                                ),
                                confirm_timeout_seconds=(
                                    runtime.settings.cfx_stop_confirm_timeout_seconds
                                ),
                            )
                    except Exception as cleanup_exc:
                        print(f"[CFD] 求解异常清理失败: {cleanup_exc}")
                        try:
                            if running_command.running:
                                running_command.terminate_tree()
                        except Exception:
                            pass
                result["status"] = "error"
                result["message"] = f"求解执行失败: {exc}"
        else:
            result["message"] = "CFD 工程求解仅支持 Windows，未执行求解"
            _report_progress("simulation_error", 0, result["message"], scheme_index=scheme_index)

    except ExecutionCancelled:
        raise
    except Exception as e:
        result["status"] = "error"
        result["message"] = f"求解异常: {str(e)}"
        _report_progress("simulation_error", 0, f"求解失败: {str(e)}", scheme_index=scheme_index)
    finally:
        if monitor_group is not None and monitor_case_id is not None:
            try:
                final_status = {
                    "success": "success",
                    "partial": "partial",
                    "stopped": "stopped",
                }.get(result["status"], "error")
                assessment, artifacts = monitor_group.finalize_case(
                    monitor_case_id,
                    status=final_status,
                    message=result["message"] or final_status,
                    performance_final_source=(
                        None if result.get("stop_mode") == "forced" else res_file
                    ),
                    extract_final_performance=(
                        result.get("stop_mode") != "forced"
                    ),
                )
                references: dict[str, str] = {}
                for artifact_kind, artifact_path in artifacts.items():
                    try:
                        references[
                            artifact_kind
                        ] = publish_convergence_artifact_reference(
                            execution,
                            artifact_path,
                            monitor_id=monitor_group.monitor_id,
                            case_id=monitor_case_id,
                            artifact_kind=artifact_kind,
                        )
                    except Exception as exc:
                        print(
                            "[CFD] 收敛诊断制品发布失败，保留运行日志副本: "
                            f"{type(exc).__name__}"
                        )
                if references:
                    monitor_group.set_artifact_references(
                        monitor_case_id,
                        references,
                    )
                performance_references: dict[str, str] = {}
                for artifact_kind, artifact_path in (
                    monitor_group.performance_artifact_paths(
                        monitor_case_id
                    ).items()
                ):
                    try:
                        performance_references[
                            artifact_kind
                        ] = publish_performance_artifact_reference(
                            execution,
                            artifact_path,
                            monitor_id=monitor_group.monitor_id,
                            case_id=monitor_case_id,
                            artifact_kind=artifact_kind,
                        )
                    except Exception as exc:
                        print(
                            "[CFD] 性能监控制品发布失败，保留运行日志副本: "
                            f"{type(exc).__name__}"
                        )
                if performance_references:
                    monitor_group.set_performance_artifact_references(
                        monitor_case_id,
                        performance_references,
                    )
                result["convergence_assessment"] = assessment
                result["convergence_artifacts"] = references
                result["convergence_cases"] = monitor_group.convergence_cases()
                result["performance_monitor"] = (
                    monitor_group.snapshot(monitor_case_id)
                    .get("selected_case", {})
                    .get("performance")
                )
                result["performance_monitor_artifacts"] = performance_references
                if (
                    result["status"] in {"success", "partial"}
                    and getattr(
                        runtime.settings,
                        "cfx_convergence_gate",
                        False,
                    )
                    and assessment.get("status")
                    in {"not_converged", "unknown"}
                ):
                    result["convergence_gate_blocked"] = True
            except Exception as exc:
                print(
                    "[CFD] 收敛监控收尾失败，不影响求解结果: "
                    f"{type(exc).__name__}"
                )
        # Web监控与求解控制句柄属于本次调用，正常/失败/提前返回都必须释放。
        if monitor_stop_event is not None:
            monitor_stop_event.set()
        if monitor_thread is not None and monitor_thread.is_alive():
            monitor_thread.join(timeout=3.0)
            if monitor_thread.is_alive():
                print(f"[CFD] 警告: 方案{scheme_index} Web监控线程未在超时内退出")

        if (
            stop_event.is_set()
            and result.get("status") == "success"
            and result.get("termination_reason") == "normal"
        ):
            controller.transition(
                run_id,
                "completed",
                event_type="stop_confirmed",
                stop_mode="normal",
                usable=True,
                result_file_valid=bool(result.get("result_file_valid")),
                stop_confirm_timeout_seconds=(
                    runtime.settings.cfx_stop_confirm_timeout_seconds
                ),
                message="提前结束信号送达前，CFX 已自然完成",
            )
        elif stop_event.is_set() and result.get("status") == "error":
            handle = controller.get(run_id)
            if handle is not None and handle.stop_state != "stop_error":
                controller.transition(
                    run_id,
                    "stop_error",
                    event_type="stop_failed",
                    error=result.get("message") or "CFX 提前结束失败",
                    stop_mode="error",
                    usable=False,
                    result_file_valid=False,
                    stop_confirm_timeout_seconds=(
                        runtime.settings.cfx_stop_confirm_timeout_seconds
                    ),
                    message=result.get("message") or "CFX 提前结束失败",
                )
        controller.unregister_run(run_id)
        if not execution.execution.cancellation_token.is_cancelled:
            _report_progress(
                "simulation_solve_end",
                75 if result["status"] in {"success", "partial"} else 0,
                f"CFD求解结束（方案{scheme_index}）：{result['message'] or result['status']}",
                run_id=run_id,
                scheme_index=scheme_index,
                solve_status=result["status"],
                monitor_id=result.get("monitor_id"),
                web_monitor_port=monitor_actual_port,
                web_monitor_url=result.get("web_monitor_url"),
            )

        if monitor_lease is not None:
            monitor_lease.release()
        elif monitor_group is not None:
            monitor_group.close()

    return result


def run_cfd_solve(
    def_path: str,
    scheme_index: int,
    task_timestamp: str,
    partition: int = 20,
    enable_web_monitor: bool = True,
    web_port: int = 5001,
    task_id: str | None = None,
    version: int | None = None,
    *,
    outlet_pressure: float | None = None,
    max_iterations: int | None = None,
    runtime: Any = None,
    context: Any = None,
) -> dict[str, Any]:
    with step_scope(runtime, context):
        return _run_cfd_solve(
            def_path,
            scheme_index,
            task_timestamp,
            partition,
            enable_web_monitor,
            web_port,
            task_id=task_id,
            version=version,
            outlet_pressure=outlet_pressure,
            max_iterations=max_iterations,
        )


__all__ = ["run_cfd_solve"]
