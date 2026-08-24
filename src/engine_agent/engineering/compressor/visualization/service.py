from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
import datetime
import os
from pathlib import Path
from typing import Any, Protocol
import uuid

import numpy as np

from engine_agent.tooling.contracts import ExecutionCancelled
from ..matplotlib_policy import matplotlib_serialized

import matplotlib.pyplot as plt

from .artifacts import VisualizationArtifactWriter

# 设置中文字体（按优先级尝试多个字体）
plt.rcParams["font.sans-serif"] = [
    "Arial Unicode MS",  # macOS
    "PingFang SC",  # macOS
    "Heiti SC",  # macOS
    "Microsoft YaHei",  # Windows
    "SimHei",  # Windows/Linux
    "DejaVu Sans",  # 通用备选
    "sans-serif",  # 最终备选
]
plt.rcParams["axes.unicode_minus"] = False


class RuntimeProtocol(Protocol):
    paths: Any
    visualization_artifact_writer: VisualizationArtifactWriter

    def bind(self, execution: Any) -> Any: ...


class ExecutionContextProtocol(Protocol):
    metadata: Mapping[str, Any]

    def report(self, **event: Any) -> None: ...

    def check_cancelled(self) -> None: ...

    def publish_artifact(
        self,
        source: Path,
        *,
        category: str,
        name: str | None = None,
    ) -> str: ...


ProgressReporter = Callable[[dict[str, Any]], None]


def _publish_visualization_artifacts(
    context: ExecutionContextProtocol | None,
    writer: VisualizationArtifactWriter,
    *public_paths: str,
) -> tuple[str, ...]:
    """Return manifest URLs for writer outputs when an execution is bound."""

    if context is None:
        return tuple(public_paths)
    image_dir = getattr(writer, "image_dir", None)
    if image_dir is None:
        return tuple("" for _path in public_paths)
    root = Path(image_dir)
    published: list[str] = []
    for public_path in public_paths:
        source = root / Path(public_path).name
        if source.is_file():
            published.append(context.publish_artifact(source, category="images"))
        else:
            published.append("")
    return tuple(published)


def _report_visualization_progress(
    stage: str,
    progress: float,
    message: str = "",
    *,
    context: ExecutionContextProtocol | None,
    reporter: ProgressReporter | None,
    **extra: Any,
) -> None:
    """Report through invocation-scoped dependencies only."""

    event = {"stage": stage, "progress": progress, "message": message, **extra}
    if context is not None:
        context.report(**event)
    elif reporter is not None:
        reporter(event)


