"""从当前会话的已发布 CFD 结果选择求解输入，不依赖文件枚举顺序。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping

from .centrifugal import read_centrifugal_ccl_config


def legacy_cfd_inputs(root: Path, scheme_index: int, version: int) -> dict[str, Any]:
    """仅在已验证的旧结果目录内识别标准 case 或唯一的 DEF/RES 配对。"""

    definitions = [
        path
        for path in root.rglob("*")
        if path.is_file()
        and path.suffix.lower() == ".def"
        and not path.stem.lower().endswith("_base")
    ]
    canonical = [
        path
        for path in definitions
        if path.name.lower() == f"centrifugal_scheme{scheme_index}_v{version}.def"
    ]
    paired = [path for path in definitions if path.with_suffix(".res").is_file()]
    candidates = canonical or paired or definitions
    if len(candidates) > 1:
        raise ValueError("已发布 CFD 结果包含多个求解 DEF，无法确定复用对象")
    definition = candidates[0] if candidates else None
    result = definition.with_suffix(".res") if definition is not None else None
    if result is not None and not result.is_file():
        result = None
    if definition is None:
        results = list(root.rglob("*.res"))
        if len(results) == 1:
            result = results[0]
    flowfields = [path for path in root.rglob("flow_field") if path.is_dir()]
    if root.name == "flow_field":
        flowfields = [root]
    return {
        "def_path": str(definition) if definition else None,
        "res_path": str(result) if result else None,
        "flowfield_dir": str(flowfields[0]) if len(flowfields) == 1 else None,
        "config": read_centrifugal_ccl_config(definition.with_suffix(".ccl")) if definition else {},
    }


def published_cfd_inputs(context, task_id: str, scheme_index: int, version: int, *, source_run_id=None):
    """返回正式结果引用；None 表示未绑定受管仓库，空字典表示无成功来源。"""

    metadata = getattr(context, "metadata", {})
    manager = metadata.get("run_manager")
    repository = getattr(manager, "repository", None)
    if manager is None or repository is None:
        return None
    runs = [
        run
        for run in repository.list_runs(
            session_id=context.session_id, design_task_id=task_id, kind="cfd"
        )
        if run.get("status") in {"succeeded", "recovered"}
        and run.get("scheme_index") == scheme_index
        and run.get("design_version") == version
        and (source_run_id is None or run.get("run_id") == source_run_id)
    ]
    runs.sort(
        key=lambda run: (
            run.get("finished_at") or run.get("updated_at") or run.get("created_at") or "",
            int(run.get("attempt") or 1),
            str(run.get("run_id") or ""),
        ),
        reverse=True,
    )
    runtime_root = Path(manager.runtime_paths.data_dir).resolve()
    for run in runs:
        artifacts = [
            item
            for item in repository.list_artifacts(run_id=run["run_id"])
            if item.get("role") == "result"
            and item.get("status") in {"ready", "published", "available"}
        ]
        manifests = [item for item in artifacts if item.get("name") == "result.json"]
        data = {}
        manifest_path = None
        for item in manifests:
            try:
                manifest_path = Path(manager.verify_artifact_record(item))
                document = json.loads(manifest_path.read_text(encoding="utf-8"))
                data = document.get("result", {}).get("data", {})
                if not isinstance(data, Mapping):
                    data = {}
                break
            except (OSError, TypeError, ValueError):
                manifest_path = None

        def resolve(reference):
            if not isinstance(reference, str) or not reference:
                return None
            if reference.startswith("artifact-manifest://"):
                return None  # 旧版本未保存 token 映射，使用下方有限目录兼容。
            if reference.startswith("/api/artifacts/"):
                matches = [
                    item
                    for item in artifacts
                    if item["artifact_id"] == reference.rsplit("/", 1)[-1]
                ]
            else:
                relative = Path(reference)
                if (
                    manifest_path is None
                    or relative.is_absolute()
                    or relative.drive
                    or ".." in relative.parts
                ):
                    raise ValueError("CFD 结果引用必须位于当前 Run 的发布目录")
                candidate = (manifest_path.parent / relative).resolve()
                matches = [
                    item
                    for item in artifacts
                    if (runtime_root / item["relative_path"]).resolve() == candidate
                ]
            if not matches:
                raise ValueError("CFD 结果引用不属于所选 Run 的已发布产物")
            return Path(manager.verify_artifact_record(matches[0]))

        steps = data.get("results") or {}
        solve = steps.get("solve") or {}
        mesh = steps.get("mesh_pre") or {}
        post = steps.get("post") or {}
        definition = resolve(solve.get("def_path") or mesh.get("def_path"))
        ccl = resolve(solve.get("ccl_path") or mesh.get("ccl_path"))
        result = resolve(solve.get("res_path"))
        flowfield = resolve(post.get("flowfield_dir"))
        if definition is not None:
            if definition.suffix.lower() != ".def" or definition.stem.lower().endswith("_base"):
                raise ValueError("CFD 结果引用不是正式求解 DEF")
            config = dict(data.get("config") or {})
            if ccl is not None:
                config.update(read_centrifugal_ccl_config(ccl))
            return {
                "def_path": str(definition),
                "res_path": str(result) if result else None,
                "flowfield_dir": str(flowfield) if flowfield else None,
                "config": config,
            }

        directories = sorted(
            (item for item in artifacts if item.get("is_directory")),
            key=lambda item: len(Path(item["relative_path"]).parts),
        )
        for item in directories:
            try:
                root = Path(manager.verify_artifact_record(item))
            except (OSError, TypeError, ValueError):
                continue
            legacy = legacy_cfd_inputs(root, scheme_index, version)
            if any(legacy.get(key) for key in ("def_path", "res_path", "flowfield_dir")):
                legacy["config"] = {**dict(data.get("config") or {}), **legacy["config"]}
                return legacy
    return {}
