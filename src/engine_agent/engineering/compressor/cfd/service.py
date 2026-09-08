"""压气机 CFD 工具应用服务。"""

from __future__ import annotations

from typing import List
from engine_agent.core.provenance import source_metadata

from engine_agent.engineering.performance_projection import (
    project_performance_to_target,
)
from engine_agent.tooling.contracts import ExecutionCancelled

from ..context import current_compressor_runtime, current_engineering_context


def cfd_simulation_tool(
    csv_path: str,
    scheme_index: int = 1,
    target_task: str = "cfd_visualization",
    task_id: str = None,
    version: int = None,
    outlet_pressure: float = 1.8010919,
    partition: int | None = None,
    max_iterations: int | None = None,
    enable_web_monitor: bool = True,
    force_recalculate: bool = False,
    web_port: int = 5001,
    target_mass_flow: float | None = None,
    target_pressure_ratio: float | None = None,
    target_efficiency: float | None = None,
    performance_projection_seed: str | None = None,
) -> dict:
    """
    执行完整CFD仿真流程（从几何生成到流场可视化）

    **功能说明**：
    - 封装 Tools/cfd_tools.py 中的完整仿真流程
    - 自动检测文件状态，智能规划执行路径
    - 支持从任意阶段开始执行
    - 【版本化支持】：支持 task_id 和 version 参数，确保文件路径与版本管理一致
    - 【并行支持】：支持 web_port 参数，多方案并行时使用不同端口避免冲突

    **仿真流程**：
    1. 几何生成 (geometry): 从CSV生成geomTurbo文件
    2. 网格前处理 (mesh_pre): NUMECA网格生成 + CFX-Pre
    3. CFD求解 (solve): CFX求解器，支持实时监控和暂停
    4. 后处理 (post): 导出流场数据和性能指标
    5. 仿真可视化 (cfd_visualization): 交互式3D流场可视化

    **与快速可视化的区别**：
    - 快速可视化 (blade_visualization_tool): 使用DAT文件的叶片几何可视化
    - 仿真可视化 (cfd_simulation_tool): 完整CFD仿真后的流场可视化

    参数说明：
    - csv_path (str): 设计生成的CSV文件路径
    - scheme_index (int): 方案索引（1-indexed，默认1）
    - target_task (str): 目标任务，可选值：
        * "geometry" - 仅几何生成
        * "mesh_pre" - 到网格前处理
        * "solve" - 到CFD求解
        * "post" - 到后处理
        * "cfd_visualization" - 完整流程（默认）
    - task_id (str): 设计任务ID，用于版本化路径管理（可选，自动推断）
    - version (int): 方案版本号，用于版本化路径管理（可选，默认为最新版本）
    - outlet_pressure (float): 出口绝对压力(atm)，默认1.8010919
    - partition (int): 本次求解并行核数；未提供时使用项目配置
    - max_iterations (int): 本次求解最大迭代轮数；未提供时使用项目配置
    - enable_web_monitor (bool): 是否启用求解Web监控，默认True
    - web_port (int): Web监控端口，默认5001。并行仿真时每个方案使用不同端口
    - target_mass_flow / target_pressure_ratio / target_efficiency: 当前设计目标；
      演示性能投影开启时用于生成目标误差 3% 内的 Post 返回值
    - performance_projection_seed: 演示性能扰动种子；相同种子返回相同结果

    返回值：
    包含执行状态、完成步骤、各步骤结果的字典
    """
    try:
        from .stage import run_full_simulation
        import datetime

        # 如果没有提供 task_id，尝试从 csv_path 推断或生成新的时间戳
        if task_id is None:
            task_timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        else:
            # 使用 task_id 作为时间戳标识（task_id 格式为 "task_YYYYMMDD_HHMMSS"）
            task_timestamp = (
                task_id.replace("task_", "") if task_id.startswith("task_") else task_id
            )

        # 如果没有提供 version，默认使用 1
        if version is None:
            version = 1

        settings = current_compressor_runtime().settings
        resolved_partition = settings.cfx_solve_partitions if partition is None else partition
        resolved_max_iterations = (
            settings.cfx_max_iterations if max_iterations is None else max_iterations
        )
        if (
            isinstance(resolved_partition, bool)
            or not isinstance(resolved_partition, int)
            or not 1 <= resolved_partition <= 256
        ):
            raise ValueError("partition must be an integer from 1 to 256")
        if (
            isinstance(resolved_max_iterations, bool)
            or not isinstance(resolved_max_iterations, int)
            or not 1 <= resolved_max_iterations <= 1_000_000
        ):
            raise ValueError("max_iterations must be an integer from 1 to 1000000")

        result = run_full_simulation(
            csv_path=csv_path,
            scheme_index=scheme_index,
            target_task=target_task,
            task_timestamp=task_timestamp,
            task_id=task_id,
            version=version,
            outlet_pressure=outlet_pressure,
            partition=resolved_partition,
            max_iterations=resolved_max_iterations,
            enable_web_monitor=enable_web_monitor,
            web_port=web_port,
            force_recalculate=force_recalculate,
        )
        if isinstance(result, dict):
            nested_results = result.get("results")
            post = nested_results.get("post") if isinstance(nested_results, dict) else None
            actual_performance = post.get("performance") if isinstance(post, dict) else None
            provenance = source_metadata("cfd" if actual_performance else "unknown")
            result.update(provenance)
            if isinstance(post, dict) and actual_performance:
                post.update(provenance)
                result.setdefault("performance", dict(actual_performance))
                result.setdefault("performance_source", "cfd")
            config = result.setdefault("config", {})
            if isinstance(config, dict):
                config.setdefault("outlet_pressure", float(outlet_pressure))
                config.setdefault("partition", resolved_partition)
                config.setdefault("max_iterations", resolved_max_iterations)
            if settings.demo_performance_projection:
                nested_results = result.get("results")
                post = nested_results.get("post") if isinstance(nested_results, dict) else None
                raw_performance = post.get("performance") if isinstance(post, dict) else None
                projection = project_performance_to_target(
                    "compressor",
                    raw_performance,
                    {
                        "MassOut": target_mass_flow,
                        "PressRatio": target_pressure_ratio,
                        "IsEff2": target_efficiency,
                    },
                    seed=(
                        performance_projection_seed
                        or f"{task_id or task_timestamp}:{scheme_index}:{version}"
                    ),
                )
                if projection is not None and isinstance(post, dict):
                    post["raw_performance"] = dict(projection.raw_performance)
                    post["demo_performance"] = {
                        **dict(projection.performance),
                        **source_metadata("demo_projection"),
                    }
                    post["performance_adjustment"] = projection.metadata()
                    result["raw_performance"] = dict(projection.raw_performance)
                    result["performance"] = dict(projection.raw_performance)
                    result["demo_performance"] = dict(post["demo_performance"])
                    result["performance_adjustment"] = projection.metadata()
                    result["performance_source"] = "cfd"

        return result
    except ExecutionCancelled:
        raise
    except Exception as e:
        return {
            "status": "error",
            "completed_steps": [],
            "results": {},
            "message": f"CFD仿真执行失败: {str(e)}",
        }


