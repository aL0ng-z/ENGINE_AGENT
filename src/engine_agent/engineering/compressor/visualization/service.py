"""Complete centrifugal-compressor geometry visualization services."""

from __future__ import annotations

import datetime
import os
import uuid
from contextlib import nullcontext
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol, Sequence

import matplotlib.pyplot as plt
import numpy as np
from mpl_toolkits.mplot3d.art3d import Poly3DCollection

from engine_agent.tooling.contracts import ExecutionCancelled

from ..geometry.assembly import (
    iter_instanced_triangles,
    parse_centrifugal_assembly,
    parse_centrifugal_diagnostics,
)
from ..matplotlib_policy import matplotlib_serialized
from .artifacts import VisualizationArtifactWriter


class RuntimeProtocol(Protocol):
    paths: Any
    visualization_artifact_writer: VisualizationArtifactWriter

    def bind(self, execution: Any) -> Any: ...


class ExecutionContextProtocol(Protocol):
    metadata: Mapping[str, Any]

    def report(self, **event: Any) -> None: ...

    def check_cancelled(self) -> None: ...

    def publish_artifact(
        self, source: Path, *, category: str, name: str | None = None
    ) -> str: ...


ProgressReporter = Callable[[dict[str, Any]], None]


def _publish_visualization_artifacts(
    context: ExecutionContextProtocol | None,
    writer: VisualizationArtifactWriter,
    *paths: str,
) -> tuple[str, ...]:
    if context is None:
        return tuple(paths)
    root = getattr(writer, "image_dir", None)
    if root is None:
        return tuple("" for _ in paths)
    published = []
    for value in paths:
        source = Path(root) / Path(value).name
        published.append(
            context.publish_artifact(source, category="images") if source.is_file() else ""
        )
    return tuple(published)


def _report(
    stage: str,
    progress: float,
    message: str,
    *,
    context: ExecutionContextProtocol | None,
    reporter: ProgressReporter | None,
    **extra: Any,
) -> None:
    event = {
        "stage": stage,
        "progress": progress,
        "message": message,
        "component_id": "compressor",
        **extra,
    }
    if context is not None:
        context.report(**event)
    elif reporter is not None:
        reporter(event)


def _binding(runtime: RuntimeProtocol, context: Any):
    # Managed engineering operations already pass a compressor context and have
    # the runtime ContextVar bound.  Direct ToolSpec calls pass the generic one.
    return nullcontext(context) if hasattr(context, "execution") else runtime.bind(context)