@matplotlib_serialized
def visualize_blade(
    # —— 叶根（Hub）参数 ——
    root_Angle_in: float = 57,
    root_Angle_out: float = -33,
    root_Chord: float = 0.17,
    root_THmax_CH: float = 15.73,
    root_THmaxP: float = 0.76,
    root_SWA: float = 0.01,
    root_BOWA: float = 0.01,
    # —— 叶中（Mid-span）参数 ——
    mid_Angle_in: float = 55,
    mid_Angle_out: float = 25,
    mid_Chord: float = 0.2,
    mid_THmax_CH: float = 6.7,
    mid_THmaxP: float = 0.6,
    mid_SWA: float = 0.02,
    mid_BOWA: float = 0.01,
    # —— 叶尖（Tip）参数 ——
    tip_Angle_in: float = 68,
    tip_Angle_out: float = 61,
    tip_Chord: float = 0.13,
    tip_THmax_CH: float = 6.3,
    tip_THmaxP: float = 0.6,
    tip_SWA: float = -0.01,
    # —— 控制参数 ——
    send_sse: bool = True,  # 是否发送 SSE 事件到前端（优化任务内部调用时设为 False）
    tip_BOWA: float = 0.02,
    blade_height: float = 0.5,
    span_samples: int = 25,
    chord_samples: int = 80,
    save_image: bool = True,
    *,
    runtime: RuntimeProtocol | None = None,
    context: ExecutionContextProtocol | None = None,
    reporter: ProgressReporter | None = None,
    artifact_writer: VisualizationArtifactWriter | None = None,
) -> dict:
    """
    根据 21 个叶片参数可视化完整三维叶片

    参数说明：
    21个参数分为3组（叶根/叶中/叶尖），每组7个参数：
    - Angle_in/out: 进出口金属角（度）
    - Chord: 弦长（米）
    - THmax_CH: 最大相对厚度（%）
    - THmaxP: 最大厚度位置（0-1）
    - SWA: 掠量（米）
    - BOWA: 弯量（米）

    返回值：
    包含图像路径和描述信息的字典
    """

    span_nodes = np.array([0.0, 0.5, 1.0])
    span_grid = np.linspace(0, 1, span_samples)
    chord_grid = np.linspace(0, 1, chord_samples)

    def interp_span(root_v, mid_v, tip_v):
        return np.interp(span_grid, span_nodes, [root_v, mid_v, tip_v])

    angle_in = np.deg2rad(interp_span(root_Angle_in, mid_Angle_in, tip_Angle_in))
    angle_out = np.deg2rad(interp_span(root_Angle_out, mid_Angle_out, tip_Angle_out))
    chord = interp_span(root_Chord, mid_Chord, tip_Chord)
    thmax_ch = interp_span(root_THmax_CH, mid_THmax_CH, tip_THmax_CH) / 100.0
    thmax_p = interp_span(root_THmaxP, mid_THmaxP, tip_THmaxP)
    swa = interp_span(root_SWA, mid_SWA, tip_SWA)
    bowa = interp_span(root_BOWA, mid_BOWA, tip_BOWA)

    XU = np.zeros((span_samples, chord_samples))
    YU = np.zeros_like(XU)
    ZU = np.zeros_like(XU)
    XL = np.zeros_like(XU)
    YL = np.zeros_like(XU)
    ZL = np.zeros_like(XU)

    for i, s in enumerate(span_grid):
        c = chord[i]
        x_norm = chord_grid
        x = x_norm * c

        theta = angle_in[i] + (angle_out[i] - angle_in[i]) * x_norm
        dx = x[1] - x[0]
        y_c = np.zeros_like(x)
        y_c[1:] = np.cumsum(np.tan(theta[1:]) * dx)

        t_max = c * thmax_ch[i]
        peak = thmax_p[i]
        th = t_max * np.exp(-(((x_norm - peak) / 0.18) ** 2))

        dy_dx = np.gradient(y_c, dx)
        normal = np.arctan(dy_dx) + np.pi / 2.0

        x_u = x + th * np.cos(normal) + swa[i] * s
        y_u = y_c + th * np.sin(normal) + bowa[i] * s
        x_l = x - th * np.cos(normal) + swa[i] * s
        y_l = y_c - th * np.sin(normal) + bowa[i] * s
        z = np.full_like(x, s * blade_height)

        XU[i], YU[i], ZU[i] = x_u, y_u, z
        XL[i], YL[i], ZL[i] = x_l, y_l, z

    fig = plt.figure(figsize=(10, 8))
    ax = fig.add_subplot(111, projection="3d")

    ax.plot_surface(XU, YU, ZU, color="steelblue", alpha=0.65, linewidth=0, antialiased=True)
    ax.plot_surface(XL, YL, ZL, color="lightgreen", alpha=0.55, linewidth=0, antialiased=True)

    ax.set_xlabel("X (m)")
    ax.set_ylabel("Y (m)")
    ax.set_zlabel("Z (m)")
    ax.set_title("3D Compressor Blade")

    max_range = (
        np.array([XU.max() - XU.min(), YU.max() - YU.min(), ZU.max() - ZU.min()]).max() / 2.0
    )
    mid_x = (XU.max() + XU.min()) * 0.5
    mid_y = (YU.max() + YU.min()) * 0.5
    mid_z = (ZU.max() + ZU.min()) * 0.5
    ax.set_xlim(mid_x - max_range, mid_x + max_range)
    ax.set_ylim(mid_y - max_range, mid_y + max_range)
    ax.set_zlim(mid_z - max_range, mid_z + max_range)

    plt.tight_layout()

    # 保存图像
    if save_image:
        # 将 3D 曲面数据转换为 JSON 格式（降采样以减小文件大小）
        # 对数据进行适当采样，保持模型清晰度同时减小数据量
        step = max(1, span_samples // 20)  # 展向采样
        chord_step = max(1, chord_samples // 40)  # 弦向采样

        blade_3d_data = {
            "upper_surface": {
                "x": XU[::step, ::chord_step].tolist(),
                "y": YU[::step, ::chord_step].tolist(),
                "z": ZU[::step, ::chord_step].tolist(),
            },
            "lower_surface": {
                "x": XL[::step, ::chord_step].tolist(),
                "y": YL[::step, ::chord_step].tolist(),
                "z": ZL[::step, ::chord_step].tolist(),
            },
            "metadata": {
                "blade_height": blade_height,
                "span_samples": len(range(0, span_samples, step)),
                "chord_samples": len(range(0, chord_samples, chord_step)),
                "parameters": {
                    "root": {
                        "Angle_in": root_Angle_in,
                        "Angle_out": root_Angle_out,
                        "Chord": root_Chord,
                        "THmax_CH": root_THmax_CH,
                        "THmaxP": root_THmaxP,
                        "SWA": root_SWA,
                        "BOWA": root_BOWA,
                    },
                    "mid": {
                        "Angle_in": mid_Angle_in,
                        "Angle_out": mid_Angle_out,
                        "Chord": mid_Chord,
                        "THmax_CH": mid_THmax_CH,
                        "THmaxP": mid_THmaxP,
                        "SWA": mid_SWA,
                        "BOWA": mid_BOWA,
                    },
                    "tip": {
                        "Angle_in": tip_Angle_in,
                        "Angle_out": tip_Angle_out,
                        "Chord": tip_Chord,
                        "THmax_CH": tip_THmax_CH,
                        "THmaxP": tip_THmaxP,
                        "SWA": tip_SWA,
                        "BOWA": tip_BOWA,
                    },
                },
            },
        }

        contextual_writer = (
            context.metadata.get("visualization_artifact_writer")
            if context is not None
            else None
        )
        writer = artifact_writer or contextual_writer or (
            runtime.visualization_artifact_writer if runtime is not None else None
        )
        if writer is None:
            plt.close(fig)
            raise RuntimeError(
                "visualization requires an explicit compressor runtime or artifact writer"
            )
        image_path, json_path = writer(
            fig,
            blade_3d_data,
            filename_prefix="blade3d",
        )
        plt.close(fig)
        image_ref, json_ref = _publish_visualization_artifacts(
            context, writer, image_path, json_path
        )
        print(f"[可视化] 叶片绘制完毕: {image_path.rsplit('/', 1)[-1]}")

        # 通过 SSE 发送可视化图片到前端图库（仅当 send_sse=True 时）
        # 优化任务内部调用时设为 False，避免干扰优化图片的展示
        if send_sse:
            # 先发送 visualization_start 清空前端图库
            _report_visualization_progress(
                "visualization_start",
                0,
                "开始可视化",
                context=context,
                reporter=reporter,
            )
            # 再发送 visualization_image 添加图片
            _report_visualization_progress(
                "visualization_image",
                100,
                "可视化完成",
                image_path=image_ref,
                json_path=json_ref,
                label="可视化结果",
                context=context,
                reporter=reporter,
            )

        return {
            "image_path": image_ref,
            "json_path": json_ref,
            "description": "压气机叶片3D几何形状，包含叶根、叶中和叶尖截面",
            "status": "success",
        }
    else:
        return {
            "status": "success",
            "message": "Blade visualization rendered (not saved)",
        }


_VISUALIZATION_ARGUMENTS = {
    "rotate_copy": True,
    "axis": "X",
    "num_blades": 16,
    "show_hub": True,
    "show_shroud": True,
    "smooth_sections": 10,
    "smooth_points": 30,
    "blade_alpha": 0.8,
    "hub_alpha": 1.0,
    "shroud_alpha": 0.15,
}


def _visualize_dat(
    dat_path: str,
    *,
    send_sse: bool,
    runtime: RuntimeProtocol,
    context: ExecutionContextProtocol | None,
) -> dict[str, Any]:
    from ..geometry.plot import visualize_blade_from_dat

    def render() -> dict[str, Any]:
        return visualize_blade_from_dat(
            file_path=dat_path,
            **_VISUALIZATION_ARGUMENTS,
            send_sse=send_sse,
        )

    if context is None:
        return render()
    execution = getattr(context, "execution", context)
    with runtime.bind(execution):
        return render()


def visualize_schemes_versioned(
    task_id: str,
    scheme_indices: Sequence[int],
    scheme_versions: Mapping[int, int],
    *,
    runtime: RuntimeProtocol,
    context: ExecutionContextProtocol | None = None,
    resolved_csv_paths: Mapping[int, str | os.PathLike[str]] | None = None,
    generation_id: str | None = None,
) -> dict[str, Any]:
    """Materialize and render explicitly versioned compressor schemes."""

    from ..geometry.step import generate_geometry_for_schemes

    normalized_indices = [int(value) for value in scheme_indices]
    generation = generation_id or f"viz_generation_{uuid.uuid4().hex}"
    result: dict[str, Any] = {
        "status": "success",
        "visualizations": {},
        "message": "",
        "warnings": [],
        "generation_id": generation,
        "progress_events_emitted": True,
    }
    total_schemes = len(normalized_indices)
    _report_visualization_progress(
        "visualization_start",
        0,
        "开始生成可视化",
        context=context,
        reporter=None,
        generation_id=generation,
        current_scheme=0,
        total_schemes=total_schemes,
    )

    def report_completed(position: int, scheme_index: int) -> None:
        _report_visualization_progress(
            "visualization_progress",
            round(100 * position / max(total_schemes, 1), 1),
            f"可视化生成进度 {position}/{total_schemes}",
            context=context,
            reporter=None,
            generation_id=generation,
            current_scheme=position,
            total_schemes=total_schemes,
            scheme_index=scheme_index,
        )

    task_timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    for position, scheme_index in enumerate(normalized_indices, start=1):
        if context is not None:
            context.check_cancelled()
        version = scheme_versions.get(scheme_index, 1)
        csv_path = (resolved_csv_paths or {}).get(scheme_index)
        if csv_path is None:
            csv_path = runtime.paths.versioned.find_existing_versioned_csv_path(
                task_id,
                scheme_index,
                version,
            )
        if not csv_path:
            result["visualizations"][scheme_index] = {"error": "CSV文件不存在"}
            report_completed(position, scheme_index)
            continue
        geometry = generate_geometry_for_schemes(
            csv_path,
            [scheme_index],
            task_timestamp,
            task_id=task_id,
            version=version,
            runtime=runtime,
            context=context,
        )
        result["warnings"].extend(geometry.get("warnings", []))
        if geometry.get("status") == "error":
            result["visualizations"][scheme_index] = {
                "error": geometry.get("message", "几何生成失败")
            }
            report_completed(position, scheme_index)
            continue
        dat_path = geometry.get("dat_files", {}).get(scheme_index)
        if not dat_path or not os.path.exists(dat_path):
            result["visualizations"][scheme_index] = {"error": "DAT文件生成失败"}
            report_completed(position, scheme_index)
            continue
        try:
            rendered = _visualize_dat(
                dat_path,
                send_sse=False,
                runtime=runtime,
                context=context,
            )
            if rendered.get("status") == "success":
                visualization = {
                    "image_path": rendered.get("image_path", ""),
                    "json_path": rendered.get("json_path", ""),
                    "dat_path": dat_path,
                    "version": version,
                }
                result["visualizations"][scheme_index] = visualization
                _report_visualization_progress(
                    "visualization_image",
                    round(100 * position / max(total_schemes, 1), 1),
                    f"方案{scheme_index}可视化已生成",
                    context=context,
                    reporter=None,
                    image_path=visualization["image_path"],
                    json_path=visualization["json_path"],
                    label=f"方案{scheme_index}",
                    scheme_index=scheme_index,
                    version=version,
                    generation_id=generation,
                )
            else:
                result["visualizations"][scheme_index] = {
                    "error": rendered.get("error", "未知错误")
                }
        except ExecutionCancelled:
            raise
        except Exception as exc:
            result["visualizations"][scheme_index] = {"error": str(exc)}
        report_completed(position, scheme_index)

    success_count = sum("image_path" in item for item in result["visualizations"].values())
    if success_count == 0:
        result["status"] = "error"
        result["message"] = "所有方案可视化失败"
    elif success_count < len(normalized_indices):
        result["message"] = f"部分成功: {success_count}/{len(normalized_indices)} 个方案"
    else:
        result["message"] = f"全部成功: {success_count} 个方案"
    return result


def _render_generated_scheme(
    item: tuple[int, str],
    *,
    runtime: RuntimeProtocol,
    context: ExecutionContextProtocol | None,
) -> tuple[int, dict[str, Any] | None, str | None]:
    scheme_index, dat_path = item
    try:
        rendered = _visualize_dat(
            dat_path,
            send_sse=False,
            runtime=runtime,
            context=context,
        )
        if rendered.get("status") == "success":
            return (
                scheme_index,
                {
                    "image_path": rendered.get("image_path", ""),
                    "json_path": rendered.get("json_path", ""),
                    "dat_path": dat_path,
                },
                None,
            )
        return scheme_index, None, rendered.get("error", "未知错误")
    except ExecutionCancelled:
        raise
    except Exception as exc:
        return scheme_index, None, str(exc)


def visualize_schemes_from_csv(
    csv_path: str,
    scheme_indices: Sequence[int],
    task_timestamp: str | None = None,
    *,
    runtime: RuntimeProtocol,
    context: ExecutionContextProtocol | None = None,
) -> dict[str, Any]:
    """Generate DAT files from a CSV and render the selected schemes."""

    from ..geometry.step import generate_geometry_for_schemes

    result: dict[str, Any] = {
        "status": "success",
        "visualizations": {},
        "message": "",
        "warnings": [],
    }
    timestamp = task_timestamp or datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    geometry = generate_geometry_for_schemes(
        csv_path,
        list(scheme_indices),
        timestamp,
        runtime=runtime,
        context=context,
    )
    result["warnings"].extend(geometry.get("warnings", []))
    if geometry.get("status") == "error":
        result["status"] = "error"
        result["message"] = f"几何生成失败: {geometry.get('message', '')}"
        return result
    dat_files = geometry.get("dat_files", {})
    if len(dat_files) == 1:
        outcomes = [
            _render_generated_scheme(
                next(iter(dat_files.items())),
                runtime=runtime,
                context=context,
            )
        ]
    else:
        with ThreadPoolExecutor(max_workers=min(4, len(dat_files))) as executor:
            futures = [
                executor.submit(
                    _render_generated_scheme,
                    item,
                    runtime=runtime,
                    context=context,
                )
                for item in dat_files.items()
            ]
            outcomes = [future.result() for future in as_completed(futures)]
    for scheme_index, rendered, _error in outcomes:
        if rendered:
            result["visualizations"][scheme_index] = rendered
    if result["visualizations"]:
        result["message"] = f"成功可视化 {len(result['visualizations'])} 个方案"
    else:
        result["status"] = "error"
        result["message"] = "未能生成任何可视化"
    return result


def visualize_from_params(
    params_21d: Sequence[float],
    scheme_name: str = "custom",
    *,
    runtime: RuntimeProtocol,
    context: ExecutionContextProtocol | None = None,
) -> dict[str, Any]:
    """Materialize and render one blade directly from its 21 parameters."""

    from ..geometry.step import generate_geometry_from_params

    result: dict[str, Any] = {
        "status": "success",
        "image_path": "",
        "json_path": "",
        "message": "",
        "warnings": [],
    }
    geometry = generate_geometry_from_params(
        list(params_21d),
        scheme_name,
        runtime=runtime,
        context=context,
    )
    result["warnings"].extend(geometry.get("warnings", []))
    if geometry.get("status") == "error":
        result["status"] = "error"
        result["message"] = f"几何生成失败: {geometry.get('message', '')}"
        return result
    try:
        rendered = _visualize_dat(
            geometry["dat_file"],
            send_sse=True,
            runtime=runtime,
            context=context,
        )
        if rendered.get("status") == "success":
            result["image_path"] = rendered.get("image_path", "")
            result["json_path"] = rendered.get("json_path", "")
            result["message"] = "自定义参数可视化成功"
        else:
            result["status"] = "error"
            result["message"] = rendered.get("error", "可视化失败")
    except ExecutionCancelled:
        raise
    except Exception as exc:
        result["status"] = "error"
        result["message"] = f"可视化异常: {exc}"
    return result