def cfd_solve_stop_tool(
    scheme_index: int = None,
    run_id: str = None,
) -> dict:
    """
    提前结束正在运行的 CFX 求解

    **功能说明**：
    - 首次请求发送 CFX 原生优雅停止信号并尽量保留可用结果
    - 配置窗口内未退出时自动强制终止完整 CFX/MPI 进程树
    - 新调用优先按 run_id 精确匹配，旧调用仍可按方案显式批量操作

    **使用场景**：
    - 用户在界面点击“提前结束并保存结果”
    - 用户通过对话请求提前结束求解
    - 收敛曲线显示结果已足够好

    参数说明：
    - scheme_index (int, 可选): 要停止的方案索引。不指定则停止所有正在运行的方案。
    - run_id (str, 可选): 要结束的持久化运行 ID；网页调用必须优先传递。

    返回值：
    包含停止状态的字典
    """
    stop_confirm_timeout = 60.0
    try:
        context = current_engineering_context(required=False)
        runtime = current_compressor_runtime()
        controller = runtime.simulation_controller
        stop_confirm_timeout = float(
            getattr(
                getattr(runtime, "settings", None),
                "cfx_stop_confirm_timeout_seconds",
                stop_confirm_timeout,
            )
        )
        request_details = getattr(controller, "request_stop_details", None)
        if callable(request_details):
            summary = request_details(
                session_id=context.session_id if context is not None else None,
                scheme_index=scheme_index,
                run_id=run_id,
            )
            matched_run_ids = list(summary.matched_run_ids)
            matched_stop_handles = summary.matched_count
            stop_state = summary.stop_state
        else:
            matched_stop_handles = controller.request_stop(
                session_id=context.session_id if context is not None else None,
                scheme_index=scheme_index,
            )
            matched_run_ids = []
            stop_state = "stop_requested" if matched_stop_handles else "idle"

        if matched_stop_handles == 0:
            if run_id is not None:
                msg = f"运行 {run_id} 当前没有可提前结束的求解"
            elif scheme_index is not None:
                msg = f"方案{scheme_index}当前没有正在运行的求解"
            else:
                msg = "当前没有正在运行的求解"
            status = "idle"
        elif run_id is not None:
            msg = (
                f"已登记运行 {run_id} 的提前结束请求；正在安全停止 CFX，"
                f"若 {stop_confirm_timeout:g} 秒内未退出，将自动强制终止"
            )
            status = "accepted"
        elif scheme_index is not None:
            msg = (
                f"已登记方案{scheme_index}的提前结束请求；"
                f"若 {stop_confirm_timeout:g} 秒内未退出，将自动强制终止"
            )
            status = "accepted"
        else:
            msg = (
                "已登记全部求解的提前结束请求；"
                f"若 {stop_confirm_timeout:g} 秒内未退出，将自动强制终止"
            )
            status = "accepted"

        return {
            "status": status,
            "message": msg,
            "scheme_index": scheme_index,
            "run_id": run_id,
            "matched_stop_handles": matched_stop_handles,
            "matched_run_ids": matched_run_ids,
            "stop_state": stop_state,
            "stop_confirm_timeout_seconds": stop_confirm_timeout,
        }
    except ExecutionCancelled:
        raise
    except Exception as e:
        return {
            "status": "error",
            "message": f"停止请求失败: {str(e)}",
            "scheme_index": scheme_index,
            "run_id": run_id,
            "matched_stop_handles": 0,
            "matched_run_ids": [],
            "stop_state": "stop_error",
            "stop_confirm_timeout_seconds": stop_confirm_timeout,
        }


