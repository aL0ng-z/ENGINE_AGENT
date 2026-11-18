"""独立工程 MCP Server 的 Streamable HTTP 装配。"""

import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal

from dotenv import dotenv_values
from fastmcp import FastMCP
from starlette.responses import FileResponse, PlainTextResponse

from engine_agent.composition.container import create_engineering_container
from engine_agent.composition.engineering_web import register_web_tools
from engine_agent.engineering.access import require_host
from engine_agent.engineering.service import EngineeringService
from engine_agent.tooling.mcp import FastMcpToolAdapter, register_specs_with_mcp
from engine_agent.platform.runtime_settings import runtime_settings_payload, save_runtime_settings
from engine_agent.platform.session_trash import SessionTrashManager

_OPERATIONS = frozenset(
    {
        "read_design_version_params",
        "write_versioned_scheme_csv",
        "describe_design_version",
        "resolve_cfd_performance",
        "render_b2b_contour",
        "resolve_design_version_csv",
        "resolve_published_cfd_source_identity",
        "visualize_schemes_versioned",
    }
)


def create_server_app(settings, *, container=None):
    container = container or create_engineering_container(settings)
    service = EngineeringService(container)
    repo = service.repo

    @asynccontextmanager
    async def lifespan(_server):
        try:
            yield {}
        finally:
            await asyncio.to_thread(service.close)

    mcp = FastMCP(
        "EngineAgent Engineering",
        version="1",
        lifespan=lifespan,
        strict_input_validation=True,
        dereference_schemas=False,
    )
    register_specs_with_mcp(service.specs.values(), FastMcpToolAdapter(mcp, service))

    @mcp.tool()
    def context_create(context_id: str | None = None) -> dict:
        """创建或取回同一工程工作区。"""
        return repo.create_context(context_id)

    @mcp.tool()
    def context_get(context_id: str) -> dict:
        """读取工程工作区及当前授权状态。"""
        context = repo.get_context(context_id)
        if not context:
            raise ValueError("未知的工程上下文")
        return context

    @mcp.tool()
    def host_context_status(
        context_id: str,
        status: Literal["active", "archived", "trashed", "restored", "purged"],
        operation_id: str | None = None,
    ) -> dict:
        """归档、回收、恢复或清除宿主会话关联的工程工作区。"""
        require_host()
        with service.lock:
            current = repo.get_context(context_id)
            if operation_id:
                previous = repo.lifecycle_operation(context_id, operation_id)
                if previous is not None:
                    if previous[0] != status:
                        raise ValueError("生命周期操作编号冲突")
                    return previous[1]
            details = {}
            trash = SessionTrashManager(container.runtime_paths, repo)
            if current is None:
                if status != "purged":
                    raise ValueError("未知的工程上下文")
            elif current["status"] != status:
                if status == "trashed":
                    with repo.unit_of_work() as uow:
                        repo._require_idle(uow.connection, context_id)
                    trash.trash(context_id)
                elif status == "purged":
                    details = trash.purge(context_id)
                else:
                    if current["status"] == "trashed":
                        trash.untrash(context_id)
                    if status != "restored":
                        repo.set_context_status(context_id, status)
            result = repo.get_context(context_id) or {"context_id": context_id, "status": "purged", **details}
            if operation_id:
                repo.record_lifecycle_operation(context_id, operation_id, status, result)
            return result

    @mcp.tool()
    def host_set_full_access(context_id: str, enabled: bool) -> dict:
        """宿主更新全自动求解权限。"""
        require_host()
        return repo.set_full_access(context_id, enabled)

    @mcp.tool()
    def host_confirm(context_id: str, call_id: str, approved: bool) -> dict:
        """记录宿主用户对指定工程调用的确认。"""
        require_host()
        return service.confirm(context_id, call_id, approved)

    @mcp.tool()
    def call_get(
        context_id: str, call_id: str | None = None, request_id: str | None = None
    ) -> dict:
        """按调用号或稳定请求号读取工程结果。"""
        return service.envelope(repo.get_call(context_id, call_id=call_id, request_id=request_id))

    @mcp.tool()
    def call_events(context_id: str, call_id: str, after: int = 0) -> dict:
        """按游标读取工程进度。"""
        return {"events": repo.list_call_events(context_id, call_id, after)}

    @mcp.tool()
    def call_cancel(context_id: str, call_id: str) -> dict:
        """取消待执行调用，已运行阶段可以完成。"""
        return service.cancel(context_id, call_id)

    @mcp.tool()
    def run_get(context_id: str, run_id: str) -> dict:
        """读取上下文中的 Run 与来源信息。"""
        record = repo.get_run(run_id)
        if not record or record["session_id"] != context_id:
            raise ValueError("未知的工程运行")
        return record

    @mcp.tool()
    def design_get(context_id: str, design_task_id: str, scheme_index: int, version: int) -> dict:
        """取得指定压气机方案的版本与参数。"""
        context = container.execution_context(session_id=context_id, execution_id="design_get")
        args = (design_task_id, scheme_index, version)
        operations = context.metadata["component_operations"]["compressor"]
        return {
            "design_ref": operations["describe_design_version"](*args),
            "params_22d": operations["read_design_version_params"](*args),
        }

    @mcp.tool()
    def candidate_get(context_id: str, overall_run_id: str, candidate_id: int) -> dict:
        """读取总体候选及部件继承目标。"""
        context = container.execution_context(session_id=context_id, execution_id="candidate_get")
        return {
            "facts": context.metadata["component_operations"]["performance"][
                "load_candidate_facts"
            ](input_refs={"overall_run_id": overall_run_id, "candidate_id": candidate_id})
        }

    @mcp.tool()
    def artifact_list(context_id: str, run_id: str | None = None) -> dict:
        """列举产物、MCP URI 与 HTTP 下载地址。"""
        rows = repo.list_artifacts(session_id=context_id, run_id=run_id)
        return {
            "artifacts": [
                {
                    **r,
                    "uri": "engine-artifact://files/" + r["artifact_id"],
                    "download_url": "/artifacts/" + r["artifact_id"],
                }
                for r in rows
            ]
        }

    def published_file(artifact_id):
        record = repo.get_artifact(artifact_id)
        if (
            not record
            or record["status"] not in {"ready", "published", "available"}
            or record["is_directory"]
        ):
            raise ValueError("未找到已发布的文件产物")
        return container.run_manager.verify_artifact_record(record)

    @mcp.resource("engine-artifact://files/{artifact_id}")
    def read_artifact(artifact_id: str) -> str:
        path = published_file(artifact_id)
        if (
            path.suffix.lower()
            not in {".json", ".csv", ".txt", ".log", ".out", ".dat", ".yaml", ".xml"}
            or path.stat().st_size > 1_048_576
        ):
            raise ValueError("该产物应通过 HTTP 下载")
        return path.read_text(encoding="utf-8-sig")

    @mcp.custom_route("/artifacts/{artifact_id}", methods=["GET"])
    async def download(request):
        try:
            path = await asyncio.to_thread(published_file, request.path_params["artifact_id"])
        except (ValueError, FileNotFoundError):
            return PlainTextResponse("未找到产物", status_code=404)
        return FileResponse(path, filename=path.name)

    @mcp.tool()
    def host_settings_get() -> dict:
        """取得有效工程默认配置。"""
        require_host()
        return runtime_settings_payload(service.settings)

    @mcp.tool()
    def host_settings_update(values: dict) -> dict:
        """保存工程默认配置，为后续调用生效。"""
        require_host()
        with service.lock:
            service.settings = save_runtime_settings(service.settings, values)
            return runtime_settings_payload(service.settings)

    @mcp.tool()
    def host_reload_model() -> dict:
        """重新加载工程优化所用模型配置。"""
        require_host()
        values = dotenv_values(service.settings.project_root / ".env")
        with service.lock:
            keys = {
                "OPENAI_API_KEY": "openai_api_key",
                "OPENAI_MODEL_NAME": "openai_model_name",
                "OPENAI_BASE_URL": "openai_base_url",
            }
            updates = {field: values[key] for key, field in keys.items() if values.get(key)}
            env = {
                **service.settings.environment,
                **{key: values[key] for key in keys if values.get(key)},
            }
            service.settings = replace(service.settings, environment=env, **updates)
        return {"reloaded": True}

    @mcp.tool()
    def host_operation(
        context_id: str,
        execution_id: str,
        turn_id: str,
        component: str,
        name: str,
        args: list[Any],
        kwargs: dict[str, Any],
    ) -> dict:
        """执行固定流程所需的版本化工程操作。"""
        require_host()
        if component != "compressor" or name not in _OPERATIONS:
            raise ValueError("未知的固定流程操作")
        context = container.execution_context(
            session_id=context_id,
            execution_id=execution_id,
            turn_id=turn_id,
            metadata={"settings": service.settings},
        )
        operation = context.metadata["component_operations"][component][name]
        if name == "visualize_schemes_versioned":
            if len(args) > 2:
                args[2] = {int(k): v for k, v in args[2].items()}
            for key in ("scheme_versions", "legacy_references"):
                if key in kwargs:
                    kwargs[key] = {int(k): v for k, v in kwargs[key].items()}
        if name in {
            "write_versioned_scheme_csv",
            "visualize_schemes_versioned",
            "render_b2b_contour",
        }:
            value = service.worker.submit(operation, *args, **kwargs).result()
        else:
            value = operation(*args, **kwargs)
        return {"value": str(value) if isinstance(value, Path) else value}

    register_web_tools(mcp, container)
    return mcp.http_app(path="/mcp", stateless_http=True)