@matplotlib_serialized
def _render_section_meridional(
    geomturbo_path: str,
    *,
    runtime: RuntimeProtocol,
    context: ExecutionContextProtocol | None,
) -> dict[str, Any]:
    """Render real blade sections and the complete meridional flowpath together."""

    diagnostics = parse_centrifugal_diagnostics(geomturbo_path)
    contextual_writer = (
        context.metadata.get("visualization_artifact_writer")
        if context is not None
        else None
    )
    writer = contextual_writer or runtime.visualization_artifact_writer
    colors = ("#2563EB", "#16A34A", "#DC2626")
    row_colors = {
        "imp_main": "#4C78A8",
        "imp_spl": "#72B7B2",
        "diff_rad": "#F58518",
        "diff_ax": "#E45756",
    }
    with plt.rc_context(
        {
            "font.sans-serif": ["Microsoft YaHei", "SimHei", "DejaVu Sans"],
            "axes.unicode_minus": False,
        }
    ):
        figure = plt.figure(figsize=(18, 10), facecolor="white")
        grid = figure.add_gridspec(2, 3, height_ratios=(1.0, 1.08))
        section_axes = (
            figure.add_subplot(grid[0, 0]),
            figure.add_subplot(grid[0, 1]),
            figure.add_subplot(grid[0, 2]),
            figure.add_subplot(grid[1, 0]),
        )
        meridional_axis = figure.add_subplot(grid[1, 1:])
        for axis, row in zip(section_axes, diagnostics["rows"], strict=True):
            for color, section in zip(colors, row["sections"], strict=False):
                profile = np.asarray(section["profile"], dtype=float)
                axis.plot(
                    profile[:, 0],
                    profile[:, 1],
                    color=color,
                    linewidth=1.8,
                    label=section["label"],
                )
            axis.set_title(
                f"{row['label']}（叶根 / 叶尖）",
                fontsize=12,
            )
            axis.set_xlabel(row["axis_labels"][0])
            axis.set_ylabel(row["axis_labels"][1])
            axis.set_aspect("equal", adjustable="datalim")
            axis.grid(True, alpha=0.22)
            axis.legend(loc="best", fontsize=9)
            axis.text(
                0.02,
                0.02,
                (
                    "闭合真实叶型：径向—周向平面"
                    if row["projection"] == "radial-tangential"
                    else "闭合真实叶型：参考流线 m–t 展开"
                ),
                transform=axis.transAxes,
                fontsize=8,
                color="#4B5563",
            )

        meridional = diagnostics["meridional"]
        hub = np.asarray(meridional["hub"], dtype=float)
        shroud = np.asarray(meridional["shroud"], dtype=float)
        meridional_axis.plot(
            hub[:, 0], hub[:, 1], color="#111827", linewidth=2.2, label="轮毂"
        )
        meridional_axis.plot(
            shroud[:, 0],
            shroud[:, 1],
            color="#6B7280",
            linewidth=2.2,
            label="机匣",
        )
        for row in diagnostics["rows"]:
            envelope = np.asarray(row["meridional_envelope"], dtype=float)
            if len(envelope) < 3:
                continue
            color = row_colors[row["id"]]
            closed = np.vstack((envelope, envelope[0]))
            meridional_axis.fill(
                envelope[:, 0],
                envelope[:, 1],
                color=color,
                alpha=0.20,
                label=row["label"],
            )
            meridional_axis.plot(
                closed[:, 0], closed[:, 1], color=color, linewidth=1.0
            )
        meridional_axis.set_title("完整离心压气机子午面", fontsize=13)
        meridional_axis.set_xlabel("轴向 Z / mm")
        meridional_axis.set_ylabel("半径 R / mm")
        meridional_axis.set_aspect("equal", adjustable="datalim")
        meridional_axis.grid(True, alpha=0.22)
        meridional_axis.legend(loc="best", fontsize=9, ncol=2)
        figure.suptitle(
            "离心压气机二维叶型截面与子午面（叶根 / 叶尖）",
            fontsize=17,
            y=0.99,
        )
        figure.tight_layout(rect=(0.0, 0.0, 1.0, 0.965))
        try:
            image_path, _diagnostic_json_path = writer(
                figure,
                diagnostics,
                filename_prefix="centrifugal_2d_sections_meridional",
            )
            diagnostic_json = Path(_diagnostic_json_path)
            if diagnostic_json.is_file():
                diagnostic_json.unlink()
        finally:
            plt.close(figure)
    (image_ref,) = _publish_visualization_artifacts(
        context, writer, image_path
    )
    return {
        "status": "success",
        "message": "离心压气机真实二维截面与完整子午面已生成",
        "image_path": image_ref,
        "schema_version": diagnostics["schema_version"],
        "section_counts": {
            row["id"]: len(row["sections"]) for row in diagnostics["rows"]
        },
        "geomturbo_section_counts": {
            row["id"]: row["source_section_count"] for row in diagnostics["rows"]
        },
        "displayed_sections": {
            row["id"]: [section["label"] for section in row["sections"]]
            for row in diagnostics["rows"]
        },
    }


def _ordered_geometry_views(
    diagnostics: Mapping[str, Any],
    assembly: Mapping[str, Any],
    *,
    scheme_label: str,
) -> list[dict[str, Any]]:
    return [
        {
            "view": "section_meridional_2d",
            "label": f"{scheme_label}：二维叶型截面与子午面",
            "image_path": diagnostics.get("image_path", ""),
            "json_path": "",
        },
        {
            "view": "full_annulus_3d",
            "label": f"{scheme_label}：完整离心压气机三维造型",
            "image_path": assembly.get("image_path", ""),
            "json_path": assembly.get("json_path", ""),
        },
    ]