def cfd_status_check_tool(
    scheme_index: int = 1,
    csv_path: str = None,
    task_id: str = None,
    version: int = None,
) -> dict:
    """
    检查指定方案的CFD仿真文件状态

    **功能说明**：
    - 检测方案的各阶段文件是否存在
    - 判断可以从哪个阶段开始执行
    - 用于智能规划仿真执行路径

    参数说明：
    - scheme_index (int): 方案索引（1-indexed，默认1）
    - csv_path (str): CSV文件路径（可选，用于确定方案总数）
    - task_id (str): 设计任务ID（可选，与 version 一起精确查询）
    - version (int): 设计版本号（可选）

    返回值：
    包含文件状态和可执行任务的字典
    """
    try:
        from engine_agent.engineering.compressor.geometry.status import (
            detect_scheme_cfd_status,
            detect_versioned_scheme_status,
            get_all_schemes_status,
            latest_manifest_status,
        )

        manifest_status = latest_manifest_status(
            "cfd",
            scheme_index,
            design_task_id=task_id,
            design_version=version,
        )
        if manifest_status is not None:
            return {
                "status": "success",
                "scheme_index": scheme_index,
                "cfd_status": manifest_status,
            }

        if task_id:
            status = detect_versioned_scheme_status(task_id, scheme_index, version)
            return {"status": "success", "scheme_index": scheme_index, "cfd_status": status}
        if csv_path:
            # 返回所有方案状态
            all_status = get_all_schemes_status(csv_path)
            return {"status": "success", "scheme_count": len(all_status), "all_schemes": all_status}
        else:
            # 返回指定方案状态
            status = detect_scheme_cfd_status(scheme_index)
            return {"status": "success", "scheme_index": scheme_index, "cfd_status": status}
    except ExecutionCancelled:
        raise
    except Exception as e:
        return {"status": "error", "message": f"状态检查失败: {str(e)}"}


