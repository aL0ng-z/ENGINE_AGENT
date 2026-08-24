"""可独立重跑的压气机几何步骤与完整几何生成链。"""

from __future__ import annotations

import datetime
import hashlib
import json
import math
import os
import re
import shutil
import tempfile
from contextlib import contextmanager, nullcontext
from functools import wraps
from typing import Any, Dict, List

import pandas as pd

from ..context import current_engineering_context
from ..paths import DesignVersionConflictError
from ..paths import current_versioned_paths as VersionedPaths
from .atomic import (
    GeometryExecutableError,
    _default_paths,
    _find_cfx_seed_file,
    copy_files_to_new_folder,
    format_and_save,
    generate_geomturbo,
    get_csv_scheme_count,
    read_and_process_dat_file,
    read_and_split_file,
    replace_none_with_space,
    run_exe_file_single,
    spline_interpolation,
)

_COPY_CHUNK_SIZE = 1024 * 1024


def _sha256_file(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(_COPY_CHUNK_SIZE):
            digest.update(chunk)
    return digest.hexdigest()


def _publish_immutable_bytes(content: bytes, destination: str) -> str:
    """Atomically create a file, accepting only byte-identical retries."""

    parent = os.path.dirname(destination)
    os.makedirs(parent, exist_ok=True)
    if os.path.exists(destination):
        if (
            os.path.isfile(destination)
            and _sha256_file(destination) == hashlib.sha256(content).hexdigest()
        ):
            return destination
        raise DesignVersionConflictError(f"immutable design artifact already exists: {destination}")

    fd, temporary = tempfile.mkstemp(prefix=".design-", suffix=".tmp", dir=parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.link(temporary, destination)
        except FileExistsError:
            if (
                not os.path.isfile(destination)
                or _sha256_file(destination) != hashlib.sha256(content).hexdigest()
            ):
                raise DesignVersionConflictError(
                    f"immutable design artifact already exists: {destination}"
                )
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)
    return destination


def publish_immutable_design_file(source: str, destination: str) -> str:
    """Publish one design file without overwriting a completed artifact."""

    if not os.path.isfile(source):
        raise FileNotFoundError(source)
    source_digest = _sha256_file(source)
    if os.path.exists(destination):
        if os.path.isfile(destination) and _sha256_file(destination) == source_digest:
            return destination
        raise DesignVersionConflictError(f"immutable design artifact already exists: {destination}")

    parent = os.path.dirname(destination)
    os.makedirs(parent, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".design-", suffix=".tmp", dir=parent)
    os.close(fd)
    try:
        shutil.copyfile(source, temporary)
        with open(temporary, "r+b") as handle:
            os.fsync(handle.fileno())
        try:
            os.link(temporary, destination)
        except FileExistsError:
            if not os.path.isfile(destination) or _sha256_file(destination) != source_digest:
                raise DesignVersionConflictError(
                    f"immutable design artifact already exists: {destination}"
                )
    finally:
        if os.path.exists(temporary):
            os.remove(temporary)
    return destination


def _canonical_json_bytes(value: Dict[str, Any]) -> bytes:
    return (
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n"
    ).encode("utf-8")


def _publish_design_identity(task_id: str) -> None:
    payload = {
        "schema_version": 1,
        "design_storage_id": VersionedPaths.get_design_storage_id(task_id),
        "design_task_id": task_id,
    }
    _publish_immutable_bytes(
        _canonical_json_bytes(payload),
        VersionedPaths.get_design_task_manifest_path(task_id),
    )


def _publish_design_version_manifest(task_id: str, scheme_idx: int, version: int) -> str:
    identity = VersionedPaths.describe_design_version(task_id, scheme_idx, version)
    version_dir = VersionedPaths.get_design_version_dir(task_id, scheme_idx, version)
    artifacts = []
    for name in sorted(os.listdir(version_dir)):
        path = os.path.join(version_dir, name)
        if not os.path.isfile(path) or name == "manifest.json":
            continue
        artifacts.append(
            {
                "name": name,
                "size_bytes": os.path.getsize(path),
                "sha256": _sha256_file(path),
            }
        )
    payload = {
        "schema_version": 1,
        **identity,
        "status": "succeeded",
        "artifacts": artifacts,
    }
    return _publish_immutable_bytes(
        _canonical_json_bytes(payload),
        VersionedPaths.get_design_version_manifest_path(task_id, scheme_idx, version),
    )


@contextmanager
def _scope(runtime=None, context=None):
    if runtime is None and context is None:
        scope = nullcontext(current_engineering_context(required=False))
    elif runtime is None or context is None:
        raise ValueError("runtime 与 context 必须同时提供")
    else:
        scope = runtime.bind(context)
    with scope as execution:
        if execution is not None:
            execution.check_cancelled()
        yield execution
        if execution is not None:
            execution.check_cancelled()


def _scoped(function):
    """让步骤既可复用当前上下文，也可显式绑定一次请求上下文。"""

    @wraps(function)
    def wrapped(*args, runtime=None, context=None, **kwargs):
        with _scope(runtime, context):
            return function(*args, **kwargs)

    return wrapped


def run_exe_sequentially(folder, folder_names):
    """顺序运行所有exe，分别返回核心错误和可忽略的 PRT 警告。"""
    errors = []
    warnings = []
    for fn in folder_names:
        print(f"[几何生成] 处理: {fn}")
        try:
            _, _, warning = run_exe_file_single(folder, fn)
        except GeometryExecutableError as exc:
            errors.append(f"{fn}: {exc}")
            continue
        if warning:
            warnings.append(f"{fn}: {warning}")
    if errors:
        error_file = os.path.join(folder, "shape_errors.txt")
        with open(error_file, "a", encoding="utf-8") as f:
            for item in errors:
                f.write(f"{item}\n")
        print(f"[错误] {len(errors)} 个方案未生成核心DAT，详见 {error_file}")
    if warnings:
        warning_file = os.path.join(folder, "shape_warnings.txt")
        with open(warning_file, "a", encoding="utf-8") as f:
            for item in warnings:
                f.write(f"{item}\n")
        print(f"[警告] {len(warnings)} 个方案未生成PRT或EXE非零退出，详见 {warning_file}")
    return errors, warnings


# ---------------- 生成 geomTurbo ----------------


@_scoped
def generate_geometry_for_schemes(
    csv_path: str,
    scheme_indices: List[int],
    task_timestamp: str = None,
    task_id: str = None,
    version: int = None,
) -> Dict[str, any]:
    """
    为指定的方案生成几何DAT文件

    这是可视化智能体调用的主要接口函数
    支持版本化路径管理（task_id + version）

    Args:
        csv_path: CSV文件路径
        scheme_indices: 方案索引列表（1-indexed），如 [1, 3, 5] 表示第1、3、5个方案
        task_timestamp: 任务时间戳（可选，用于命名输出文件）
        task_id: 设计任务ID（版本化路径管理）
        version: 方案版本号（版本化路径管理）

    Returns:
        {
            "status": "success" | "error",
            "dat_files": {
                1: "/path/to/scheme1.dat",
                3: "/path/to/scheme3.dat",
                ...
            },
            "message": "描述信息",
            "errors": ["错误列表"]
        }
    """
    # 版本化路径支持
    use_versioned_paths = task_id is not None and version is not None
    version_str = f" v{version}" if use_versioned_paths else ""

    print(f"\n{'='*60}")
    print(f"[几何生成] 开始生成DAT文件{version_str}")
    print(f"{'='*60}")
    print(f"  • CSV文件: {os.path.basename(csv_path)}")
    print(f"  • 目标方案: {scheme_indices}")
    if use_versioned_paths:
        print(f"  • task_id: {task_id}, 版本: v{version}")

    result = {
        "status": "success",
        "dat_files": {},
        "geomturbo_files": {},  # 新增：geomTurbo文件路径
        "message": "",
        "errors": [],
        "warnings": [],
        "task_id": task_id,
        "version": version,
    }

    # 验证CSV文件存在
    if not os.path.exists(csv_path):
        result["status"] = "error"
        result["message"] = f"CSV文件不存在: {csv_path}"
        return result

    # 获取方案总数
    total_schemes = get_csv_scheme_count(csv_path)
    if total_schemes == 0:
        result["status"] = "error"
        result["message"] = "CSV文件为空或格式错误"
        return result

    # 版本化路径模式：每个CSV只包含单个方案的数据
    # 此时 scheme_indices 中的索引是原始方案编号，但CSV中只有1行数据
    if use_versioned_paths:
        # 版本化模式：不检查索引范围，直接使用传入的方案索引
        # 但实际读取CSV时使用索引1（因为每个CSV只有一行）
        valid_indices = scheme_indices  # 保留原始方案编号用于文件命名
        print(f"  [版本化模式] 使用方案索引: {valid_indices}，CSV数据行数: {total_schemes}")
    else:
        # 传统模式：验证方案索引有效性
        valid_indices = [i for i in scheme_indices if 1 <= i <= total_schemes]
        if not valid_indices:
            result["status"] = "error"
            result["message"] = f"无效的方案索引，可用范围: 1-{total_schemes}"
            return result

    # 生成时间戳
    if task_timestamp is None:
        task_timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")

    # 准备路径
    paths = _default_paths()
    dependent_folder = paths["dependent_dir"]
    output_folder = os.path.join(paths["output_dir"], f"task_{task_timestamp}")
    dat_folder = paths["dat_dir"]
    geomturbo_folder = paths["geomturbo_dir"]  # 新增：geomTurbo输出目录

    os.makedirs(output_folder, exist_ok=True)
    os.makedirs(dat_folder, exist_ok=True)
    os.makedirs(geomturbo_folder, exist_ok=True)

    # Geometry executables and their input templates share the configured
    # machine-local geometry asset directory.
    file_names = ["Aerofoil_Con20190510.exe", "Rotor-BH13.TXT"]
    source_files = {
        "Aerofoil_Con20190510.exe": os.path.join(dependent_folder, "Aerofoil_Con20190510.exe"),
        "Rotor-BH13.TXT": os.path.join(dependent_folder, "Rotor-BH13.TXT"),
    }

    # 检查依赖文件
    for fn in file_names:
        if not os.path.exists(source_files[fn]):
            result["status"] = "error"
            result["message"] = f"缺少依赖文件: {fn}"
            return result

    # Step 1 & 2: 并行准备工作环境和处理数据
    from concurrent.futures import ThreadPoolExecutor, as_completed
    import threading

    # 预先读取CSV（避免多线程同时读取）
    df_full = pd.read_csv(csv_path, sep="\t", header=0)

    def prepare_and_process_scheme(idx):
        """单个方案的准备和数据处理（线程安全）"""
        thread_name = threading.current_thread().name
        folder_i = os.path.join(output_folder, f"folder_{idx}")

        try:
            # Step 1: 复制依赖文件
            copy_files_to_new_folder(
                dependent_folder,
                folder_i,
                file_names,
                idx,
                source_files=source_files,
            )

            # Step 2: 创建临时CSV并处理数据
            # 版本化模式：每个CSV只有一行数据，始终使用索引0
            # 非版本化模式：CSV包含所有方案，使用idx-1作为索引
            if use_versioned_paths:
                df_single = df_full.iloc[[0]]  # 版本化CSV只有一行
            else:
                df_single = df_full.iloc[[idx - 1]]  # 0-indexed
            temp_csv = os.path.join(output_folder, f"temp_scheme_{idx}.csv")
            df_single.to_csv(temp_csv, sep="\t", index=False)

            # 处理数据
            df = read_and_process_dat_file(folder_i, idx, temp_csv, start_index=idx)
            output_file_path = os.path.join(folder_i, "processed_data.txt")
            format_and_save(df, output_file_path)

            split_lines = [26, 29]
            dataframes = read_and_split_file(output_file_path, split_lines.copy())
            x_col = 1
            y_cols = list(range(2, 28))
            x_new_values = [0.1, 0.3, 0.7, 0.9]
            df_interp = spline_interpolation(dataframes[1], x_col, y_cols, x_new_values)
            dataframes[0].iloc[22, 0] = df_interp.shape[0]
            new_data = pd.concat([dataframes[0], df_interp, dataframes[2]], axis=0)
            format_and_save(new_data, output_file_path)
            replace_none_with_space(output_file_path, output_file_path)

            print(f"  ✅ 方案{idx} 数据处理完成 (线程: {thread_name})")
            return idx, None

        except Exception as e:
            print(f"  ❌ 方案{idx} 处理失败: {e} (线程: {thread_name})")
            return idx, str(e)

    num_schemes = len(valid_indices)
    if num_schemes == 1:
        # 单方案，顺序执行
        print(f"\n[Step 1-2] 准备工作环境和处理数据...")
        idx, error = prepare_and_process_scheme(valid_indices[0])
        if error:
            result["errors"].append(f"方案{idx}处理失败: {error}")
    else:
        # 多方案，并行执行（最多4个线程）
        max_workers = min(4, num_schemes)
        print(f"\n[Step 1-2] 并行准备和处理: {num_schemes}个方案，{max_workers}个线程")

        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            futures = {
                executor.submit(prepare_and_process_scheme, idx): idx for idx in valid_indices
            }

            for future in as_completed(futures):
                idx, error = future.result()
                if error:
                    result["errors"].append(f"方案{idx}处理失败: {error}")

    # Step 3: 运行exe生成几何
    print(f"\n[Step 3] 生成叶片几何...")
    folder_names = [f"folder_{idx}" for idx in valid_indices]
    exe_errors, exe_warnings = run_exe_sequentially(output_folder, folder_names)
    for item in exe_errors:
        result["errors"].append(f"几何EXE执行失败: {item}")
    for item in exe_warnings:
        result["warnings"].append(f"几何EXE警告: {item}")

    # Step 3.5: 使用与1.5.trb配套的7截面几何生成 geomTurbo 文件。
    template_path = _find_cfx_seed_file("1.5.geomTurbo")
    geomturbo_files = {}
    if os.path.exists(template_path):
        print(f"\n[Step 3.5] 生成 geomTurbo 文件...")
        for idx in valid_indices:
            try:
                geomturbo_file = generate_geomturbo(idx, template_path, output_folder)
                geomturbo_files[idx] = geomturbo_file
                print(f"  ✅ 方案{idx} geomTurbo: {os.path.basename(geomturbo_file)}")
            except Exception as e:
                print(f"  ⚠️ 方案{idx} geomTurbo生成失败: {e}")
                result["errors"].append(f"方案{idx} geomTurbo生成失败: {e}")
    else:
        print(f"\n[Step 3.5] ⚠️ 未找到geomTurbo模板文件，跳过此步骤")

    # Step 4: 复制DAT文件到dat_files目录，并使用规范命名
    print(f"\n[Step 4] 整理输出文件...")
    for idx in valid_indices:
        folder_i = os.path.join(output_folder, f"folder_{idx}")
        # 查找生成的DAT文件（BladeIn.dat 或 类似名称）
        dat_source = None
        for fn in os.listdir(folder_i):
            if fn.endswith("_BladeIn.dat") or fn.endswith("BladeIn.dat"):
                dat_source = os.path.join(folder_i, fn)
                break

        if dat_source and os.path.exists(dat_source):
            # 版本化命名支持
            if use_versioned_paths:
                # 使用版本化路径
                dat_dest_dir = VersionedPaths.get_versioned_dat_dir(task_id, idx, version)
                dat_dest_name = f"scheme{idx}_v{version}.dat"
                dat_dest = os.path.join(dat_dest_dir, dat_dest_name)
            else:
                # 兼容旧版命名：{timestamp}_scheme{idx}.dat
                dat_dest_name = f"{task_timestamp}_scheme{idx}.dat"
                dat_dest = os.path.join(dat_folder, dat_dest_name)

            if use_versioned_paths:
                publish_immutable_design_file(dat_source, dat_dest)
            else:
                shutil.copy2(dat_source, dat_dest)
            result["dat_files"][idx] = dat_dest
            print(f"  ✅ 方案{idx} DAT文件: {dat_dest_name}")
        else:
            result["errors"].append(f"方案{idx}未生成DAT文件")
            print(f"  ⚠️ 方案{idx} 未找到DAT文件")

        # 复制 geomTurbo 文件到独立目录（如果存在）
        if idx in geomturbo_files and os.path.exists(geomturbo_files[idx]):
            if use_versioned_paths:
                # 使用版本化路径
                geomturbo_dest = VersionedPaths.get_versioned_geomturbo_path(task_id, idx, version)
                geomturbo_dest_name = os.path.basename(geomturbo_dest)
            else:
                # 兼容旧版命名
                geomturbo_dest_name = f"{task_timestamp}_scheme{idx}.geomTurbo"
                geomturbo_dest = os.path.join(geomturbo_folder, geomturbo_dest_name)

            os.makedirs(os.path.dirname(geomturbo_dest), exist_ok=True)
            if use_versioned_paths:
                publish_immutable_design_file(geomturbo_files[idx], geomturbo_dest)
            else:
                shutil.copy2(geomturbo_files[idx], geomturbo_dest)
            result["geomturbo_files"][idx] = geomturbo_dest
            print(f"  ✅ 方案{idx} geomTurbo: {geomturbo_dest_name}")

            # ==================== 同时复制缩放版本（供结构强度分析使用）====================
            scaled_source = geomturbo_files[idx].replace(".geomTurbo", "_scaled.geomTurbo")
            if not os.path.exists(scaled_source):
                # 尝试在同目录下查找 {index}_scaled.geomTurbo
                scaled_dir = os.path.dirname(geomturbo_files[idx])
                folder_name = os.path.basename(scaled_dir)  # folder_{idx}
                scaled_source = os.path.join(scaled_dir, f"{idx}_scaled.geomTurbo")

            if os.path.exists(scaled_source):
                scaled_dest = geomturbo_dest.replace(".geomTurbo", "_scaled.geomTurbo")
                if use_versioned_paths:
                    publish_immutable_design_file(scaled_source, scaled_dest)
                else:
                    shutil.copy2(scaled_source, scaled_dest)
                print(f"  ✅ 方案{idx} geomTurbo (scaled): {os.path.basename(scaled_dest)}")
            else:
                print(f"  ⚠️ 方案{idx} 缩放版本不存在: {scaled_source}")

    # 汇总结果
    geomturbo_count = len(result["geomturbo_files"])
    if result["dat_files"]:
        result["message"] = f"成功生成 {len(result['dat_files'])} 个DAT文件"
        if geomturbo_count > 0:
            result["message"] += f"，{geomturbo_count} 个geomTurbo文件"
    else:
        result["status"] = "error"
        result["message"] = "未能生成任何DAT文件"

    print(f"\n{'='*60}")
    print(f"[几何生成] 完成 - {result['message']}")
    print(f"{'='*60}\n")

    if use_versioned_paths and result.get("status") == "success":
        _publish_design_identity(task_id)
        for idx in valid_indices:
            canonical_csv = VersionedPaths.get_versioned_csv_path(task_id, idx, version)
            publish_immutable_design_file(csv_path, canonical_csv)
            _publish_design_version_manifest(task_id, idx, version)
        result["design_storage_id"] = VersionedPaths.get_design_storage_id(task_id)

    return result


@_scoped
def generate_geometry_from_params(
    params_21d: List[float], scheme_name: str = "custom"
) -> Dict[str, any]:
    """
    从21维参数直接生成几何DAT文件（用于用户手动输入参数的场景）

    Args:
        params_21d: 21维叶片参数列表
        scheme_name: 方案名称（用于文件命名）

    Returns:
        {
            "status": "success" | "error",
            "dat_file": "/path/to/file.dat",
            "message": "描述信息"
        }
    """
    print(f"\n[几何生成] 从21维参数生成DAT文件...")

    result = {
        "status": "success",
        "dat_file": None,
        "message": "",
        "errors": [],
        "warnings": [],
    }

    # 验证参数
    if len(params_21d) != 21:
        result["status"] = "error"
        result["message"] = f"参数数量错误，需要21个，实际{len(params_21d)}个"
        return result

    # 生成时间戳
    timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")

    # 创建临时CSV文件
    csv_dir = _default_paths()["csv_dir"]
    os.makedirs(csv_dir, exist_ok=True)
    temp_csv = os.path.join(csv_dir, f"custom_{timestamp}_{scheme_name}.csv")

    # 写入CSV
    header = "Index\t" + "\t".join(
        [
            "Angle_in1",
            "Angle_out1",
            "Chord1",
            "THmax/CH1",
            "THmaxP1",
            "SWA1",
            "BOWA1",
            "Angle_in2",
            "Angle_out2",
            "Chord2",
            "THmax/CH2",
            "THmaxP2",
            "SWA2",
            "BOWA2",
            "Angle_in3",
            "Angle_out3",
            "Chord3",
            "THmax/CH3",
            "THmaxP3",
            "SWA3",
            "BOWA3",
        ]
    )

    with open(temp_csv, "w") as f:
        f.write(header + "\n")
        f.write("1\t" + "\t".join([f"{p:.6f}" for p in params_21d]) + "\n")

    # 调用几何生成
    gen_result = generate_geometry_for_schemes(temp_csv, [1], timestamp)
    result["errors"] = list(gen_result.get("errors", []))
    result["warnings"] = list(gen_result.get("warnings", []))

    if gen_result["status"] == "success" and 1 in gen_result["dat_files"]:
        result["dat_file"] = gen_result["dat_files"][1]
        result["message"] = "成功从21维参数生成DAT文件"
    else:
        result["status"] = "error"
        result["message"] = gen_result.get("message", "生成失败")

    return result


# ================== CFD仿真文件状态检测（供仿真智能体调用）==================


@_scoped
def _legacy_save_versioned_scheme_csv(
    task_id: str, scheme_idx: int, version: int, params_21d: List[float]
) -> str:
    """
    保存方案的版本化CSV文件（单行）

    当用户修改方案参数后，调用此函数保存修改后的参数

    Args:
        task_id: 设计任务ID（如 "task_20260107_103000"）
        scheme_idx: 方案索引（1-indexed）
        version: 版本号
        params_21d: 21维叶片参数

    Returns:
        CSV文件路径
    """
    if len(params_21d) != 21:
        raise ValueError(f"params_21d 必须包含21个参数，实际为 {len(params_21d)}")
    try:
        normalized_params = [float(value) for value in params_21d]
    except (TypeError, ValueError) as exc:
        raise ValueError("params_21d 必须全部为数值") from exc
    if not all(math.isfinite(value) for value in normalized_params):
        raise ValueError("params_21d 不能包含 NaN 或无穷值")

    # 获取版本化CSV路径
    csv_path = VersionedPaths.get_versioned_csv_path(task_id, scheme_idx, version)

    # 创建CSV内容
    header = "Index\t" + "\t".join(
        [
            "Angle_in1",
            "Angle_out1",
            "Chord1",
            "THmax/CH1",
            "THmaxP1",
            "SWA1",
            "BOWA1",
            "Angle_in2",
            "Angle_out2",
            "Chord2",
            "THmax/CH2",
            "THmaxP2",
            "SWA2",
            "BOWA2",
            "Angle_in3",
            "Angle_out3",
            "Chord3",
            "THmax/CH3",
            "THmaxP3",
            "SWA3",
            "BOWA3",
        ]
    )

    os.makedirs(os.path.dirname(csv_path), exist_ok=True)

    fd, temp_path = tempfile.mkstemp(
        prefix=".scheme-", suffix=".tmp", dir=os.path.dirname(csv_path)
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(header + "\n")
            f.write("1\t" + "\t".join([f"{p:.6f}" for p in normalized_params]) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(temp_path, csv_path)
    finally:
        if os.path.exists(temp_path):
            os.remove(temp_path)

    print(f"[几何生成] 保存版本化CSV: {os.path.basename(csv_path)}")

    return csv_path


@_scoped
def save_versioned_scheme_csv(
    task_id: str, scheme_idx: int, version: int, params_21d: List[float]
) -> str:
    """Publish one immutable design-parameter CSV."""

    if len(params_21d) != 21:
        raise ValueError(f"params_21d must contain exactly 21 values, got {len(params_21d)}")
    try:
        normalized_params = [float(value) for value in params_21d]
    except (TypeError, ValueError) as exc:
        raise ValueError("params_21d must contain numeric values") from exc
    if not all(math.isfinite(value) for value in normalized_params):
        raise ValueError("params_21d cannot contain NaN or infinity")

    labels = [
        "Angle_in1",
        "Angle_out1",
        "Chord1",
        "THmax/CH1",
        "THmaxP1",
        "SWA1",
        "BOWA1",
        "Angle_in2",
        "Angle_out2",
        "Chord2",
        "THmax/CH2",
        "THmaxP2",
        "SWA2",
        "BOWA2",
        "Angle_in3",
        "Angle_out3",
        "Chord3",
        "THmax/CH3",
        "THmaxP3",
        "SWA3",
        "BOWA3",
    ]
    content = (
        "Index\t"
        + "\t".join(labels)
        + "\n1\t"
        + "\t".join(f"{value:.6f}" for value in normalized_params)
        + "\n"
    ).encode("utf-8")
    csv_path = VersionedPaths.get_versioned_csv_path(task_id, scheme_idx, version)
    _publish_design_identity(task_id)
    _publish_immutable_bytes(content, csv_path)
    print(f"[geometry] published immutable design CSV: {csv_path}")
    return csv_path


@_scoped
def generate_versioned_geometry(
    task_id: str,
    scheme_idx: int,
    version: int,
    csv_path: str = None,
    params_21d: List[float] = None,
) -> Dict[str, Any]:
    """
    生成版本化的几何文件

    支持两种输入方式：
    1. 提供csv_path：从CSV读取参数生成
    2. 提供params_21d：直接使用参数生成

    Args:
        task_id: 设计任务ID
        scheme_idx: 方案索引（1-indexed）
        version: 版本号
        csv_path: CSV文件路径（可选）
        params_21d: 21维参数列表（可选）

    Returns:
        {
            "status": "success" | "error",
            "geomturbo_path": str,
            "dat_path": str,
            "csv_path": str,
            "message": str
        }
    """
    print(f"\n{'='*60}")
    print(f"[版本化几何生成] task_id={task_id}, scheme{scheme_idx}_v{version}")
    print(f"{'='*60}")

    result = {
        "status": "success",
        "geomturbo_path": None,
        "dat_path": None,
        "csv_path": None,
        "message": "",
    }

    try:
        # 如果提供了params_21d，先保存CSV
        if params_21d is not None:
            if len(params_21d) != 21:
                result["status"] = "error"
                result["message"] = f"参数数量错误，需要21个，实际{len(params_21d)}个"
                return result

            csv_path = save_versioned_scheme_csv(task_id, scheme_idx, version, params_21d)

        # 验证CSV路径
        if not csv_path or not os.path.exists(csv_path):
            result["status"] = "error"
            result["message"] = f"CSV文件不存在: {csv_path}"
            return result

        result["csv_path"] = csv_path

        # 获取版本化输出路径
        canonical_csv = VersionedPaths.get_versioned_csv_path(task_id, scheme_idx, version)
        _publish_design_identity(task_id)
        publish_immutable_design_file(csv_path, canonical_csv)
        csv_path = canonical_csv
        result["csv_path"] = canonical_csv
        geomturbo_path = VersionedPaths.get_versioned_geomturbo_path(task_id, scheme_idx, version)
        dat_dir = VersionedPaths.get_versioned_dat_dir(task_id, scheme_idx, version)

        # 使用现有的几何生成逻辑，但输出到版本化目录
        # 创建临时时间戳用于中间文件
        temp_timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")

        # 调用标准几何生成
        gen_result = generate_geometry_for_schemes(csv_path, [1], temp_timestamp)

        if gen_result["status"] == "success":
            # 将生成的文件移动到版本化目录

            # 移动geomTurbo文件
            if 1 in gen_result.get("geomturbo_files", {}):
                src_geomturbo = gen_result["geomturbo_files"][1]
                if os.path.exists(src_geomturbo):
                    os.makedirs(os.path.dirname(geomturbo_path), exist_ok=True)
                    publish_immutable_design_file(src_geomturbo, geomturbo_path)
                    result["geomturbo_path"] = geomturbo_path
                    print(f"  ✅ geomTurbo: {os.path.basename(geomturbo_path)}")

            # 移动DAT文件
            if 1 in gen_result.get("dat_files", {}):
                src_dat = gen_result["dat_files"][1]
                if os.path.exists(src_dat):
                    os.makedirs(dat_dir, exist_ok=True)
                    dat_dest = os.path.join(dat_dir, f"scheme{scheme_idx}_v{version}_BladeIn.dat")
                    publish_immutable_design_file(src_dat, dat_dest)
                    result["dat_path"] = dat_dest
                    print(f"  ✅ DAT: {os.path.basename(dat_dest)}")

            result["message"] = f"版本化几何生成成功: scheme{scheme_idx}_v{version}"
        else:
            result["status"] = "error"
            result["message"] = gen_result.get("message", "几何生成失败")

        if result.get("status") == "success":
            manifest_path = _publish_design_version_manifest(task_id, scheme_idx, version)
            result.update(VersionedPaths.describe_design_version(task_id, scheme_idx, version))
            result["design_manifest_path"] = manifest_path

    except Exception as e:
        import traceback

        traceback.print_exc()
        result["status"] = "error"
        result["message"] = f"版本化几何生成异常: {str(e)}"

    print(f"[版本化几何生成] 完成 - {result['status']}")
    return result


@_scoped
def preprocess_geometry(design_csv_path: str, output_folder: str = "") -> dict:
    """Run the filesystem-backed geometry preprocessing workflow.

    The LangChain wrapper deliberately delegates here so path inspection,
    timestamp recovery, and generated-file adaptation remain in the
    infrastructure layer.
    """

    if not os.path.isfile(design_csv_path):
        return {
            "status": "failed",
            "error": f"设计 CSV 不存在: {design_csv_path}",
        }

    scheme_count = get_csv_scheme_count(design_csv_path)
    if scheme_count < 1:
        return {"status": "failed", "error": "设计 CSV 为空或无法解析"}

    task_timestamp = None
    folder_name = os.path.basename(os.path.normpath(output_folder)) if output_folder else ""
    match = re.fullmatch(r"task_(\d{8}_\d{6})", folder_name)
    if match:
        task_timestamp = match.group(1)

    result = generate_geometry_for_schemes(
        csv_path=design_csv_path,
        scheme_indices=list(range(1, scheme_count + 1)),
        task_timestamp=task_timestamp,
    )
    result["output_files"] = list(result.get("dat_files", {}).values())
    return result


# ---------------- 运行示例 ----------------

__all__ = [
    "generate_geometry_for_schemes",
    "generate_geometry_from_params",
    "generate_versioned_geometry",
    "preprocess_geometry",
    "save_versioned_scheme_csv",
]
