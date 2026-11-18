"""工程进程内的展示查询。文件解析与 Viewer、Monitor 都归工程进程所有。"""

from types import SimpleNamespace

from engine_agent.engineering.access import require_host


def register_web_tools(mcp, container):
    from engine_agent.engineering.compressor.capabilities import capability_status
    from engine_agent.web.services.artifacts import ArtifactService
    from engine_agent.web.services.monitor_activation import (
        MonitorActivationError,
        MonitorActivationService,
    )
    from engine_agent.web.services.simulation_runs import project_simulation_runs

    repository = container.session_repository
    artifacts = ArtifactService(
        container.settings, container.runtime_paths, repository, container.artifact_store
    )
    services = SimpleNamespace(container=container, artifacts=artifacts)
    services.monitor_activation = MonitorActivationService(services)

    @mcp.tool()
    def host_web_capabilities(initialized: bool) -> dict:
        require_host()
        return capability_status(container.settings, llm_initialized=initialized)

    @mcp.tool()
    def host_web_simulations(context_id: str, turn_id: str | None = None) -> dict:
        require_host()
        return {"items": project_simulation_runs(services, context_id, turn_id=turn_id)}

    @mcp.tool()
    def monitor_activate(context_id: str, run_id: str) -> dict:
        try:
            return services.monitor_activation.activate(context_id, run_id)
        except MonitorActivationError as exc:
            return {"error": str(exc), "status_code": exc.status_code}

    @mcp.tool()
    def host_web_monitor_close(context_id: str) -> dict:
        require_host()
        services.monitor_activation.close_session(context_id)
        return {"closed": True}

    @mcp.tool()
    def host_web_gallery(context_id: str, component: str, state_image_ids: list[str]) -> dict:
        require_host()
        from engine_agent.web.blueprints.sessions import (
            _artifact_gallery,
            _chat_image_artifacts,
            _interactive_artifacts,
        )
        from engine_agent.core.artifact_accounting import non_overlapping_artifacts

        manifest = repository.list_artifacts(session_id=context_id)
        requested = set(state_image_ids)
        verified = [
            a["artifact_id"]
            for a in manifest
            if a["artifact_id"] in requested
            and artifacts.resolve_artifact(a["artifact_id"]) is not None
        ]
        return {
            "gallery": _artifact_gallery(services, context_id, component),
            "chat_images": _chat_image_artifacts(services, context_id, component),
            "interactive": _interactive_artifacts(services, context_id, component),
            "state_image_ids": verified,
            "artifact_bytes": sum(
                a["size_bytes"]
                for a in non_overlapping_artifacts(a for a in manifest if a["status"] != "trashed")
            ),
        }

    @mcp.tool()
    def host_web_session_sizes(context_ids: list[str]) -> dict:
        require_host()
        from engine_agent.core.artifact_accounting import non_overlapping_artifacts

        sizes = {}
        for context_id in context_ids:
            rows = repository.list_artifacts(session_id=context_id)
            sizes[context_id] = {
                "artifact_bytes": sum(
                    a["size_bytes"]
                    for a in non_overlapping_artifacts(a for a in rows if a["status"] != "trashed")
                ),
                "total_artifact_bytes": sum(
                    a["size_bytes"] for a in non_overlapping_artifacts(rows)
                ),
            }
        return sizes

    @mcp.tool()
    def host_web_artifacts(context_id: str) -> dict:
        require_host()
        return {"items": repository.list_artifacts(session_id=context_id)}

    @mcp.tool()
    def host_web_artifact(artifact_id: str) -> dict:
        require_host()
        resolved = artifacts.resolve_artifact(artifact_id)
        return {"artifact": resolved[1] if resolved else None}

    @mcp.tool()
    def host_web_runs(context_id: str) -> dict:
        require_host()
        return {"items": repository.list_runs(session_id=context_id)}

    @mcp.tool()
    def host_web_run(run_id: str) -> dict:
        require_host()
        return {"run": repository.get_run(run_id)}

    @mcp.tool()
    def viewer_activate(context_id: str, artifact_id: str) -> dict:
        record = artifacts.validate_visualization_artifact(artifact_id, session_id=context_id)
        if not record:
            raise ValueError("本工程上下文没有此可视化产物")
        runtime = container.component_runtime("compressor")
        started = bool(
            runtime.viewer_launcher(port=container.settings.viewer_port, artifact_id=artifact_id)
        )
        if record.get("run_id"):
            repository.add_run_event(
                record["run_id"],
                "presentation_ready" if started else "presentation_unavailable",
                session_id=context_id,
                stage="presentation",
                status="ready" if started else "unavailable",
                detail={
                    "artifact_id": artifact_id,
                    "viewer_status": "ready" if started else "unavailable",
                },
            )
        return {"started": started}

    @mcp.tool()
    def host_web_design_parameters(
        context_id: str, task_id: str, scheme: int, version: int
    ) -> dict:
        require_host()
        context = container.execution_context(session_id=context_id, execution_id="web_design_read")
        return {
            "parameters": container.invoke_component_operation(
                "compressor",
                "read_design_version_params",
                task_id,
                scheme,
                version,
                context=context,
            )
        }