def run_cfd_geometry_generation(
    csv_path: str, scheme_index: int, task_timestamp: str = None
) -> dict:
    """
    执行CFD几何生成（从CSV生成geomTurbo文件）

    这是内部函数，供仿真智能体节点直接调用

    Args:
        csv_path: CSV文件路径
        scheme_index: 方案索引（1-indexed）
        task_timestamp: 任务时间戳

    Returns:
        包含geomTurbo文件路径的字典
    """
    try:
        from .step_geometry import run_geometry_generation

        return run_geometry_generation(csv_path, scheme_index, task_timestamp)
    except ExecutionCancelled:
        raise
    except Exception as e:
        return {
            "status": "error",
            "geomturbo_path": None,
            "dat_path": None,
            "message": f"几何生成失败: {str(e)}",
        }


def run_cfd_mesh_preprocessing(
    geomturbo_path: str, scheme_index: int, task_timestamp: str, outlet_pressure: float = 1.8010919
) -> dict:
    """
    执行CFD网格前处理（NUMECA + CFX-Pre）

    这是内部函数，供仿真智能体节点直接调用

    Args:
        geomturbo_path: geomTurbo文件路径
        scheme_index: 方案索引
        task_timestamp: 任务时间戳
        outlet_pressure: 出口绝对压力(atm)

    Returns:
        包含网格文件和定义文件路径的字典
    """
    try:
        from .step_mesh import run_mesh_preprocessing

        return run_mesh_preprocessing(geomturbo_path, scheme_index, task_timestamp, outlet_pressure)
    except ExecutionCancelled:
        raise
    except Exception as e:
        return {
            "status": "error",
            "cgns_path": None,
            "def_path": None,
            "message": f"网格前处理失败: {str(e)}",
        }


def run_cfd_solve(
    def_path: str,
    scheme_index: int,
    task_timestamp: str,
    partition: int = 20,
    enable_web_monitor: bool = True,
    web_port: int = 5001,
) -> dict:
    """
    执行CFD求解

    这是内部函数，供仿真智能体节点直接调用

    Args:
        def_path: .def文件路径
        scheme_index: 方案索引
        task_timestamp: 任务时间戳
        partition: 并行分区数
        enable_web_monitor: 是否启用Web监控
        web_port: Web监控端口

    Returns:
        包含求解结果文件路径的字典
    """
    try:
        from .step_solve import (
            run_cfd_solve as _run_cfd_solve,
        )

        return _run_cfd_solve(
            def_path, scheme_index, task_timestamp, partition, enable_web_monitor, web_port
        )
    except ExecutionCancelled:
        raise
    except Exception as e:
        return {
            "status": "error",
            "res_path": None,
            "out_path": None,
            "message": f"CFD求解失败: {str(e)}",
        }


def run_cfd_post_processing(
    res_path: str,
    scheme_index: int,
    task_timestamp: str,
    turbo_domain: str = "complete-centrifugal",
    spans: List[float] = None,
) -> dict:
    """
    执行CFD后处理

    这是内部函数，供仿真智能体节点直接调用

    Args:
        res_path: .res文件路径
        scheme_index: 方案索引
        task_timestamp: 任务时间戳
        turbo_domain: 保留的调用参数；离心链固定处理 impeller/diff_rad/diff_ax
        spans: 展向截面位置列表

    Returns:
        包含流场数据目录和性能文件路径的字典
    """
    try:
        from .step_post import run_post_processing

        return run_post_processing(res_path, scheme_index, task_timestamp, turbo_domain, spans)
    except ExecutionCancelled:
        raise
    except Exception as e:
        return {
            "status": "error",
            "flowfield_dir": None,
            "performance_file": None,
            "message": f"后处理失败: {str(e)}",
        }


def run_cfd_flow_visualization(
    flowfield_dir: str, scheme_index: int, total_blades: int | None = None
) -> dict:
    """
    执行CFD流场可视化

    这是内部函数，供仿真智能体节点直接调用

    Args:
        flowfield_dir: 流场数据目录
        scheme_index: 方案索引
        total_blades: 兼容保留参数；三域离心流场不执行单叶排周向复制

    Returns:
        包含可视化状态的字典
    """
    try:
        from .step_post import run_cfd_visualization

        return run_cfd_visualization(flowfield_dir, scheme_index, total_blades)
    except ExecutionCancelled:
        raise
    except Exception as e:
        return {"status": "error", "message": f"流场可视化失败: {str(e)}"}
