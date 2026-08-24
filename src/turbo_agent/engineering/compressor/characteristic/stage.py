"""特性线高层 stage。

CFX/Windows 执行、搜索 step 与文件/绘图 atomic 保持在各自模块；这里仅暴露
稳定的总阶段入口，并保持既有参数与返回 payload。
"""

from __future__ import annotations

import threading
from typing import Any, Dict, List


def calculate_full_characteristic_line(
    case_id: int,
    initial_pressure: int,
    base_dir: str,
    ccl_template_path: str,
    def_file_path: str,
    initial_res_path: str,
    solver_exe: str,
    cfx_post_exe: str,
    partition: int = 20,
    pressure_step: int = 1000,
    max_iterations: int = 50,
    choke_flow_threshold: float = 0.02,
    choke_check_points: int = 3,
    binary_search_tolerance: int = 100,
    min_choke_pressure: int = -10000,
    max_stall_pressure: int = 20000,
    stall_pr_drop_threshold: float = 0.02,
    design_angular_velocity: float = 22080.0,
    speed_fractions: List[float] | None = None,
    generate_plots: bool = True,
    progress_callback: Any = None,
    stop_event: threading.Event | None = None,
    execution_plan: dict[str, Any] | None = None,
    cache_fingerprint: str | None = None,
    source_cfd: dict[str, Any] | None = None,
    solve_timeout: int | None = 7200,
    post_timeout: int = 600,
    resume_cache_dirs: list[str] | tuple[str, ...] | None = None,
    point_monitor: Any = None,
) -> dict[str, Any]:
    """组合特性线搜索 steps，执行单转速或多转速完整阶段。"""

    from .step_windows import calculate_full_characteristic_line as run_windows_stage

    return run_windows_stage(
        case_id=case_id,
        initial_pressure=initial_pressure,
        base_dir=base_dir,
        ccl_template_path=ccl_template_path,
        def_file_path=def_file_path,
        initial_res_path=initial_res_path,
        solver_exe=solver_exe,
        cfx_post_exe=cfx_post_exe,
        partition=partition,
        pressure_step=pressure_step,
        max_iterations=max_iterations,
        choke_flow_threshold=choke_flow_threshold,
        choke_check_points=choke_check_points,
        binary_search_tolerance=binary_search_tolerance,
        min_choke_pressure=min_choke_pressure,
        max_stall_pressure=max_stall_pressure,
        stall_pr_drop_threshold=stall_pr_drop_threshold,
        design_angular_velocity=design_angular_velocity,
        speed_fractions=speed_fractions,
        generate_plots=generate_plots,
        progress_callback=progress_callback,
        stop_event=stop_event,
        execution_plan=execution_plan,
        cache_fingerprint=cache_fingerprint,
        source_cfd=source_cfd,
        solve_timeout=solve_timeout,
        post_timeout=post_timeout,
        resume_cache_dirs=resume_cache_dirs,
        point_monitor=point_monitor,
    )


def plot_multi_speed_characteristics(
    all_speed_data: Dict[float, List[dict]],
    case_id: int,
    base_dir: str,
    design_rpm: float = 22080.0,
) -> str:
    """调用特性线绘图 atomic，保持原文件名与返回路径。"""

    from .step_windows import plot_multi_speed_characteristics as plot_windows_results

    return plot_windows_results(all_speed_data, case_id, base_dir, design_rpm)


__all__ = ["calculate_full_characteristic_line", "plot_multi_speed_characteristics"]
