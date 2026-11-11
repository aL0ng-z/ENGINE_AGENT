"""工程几何引用解析：保持已发布产物的会话与部件归属。"""

from pathlib import Path

from engine_agent.tooling.contracts import ExecutionContext


def resolve_geometry_reference(
    reference: str, context: ExecutionContext, *, component: str
) -> Path:
    """接受明确文件或当前会话已发布 geomTurbo；不生成或改写源几何。"""

    if reference.startswith(("/api/artifacts/", "a_")):
        manager = context.metadata.get("run_manager")
        if manager is None:
            raise ValueError("解析几何 Artifact 需要 RunManager")
        artifact = manager.repository.get_artifact(reference.rsplit("/", 1)[-1])
        if artifact is None:
            raise ValueError("几何 Artifact 不存在")
        run = manager.repository.get_run(artifact["run_id"])
        if run is None or run.get("session_id") != context.session_id:
            raise ValueError("几何 Artifact 不属于当前会话")
        owner = (run.get("metadata") or {}).get("component_id")
        kind = str(run.get("kind") or "")
        if owner != component and not kind.startswith(component + "_"):
            if component != "compressor" or kind not in {"geomturbo", "geometry_import"}:
                raise ValueError("几何 Artifact 不属于当前部件")
        path = Path(manager.verify_artifact_record(artifact))
    else:
        path = Path(reference).expanduser().resolve()
    if not path.is_file() or path.suffix.casefold() != ".geomturbo":
        raise ValueError("需要明确的现有 .geomTurbo 文件或几何 Artifact 引用")
    return path
