"""Low-level Windows CFX adapter for one characteristic operating point."""

from __future__ import annotations

import os
import re
import subprocess
import time
from typing import Any

from engine_agent.engineering.compressor.cfd.adapter import CfxRunner, cfx_post_error_detail
from engine_agent.engineering.compressor.cfd.control import stop_request_started_at
from engine_agent.engineering.compressor.cfd.solver_settings import (
    CfxSolverSettingsError,
    apply_cfx_solver_settings,
    resolve_iteration_limits,
)
from engine_agent.engineering.compressor.cfd.shutdown import (
    capture_solver_directory_fingerprint,
    solver_directory_is_ready_for_run,
    stop_cfx_process,
)
from engine_agent.engineering.compressor.context import current_compressor_runtime

from .adapter import PointSolveRequest, PostProcessRequest
from .artifacts import format_pressure_for_filename, read_performance_file
from .command_log import record_characteristic_command, redact_characteristic_output

_NUMBER_PATTERN = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
_RELATIVE_PRESSURE_PATTERN = re.compile(
    rf"(?m)^(\s*BCPsOut\s*=\s*){_NUMBER_PATTERN}" r"(\s*\[\s*atm\s*\]\s*)$"
)
_ANGULAR_VELOCITY_PATTERN = re.compile(
    rf"(?m)^(\s*BCRotSpeed\s*=\s*){_NUMBER_PATTERN}" r"(\s*\[\s*rev\s+min\^-1\s*\]\s*)$"
)


def _replace_unique_ccl_value(
    content: str,
    *,
    pattern: re.Pattern[str],
    value: int | float,
    label: str,
) -> tuple[str | None, str | None]:
    matches = tuple(pattern.finditer(content))
    if len(matches) != 1:
        return None, f"CCL {label} 字段必须且只能匹配一次，实际匹配 {len(matches)} 次"
    replaced = pattern.sub(
        lambda match: f"{match.group(1)}{value}{match.group(2)}",
        content,
        count=1,
    )
    return replaced, None


def run_cfx_post_only(
    res_file_path: str,
    pressure: int,
    base_dir: str,
    cfx_post_exe: str,
    timeout: int = 600,
) -> dict:
    """
    仅执行 CFX-Post 从已有 .res 文件提取性能数据（跳过求解）。

    用于初始工况点已有收敛的 .res 文件时，避免重复求解。

    Parameters
    ----------
    res_file_path : str
        已有的 .res 结果文件路径
    pressure : int
        当前背压 (Pa)
    base_dir : str
        工作目录（保存后处理脚本和输出）
    cfx_post_exe : str
        CFX-Post 可执行文件路径

    Returns
    -------
    dict
        性能数据字典，或包含 "error" 键的错误信息
    """
    if not os.path.exists(res_file_path):
        return {"error": f"结果文件不存在: {res_file_path}"}

    pressure_str = format_pressure_for_filename(pressure)
    perf_file = os.path.join(base_dir, f"performance_{pressure_str}.txt")
    cse_path = os.path.join(base_dir, f"performance_extract_{pressure_str}.cse")

    os.makedirs(base_dir, exist_ok=True)

    script = f"""COMMAND FILE:
  CFX Post Version = 21.2
END

>load filename="{res_file_path.replace(chr(92), '/')}", force_reload=true
> turbo init

TABLE:Performance
  TABLE CELLS:
    A1="IsEff2"
    B1="MassOut"
    C1="PressRatio"
    A2="=IsEff2"
    B2="=MassOut"
    C2="=PressRatio"
  END
END

TABLE:Performance
  Export Table Only=True
  Table Export Separator=Tab
END
>table save="{perf_file.replace(chr(92), '/')}", name=Performance
>quit
"""

    with open(cse_path, "w", encoding="utf-8") as f:
        f.write(script)

    post_result = None
    post_started = time.monotonic()
    try:
        post_result = CfxRunner(
            command_runner=current_compressor_runtime().command_runner,
            timeout_seconds=timeout,
        ).run_batch(
            cfx_post_exe,
            cse_path,
            cwd=base_dir,
            expected_outputs=[perf_file],
        )
        record_characteristic_command(
            "source_post",
            post_result,
            executable=cfx_post_exe,
            pressure=pressure,
            timeout_seconds=timeout,
        )
        if post_result.timed_out:
            return {"error": "CFX后处理超时（超过10分钟）"}
        if post_result.launch_error is not None:
            raise RuntimeError(post_result.launch_error)
        semantic_error = cfx_post_error_detail(post_result)
        if post_result.returncode != 0 or semantic_error:
            return {"error": f"CFX后处理失败: {(semantic_error or post_result.stderr)[:500]}"}
        if post_result.missing_outputs:
            return {"error": f"CFX后处理未生成性能文件: {perf_file}"}
    except subprocess.TimeoutExpired as exc:
        if post_result is None:
            record_characteristic_command(
                "source_post",
                None,
                executable=cfx_post_exe,
                pressure=pressure,
                timeout_seconds=timeout,
                error=exc,
                status="timed_out",
                duration_seconds=time.monotonic() - post_started,
                timed_out=True,
            )
        return {"error": "CFX后处理超时（超过10分钟）"}
    except Exception as e:
        if post_result is None:
            record_characteristic_command(
                "source_post",
                None,
                executable=cfx_post_exe,
                pressure=pressure,
                timeout_seconds=timeout,
                error=e,
                duration_seconds=time.monotonic() - post_started,
            )
        return {"error": f"CFX后处理异常: {str(e)}"}

    result = read_performance_file(perf_file, pressure)
    return result