@matplotlib_serialized
def _render_assembly(
    geomturbo_path: str,
    *,
    runtime: RuntimeProtocol,
    context: ExecutionContextProtocol | None,
) -> dict[str, Any]:
    assembly = parse_centrifugal_assembly(geomturbo_path)
    contextual_writer = (
        context.metadata.get("visualization_artifact_writer")
        if context is not None
        else None
    )
    writer = contextual_writer or runtime.visualization_artifact_writer
    figure = plt.figure(figsize=(12, 10), facecolor="white")
    axes = figure.add_subplot(111, projection="3d")
    components = sorted(
        assembly["components"],
        key=lambda item: 0 if item["kind"] == "flowpath" else 1,
    )
    for component in components:
        # Keep coherent surfaces in the static overview.  Sampling isolated
        # triangles creates false spike-like geometry at full-annulus scale.
        triangles = list(iter_instanced_triangles(component))
        material = component["material"]
        static_opacity = {
            "hub": 0.30,
            "shroud": 0.08,
        }.get(component["id"], float(material["opacity"]))
        collection = Poly3DCollection(
            triangles,
            facecolor=material["color"],
            edgecolor="#111827" if material["wireframe"] else "none",
            linewidth=0.08,
            alpha=static_opacity,
        )
        axes.add_collection3d(collection)
    lower = np.asarray(assembly["bounds"]["min"], dtype=float)
    upper = np.asarray(assembly["bounds"]["max"], dtype=float)
    center = (lower + upper) / 2
    radius = max(float(np.max(upper - lower)) / 2, 1.0)
    axes.set_xlim(center[0] - radius, center[0] + radius)
    axes.set_ylim(center[1] - radius, center[1] + radius)
    axes.set_zlim(center[2] - radius, center[2] + radius)
    axes.set_box_aspect((1, 1, 1))
    axes.view_init(elev=28, azim=-48)
    axes.set_axis_off()
    axes.set_title("Complete Centrifugal Compressor — Full Annulus", fontsize=16, pad=16)
    figure.tight_layout()
    image_path, json_path = writer(
        figure,
        assembly,
        filename_prefix="centrifugal_assembly",
    )
    plt.close(figure)
    image_ref, json_ref = _publish_visualization_artifacts(
        context, writer, image_path, json_path
    )
    return {
        "status": "success",
        "message": "完整离心压气机全周几何可视化生成成功",
        "image_path": image_ref,
        "json_path": json_ref,
        "geomturbo_path": geomturbo_path,
        "schema_version": assembly["schema_version"],
        "components": assembly["component_order"],
        "instance_counts": {
            component["id"]: component["periodicity"]
            for component in assembly["components"]
        },
        "description": "叶轮主/分流叶片、径向扩压器、轴向扩压器及完整轮毂/机匣流道",
    }


def visualize_existing_geometry(
    geometry_reference: str,
    *,
    runtime: RuntimeProtocol,
    context: Any,
) -> dict[str, Any]:
    """纯展示入口：消费明确几何，绝不补生成或启动求解。"""
    from engine_agent.engineering.geometry_references import resolve_geometry_reference

    source = resolve_geometry_reference(geometry_reference, context, component="compressor")
    with _binding(runtime, context) as bound:
        bound.check_cancelled()
        source_reference = (
            geometry_reference
            if geometry_reference.startswith("/api/artifacts/")
            else bound.publish_artifact(source, category="geometry")
        )
        diagnostics = _render_section_meridional(str(source), runtime=runtime, context=bound)
        _report(
            "visualization_image",
            50,
            diagnostics["message"],
            context=bound,
            reporter=None,
            image_path=diagnostics["image_path"],
            json_path="",
            label="二维叶型截面与子午面",
        )
        bound.check_cancelled()
        rendered = _render_assembly(str(source), runtime=runtime, context=bound)
        rendered["diagnostic_image_path"] = diagnostics["image_path"]
        rendered["diagnostic_summary"] = diagnostics
        rendered["views"] = _ordered_geometry_views(diagnostics, rendered, scheme_label="已有几何")
        rendered["geometry_reference"] = source_reference
        rendered["geomturbo_path"] = source_reference
        rendered["solver_started"] = False
        _report(
            "visualization_image",
            100,
            rendered["message"],
            context=bound,
            reporter=None,
            image_path=rendered["image_path"],
            json_path=rendered["json_path"],
            label="完整离心压气机",
        )
        return rendered


