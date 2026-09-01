"""Legacy CFD batch steps composed from request-scoped atomic operations.

These helpers remain importable for compatibility, but they are not installed as
project CLI entry points.  Production agent workflows use the feature stage and
the rerunnable steps in ``step_mesh``, ``step_solve`` and ``step_post``.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
import locale
import os
from pathlib import Path
import threading
import time
from typing import Sequence, Tuple

from engine_agent.platform.process import CommandSpec

from ..context import current_compressor_runtime
from .atomic_post import run_cfx_post_export
from .atomic_pre import (
    CfxPreExecutionError,
    create_cfx_pre_file,
    create_numeca_script,
    run_cfx_pre,
)
from .atomic_solve import CfxSolveExecutionError, run_cfx5solver, start_web_monitor
from .atomic_stop import stop_cfx5_solver

_DEFAULT_ERROR_LOG = "cfd_" + "pipe" + "line_errors.txt"


def generate_mesh(
    case_id: int,
    numeca_exe: str,
    error_log: str,
    *,
    base_directory: str | os.PathLike[str] | None = None,
    numeca_project: str | os.PathLike[str] | None = None,
    geometry_file: str | os.PathLike[str] | None = None,
) -> bool:
    """Prepare and execute the legacy NUMECA mesh step for one case."""

    runtime = current_compressor_runtime()
    base_root = Path(base_directory or runtime.paths.cases_dir).expanduser().resolve()
    case_folder = base_root / f"folder_{case_id}"
    mesh_folder = case_folder / str(case_id)
    script_file = case_folder / f"blade{case_id}.py"
    mesh_output = mesh_folder / str(case_id)
    cgns_file = mesh_folder / f"{case_id}.cgns"
    project = numeca_project or runtime.settings.environment_value("ENGINE_AGENT_NUMECA_PROJECT")
    if not project:
        raise ValueError(
            "numeca_project is required (or set ENGINE_AGENT_NUMECA_PROJECT); "
            "machine-specific project paths are no longer embedded"
        )
    if geometry_file is None:
        geometry_file = runtime.paths.find_existing(
            "geometry", f"folder_{case_id}", f"{case_id}.geomTurbo"
        )
    if geometry_file is None:
        raise FileNotFoundError(
            f"No geometry found for case {case_id}; pass geometry_file explicitly"
        )

    case_folder.mkdir(parents=True, exist_ok=True)
    mesh_folder.mkdir(parents=True, exist_ok=True)
    print(f"[案例 {case_id}] 已创建/确认文件夹: {mesh_folder}")
    if not mesh_folder.exists():
        print(f"[案例 {case_id}] ✗ 文件夹创建失败: {mesh_folder}")
        with open(error_log, "a", encoding="utf-8") as stream:
            stream.write(f"案例 {case_id} 错误: 无法创建文件夹 {mesh_folder}\n")
        return False

    create_numeca_script(
        case_id,
        str(script_file),
        str(mesh_output),
        project_file=project,
        geometry_file=geometry_file,
    )

    try:
        print(f"[案例 {case_id}] 开始生成网格...")
        result = runtime.command_runner.run(
            CommandSpec(
                [numeca_exe, "igg", "-autogrid5", "-batch", "-script", str(script_file)],
                capture_output=True,
                encoding=locale.getpreferredencoding(False),
            )
        )
        if result.failed:
            detail = (
                "执行超时"
                if result.timed_out
                else result.launch_error or result.stderr.strip() or f"退出代码 {result.returncode}"
            )
            print(f"[案例 {case_id}] ✗ 网格生成失败: {detail}")
            with open(error_log, "a", encoding="utf-8") as stream:
                stream.write(f"案例 {case_id} 失败: {detail}\n")
            return False

        if result.stderr:
            print(f"[案例 {case_id}] 网格生成出现警告: {result.stderr}")
            with open(error_log, "a", encoding="utf-8") as stream:
                stream.write(f"案例 {case_id} 警告: {result.stderr}\n")
        if cgns_file.exists():
            print(f"[案例 {case_id}] ✓ 网格生成成功，文件位置: {cgns_file}")
        else:
            print(f"[案例 {case_id}] ⚠ NUMECA执行完成，但未找到cgns文件")
            print(f"[案例 {case_id}] 文件夹内容: {list(mesh_folder.iterdir())}")
        return True
    except Exception as exc:
        print(f"[案例 {case_id}] ✗ 网格生成失败: {exc}")
        with open(error_log, "a", encoding="utf-8") as stream:
            stream.write(f"案例 {case_id} 失败: {exc}\n")
        return False


def process_one_case(
    args: (
        Tuple[int, float, Path, Path, str, str, str]
        | Tuple[int, float, Path, Path, str, str, str, Path, Path]
        | Tuple[int, float, Path, Path, str, str, str, Path, Path, int, str]
    ),
) -> None:
    """Compose NUMECA mesh generation and CFX-Pre for one legacy case."""

    runtime = current_compressor_runtime()
    if len(args) == 7:
        case_id, pressure, template, base_dir, cfx_exe, numeca_exe, error_log = args
        configured_project = runtime.settings.environment_value("ENGINE_AGENT_NUMECA_PROJECT")
        if not configured_project:
            raise ValueError("ENGINE_AGENT_NUMECA_PROJECT is required for the legacy tuple contract")
        numeca_project = Path(configured_project)
        geometry_directory = runtime.paths.geometry_dir
        max_iterations = runtime.settings.cfx_max_iterations
        turbulence_model = runtime.settings.cfx_turbulence_model
    elif len(args) == 9:
        (
            case_id,
            pressure,
            template,
            base_dir,
            cfx_exe,
            numeca_exe,
            error_log,
            numeca_project,
            geometry_directory,
        ) = args
        max_iterations = runtime.settings.cfx_max_iterations
        turbulence_model = runtime.settings.cfx_turbulence_model
    elif len(args) == 11:
        (
            case_id,
            pressure,
            template,
            base_dir,
            cfx_exe,
            numeca_exe,
            error_log,
            numeca_project,
            geometry_directory,
            max_iterations,
            turbulence_model,
        ) = args
    else:
        raise ValueError(f"unsupported legacy CFX-Pre case tuple length: {len(args)}")

    print(f"\n{'=' * 80}\n开始处理案例 {case_id}\n{'=' * 80}")
    mesh_success = generate_mesh(
        case_id,
        numeca_exe,
        error_log,
        base_directory=base_dir,
        numeca_project=numeca_project,
        geometry_file=geometry_directory / f"folder_{case_id}" / f"{case_id}.geomTurbo",
    )
    if not mesh_success:
        print(f"[案例 {case_id}] 网格生成失败，跳过后续步骤\n")
        return

    case_dir = base_dir / f"folder_{case_id}" / str(case_id)
    mesh_file = case_dir / f"{case_id}.cgns"
    pre_file = case_dir / f"{case_id}.pre"
    def_file = case_dir / f"{case_id}_{int(pressure)}.def"
    case_dir.mkdir(parents=True, exist_ok=True)
    if not mesh_file.exists():
        print(f"[案例 {case_id}] ✗ 网格文件不存在: {mesh_file}")
        with open(error_log, "a", encoding="utf-8") as stream:
            stream.write(f"案例 {case_id} 错误: 网格文件未找到\n")
        return

    create_cfx_pre_file(
        template,
        pre_file,
        mesh_file,
        def_file,
        pressure,
        max_iterations=max_iterations,
        turbulence_model=turbulence_model,
    )
    try:
        run_cfx_pre(
            pre_file,
            cfx_exe,
            error_log,
            case_id,
            expected_def_file=def_file,
        )
        print(f"\n{'#' * 80}\n案例 {case_id} 完整流程执行成功！\n{'#' * 80}\n")
    except CfxPreExecutionError:
        print(f"[案例 {case_id}] 流程未完全成功\n")


def run_mesh_and_pre_batch(
    start_id: int,
    end_id: int,
    batch_size: int,
    outlet_pressure: float,
    template_file: Path,
    base_directory: Path,
    cfx_executable: Path,
    numeca_executable: Path,
    error_log_file: str = _DEFAULT_ERROR_LOG,
    *,
    numeca_project: Path | None = None,
    geometry_directory: Path | None = None,
) -> None:
    """Run legacy mesh and CFX-Pre cases in context-preserving batches."""

    runtime = current_compressor_runtime()
    configured_project = numeca_project or runtime.settings.environment_value(
        "ENGINE_AGENT_NUMECA_PROJECT"
    )
    if not configured_project:
        raise ValueError("numeca_project is required (or set ENGINE_AGENT_NUMECA_PROJECT)")
    geometry_root = geometry_directory or runtime.paths.geometry_dir
    max_iterations = runtime.settings.cfx_max_iterations
    turbulence_model = runtime.settings.cfx_turbulence_model
    base_directory.mkdir(parents=True, exist_ok=True)
    with open(error_log_file, "w", encoding="utf-8") as stream:
        stream.write("CFD完整流程错误日志\n")
        stream.write(f"处理范围: 案例 {start_id} 至 {end_id - 1}\n")
        stream.write(f"{'=' * 80}\n\n")

    print(
        f"\n{'=' * 80}\n开始批量处理CFD流程\n"
        f"案例范围: {start_id} - {end_id - 1}\n并行数量: {batch_size}\n{'=' * 80}\n"
    )
    for batch_start in range(start_id, end_id, batch_size):
        batch_end = min(batch_start + batch_size, end_id)
        arguments = [
            (
                case_id,
                outlet_pressure,
                template_file,
                base_directory,
                str(cfx_executable),
                str(numeca_executable),
                error_log_file,
                Path(configured_project),
                Path(geometry_root),
                max_iterations,
                turbulence_model,
            )
            for case_id in range(batch_start, batch_end)
        ]
        with ThreadPoolExecutor(max_workers=len(arguments)) as executor:
            futures = [
                executor.submit(copy_context().run, process_one_case, item) for item in arguments
            ]
            for future in futures:
                future.result()
    print(f"\n{'=' * 80}\n所有批次处理完成！\n" f"错误日志已保存至: {error_log_file}\n{'=' * 80}\n")


def run_single_case(args) -> None:
    """Compose path selection and one CFX solver action."""

    case_id, base_dir, solver_exe, def_suffix, partition, start_method, plot_convergence = args
    case_dir = os.path.join(base_dir, f"folder_{case_id}", str(case_id))
    def_file = os.path.join(case_dir, f"{case_id}{def_suffix}")
    try:
        run_cfx5solver(def_file, case_dir, solver_exe, partition, start_method, plot_convergence)
    except CfxSolveExecutionError as exc:
        print(exc)
    print("#" * 20)
    print(f"Case {case_id} finished.\n")


def run_in_batches(
    start,
    end,
    batch_size,
    base_dir,
    solver_exe,
    def_suffix="_6000.def",
    partition=20,
    start_method="Intel MPI Local Parallel",
    plot_convergence=False,
) -> None:
    """Run CFX solver cases in context-preserving concurrent batches."""

    for batch_start in range(start, end, batch_size):
        arguments = [
            (
                case_id,
                base_dir,
                solver_exe,
                def_suffix,
                partition,
                start_method,
                plot_convergence,
            )
            for case_id in range(batch_start, min(batch_start + batch_size, end))
        ]
        with ThreadPoolExecutor(max_workers=min(len(arguments), 8)) as executor:
            futures = [
                executor.submit(copy_context().run, run_single_case, item) for item in arguments
            ]
            for future in futures:
                future.result()


def run_solve_batch(
    start=None,
    end=None,
    batch_size=3,
    base_dir=None,
    solver_exe=None,
    def_suffix="_6000.def",
    partition=20,
    start_method="Intel MPI Local Parallel",
    plot_convergence=False,
    auto_start_web=False,
) -> None:
    """Validate and compose a legacy CFX solver batch."""

    if start is None or end is None:
        raise ValueError("start and end case IDs must be supplied explicitly")
    if start < 0 or end <= start:
        raise ValueError("end must be greater than the non-negative start")
    if batch_size < 1:
        raise ValueError("batch_size must be positive")
    runtime = current_compressor_runtime()
    base_dir = str(base_dir or runtime.paths.cases_dir)
    solver_exe = solver_exe or runtime.settings.cfx_solve_executable
    if not solver_exe:
        raise ValueError("solver_exe is required (or set ENGINE_AGENT_CFX_SOLVE_EXE)")

    monitor_thread = None
    if plot_convergence and auto_start_web:
        print("\n" + "=" * 60 + "\nStarting Web Monitor Server...\n" + "=" * 60 + "\n")

        def run_web_server() -> None:
            try:
                start_web_monitor(base_dir, port=5001, open_browser=True)
            except Exception as exc:
                print(f"Web server startup failed: {exc}")

        monitor_context = copy_context()
        monitor_thread = threading.Thread(
            target=monitor_context.run,
            args=(run_web_server,),
            daemon=True,
        )
        monitor_thread.start()
        time.sleep(2)

    started = time.time()
    run_in_batches(
        start,
        end,
        batch_size,
        base_dir,
        solver_exe,
        def_suffix,
        partition,
        start_method,
        plot_convergence,
    )
    print(f"Total runtime: {(time.time() - started) / 60:.2f} minutes.")
    if monitor_thread and monitor_thread.is_alive():
        try:
            monitor_thread.join()
        except KeyboardInterrupt:
            print("\nMonitor server stopped")


def _pre_cli_parser() -> argparse.ArgumentParser:
    runtime = current_compressor_runtime()
    settings = runtime.settings
    parser = argparse.ArgumentParser(
        description="Run the deprecated NUMECA + CFX-Pre batch workflow with explicit inputs"
    )
    parser.add_argument("--start-id", type=int, required=True)
    parser.add_argument("--end-id", type=int, required=True)
    parser.add_argument("--batch-size", type=int, default=1)
    parser.add_argument("--outlet-pressure", type=float, default=1.8010919)
    parser.add_argument(
        "--template-file",
        type=Path,
        default=settings.environment_value("ENGINE_AGENT_CFX_PRE_TEMPLATE"),
        required=not bool(settings.environment_value("ENGINE_AGENT_CFX_PRE_TEMPLATE")),
    )
    parser.add_argument("--base-directory", type=Path, default=runtime.paths.cases_dir)
    parser.add_argument("--geometry-directory", type=Path, default=runtime.paths.geometry_dir)
    parser.add_argument(
        "--cfx-executable",
        type=Path,
        default=settings.cfx_pre_executable,
        required=not bool(settings.cfx_pre_executable),
    )
    parser.add_argument(
        "--numeca-executable",
        type=Path,
        default=settings.numeca_executable,
        required=not bool(settings.numeca_executable),
    )
    parser.add_argument(
        "--numeca-project",
        type=Path,
        default=settings.environment_value("ENGINE_AGENT_NUMECA_PROJECT"),
        required=not bool(settings.environment_value("ENGINE_AGENT_NUMECA_PROJECT")),
    )
    parser.add_argument("--error-log", type=Path)
    return parser


def pre_main(argv: Sequence[str] | None = None) -> int:
    """Compatibility CLI implementation; no project entry point is registered."""

    parser = _pre_cli_parser()
    arguments = parser.parse_args(argv)
    if arguments.start_id < 0 or arguments.end_id <= arguments.start_id:
        parser.error("--end-id must be greater than the non-negative --start-id")
    if arguments.batch_size <= 0:
        parser.error("--batch-size must be positive")
    error_log = arguments.error_log or arguments.base_directory / _DEFAULT_ERROR_LOG
    run_mesh_and_pre_batch(
        start_id=arguments.start_id,
        end_id=arguments.end_id,
        batch_size=arguments.batch_size,
        outlet_pressure=arguments.outlet_pressure,
        template_file=arguments.template_file,
        base_directory=arguments.base_directory,
        cfx_executable=arguments.cfx_executable,
        numeca_executable=arguments.numeca_executable,
        error_log_file=str(error_log),
        numeca_project=arguments.numeca_project,
        geometry_directory=arguments.geometry_directory,
    )
    return 0


def _solve_cli_parser() -> argparse.ArgumentParser:
    runtime = current_compressor_runtime()
    settings = runtime.settings
    parser = argparse.ArgumentParser(
        description="Run explicit CFX solver case ranges through the shared runner"
    )
    parser.add_argument("--start", type=int, required=True)
    parser.add_argument("--end", type=int, required=True)
    parser.add_argument("--batch-size", type=int, default=1)
    parser.add_argument("--base-dir", type=Path, default=runtime.paths.cases_dir)
    parser.add_argument(
        "--solver-exe",
        type=Path,
        default=settings.cfx_solve_executable,
        required=not bool(settings.cfx_solve_executable),
    )
    parser.add_argument("--def-suffix", default="_6000.def")
    parser.add_argument(
        "--partition",
        type=int,
        default=settings.cfx_solve_partitions,
    )
    parser.add_argument("--start-method", default="Intel MPI Local Parallel")
    parser.add_argument("--plot-convergence", action="store_true")
    parser.add_argument("--auto-start-web", action="store_true")
    return parser


def solve_main(argv: Sequence[str] | None = None) -> int:
    """Compatibility CLI implementation; no project entry point is registered."""

    arguments = _solve_cli_parser().parse_args(argv)
    run_solve_batch(
        start=arguments.start,
        end=arguments.end,
        batch_size=arguments.batch_size,
        base_dir=arguments.base_dir,
        solver_exe=arguments.solver_exe,
        def_suffix=arguments.def_suffix,
        partition=arguments.partition,
        start_method=arguments.start_method,
        plot_convergence=arguments.plot_convergence,
        auto_start_web=arguments.auto_start_web,
    )
    return 0


def post_main(argv: Sequence[str] | None = None) -> int:
    """Compatibility CFX-Post CLI implementation without a registered entry point."""

    settings = current_compressor_runtime().settings
    parser = argparse.ArgumentParser(description="Export one explicit CFX result")
    parser.add_argument("res_file", type=Path)
    parser.add_argument("output_dir", type=Path)
    parser.add_argument(
        "--cfx-post-exe",
        type=Path,
        default=settings.cfx_post_executable,
        required=not bool(settings.cfx_post_executable),
    )
    parser.add_argument("--turbo-domain", default="complete-centrifugal")
    parser.add_argument("--span", type=float, action="append", dest="spans")
    arguments = parser.parse_args(argv)
    run_cfx_post_export(
        res_file=str(arguments.res_file),
        output_dir=str(arguments.output_dir),
        cfx_post_exe=str(arguments.cfx_post_exe),
        turbo_domain=arguments.turbo_domain,
        spans=arguments.spans,
    )
    return 0


def stop_main(argv: Sequence[str] | None = None) -> int:
    """Compatibility CFX-stop CLI implementation without a registered entry point."""

    settings = current_compressor_runtime().settings
    parser = argparse.ArgumentParser(description="Stop an active CFX solver directory")
    parser.add_argument("solver_dir", type=Path)
    parser.add_argument("--cfx-bin", type=Path, default=settings.cfx_stop_executable)
    arguments = parser.parse_args(argv)
    stop_cfx5_solver(arguments.solver_dir, arguments.cfx_bin)
    return 0


__all__ = [
    "generate_mesh",
    "post_main",
    "pre_main",
    "process_one_case",
    "run_in_batches",
    "run_mesh_and_pre_batch",
    "run_single_case",
    "run_solve_batch",
    "solve_main",
    "stop_main",
]
