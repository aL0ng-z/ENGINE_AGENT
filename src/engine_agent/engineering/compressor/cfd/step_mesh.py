"""Rerunnable NUMECA mesh and CFX-Pre step."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict

from engine_agent.platform.process import CommandSpec

from ..context import current_compressor_runtime
from ..paths import current_cfd_paths as CFDPaths
from ..paths import current_versioned_paths as VersionedPaths
from .atomic_numeca import render_autogrid_script
from .solver_settings import inject_cfx_pre_solver_settings
from .step_support import (
    _cfx_pre_failure_detail,
    _clear_numeca_outputs,
    _numeca_block_count,
    _numeca_fatal_error,
    _numeca_mesh_validation_error,
    _report_progress,
    _run_cfx_pre_with_lock_retry,
    _write_numeca_log,
    step_scope,
)


def _run_mesh_preprocessing(
    geomturbo_path: str,
    scheme_index: int,
    task_timestamp: str,
    outlet_pressure: float = 6000.0,
    task_id: str = None,
    version: int = None,
) -> Dict[str, Any]:
    """
    执行网格前处理（NUMECA网格生成 + CFX-Pre）

    支持版本化路径管理

    Args:
        geomturbo_path: geomTurbo文件路径
        scheme_index: 方案索引
        task_timestamp: 任务时间戳（兼容旧版）
        outlet_pressure: 出口压力(Pa)
        task_id: 设计任务ID（版本化路径管理）
        version: 方案版本号（版本化路径管理）

    Returns:
        {
            "status": "success" | "error",
            "cgns_path": str,
            "def_path": str,
            "message": str
        }
    """
    runtime = current_compressor_runtime()
    version_str = f" v{version}" if version else ""
    _report_progress("simulation_step", 25, f"开始网格前处理（方案{scheme_index}{version_str}）...")

    # 根据是否使用版本化路径选择目录
    use_versioned_paths = task_id is not None and version is not None

    if use_versioned_paths:
        # 使用版本化路径
        mesh_dir = VersionedPaths.get_versioned_cfd_mesh_dir(task_id, scheme_index, version)
        solve_dir = VersionedPaths.get_versioned_cfd_solve_dir(task_id, scheme_index, version)
        os.makedirs(mesh_dir, exist_ok=True)
        os.makedirs(solve_dir, exist_ok=True)
    else:
        # 兼容旧版路径
        CFDPaths.ensure_dirs(task_timestamp, scheme_index)
        mesh_dir = CFDPaths.get_mesh_dir(task_timestamp)
        solve_dir = CFDPaths.get_solve_dir(task_timestamp)

    result = {
        "status": "success",
        "cgns_path": None,
        "def_path": None,
        "numeca_stdout_log": None,
        "numeca_stderr_log": None,
        "message": "",
    }

    import platform

    if platform.system() != "Windows":
        result["status"] = "error"
        result["message"] = "网格与 CFX-Pre 工程链仅支持 Windows，未执行任何求解步骤"
        _report_progress("simulation_error", 0, result["message"])
        return result

    try:
        # Step 1: NUMECA网格生成
        _report_progress(
            "simulation_step", 30, f"NUMECA网格生成中（方案{scheme_index}{version_str}）..."
        )

        # 创建NUMECA脚本 - 使用版本化文件名
        if use_versioned_paths:
            script_path = os.path.join(mesh_dir, f"blade_scheme{scheme_index}_v{version}.py")
            cgns_output = os.path.join(mesh_dir, f"scheme{scheme_index}_v{version}")
        else:
            script_path = os.path.join(mesh_dir, f"blade_scheme{scheme_index}.py")
            cgns_output = os.path.join(mesh_dir, f"scheme{scheme_index}")
        cgns_file = f"{cgns_output}.cgns"
        output_name = Path(cgns_output).name
        stdout_log = Path(mesh_dir) / f"{output_name}_numeca.stdout.log"
        stderr_log = Path(mesh_dir) / f"{output_name}_numeca.stderr.log"
        result["numeca_stdout_log"] = str(stdout_log)
        result["numeca_stderr_log"] = str(stderr_log)

        # 使用动态路径创建NUMECA脚本
        trb_template = os.path.join(CFDPaths.CFD_DEPENDENT_DIR, "1.5.trb")

        script_content = render_autogrid_script(
            trb_template,
            geomturbo_path,
            cgns_output,
        )

        os.makedirs(os.path.dirname(script_path), exist_ok=True)
        with open(script_path, "w") as f:
            f.write(script_content)

        # NUMECA can exit successfully after a mesh-generation error. Remove any
        # previous artifacts first so they cannot masquerade as this run's result.
        _clear_numeca_outputs(cgns_output)

        # 执行NUMECA。不能只依赖退出码：部分网格错误仍会返回0。
        try:
            print(f"[CFD] 执行NUMECA: {CFDPaths.NUMECA_EXE}")
            print(f"[CFD] 脚本路径: {script_path}")
            proc_result = runtime.command_runner.run(
                CommandSpec(
                    [
                        CFDPaths.NUMECA_EXE,
                        "igg",
                        "-autogrid5",
                        "-batch",
                        "-script",
                        script_path,
                    ],
                    capture_output=True,
                    encoding="utf-8",
                )
            )
            _write_numeca_log(stdout_log, proc_result.stdout)
            _write_numeca_log(stderr_log, proc_result.stderr)
            print(f"[CFD] NUMECA执行完成，退出码: {proc_result.returncode}")
            print(f"[CFD] NUMECA完整日志: {stdout_log}, {stderr_log}")
            if proc_result.stdout:
                print(f"[CFD] NUMECA stdout: {proc_result.stdout[:500]}")
            if proc_result.launch_error:
                raise OSError(proc_result.launch_error)
        except Exception as e:
            print(f"[CFD] NUMECA执行异常: {e}")
            result["status"] = "error"
            result["message"] = f"NUMECA执行异常: {str(e)}"
            return result

        if proc_result.returncode != 0:
            detail = _numeca_fatal_error(proc_result.stdout, proc_result.stderr)
            if not detail:
                detail = proc_result.stderr.strip() or f"退出码 {proc_result.returncode}"
            result["status"] = "error"
            result["message"] = f"NUMECA执行失败: {detail}"
            return result

        validation_error = _numeca_mesh_validation_error(
            cgns_output,
            stdout=proc_result.stdout,
            stderr=proc_result.stderr,
        )
        if validation_error:
            print(f"[CFD] ✗ NUMECA网格无效: {validation_error}")
            result["status"] = "error"
            result["message"] = (
                f"NUMECA网格生成失败: {validation_error}。" f"完整日志: {stdout_log}"
            )
            return result

        block_count = _numeca_block_count(cgns_output)
        print(f"[CFD] ✓ NUMECA网格已验证: {cgns_file} " f"(NUMBER_OF_BLOCKS={block_count})")

        result["cgns_path"] = cgns_file

        # Step 2: CFX-Pre生成.def文件
        _report_progress(
            "simulation_step", 40, f"CFX-Pre处理中（方案{scheme_index}{version_str}）..."
        )

        pre_template = os.path.join(CFDPaths.CFD_DEPENDENT_DIR, "1.5_pre.txt")
        # 使用版本化文件名
        if use_versioned_paths:
            pre_file = os.path.join(solve_dir, f"scheme{scheme_index}_v{version}.pre")
            def_file = os.path.join(
                solve_dir, f"scheme{scheme_index}_v{version}_{int(outlet_pressure)}.def"
            )
        else:
            pre_file = os.path.join(solve_dir, f"scheme{scheme_index}.pre")
            def_file = os.path.join(solve_dir, f"scheme{scheme_index}_{int(outlet_pressure)}.def")

        if os.path.exists(pre_template):
            # 读取模板并替换
            with open(pre_template, "r", encoding="utf-8") as f:
                content = f.read()

            # 调试：打印替换前后的关键信息
            print(f"[CFD] CFX-Pre模板路径: {pre_template}")
            print(f"[CFD] 目标cgns文件: {cgns_file}")
            print(f"[CFD] 目标def文件: {def_file}")

            # 【关键】替换原始DEF模板路径（加载基础设置）
            # 模板第8行引用的原始DEF文件，现在使用项目内的文件
            old_base_def = "E:/3stage_R0_Blade_gemoturbo_shape/folder_0/0/0_4000.def"
            new_base_def = os.path.join(CFDPaths.CFD_DEPENDENT_DIR, "0_4000.def").replace(
                os.sep, "/"
            )
            if old_base_def in content:
                content = content.replace(old_base_def, new_base_def)
                print(f"[CFD] ✓ 原始DEF模板路径替换成功: {new_base_def}")
            else:
                print(f"[CFD] ⚠️ 未找到原始DEF模板路径模式")

            # 替换关键参数 - cgns路径（导入的网格文件）
            old_cgns = "E:/3stage_R0_Blade_gemoturbo_shape/folder_1/1/1.cgns"
            new_cgns = cgns_file.replace(os.sep, "/")
            if old_cgns in content:
                content = content.replace(old_cgns, new_cgns)
                print(f"[CFD] ✓ cgns路径替换成功: {new_cgns}")
            else:
                print(f"[CFD] ⚠️ 未找到cgns路径模式: {old_cgns}")

            # 替换出口压力
            old_pressure = "Relative Pressure = 6000 [Pa]"
            new_pressure = f"Relative Pressure = {outlet_pressure} [Pa]"
            if old_pressure in content:
                content = content.replace(old_pressure, new_pressure)
                print(f"[CFD] ✓ 压力替换成功: {outlet_pressure} Pa")
            else:
                print(f"[CFD] ⚠️ 未找到压力模式: {old_pressure}")

            # 替换def输出路径（生成的新DEF文件）
            old_def = "E:/3stage_R0_Blade_gemoturbo_shape/folder_1/1/0_4000.def"
            new_def = def_file.replace(os.sep, "/")
            if old_def in content:
                content = content.replace(old_def, new_def)
                print(f"[CFD] ✓ def输出路径替换成功: {new_def}")
            else:
                print(f"[CFD] ⚠️ 未找到def输出路径模式: {old_def}")

            # 注意：不再替换 Target Location 和 gtmTransform
            # 因为现在使用匹配的模板（0_4000.def + 1.cgns），边界名称是一致的

            content = inject_cfx_pre_solver_settings(
                content,
                definition_file=new_def,
                max_iterations=runtime.settings.cfx_max_iterations,
                turbulence_model=runtime.settings.cfx_turbulence_model,
            )
            os.makedirs(os.path.dirname(pre_file), exist_ok=True)
            with open(pre_file, "w", encoding="utf-8") as f:
                f.write(content)
            print(f"[CFD] 已生成pre文件: {pre_file}")

            # 执行CFX-Pre
            if platform.system() == "Windows":
                print(f"[CFD] Running CFX-Pre: {CFDPaths.CFX_PRE_EXE}")
                pre_result, pre_error, pre_attempts = _run_cfx_pre_with_lock_retry(
                    executable=CFDPaths.CFX_PRE_EXE,
                    pre_file=pre_file,
                    solve_dir=solve_dir,
                    def_file=def_file,
                )
                if pre_error or not pre_result.succeeded:
                    detail = _cfx_pre_failure_detail(pre_result, pre_error)
                    result["status"] = "error"
                    result["message"] = f"CFX-Pre failed: {detail}"
                    return result
                retry_count = pre_attempts - 1
                retry_note = ""
                if retry_count:
                    retry_label = "retry" if retry_count == 1 else "retries"
                    retry_note = f" after {retry_count} GTM lock {retry_label}"
                print(f"[CFD] CFX-Pre completed{retry_note}")
                if pre_result.stdout:
                    print(f"[CFD] CFX-Pre stdout: {pre_result.stdout[:500]}")
            else:
                print(f"[CFD] 非Windows系统，跳过CFX-Pre执行")

            # 验证def文件是否生成
            if platform.system() == "Windows":
                if os.path.exists(def_file):
                    print(f"[CFD] ✓ def文件已生成: {def_file}")
                else:
                    print(f"[CFD] ✗ def文件未生成: {def_file}")
                    # 列出目录内容
                    parent_dir = os.path.dirname(def_file)
                    if os.path.exists(parent_dir):
                        files = os.listdir(parent_dir)
                        print(f"[CFD] 目录内容: {files}")
                    result["status"] = "error"
                    result["message"] = f"CFX-Pre未生成def文件: {def_file}"
                    return result
        else:
            print(f"[CFD] ✗ 模板文件不存在: {pre_template}")
            result["status"] = "error"
            result["message"] = f"CFX-Pre模板文件不存在: {pre_template}"
            return result

        result["def_path"] = def_file
        result["message"] = "网格前处理完成"
        _report_progress(
            "simulation_step", 50, f"网格前处理完成（方案{scheme_index}{version_str}）"
        )

    except Exception as e:
        result["status"] = "error"
        result["message"] = f"网格前处理异常: {str(e)}"
        _report_progress("simulation_error", 0, f"网格前处理失败: {str(e)}")

    return result


def run_mesh_preprocessing(
    geomturbo_path: str,
    scheme_index: int,
    task_timestamp: str,
    outlet_pressure: float = 6000.0,
    task_id: str | None = None,
    version: int | None = None,
    *,
    runtime: Any = None,
    context: Any = None,
) -> dict[str, Any]:
    with step_scope(runtime, context):
        return _run_mesh_preprocessing(
            geomturbo_path,
            scheme_index,
            task_timestamp,
            outlet_pressure,
            task_id=task_id,
            version=version,
        )


__all__ = ["run_mesh_preprocessing"]