def visualize_from_params(
    params_22d: list[float],
    scheme_name: str = "custom",
    *,
    send_sse: bool = True,
    runtime: RuntimeProtocol,
    context: Any = None,
    reporter: ProgressReporter | None = None,
) -> dict[str, Any]:
    from ..geometry.step import generate_geometry_from_params

    if context is None:
        raise RuntimeError("visualization requires an execution context")
    with _binding(runtime, context) as bound:
        bound.check_cancelled()
        _report(
            "visualization_start",
            0,
            "开始生成完整离心压气机几何",
            context=bound,
            reporter=reporter,
        )
        generated = generate_geometry_from_params(params_22d, scheme_name)
        if generated.get("status") != "success":
            return {
                "status": "error",
                "error": generated.get("message", "离心几何生成失败"),
                "image_path": "",
                "json_path": "",
            }
        bound.check_cancelled()
        diagnostics = _render_section_meridional(
            generated["geomturbo_file"], runtime=runtime, context=bound
        )
        if send_sse:
            _report(
                "visualization_image",
                50,
                diagnostics["message"],
                context=bound,
                reporter=reporter,
                image_path=diagnostics["image_path"],
                json_path="",
                label="二维叶型截面与完整子午面",
            )
        bound.check_cancelled()
        rendered = _render_assembly(
            generated["geomturbo_file"], runtime=runtime, context=bound
        )
        rendered["diagnostic_image_path"] = diagnostics["image_path"]
        rendered["diagnostic_summary"] = diagnostics
        rendered["views"] = _ordered_geometry_views(
            diagnostics, rendered, scheme_label=scheme_name
        )
        if send_sse:
            _report(
                "visualization_image",
                100,
                rendered["message"],
                context=bound,
                reporter=reporter,
                image_path=rendered["image_path"],
                json_path=rendered["json_path"],
                label="完整离心压气机",
            )
        return rendered


def visualize_blade(
    params_22d: list[float],
    *,
    send_sse: bool = True,
    runtime: RuntimeProtocol,
    context: Any = None,
    reporter: ProgressReporter | None = None,
) -> dict[str, Any]:
    """Stable tool entry; its semantics are now the complete compressor."""

    return visualize_from_params(
        params_22d,
        send_sse=send_sse,
        runtime=runtime,
        context=context,
        reporter=reporter,
    )


def _visualize_schemes_versioned_bound(
    task_id: str,
    scheme_indices: Sequence[int],
    scheme_versions: Mapping[int, int],
    *,
    runtime: RuntimeProtocol,
    context: ExecutionContextProtocol,
    resolved_csv_paths: Mapping[int, str | os.PathLike[str]] | None = None,
    generation_id: str | None = None,
) -> dict[str, Any]:
    from ..geometry.step import generate_geometry_for_schemes

    generation = generation_id or f"viz_generation_{uuid.uuid4().hex}"
    result: dict[str, Any] = {
        "status": "success",
        "visualizations": {},
        "message": "",
        "warnings": [],
        "generation_id": generation,
        "progress_events_emitted": True,
    }
    schemes = [int(value) for value in scheme_indices]
    _report(
        "visualization_start",
        0,
        "开始生成完整离心压气机可视化",
        context=context,
        reporter=None,
        generation_id=generation,
        total_schemes=len(schemes),
    )
    for position, scheme in enumerate(schemes, start=1):
        context.check_cancelled()
        version = int(scheme_versions.get(scheme, 1))
        csv_path = (resolved_csv_paths or {}).get(scheme)
        if csv_path is None:
            csv_path = runtime.paths.versioned.find_existing_versioned_csv_path(
                task_id, scheme, version
            )
        if not csv_path:
            result["visualizations"][scheme] = {"error": "离心 22D 设计 CSV 不存在"}
            continue
        generated = generate_geometry_for_schemes(
            os.fspath(csv_path),
            [scheme],
            datetime.datetime.now().strftime("%Y%m%d_%H%M%S"),
            task_id=task_id,
            version=version,
        )
        geomturbo = generated.get("geomturbo_files", {}).get(scheme)
        if not geomturbo:
            result["visualizations"][scheme] = {
                "error": generated.get("message", "完整离心几何生成失败")
            }
            continue
        diagnostics = _render_section_meridional(
            geomturbo, runtime=runtime, context=context
        )
        section_progress = round(
            100 * (position - 0.5) / max(len(schemes), 1), 1
        )
        _report(
            "visualization_image",
            section_progress,
            f"方案 {scheme} 二维叶型截面与子午面已生成",
            context=context,
            reporter=None,
            image_path=diagnostics["image_path"],
            json_path="",
            label=f"方案{scheme}：二维叶型截面与子午面",
            scheme_index=scheme,
            version=version,
            generation_id=generation,
        )
        context.check_cancelled()
        rendered = _render_assembly(geomturbo, runtime=runtime, context=context)
        rendered["version"] = version
        rendered["diagnostic_image_path"] = diagnostics["image_path"]
        rendered["diagnostic_summary"] = diagnostics
        rendered["views"] = _ordered_geometry_views(
            diagnostics, rendered, scheme_label=f"方案{scheme}"
        )
        result["visualizations"][scheme] = rendered
        progress = round(100 * position / max(len(schemes), 1), 1)
        _report(
            "visualization_image",
            progress,
            f"方案 {scheme} 完整离心压气机可视化已生成",
            context=context,
            reporter=None,
            image_path=rendered["image_path"],
            json_path=rendered["json_path"],
            label=f"方案{scheme}：完整离心压气机",
            scheme_index=scheme,
            version=version,
            generation_id=generation,
        )
        _report(
            "visualization_progress",
            progress,
            f"complete centrifugal assembly {position}/{len(schemes)}",
            context=context,
            reporter=None,
            current_scheme=position,
            total_schemes=len(schemes),
            scheme_index=scheme,
            version=version,
            generation_id=generation,
        )
    success_count = sum(
        item.get("status") == "success" for item in result["visualizations"].values()
    )
    if success_count == 0:
        result["status"] = "error"
        result["message"] = "所有完整离心压气机可视化均失败"
    elif success_count < len(schemes):
        result["status"] = "partial"
        result["message"] = f"部分成功: {success_count}/{len(schemes)}"
    else:
        result["message"] = f"全部成功: {success_count} 个完整离心压气机方案"
    return result


