"""将正式工具的图片产物投影为主对话与后台任务共用的展示列表。"""

from collections.abc import Mapping
from copy import deepcopy


def tool_visualizations(data, *, component_id, run_id=None, display_target=None):
    if not isinstance(data, Mapping):
        return []
    target = display_target or data.get("display_target")
    if data.get("target_task") == "b2b_postprocess":
        target = "chat_only"
    candidates = []
    overall_design = component_id == "performance" and "pareto_plot_path" in data
    for key in ("views", "visualization_all_schemes", "images"):
        entries = data.get(key)
        if isinstance(entries, (list, tuple)):
            candidates.extend(item for item in entries if isinstance(item, Mapping))
    for image_key, scene_key in (
        ("visualization_path", "visualization_json_path"),
        ("image_path", "json_path"),
        ("diagnostic_visualization_path", None),
        ("plot_path", None),
        ("pareto_plot_path", None),
    ):
        if overall_design and image_key in {"visualization_path", "image_path"}:
            continue  # 总体设计的静态配图不占用工程结果预览。
        if data.get(image_key):
            candidates.append(
                {
                    "image_path": data[image_key],
                    "json_path": data.get(scene_key) if scene_key else None,
                    "type": "design" if overall_design else "visualization",
                    "label": "Pareto 分布图" if image_key == "pareto_plot_path" else data.get("label")
                    or ("优化收敛图" if "plot" in image_key else "任务结果"),
                }
            )
    result, seen = [], set()
    for source in candidates:
        view = deepcopy(dict(source))
        image = view.get("image_path") or view.get("image_url")
        artifact = view.get("image_artifact_id") or view.get("artifact_id")
        if not image and not artifact:
            continue
        # 同一图片的 Artifact ID 和公开 URL 表示同一产物。
        identity = artifact or (
            image.rsplit("/", 1)[-1] if str(image).startswith("/api/artifacts/") else image
        )
        owner = view.get("component_id") or component_id
        if (owner, identity) in seen:
            continue
        seen.add((owner, identity))
        view["component_id"] = owner
        view.setdefault("run_id", run_id or data.get("run_id"))
        view.setdefault("display_target", target or "gallery")
        view.setdefault("type", "visualization")
        result.append(view)
    return result