def run_cfx_characteristic_solve_post(
    case_id: int,
    pressure: int,
    base_dir: str,
    ccl_template_path: str,
    def_file_path: str,
    initial_res_path: str,
    solver_exe: str,
    cfx_post_exe: str,
    partition: int = 30,
    angular_velocity: float = None,
    design_angular_velocity: float = 61000.0,
    solve_timeout: int | None = 7200,
    post_timeout: int = 600,
    stop_event=None,
    search_phase: str | None = None,
    point_monitor=None,
) -> dict:
    """
    执行单个背压点的CFX求解和后处理

    Parameters
    ----------
    angular_velocity : float, optional
        目标转速 (rev/min)。若为 None 则不修改CCL中的转速。
    design_angular_velocity : float
        CCL模板中的设计转速 (rev/min)，用于定位替换，默认 61000。
    """

    # 格式化背压为文件名
    pressure_str = format_pressure_for_filename(pressure)

    # 1. 修改CCL文件
    with open(ccl_template_path, "r", encoding="utf-8") as f:
        content = f.read()

    new_content, pressure_error = _replace_unique_ccl_value(
        content,
        pattern=_RELATIVE_PRESSURE_PATTERN,
        value=float(pressure) / 101325.0,
        label="BCPsOut",
    )
    if pressure_error is not None or new_content is None:
        return {"error": pressure_error or "CCL 背压替换失败"}

    # 替换转速（如果指定了目标转速）
    if angular_velocity is not None:
        new_content, velocity_error = _replace_unique_ccl_value(
            new_content,
            pattern=_ANGULAR_VELOCITY_PATTERN,
            value=angular_velocity,
            label="BCRotSpeed",
        )
        if velocity_error is not None or new_content is None:
            return {"error": velocity_error or "CCL 转速替换失败"}

    runtime = current_compressor_runtime()
    try:
        minimum, maximum = resolve_iteration_limits(runtime.settings)
        new_content = apply_cfx_solver_settings(
            new_content,
            max_iterations=maximum,
            min_iterations=(minimum if "Minimum Number of Iterations" in new_content else None),
            turbulence_model=runtime.settings.cfx_turbulence_model,
        )
    except CfxSolverSettingsError as exc:
        return {"error": f"CCL 求解参数覆盖失败: {exc}"}

    new_ccl_path = os.path.join(base_dir, f"{pressure_str}.ccl")
    with open(new_ccl_path, "w", encoding="utf-8") as f:
        f.write(new_content)

    # 2. CFX求解
    res_output_name = f"{case_id}_{pressure_str}"
    res_file_path = os.path.join(base_dir, f"{res_output_name}.res")
    out_file_path = os.path.join(base_dir, f"{res_output_name}.out")
    solver_directory = os.path.join(base_dir, f"{res_output_name}.dir")
    register_directory = getattr(stop_event, "set_directory", None)
    if callable(register_directory):
        register_directory(solver_directory)
    monitor_case_id = None
    monitor_payload: dict[str, Any] = {}
    if point_monitor is not None:
        try:
            speed_fraction = (
                float(angular_velocity) / float(design_angular_velocity)
                if angular_velocity is not None and design_angular_velocity
                else None
            )
            monitor_case_id = point_monitor.begin_case(
                pressure=pressure,
                speed_fraction=speed_fraction,
                rpm=angular_velocity,
                phase=search_phase,
                out_file=out_file_path,
                performance_source=os.path.join(solver_directory, "mon"),
                performance_final_source=res_file_path,
            )
        except Exception as exc:
            print(
                "[Characteristic] 工况监控登记失败，不影响 CFX 求解: "
                f"{type(exc).__name__}"
            )
            monitor_case_id = None

    def finish_monitor(status: str, message: str) -> dict[str, Any]:
        nonlocal monitor_payload
        if point_monitor is None or monitor_case_id is None:
            return {}
        try:
            monitor_payload = point_monitor.finish_case(
                monitor_case_id,
                status=status,
                message=message,
            )
        except Exception as exc:
            print(
                "[Characteristic] 工况监控收尾失败，不影响 CFX 结果: "
                f"{type(exc).__name__}"
            )
        return dict(monitor_payload)

    print("  [DEBUG] CFX solve command:")
    print(f"    solver: {solver_exe}")
    print(f"    DEF: {os.path.basename(def_file_path)}")
    print(f"    CCL: {os.path.basename(new_ccl_path)}")
    print(f"    initial field: {os.path.basename(initial_res_path)}")
    print(f"    output: {res_output_name}")
    print(
        "    solver settings: "
        f"max iterations={runtime.settings.cfx_max_iterations}, "
        f"turbulence model={runtime.settings.cfx_turbulence_model}"
    )

    solve_result = None
    solve_logged = False
    solve_started = time.monotonic()

    def log_solve(
        *,
        result=None,
        error=None,
        status: str | None = None,
        timed_out: bool | None = None,
        terminated: bool | None = None,
    ) -> None:
        nonlocal solve_logged
        if solve_logged:
            return
        record_characteristic_command(
            "solve",
            result,
            executable=solver_exe,
            pressure=pressure,
            timeout_seconds=solve_timeout,
            case_id=case_id,
            angular_velocity=angular_velocity,
            error=error,
            status=status,
            duration_seconds=time.monotonic() - solve_started,
            timed_out=timed_out,
            terminated=terminated,
        )
        solve_logged = True

    try:
        solve_runner = CfxRunner(
            command_runner=runtime.command_runner,
            timeout_seconds=solve_timeout,
        )
        solve_arguments = {
            "partitions": partition,
            "output_directory": base_dir,
            "fullname": res_output_name,
            "batch": False,
            "ccl_file": new_ccl_path,
            "initial_file": initial_res_path,
            "expected_outputs": [res_file_path],
        }
        if stop_event is None:
            solve_result = solve_runner.run_solve_case(
                solver_exe,
                def_file_path,
                **solve_arguments,
            )
        else:
            directory_fingerprint_before = capture_solver_directory_fingerprint(
                solver_directory
            )
            running_command = solve_runner.start_solve_case(
                solver_exe,
                def_file_path,
                capture_output=False,
                **solve_arguments,
            )
            solve_result = None
            while running_command.running:
                if running_command.timed_out:
                    solve_result = running_command.terminate_tree(timed_out=True)
                    break
                if stop_event.is_set():
                    cfd_paths = getattr(runtime.paths, "cfd", None)
                    stop_executable = runtime.settings.cfx_stop_executable or getattr(
                        cfd_paths, "CFX_STOP_EXE", None
                    )
                    stop_confirm_timeout = (
                        runtime.settings.cfx_stop_confirm_timeout_seconds
                    )

                    def request_native_stop() -> Any | None:
                        if not solver_directory_is_ready_for_run(
                            solver_directory,
                            before=directory_fingerprint_before,
                        ):
                            return None
                        if not stop_executable:
                            raise RuntimeError("未配置 cfx5stop 可执行文件")
                        return CfxRunner(
                            command_runner=runtime.command_runner,
                            timeout_seconds=stop_confirm_timeout,
                        ).start_stop(stop_executable, solver_directory)

                    def update_stop_state(state: str, error: str | None) -> None:
                        transition = getattr(stop_event, "transition", None)
                        if not callable(transition):
                            return
                        if state == "graceful_signal_pending":
                            transition(state)
                        elif state == "graceful_stopping":
                            transition(
                                state,
                                event_type=(
                                    "stop_signal_sent"
                                    if error is None
                                    else "stop_failed"
                                ),
                                error=error,
                            )

                    shutdown = stop_cfx_process(
                        running_command,
                        request_native_stop,
                        requested_at=stop_request_started_at(stop_event),
                        confirm_timeout_seconds=stop_confirm_timeout,
                        on_state=update_stop_state,
                    )
                    solve_result = shutdown.command_result
                    if shutdown.mode == "normal":
                        # CFX exited naturally before a native stop was
                        # confirmed. Continue through the normal result checks.
                        if solve_result is None:
                            solve_result = running_command.result()
                        break
                    log_solve(
                        result=solve_result,
                        error=shutdown.error,
                        status="cancelled" if shutdown.stopped else "failed",
                        terminated=shutdown.mode == "forced",
                    )
                    if shutdown.mode == "error":
                        message = (
                            "特性计算停止失败，无法确认 CFX 已终止："
                            f"{shutdown.error or '未知错误'}"
                        )
                        finish_monitor("error", message)
                        transition = getattr(stop_event, "transition", None)
                        if callable(transition):
                            transition(
                                "stop_error",
                                event_type="stop_failed",
                                error=shutdown.error,
                            )
                        return {
                            "error": message,
                            "stopped": False,
                            "stop_mode": "error",
                            "usable": False,
                            "result_file_valid": False,
                            "stop_confirm_timeout_seconds": stop_confirm_timeout,
                        }
                    if shutdown.mode == "forced":
                        message = (
                            f"CFX 未在 {stop_confirm_timeout:g} 秒内安全退出，"
                            "已自动强制终止"
                        )
                    else:
                        message = "特性计算已安全停止"
                    finish_monitor("cancelled", message)
                    return {
                        "error": message,
                        "stopped": True,
                        "stop_mode": shutdown.mode,
                        "usable": False,
                        "result_file_valid": False,
                        "stop_confirm_timeout_seconds": stop_confirm_timeout,
                    }
                time.sleep(0.1)
            if solve_result is None:
                solve_result = running_command.result()
        log_solve(result=solve_result)
        log_file = os.path.join(base_dir, f"cfx_solve_{pressure_str}.log")
        with open(log_file, "w", encoding="utf-8") as stream:
            stream.write("=" * 80 + "\n")
            stream.write(f"CFX solve log - backpressure {pressure} Pa\n")
            stream.write("=" * 80 + "\n\n")
            stream.write("STDOUT:\n")
            stream.write(redact_characteristic_output(solve_result.stdout))
            stream.write("\n" + "=" * 80 + "\n")
            stream.write("STDERR:\n")
            stream.write(redact_characteristic_output(solve_result.stderr))

        if solve_result.timed_out:
            finish_monitor("error", "CFX 求解超时")
            return {"error": "CFX求解超时（超过配置时限）"}
        if solve_result.launch_error is not None:
            finish_monitor("error", "CFX 求解启动异常")
            return {"error": f"CFX求解异常: {solve_result.launch_error}"}
        if solve_result.returncode != 0:
            finish_monitor("error", "CFX 求解返回非零状态")
            return {
                "error": (f"CFX求解失败 (返回码: {solve_result.returncode}), " f"详见 {log_file}")
            }
        if solve_result.missing_outputs:
            finish_monitor("error", "CFX 未生成结果文件")
            return {"error": f"CFX求解未生成结果文件: {res_file_path}"}

        if point_monitor is not None and monitor_case_id is not None:
            try:
                monitor_payload = point_monitor.solver_finished(monitor_case_id)
            except Exception as exc:
                print(
                    "[Characteristic] 收敛判据生成失败，不影响默认求解语义: "
                    f"{type(exc).__name__}"
                )
                monitor_payload = {}
            if monitor_payload.get("convergence_gate_blocked"):
                return {
                    "error": "CFX 求解器正常退出，但该工况未通过收敛门控",
                    "solver_exit_normal": True,
                    **monitor_payload,
                }
    except Exception as exc:
        log_solve(
            result=solve_result,
            error=exc,
            status="timed_out" if isinstance(exc, subprocess.TimeoutExpired) else None,
            timed_out=True if isinstance(exc, subprocess.TimeoutExpired) else None,
        )
        finish_monitor("error", "CFX 求解异常")
        return {"error": f"CFX求解异常: {exc}"}

    if stop_event is not None and stop_event.is_set():
        finish_monitor("cancelled", "特性计算已安全停止")
        return {
            "error": "特性计算已安全停止",
            "stopped": True,
            "stop_mode": "graceful",
        }

    # 3. 后处理 - 提取性能
    perf_file = os.path.join(base_dir, f"performance_{pressure_str}.txt")
    cse_path = os.path.join(base_dir, f"performance_extract_{pressure_str}.cse")

    script = f"""COMMAND FILE:
  CFX Post Version = 21.2
END

>load filename="{res_file_path.replace(chr(92), '/')}", force_reload=true
> turbo init

TABLE:Performance
  TABLE CELLS:
    A1="IsEff2"
    B1="MassOut"
    C1="PressRatio"
    A2="=IsEff2"
    B2="=MassOut"
    C2="=PressRatio"
  END
END

TABLE:Performance
  Export Table Only=True
  Table Export Separator=Tab
END
>table save="{perf_file.replace(chr(92), '/')}", name=Performance
>quit
"""

    with open(cse_path, "w", encoding="utf-8") as f:
        f.write(script)

    post_result = None
    post_started = time.monotonic()
    try:
        # 添加超时保护（后处理通常很快，设置为10分钟）
        post_result = CfxRunner(
            command_runner=current_compressor_runtime().command_runner,
            timeout_seconds=post_timeout,
        ).run_batch(
            cfx_post_exe,
            cse_path,
            cwd=base_dir,
            expected_outputs=[perf_file],
        )
        record_characteristic_command(
            "post",
            post_result,
            executable=cfx_post_exe,
            pressure=pressure,
            timeout_seconds=post_timeout,
            case_id=case_id,
            angular_velocity=angular_velocity,
        )
        if post_result.timed_out:
            finish_monitor("error", "CFX 后处理超时")
            return {"error": "CFX后处理超时（超过10分钟）"}
        if post_result.launch_error is not None:
            raise RuntimeError(post_result.launch_error)
        semantic_error = cfx_post_error_detail(post_result)
        if post_result.returncode != 0 or semantic_error:
            finish_monitor("error", "CFX 后处理失败")
            return {"error": f"CFX后处理失败: {semantic_error or post_result.stderr}"}
        if post_result.missing_outputs:
            finish_monitor("error", "CFX 后处理未生成性能文件")
            return {"error": f"CFX后处理未生成性能文件: {perf_file}"}
    except subprocess.TimeoutExpired as exc:
        if post_result is None:
            record_characteristic_command(
                "post",
                None,
                executable=cfx_post_exe,
                pressure=pressure,
                timeout_seconds=post_timeout,
                case_id=case_id,
                angular_velocity=angular_velocity,
                error=exc,
                status="timed_out",
                duration_seconds=time.monotonic() - post_started,
                timed_out=True,
            )
        finish_monitor("error", "CFX 后处理超时")
        return {"error": "CFX后处理超时（超过10分钟）"}
    except Exception as e:
        if post_result is None:
            record_characteristic_command(
                "post",
                None,
                executable=cfx_post_exe,
                pressure=pressure,
                timeout_seconds=post_timeout,
                case_id=case_id,
                angular_velocity=angular_velocity,
                error=e,
                duration_seconds=time.monotonic() - post_started,
            )
        finish_monitor("error", "CFX 后处理异常")
        return {"error": f"CFX后处理异常: {str(e)}"}

    # 4. 读取性能数据
    result = read_performance_file(perf_file, pressure)
    if "error" in result:
        result.update(finish_monitor("error", "性能数据解析失败"))
    else:
        result.update(finish_monitor("success", "特性工况完成"))
        result.update(monitor_payload)
    return result


class WindowsCFXCharacteristicAdapter:
    """Expose the legacy Windows CFX policy through the shared adapter boundary.

    The wrapped functions retain their existing fixed timeouts, command lines,
    localized errors, and public signatures.
    """

    def post_process(self, request: PostProcessRequest) -> dict:
        return run_cfx_post_only(
            request.result_file,
            request.pressure,
            request.work_dir,
            request.post_executable,
        )

    def solve_point(self, request: PointSolveRequest) -> dict:
        return run_cfx_characteristic_solve_post(
            request.case_id,
            request.pressure,
            request.work_dir,
            request.ccl_template,
            request.definition_file,
            request.initial_result_file,
            request.solver_executable,
            request.post_executable,
            partition=request.partition,
            angular_velocity=request.angular_velocity,
            design_angular_velocity=request.design_angular_velocity,
            solve_timeout=request.solve_timeout,
            post_timeout=request.post_timeout,
            stop_event=request.stop_event,
            search_phase=request.search_phase,
            point_monitor=request.point_monitor,
        )


__all__ = [
    "WindowsCFXCharacteristicAdapter",
    "run_cfx_characteristic_solve_post",
    "run_cfx_post_only",
]