def visualize_schemes_versioned(
    task_id: str,
    scheme_indices: Sequence[int],
    scheme_versions: Mapping[int, int],
    *,
    runtime: RuntimeProtocol,
    context: ExecutionContextProtocol,
    resolved_csv_paths: Mapping[int, str | os.PathLike[str]] | None = None,
    generation_id: str | None = None,
) -> dict[str, Any]:
    """Render versioned designs with a request-scoped compressor runtime."""

    with _binding(runtime, context) as bound:
        bound.check_cancelled()
        return _visualize_schemes_versioned_bound(
            task_id,
            scheme_indices,
            scheme_versions,
            runtime=runtime,
            context=bound,
            resolved_csv_paths=resolved_csv_paths,
            generation_id=generation_id,
        )


def visualize_schemes_from_csv(
    csv_path: str,
    scheme_indices: Sequence[int],
    task_timestamp: str | None = None,
    *,
    runtime: RuntimeProtocol,
    context: ExecutionContextProtocol,
) -> dict[str, Any]:
    from ..geometry.step import generate_geometry_for_schemes

    with _binding(runtime, context) as bound:
        bound.check_cancelled()
        generated = generate_geometry_for_schemes(
            csv_path,
            scheme_indices,
            task_timestamp or datetime.datetime.now().strftime("%Y%m%d_%H%M%S"),
        )
        result: dict[str, Any] = {
            "status": generated["status"],
            "visualizations": {},
            "warnings": generated.get("warnings", []),
            "message": generated.get("message", ""),
        }
        for scheme, geomturbo in generated.get("geomturbo_files", {}).items():
            bound.check_cancelled()
            diagnostics = _render_section_meridional(
                geomturbo, runtime=runtime, context=bound
            )
            bound.check_cancelled()
            rendered = _render_assembly(geomturbo, runtime=runtime, context=bound)
            rendered["diagnostic_image_path"] = diagnostics["image_path"]
            rendered["diagnostic_summary"] = diagnostics
            rendered["views"] = _ordered_geometry_views(
                diagnostics, rendered, scheme_label=f"方案{scheme}"
            )
            result["visualizations"][scheme] = rendered
        return result


__all__ = [
    "visualize_blade",
    "visualize_from_params",
    "visualize_schemes_from_csv",
    "visualize_schemes_versioned",
]
