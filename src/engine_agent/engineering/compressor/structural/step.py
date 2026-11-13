"""可独立重跑的结构强度工程步骤。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import stat
import subprocess
import time
import urllib.parse
from typing import Any, Dict, List, Tuple
import uuid

from engine_agent.platform.console import harden_console_streams

from ..cfd.step_geometry import run_geometry_generation
from ..cfd.step_support import (
    _get_visualization_endpoint,
    _record_visualization_result,
    step_scope,
)
from ..context import current_compressor_runtime, current_engineering_context
from ..paths import current_versioned_paths as VersionedPaths
from .atomic import (
    StructuralPaths,
    _run_structural_executable,
    _structural_subprocess_env,
    collect_structural_results,
    copy_dependency_files,
    copy_geometry_file,
    update_material_properties,
    update_rotation_boundary,
    write_blade_name,
)


def _report(progress: int, message: str, **details: Any) -> None:
    context = current_engineering_context(required=False)
    if context is not None:
        context.report(
            stage="simulation_step",
            progress=progress,
            message=message,
            **details,
        )


def _file_descriptor(path: Path) -> dict[str, Any]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            size += len(chunk)
            digest.update(chunk)
    return {
        "name": path.name,
        "size_bytes": size,
        "sha256": digest.hexdigest(),
    }


def _write_json_atomic(
    path: Path,
    payload: dict[str, Any],
    *,
    immutable: bool = False,
) -> None:
    encoded = (
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        + "\n"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    if immutable and path.exists():
        if path.read_text(encoding="utf-8") != encoded:
            raise RuntimeError(f"immutable run manifest conflicts with existing file: {path}")
        return
    # A short sibling name avoids crossing legacy Windows MAX_PATH in deeply
    # nested managed run directories.
    temporary = path.parent / f".j-{uuid.uuid4().hex[:8]}.tmp"
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _managed_structural_layout(
    scheme_index: int,
    version: int | None,
) -> tuple[Any, Path, Path, Path] | None:
    execution = current_engineering_context(required=False)
    run_context = execution.execution.run_context if execution is not None else None
    if execution is None or run_context is None:
        return None
    scratch_root = execution.metadata.get("run_scratch_root")
    logs_root = execution.metadata.get("run_logs_root")
    manager = execution.metadata.get("run_manager")
    if scratch_root is None or logs_root is None or manager is None:
        raise RuntimeError("managed structural run is missing canonical run directories")
    label = f"scheme{scheme_index}_v{version or run_context.design_version}"
    return (
        run_context,
        Path(scratch_root) / "structural" / label,
        Path(logs_root) / "structural",
        run_context.input_path(manager.runtime_paths, "manifest.json"),
    )


def _write_structural_input_manifest(
    path: Path,
    *,
    run_context: Any,
    geometry_path: Path,
    rotation_speed: float,
    density: float,
    youngs_modulus: float,
    poisson_ratio: float,
    material_mode: str,
) -> None:
    geometry = _file_descriptor(geometry_path)
    _write_json_atomic(
        path,
        {
            "schema": "engine-agent-run-input",
            "version": 1,
            "run_id": run_context.run_id,
            "kind": "structural",
            "design": {
                "design_task_id": run_context.design_task_id,
                "scheme_index": run_context.scheme_index,
                "design_version": run_context.design_version,
            },
            "geometry": geometry,
            "conditions": {
                "material_mode": material_mode,
                "rotation_speed_rpm": rotation_speed * 60 / (2 * math.pi),
                "rotation_speed_rad_s": rotation_speed,
                "density_kg_m3": density,
                "youngs_modulus_pa": youngs_modulus,
                "poisson_ratio": poisson_ratio,
            },
        },
        immutable=True,
    )


def _command_record(name: str, command: Any | None, error: Exception | None = None) -> dict[str, Any]:
    return {
        "name": name,
        "returncode": getattr(command, "returncode", None),
        "duration_seconds": float(getattr(command, "duration_seconds", 0.0) or 0.0),
        "timed_out": bool(getattr(command, "timed_out", False)),
        "terminated": bool(getattr(command, "terminated", False)),
        "launch_error": (
            str(getattr(command, "launch_error", "") or "")
            or (str(error) if error is not None and command is None else "")
        ),
        "status": "succeeded" if command is not None and not command.failed else "failed",
    }


def _write_command_manifest(
    log_dir: Path,
    *,
    run_id: str,
    commands: list[dict[str, Any]],
) -> None:
    _write_json_atomic(
        log_dir / "commands.json",
        {
            "schema": "engine-agent-command-log",
            "version": 1,
            "run_id": run_id,
            "commands": commands,
        },
    )


def _regular_result_file(path: Path) -> bool:
    if not path.exists():
        return False
    info = os.lstat(path)
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    return (
        stat.S_ISREG(info.st_mode)
        and not stat.S_ISLNK(info.st_mode)
        and not bool(getattr(info, "st_file_attributes", 0) & reparse)
        and info.st_size > 0
    )


def parse_structural_stress_result(path: Path) -> dict[str, Any]:
    """Parse solver stress extrema without assuming an undocumented unit."""

    text = path.read_text(encoding="gbk", errors="replace")
    rows: dict[int, tuple[float, float]] = {}
    for line in text.splitlines():
        fields = line.split()
        if len(fields) < 3:
            continue
        try:
            component_index = int(fields[0])
            maximum = float(fields[1])
            minimum = float(fields[2])
        except (TypeError, ValueError):
            continue
        if component_index in range(1, 8):
            rows[component_index] = (maximum, minimum)
    if 7 not in rows:
        raise ValueError(f"equivalent stress row 7 not found in {path}")

    names = {
        1: "Sx",
        2: "Sy",
        3: "Sz",
        4: "Sxy",
        5: "Syz",
        6: "Sxz",
        7: "Seq",
    }
    components = {
        names[index]: {"maximum": values[0], "minimum": values[1]}
        for index, values in sorted(rows.items())
    }
    equivalent = rows[7]
    return {
        "components": components,
        "max_equivalent": equivalent[0],
        "min_equivalent": equivalent[1],
        "unit": "solver_raw",
        "verdict": "not_evaluated",
    }


def _assemble_structural_results(
    scratch_dir: Path,
    publication_dir: Path,
    *,
    run_context: Any,
) -> tuple[list[str], str]:
    plot_files = [
        path
        for path in sorted(scratch_dir.glob("*.plt"), key=lambda item: item.name)
        if _regular_result_file(path)
    ]
    if not plot_files:
        raise RuntimeError("结构求解未生成有效的 .plt 结果文件")
    stress_source = scratch_dir / "应力计算结果.dat"
    selected = list(plot_files)
    if _regular_result_file(stress_source):
        selected.append(stress_source)

    publication_dir.parent.mkdir(parents=True, exist_ok=True)
    if publication_dir.exists():
        if not publication_dir.is_dir() or any(publication_dir.iterdir()):
            raise FileExistsError(f"structural publication directory is not empty: {publication_dir}")
    # Keep the atomic sibling name short enough for legacy Windows solver trees
    # where the final publication path is already close to MAX_PATH.
    assembly = publication_dir.parent / f".a-{uuid.uuid4().hex[:8]}"
    assembly.mkdir(parents=False, exist_ok=False)
    try:
        copied: list[Path] = []
        for source in selected:
            destination = assembly / source.name
            shutil.copy2(source, destination)
            copied.append(destination)
        _write_json_atomic(
            assembly / "structural-result.json",
            {
                "schema": "engine-agent-structural-result",
                "version": 1,
                "run_id": run_context.run_id,
                "design_task_id": run_context.design_task_id,
                "scheme_index": run_context.scheme_index,
                "design_version": run_context.design_version,
                "outputs": [_file_descriptor(path) for path in copied],
            },
            immutable=True,
        )
        if publication_dir.exists():
            publication_dir.rmdir()
        os.replace(assembly, publication_dir)
    finally:
        if assembly.exists():
            shutil.rmtree(assembly)

    published_plots = [
        str(publication_dir / path.name)
        for path in plot_files
    ]
    published_stress = (
        str(publication_dir / stress_source.name)
        if stress_source in selected
        else ""
    )
    return published_plots, published_stress


def resolve_structural_conditions(settings, *, rotation_speed=None, density=None,
                                  youngs_modulus=None, poisson_ratio=None):
    """解析实际载荷和材料模式，供计算与已发布结果复用共同使用。"""
    rpm = float(settings.compressor_rotation_speed_rpm if rotation_speed is None else rotation_speed)
    if not math.isfinite(rpm) or rpm <= 0:
        raise ValueError("rotation_speed must be a positive finite rpm value")
    return {
        "rotation_speed_rpm": rpm,
        "rotation_speed_rad_s": rpm * 2 * math.pi / 60,
        "material_mode": (
            "override" if any(value is not None for value in (density, youngs_modulus, poisson_ratio))
            else "template"
        ),
        "density_kg_m3": float(StructuralPaths.DEFAULT_DENSITY if density is None else density),
        "youngs_modulus_pa": float(StructuralPaths.DEFAULT_YOUNGS_MODULUS if youngs_modulus is None else youngs_modulus),
        "poisson_ratio": float(StructuralPaths.DEFAULT_POISSON_RATIO if poisson_ratio is None else poisson_ratio),
    }


def run_structural_strength_analysis(
    geomturbo_path: str,
    scheme_index: int,
    task_timestamp: str,
    task_id: str | None = None,
    version: int | None = None,
    rotation_speed: float | None = None,
    density: float | None = None,
    youngs_modulus: float | None = None,
    poisson_ratio: float | None = None,
) -> Dict[str, Any]:
    """Compose preparation, three solver actions and result collection for one case."""

    harden_console_streams()
    runtime = current_compressor_runtime()
    conditions = resolve_structural_conditions(runtime.settings, rotation_speed=rotation_speed,
        density=density, youngs_modulus=youngs_modulus, poisson_ratio=poisson_ratio)
    material_override_requested = conditions["material_mode"] == "override"
    use_versioned_paths = task_id is not None and version is not None
    version_str = f" v{version}" if use_versioned_paths else ""
    rotation_speed_rpm = conditions["rotation_speed_rpm"]
    rotation_speed = conditions["rotation_speed_rad_s"]
    print(f"  [转速换算] {rotation_speed_rpm:g} rpm → {rotation_speed:.2f} rad/s")
    density = conditions["density_kg_m3"]
    youngs_modulus = conditions["youngs_modulus_pa"]
    poisson_ratio = conditions["poisson_ratio"]

    result: Dict[str, Any] = {
        "status": "success",
        "output_dir": "",
        "message": "",
        "plt_files": [],
        "stress_result_file": "",
        "stress": {},
        "conditions": conditions,
        "task_id": task_id,
        "version": version,
    }
    if not os.path.exists(geomturbo_path):
        result.update(status="error", message=f"几何文件未找到: {geomturbo_path}")
        return result
    depend_dir = StructuralPaths.DEPEND_DIR
    if not os.path.exists(depend_dir):
        result.update(status="error", message=f"依赖文件目录不存在: {depend_dir}")
        return result

    managed_layout = _managed_structural_layout(scheme_index, version)
    if managed_layout is not None:
        run_context, scratch_dir, log_dir, input_manifest = managed_layout
        effective_task_id = task_id or run_context.design_task_id
        effective_version = version or run_context.design_version
        publication_dir = Path(
            VersionedPaths.get_versioned_structural_dir(
                effective_task_id,
                scheme_index,
                effective_version,
            )
        )
        solver_dir = scratch_dir
        use_versioned_paths = True
        version = effective_version
        task_id = effective_task_id
        version_str = f" v{effective_version}"
        result["task_id"] = effective_task_id
        result["version"] = effective_version
    else:
        run_context = None
        log_dir = None
        input_manifest = None
        publication_dir = Path(
            VersionedPaths.get_versioned_structural_dir(task_id, scheme_index, version)
            if use_versioned_paths
            else StructuralPaths.ensure_dirs(task_timestamp, scheme_index)
        )
        solver_dir = publication_dir

    print(f"\n{'=' * 60}")
    print(f"[强度分析] 开始对方案{scheme_index}{version_str}进行结构强度分析")
    print(f"{'=' * 60}")
    if managed_layout is not None:
        print(f"  求解工作目录: {solver_dir}")
        print(f"  发布候选目录: {publication_dir}")
    else:
        print(f"  输出目录: {solver_dir}")
    print(f"  几何文件: {geomturbo_path}")
    if use_versioned_paths:
        print(f"  task_id: {task_id}, 版本: v{version}")
    print(f"  转速: {rotation_speed:.2f} rad/s " f"({rotation_speed * 60 / (2 * math.pi):.0f} rpm)")
    print(f"  密度: {density} kg/m^3")
    print(f"  杨氏模量: {youngs_modulus} Pa")
    print(f"  泊松比: {poisson_ratio}")

    try:
        if managed_layout is not None:
            if solver_dir.exists():
                raise FileExistsError(f"structural scratch directory already exists: {solver_dir}")
            solver_dir.mkdir(parents=True, exist_ok=False)
            _write_structural_input_manifest(
                input_manifest,
                run_context=run_context,
                geometry_path=Path(geomturbo_path),
                rotation_speed=rotation_speed,
                density=density,
                youngs_modulus=youngs_modulus,
                poisson_ratio=poisson_ratio,
                material_mode=conditions["material_mode"],
            )

        print("\n[Step 1] 复制依赖文件...")
        copy_dependency_files(depend_dir, str(solver_dir))
        print("  ✓ 依赖文件已复制")

        print("\n[Step 2] 准备几何文件...")
        geometry_filename = f"scheme{scheme_index}_scaled.geomTurbo"
        copy_geometry_file(geomturbo_path, str(solver_dir), geometry_filename)
        print(f"  ✓ 几何文件: {geometry_filename}")

        print("\n[Step 3] 更新边界条件...")
        if update_rotation_boundary(str(solver_dir), rotation_speed):
            print(
                f"  ✓ 转速设置: {rotation_speed:.2f} rad/s "
                f"({rotation_speed * 60 / (2 * math.pi):.0f} rpm)"
            )
        else:
            print("  ⚠️ strBC.dat 不存在，跳过")

        print("\n[Step 4] 更新材料属性...")
        if material_override_requested and update_material_properties(
            str(solver_dir),
            density=density,
            youngs_modulus=youngs_modulus,
            poisson_ratio=poisson_ratio,
        ):
            print("  ✓ 已应用显式材料属性覆盖")
        elif not material_override_requested:
            print("  ✓ 保留离心压气机结构模板的温度相关材料数据")
        else:
            print("  ⚠️ strmat.dat 不存在，跳过")

        print("\n[Step 5] 配置几何文件名...")
        write_blade_name(str(solver_dir), geometry_filename)
        print("  ✓ Bladename.dat 已更新")

        print("\n[Step 6] 执行求解...")
        solver_env = _structural_subprocess_env(solver_dir)
        command_records: list[dict[str, Any]] = []
        for number, executable_name, label, log_stem in (
            ("6.1", "Blade_DTrans.exe", "Blade_DTrans", "01-Blade_DTrans"),
            ("6.2", "Blade_mesh.exe", "Blade_mesh", "02-Blade_mesh"),
            ("6.3", "Solve_3D20.exe", "Solve_3D20", "03-Solve_3D20"),
        ):
            print(f"  [{number}] 运行 {executable_name}...")
            if runtime.settings.structural_dry_run:
                dry_products = {
                    "Blade_DTrans.exe": ("data.dat", "PSdata.dat", "para.dat"),
                    "Blade_mesh.exe": (
                        "FEM_3D20.dat",
                        "Bnode.dat",
                        "Belem.dat",
                        "bdsurface.dat",
                    ),
                    "Solve_3D20.exe": (
                        "tecplot.plt",
                        "node8_xy_uxy_sxy.rst",
                        "应力计算结果.dat",
                    ),
                }[executable_name]
                for product in dry_products:
                    content = "ENGINE_AGENT_CENTRIFUGAL_STRUCTURAL_DRY_RUN\n"
                    if product == "应力计算结果.dat":
                        content += (
                            "1-Sx 2-Sy 3-Sz 4-Sxy 5-Syz 6-Sxz 7-Seq\n"
                            "1 10 -2\n2 11 -3\n3 12 -4\n4 13 -5\n"
                            "5 14 -6\n6 15 -7\n7 21 1\n"
                        )
                    (solver_dir / product).write_text(content, encoding="utf-8")
                command_records.append(
                    {
                        "name": executable_name,
                        "returncode": 0,
                        "duration_seconds": 0.0,
                        "timed_out": False,
                        "terminated": False,
                        "launch_error": "",
                        "status": "dry_run",
                    }
                )
                if log_dir is not None:
                    _write_command_manifest(
                        log_dir,
                        run_id=run_context.run_id,
                        commands=command_records,
                    )
                print(f"  ✓ {label} dry-run 完成")
                continue
            try:
                command = _run_structural_executable(
                    os.path.join(solver_dir, executable_name),
                    cwd=str(solver_dir),
                    env=solver_env,
                    log_dir=log_dir,
                    log_stem=log_stem,
                )
            except Exception as exc:
                command = getattr(exc, "command_result", None)
                if log_dir is not None and command is None:
                    log_dir.mkdir(parents=True, exist_ok=True)
                    (log_dir / f"{log_stem}.stdout.log").write_text(
                        "",
                        encoding="utf-8",
                        newline="\n",
                    )
                    (log_dir / f"{log_stem}.stderr.log").write_text(
                        str(exc),
                        encoding="utf-8",
                        newline="\n",
                    )
                command_records.append(_command_record(executable_name, command, exc))
                if log_dir is not None:
                    _write_command_manifest(
                        log_dir,
                        run_id=run_context.run_id,
                        commands=command_records,
                    )
                raise
            command_records.append(_command_record(executable_name, command))
            if log_dir is not None:
                _write_command_manifest(
                    log_dir,
                    run_id=run_context.run_id,
                    commands=command_records,
                )
            print(f"  ✓ {label} 完成")
            expected_products = {
                "Blade_DTrans.exe": ("data.dat", "PSdata.dat", "para.dat"),
                "Blade_mesh.exe": (
                    "FEM_3D20.dat",
                    "Bnode.dat",
                    "Belem.dat",
                    "bdsurface.dat",
                ),
                "Solve_3D20.exe": ("tecplot.plt", "应力计算结果.dat"),
            }[executable_name]
            missing_products = [
                name
                for name in expected_products
                if not _regular_result_file(solver_dir / name)
            ]
            if executable_name == "Solve_3D20.exe" and not any(
                _regular_result_file(path) for path in solver_dir.glob("*.rst")
            ):
                missing_products.append("*.rst")
            if missing_products:
                raise RuntimeError(
                    f"{label} 未生成必要结果: {', '.join(missing_products)}"
                )

        print("\n[Step 7] 收集结果文件...")
        if managed_layout is not None:
            plot_files, stress_result = _assemble_structural_results(
                solver_dir,
                publication_dir,
                run_context=run_context,
            )
        else:
            raw_plots, raw_stress = collect_structural_results(str(solver_dir))
            plot_files = [
                path for path in raw_plots if _regular_result_file(Path(path))
            ]
            if not plot_files:
                raise RuntimeError("结构求解未生成有效的 .plt 结果文件")
            stress_result = (
                raw_stress
                if raw_stress and _regular_result_file(Path(raw_stress))
                else ""
            )
        result["output_dir"] = str(publication_dir)
        result["plt_files"] = plot_files
        result["stress_result_file"] = stress_result
        if stress_result:
            result["stress"] = parse_structural_stress_result(Path(stress_result))
        print(f"  ✓ 找到 {len(plot_files)} 个 .plt 文件")
        if stress_result:
            print("  ✓ 应力计算结果文件已生成")
        result["message"] = f"方案{scheme_index}结构强度分析成功完成"
        print(f"\n{'=' * 60}")
        print(f"[强度分析] ✓ 方案{scheme_index}分析完成")
        print(f"{'=' * 60}")
    except subprocess.CalledProcessError as exc:
        result.update(status="error", message=f"求解器执行失败，退出代码: {exc.returncode}")
        print(f"\n[强度分析] ❌ 方案{scheme_index}分析失败: {result['message']}")
        if exc.stdout:
            print(f"  stdout: {exc.stdout[:500]}")
        if exc.stderr:
            print(f"  stderr: {exc.stderr[:500]}")
    except Exception as exc:
        result.update(status="error", message=f"分析过程异常: {exc}")
        print(f"\n[强度分析] ❌ 方案{scheme_index}分析失败: {result['message']}")
    return result


def run_single_structural_case(args: Tuple[Any, ...]) -> Dict[str, Any]:
    """Run one structural step from a batch-compatible argument tuple."""

    (
        geomturbo_path,
        scheme_index,
        task_timestamp,
        rotation_speed,
        density,
        youngs_modulus,
        poisson_ratio,
    ) = args
    return run_structural_strength_analysis(
        geomturbo_path=geomturbo_path,
        scheme_index=scheme_index,
        task_timestamp=task_timestamp,
        rotation_speed=rotation_speed,
        density=density,
        youngs_modulus=youngs_modulus,
        poisson_ratio=poisson_ratio,
    )


def run_structural_batch(
    scheme_indices: List[int],
    task_timestamp: str,
    rotation_speed: float | None = None,
    density: float | None = None,
    youngs_modulus: float | None = None,
    poisson_ratio: float | None = None,
    max_processes: int = 4,
) -> Dict[int, Dict[str, Any]]:
    """Run structural steps concurrently while preserving request context."""

    print(f"\n{'=' * 60}")
    print(f"[批量强度分析] 开始对 {len(scheme_indices)} 个方案进行分析")
    print(f"{'=' * 60}")
    effective_speed = rotation_speed or StructuralPaths.DEFAULT_ROTATION_SPEED_RPM
    print("  材料参数:")
    print(f"    转速: {effective_speed} rpm " f"({effective_speed * 2 * math.pi / 60:.2f} rad/s)")
    print(f"    密度: {density or StructuralPaths.DEFAULT_DENSITY} kg/m^3")
    print(f"    杨氏模量: " f"{youngs_modulus or StructuralPaths.DEFAULT_YOUNGS_MODULUS} Pa")
    print(f"    泊松比: {poisson_ratio or StructuralPaths.DEFAULT_POISSON_RATIO}")
    print(f"  最大并行进程数: {max_processes}")
    started = time.time()

    arguments = []
    for scheme_index in scheme_indices:
        geomturbo_path = StructuralPaths.find_geomturbo_file(scheme_index, task_timestamp)
        if geomturbo_path:
            arguments.append(
                (
                    geomturbo_path,
                    scheme_index,
                    task_timestamp,
                    rotation_speed,
                    density,
                    youngs_modulus,
                    poisson_ratio,
                )
            )
        else:
            print(f"  ⚠️ 方案{scheme_index} 未找到 geomTurbo 文件，跳过")
    if not arguments:
        print("  ❌ 没有有效的方案可分析")
        return {}

    results: Dict[int, Dict[str, Any]] = {}
    actual_workers = min(max_processes, len(arguments))
    if actual_workers == 1:
        for item in arguments:
            results[item[1]] = run_single_structural_case(item)
    else:
        with ThreadPoolExecutor(max_workers=actual_workers) as executor:
            futures = [
                executor.submit(copy_context().run, run_single_structural_case, item)
                for item in arguments
            ]
            for item, future in zip(arguments, futures):
                results[item[1]] = future.result()

    successful = sum(1 for value in results.values() if value["status"] == "success")
    print(f"\n{'=' * 60}\n[批量强度分析] 完成\n{'=' * 60}")
    print(f"  总方案数: {len(scheme_indices)}")
    print(f"  成功: {successful}")
    print(f"  失败: {len(results) - successful}")
    print(f"  总运行时间: {(time.time() - started) / 60:.2f} 分钟")
    return results


def run_structural_strength_solve(
    geomturbo_path: str,
    scheme_index: int,
    task_timestamp: str,
    task_id: str | None = None,
    version: int | None = None,
    rotation_speed: float | None = None,
    density: float | None = None,
    youngs_modulus: float | None = None,
    poisson_ratio: float | None = None,
    *,
    runtime: Any = None,
    context: Any = None,
) -> dict[str, Any]:
    """执行一个结构强度求解步骤，保持既有结果 payload。"""

    with step_scope(runtime, context):
        _report(30, f"开始结构强度分析（方案{scheme_index}）")
        result = run_structural_strength_analysis(
            geomturbo_path=geomturbo_path,
            scheme_index=scheme_index,
            task_timestamp=task_timestamp,
            task_id=task_id,
            version=version,
            rotation_speed=rotation_speed,
            density=density,
            youngs_modulus=youngs_modulus,
            poisson_ratio=poisson_ratio,
        )
        if result.get("status") == "success":
            _report(70, f"结构强度分析完成（方案{scheme_index}）")
        return result


def run_structural_visualization(
    structural_dir: str,
    scheme_index: int,
    task_id: str | None = None,
    version: int = 1,
    *,
    runtime: Any = None,
    context: Any = None,
) -> dict[str, Any]:
    """Register structural data and defer managed Viewer activation until commit."""

    with step_scope(runtime, context):
        execution = current_engineering_context(required=False)
        if execution is not None:
            execution.report(
                stage="visualization_start",
                progress=85,
                message=f"准备结构强度可视化（方案{scheme_index} v{version}）...",
                viz_type="structural",
            )
        if not os.path.isdir(structural_dir):
            message = f"结构强度可视化目录不存在: {structural_dir}"
            if execution is not None:
                execution.report(
                    stage="visualization_unavailable",
                    progress=99,
                    message=message,
                    viz_type="structural",
                    retryable=False,
                    error_code="presentation_source_missing",
                )
            return {
                "status": "success",
                "message": "结构计算已完成，但可视化数据不可用",
                "visualization_url": "",
                "artifact_id": "",
                "presentation": {
                    "status": "unavailable",
                    "retryable": False,
                    "message": message,
                },
                "warnings": [message],
            }

        port, base_url = _get_visualization_endpoint()
        managed = execution is not None and execution.execution.run_context is not None
        if managed:
            execution.report(
                stage="visualization_pending",
                progress=98,
                message="结构数据已准备，等待结果发布后绑定 Artifact 并激活 Viewer",
                presentation_path=os.path.abspath(structural_dir),
                viewer_base_url=base_url,
                viz_type="structural",
                viewer_port=port,
                task_id=task_id or "",
            )
            return {
                "status": "success",
                "message": "结构计算完成，Viewer 将在结果发布后激活",
                "visualization_url": "",
                "artifact_id": "",
                "presentation": {
                    "status": "pending",
                    "artifact_id": "",
                    "visualization_url": "",
                },
            }

        try:
            presentation = _record_visualization_result(
                viz_type="structural",
                folder_path=structural_dir,
                scheme_index=scheme_index,
                version=version,
                task_id=task_id or "",
            )
            artifact_id = presentation["artifact_id"]
            url = presentation["visualization_url"] or (
                f"{base_url}/?artifact_id="
                f"{urllib.parse.quote(artifact_id, safe='')}"
            )
        except Exception as exc:
            message = f"结构强度可视化数据登记失败: {exc}"
            if execution is not None:
                execution.report(
                    stage="visualization_unavailable",
                    progress=99,
                    message=message,
                    viz_type="structural",
                    retryable=False,
                    error_code="presentation_registration_failed",
                )
            return {
                "status": "success",
                "message": "结构计算已完成，但可视化登记失败",
                "visualization_url": "",
                "artifact_id": "",
                "presentation": {
                    "status": "unavailable",
                    "retryable": False,
                    "message": message,
                },
                "warnings": [message],
            }

        try:
            started = bool(
                current_compressor_runtime().viewer_launcher(
                    port=port,
                    artifact_id=artifact_id,
                )
            )
        except Exception as exc:
            started = False
            failure = f"结构强度 Viewer 启动异常: {exc}"
        else:
            failure = "结构强度 Viewer 暂不可用"
        event = {
            "stage": (
                "visualization_interactive" if started else "visualization_unavailable"
            ),
            "progress": 99,
            "message": "结构强度可视化服务已就绪" if started else failure,
            "artifact_id": artifact_id,
            "visualization_url": url if started else "",
            "viz_type": "structural",
            "viewer_status": "ready" if started else "unavailable",
            "retryable": not started,
        }
        if execution is not None:
            execution.report(**event)
            finalize = getattr(
                execution.execution.metadata.get("presentation_sink"),
                "finalize",
                None,
            )
            if callable(finalize):
                finalize(event)
        if started:
            return {
                "status": "success",
                "message": "结构计算和 Viewer 均已就绪",
                "visualization_url": url,
                "artifact_id": artifact_id,
                "presentation": {"status": "ready", "artifact_id": artifact_id},
            }
        return {
            "status": "success",
            "message": "结构计算已完成，Viewer 暂不可用",
            "visualization_url": "",
            "artifact_id": artifact_id,
            "presentation": {
                "status": "unavailable",
                "artifact_id": artifact_id,
                "retryable": True,
                "message": failure,
            },
            "warnings": [failure],
        }


__all__ = [
    "run_geometry_generation",
    "run_single_structural_case",
    "run_structural_batch",
    "run_structural_strength_analysis",
    "run_structural_strength_solve",
    "run_structural_visualization",
]
