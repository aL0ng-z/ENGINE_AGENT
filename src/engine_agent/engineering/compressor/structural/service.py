"""压气机结构强度工具应用服务。"""

from __future__ import annotations

from typing import Optional

from engine_agent.tooling.contracts import ExecutionCancelled


def structural_simulation_tool(
    csv_path: str,
    scheme_index: int = 1,
    target_task: str = "structural_visualization",
    task_id: str = None,
    version: int = None,
    rotation_speed: Optional[float] = None,
    density: Optional[float] = None,
    youngs_modulus: Optional[float] = None,
    poisson_ratio: Optional[float] = None,
    force_recalculate: bool = False,
) -> dict:
    """
    执行完整结构强度分析流程（从几何生成到强度可视化）

    **功能说明**：
    - 封装结构强度分析的完整流程
    - 自动检测文件状态，智能规划执行路径
    - 支持从任意阶段开始执行
    - 【版本化支持】：支持 task_id 和 version 参数，确保文件路径与版本管理一致

    **分析流程**：
    1. 几何生成 (geometry): 从CSV生成geomTurbo文件
    2. 结构强度求解 (structural_solve): 运行强度分析求解器
    3. 强度可视化 (structural_visualization): 交互式3D应力可视化

    **与CFD仿真的区别**：
    - CFD仿真: 流场分析，计算流动特性（压力、温度、马赫数等）
    - 结构强度分析: 应力分析，计算结构强度和变形（应力、位移等）

    参数说明：
    - csv_path (str): 设计生成的CSV文件路径
    - scheme_index (int): 方案索引（1-indexed，默认1）
    - target_task (str): 目标任务，可选值：
        * "geometry" - 仅几何生成
        * "structural_solve" - 到结构强度求解
        * "structural_visualization" - 完整流程（默认）
    - task_id (str): 设计任务ID，用于版本化路径管理（可选，自动推断）
    - version (int): 方案版本号，用于版本化路径管理（可选，默认为最新版本）
    - rotation_speed (float): 转速(rpm)，默认61000；写入求解器前转换为rad/s
    - density / youngs_modulus / poisson_ratio: 可选显式材料覆盖；未传时保留迁移模板

    返回值：
    包含执行状态、完成步骤、各步骤结果的字典
    """
    try:
        from .stage import (
            run_full_structural_analysis,
        )
        import datetime

        # 如果没有提供 task_id，尝试生成新的时间戳
        if task_id is None:
            task_timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        else:
            # 使用 task_id 作为时间戳标识
            task_timestamp = (
                task_id.replace("task_", "") if task_id.startswith("task_") else task_id
            )

        # 如果没有提供 version，默认使用 1
        if version is None:
            version = 1

        result = run_full_structural_analysis(
            csv_path=csv_path,
            scheme_index=scheme_index,
            target_task=target_task,
            task_timestamp=task_timestamp,
            task_id=task_id,
            version=version,
            rotation_speed=rotation_speed,
            density=density,
            youngs_modulus=youngs_modulus,
            poisson_ratio=poisson_ratio,
            force_recalculate=force_recalculate,
        )

        return result
    except ExecutionCancelled:
        raise
    except Exception as e:
        return {
            "status": "error",
            "completed_steps": [],
            "results": {},
            "message": f"结构强度分析执行失败: {str(e)}",
        }


def structural_status_check_tool(
    scheme_index: int = 1,
    task_id: str = None,
    version: int = None,
) -> dict:
    """
    检查已有结构强度分析文件状态；不代表环境预检，环境检查请用compressor_preflight_tool。

    **功能说明**：
    - 检测方案的各阶段文件是否存在
    - 判断可以从哪个阶段开始执行
    - 用于智能规划结构强度分析执行路径

    参数说明：
    - scheme_index (int): 方案索引（1-indexed，默认1）
    - task_id (str): 设计任务ID（可选，与 version 一起精确查询）
    - version (int): 设计版本号（可选）

    返回值：
    包含文件状态和可执行任务的字典
    """
    try:
        from engine_agent.engineering.compressor.geometry.status import (
            detect_scheme_structural_status,
            detect_versioned_scheme_status,
            latest_manifest_status,
        )

        status = latest_manifest_status(
            "structural",
            scheme_index,
            design_task_id=task_id,
            design_version=version,
        )
        if status is None:
            status = (
                detect_versioned_scheme_status(task_id, scheme_index, version)
                if task_id
                else detect_scheme_structural_status(scheme_index)
            )
        return {"status": "success", "scheme_index": scheme_index, "structural_status": status}
    except ExecutionCancelled:
        raise
    except Exception as e:
        return {"status": "error", "message": f"状态检查失败: {str(e)}"}


# 结构强度分析内部函数（供仿真智能体节点直接调用）
def run_structural_solve(
    geomturbo_path: str,
    scheme_index: int,
    task_timestamp: str,
    rotation_speed: float = None,
    density: float = None,
    youngs_modulus: float = None,
    poisson_ratio: float = None,
) -> dict:
    """
    执行结构强度求解（内部函数）
    """
    try:
        from .step import (
            run_structural_strength_solve,
        )

        return run_structural_strength_solve(
            geomturbo_path=geomturbo_path,
            scheme_index=scheme_index,
            task_timestamp=task_timestamp,
            rotation_speed=rotation_speed,
            density=density,
            youngs_modulus=youngs_modulus,
            poisson_ratio=poisson_ratio,
        )
    except ExecutionCancelled:
        raise
    except Exception as e:
        return {"status": "error", "message": f"结构强度求解失败: {str(e)}"}


def run_structural_visualization(structural_dir: str, scheme_index: int) -> dict:
    """
    执行结构强度可视化（内部函数）
    """
    try:
        from .step import (
            run_structural_visualization as _run_viz,
        )

        return _run_viz(structural_dir, scheme_index)
    except ExecutionCancelled:
        raise
    except Exception as e:
        return {"status": "error", "message": f"结构强度可视化失败: {str(e)}"}
