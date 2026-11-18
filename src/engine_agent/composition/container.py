"""EngineAgent 的唯一应用装配根（Composition Root）。"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
import os
from types import MappingProxyType
from typing import Any, ContextManager, TYPE_CHECKING

from engine_agent.composition.startup import StartupCoordinator
from engine_agent.platform.artifacts import ArtifactCategory, RuntimeArtifactStore
from engine_agent.platform.paths import RuntimePaths
from engine_agent.platform.run_manager import RunManager
from engine_agent.platform.runtime_owner import RuntimeOwner
from engine_agent.platform.settings import Settings, load_project_settings
from engine_agent.tooling.contracts import (
    CancellationToken,
    ComponentModule,
    ExecutionContext,
    ProgressSink,
    TaskResult,
)
from engine_agent.tooling.registry import ToolRegistry

if TYPE_CHECKING:
    from engine_agent.agents.session import SessionRegistry
    from engine_agent.engineering.compressor.context import CompressorRuntime


@dataclass(frozen=True, slots=True)
class ApplicationContainer:
    """Web、CLI 与 Agent 共享的对象化应用依赖。"""

    settings: Settings
    runtime_paths: RuntimePaths
    session_repository: Any
    run_manager: RunManager
    artifact_store: RuntimeArtifactStore
    session_registry: SessionRegistry | None
    tool_registry: ToolRegistry
    component_runtimes: Mapping[str, Any]
    component_operations: Mapping[str, Mapping[str, Callable[..., Any]]]
    runtime_owner: RuntimeOwner | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "component_runtimes",
            MappingProxyType(dict(self.component_runtimes)),
        )
        object.__setattr__(
            self,
            "component_operations",
            MappingProxyType(
                {
                    component_id: MappingProxyType(dict(operations))
                    for component_id, operations in self.component_operations.items()
                }
            ),
        )

    @property
    def registry(self) -> ToolRegistry:
        """供只关心工具调用的上层使用的简洁别名。"""

        return self.tool_registry

    @property
    def components(self) -> Mapping[str, ComponentModule]:
        return self.tool_registry.components

    def component_runtime(self, component_id: str) -> Any:
        """显式取得一个已注册组件的容器私有 runtime。"""

        try:
            return self.component_runtimes[component_id]
        except KeyError as exc:
            raise KeyError(f"未注册组件 runtime: {component_id!r}") from exc

    def close(self) -> None:
        """Release container-owned optional servers and background resources."""

        try:
            for runtime in self.component_runtimes.values():
                close_monitors = getattr(
                    getattr(runtime, "monitor_launcher", None), "close_all", None
                )
                if callable(close_monitors):
                    close_monitors()
        finally:
            if self.runtime_owner is not None:
                self.runtime_owner.close()

    def execution_context(
        self,
        *,
        session_id: str,
        execution_id: str | None = None,
        turn_id: str | None = None,
        run_context: Any | None = None,
        task_id: str | None = None,
        progress_sink: ProgressSink | None = None,
        cancellation_token: CancellationToken | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> ExecutionContext:
        if execution_id is None:
            execution_id = task_id
        elif task_id is not None and task_id != execution_id:
            raise ValueError("task_id compatibility alias must equal execution_id")
        if execution_id is None:
            raise ValueError("execution_id must be provided")
        context_holder: dict[str, ExecutionContext] = {}

        def bind_operation(operation: Callable[..., Any]) -> Callable[..., Any]:
            def invoke(*args: Any, **kwargs: Any) -> Any:
                return operation(context_holder["execution"], *args, **kwargs)

            return invoke

        bound_operations = MappingProxyType(
            {
                component_id: MappingProxyType(
                    {name: bind_operation(operation) for name, operation in operations.items()}
                )
                for component_id, operations in self.component_operations.items()
            }
        )
        context_metadata: dict[str, Any] = {
            "settings": self.settings,
            "component_operations": bound_operations,
        }
        context_metadata.update(dict(metadata or {}))
        context_metadata.setdefault("session_repository", self.session_repository)
        context_metadata.setdefault("run_manager", self.run_manager)
        arguments: dict[str, Any] = {
            "session_id": session_id,
            "task_id": task_id,
            "artifact_store": self.artifact_store,
            "metadata": context_metadata,
        }
        arguments.pop("task_id", None)
        arguments["execution_id"] = execution_id
        arguments["turn_id"] = turn_id or execution_id
        arguments["run_context"] = run_context
        if progress_sink is not None:
            arguments["progress_sink"] = progress_sink
        if cancellation_token is not None:
            arguments["cancellation_token"] = cancellation_token
        context = ExecutionContext(**arguments)
        context_holder["execution"] = context
        return context

    def invoke_registered_tool(
        self,
        component_id: str,
        tool_name: str,
        payload: Mapping[str, Any],
        *,
        context: ExecutionContext,
    ) -> TaskResult:
        """通过显式 ``component/tool`` 边界调用一个已装配工具。"""

        return self.tool_registry.invoke(component_id, tool_name, payload, context)

    def invoke_component_operation(
        self,
        component_id: str,
        operation_name: str,
        *args: Any,
        context: ExecutionContext,
        **kwargs: Any,
    ) -> Any:
        """显式调用一个请求级、非 ToolSpec 的组件服务。"""

        try:
            operation = self.component_operations[component_id][operation_name]
        except KeyError as exc:
            raise KeyError(f"未注册组件操作: {component_id}/{operation_name}") from exc
        return operation(context, *args, **kwargs)

    def agent_execution_scope(
        self,
        *,
        session_id: str,
        execution_id: str | None = None,
        turn_id: str | None = None,
        run_context: Any | None = None,
        task_id: str | None = None,
        progress_sink: ProgressSink | None = None,
        cancellation_token: CancellationToken | None = None,
        metadata: Mapping[str, Any] | None = None,
    ) -> ContextManager[Any]:
        """组合并绑定一次完整的 Agent 工具执行上下文。"""

        from engine_agent.agents.session import use_session_registry
        from engine_agent.tooling.adapters.agent_execution import (
            bind_tool_execution,
            new_execution_task_id,
        )

        def record_optimization_token_usage(
            input_tokens: int,
            output_tokens: int,
            caller: str,
            task_label: str,
        ) -> None:
            self.session_registry.get(session_id).record_token_usage(
                input_tokens,
                output_tokens,
                caller=caller,
                task_label=task_label,
            )

        execution_metadata = dict(metadata or {})
        execution_metadata.setdefault(
            "optimization_token_reporter",
            record_optimization_token_usage,
        )
        task_id = execution_id or task_id or new_execution_task_id("agent")
        context = self.execution_context(
            session_id=session_id,
            turn_id=turn_id or task_id,
            run_context=run_context,
            task_id=task_id or new_execution_task_id("agent"),
            progress_sink=progress_sink,
            cancellation_token=cancellation_token,
            metadata=execution_metadata,
        )

        @contextmanager
        def execution_scope():
            with use_session_registry(self.session_registry):
                with bind_tool_execution(self.tool_registry, context) as execution:
                    yield execution

        return execution_scope()


def _load_settings(
    settings: Settings | None,
    *,
    environ: Mapping[str, str] | None,
    project_root: str | os.PathLike[str] | None,
) -> Settings:
    if settings is not None and (environ is not None or project_root is not None):
        raise ValueError("pass either settings or environment/project_root overrides")
    return settings or load_project_settings(environ, project_root=project_root)


def _build_viewer_launcher(
    settings: Settings,
    runtime_paths: RuntimePaths,
    *,
    repository: Any,
) -> Callable[..., Any]:
    """在应用边界惰性取得 Viewer launcher 闭包。"""

    from engine_agent.viewer.launcher import build_packaged_viewer_launcher

    return build_packaged_viewer_launcher(
        settings,
        runtime_paths,
        repository=repository,
    )


def _build_monitor_launcher(
    settings: Settings,
    *,
    stop_request: Callable[..., Any],
) -> Callable[..., Any]:
    """在应用边界惰性取得 CFD monitor launcher 闭包。"""

    from engine_agent.web.cfd_monitor_launcher import (
        build_packaged_cfd_monitor_launcher,
    )

    return build_packaged_cfd_monitor_launcher(
        settings,
        stop_request=stop_request,
    )


def create_application_container(
    settings: Settings | None = None,
    *,
    environ: Mapping[str, str] | None = None,
    project_root: str | os.PathLike[str] | None = None,
    viewer_launcher: Callable[..., Any] | None = None,
    monitor_launcher: Callable[..., Any] | None = None,
    recover_runtime: bool = False,
) -> ApplicationContainer:
    """构建仅注册当前压气机对象的隔离应用容器。

    ``recover_runtime`` 只应由拥有运行编排权的 Web 进程启用。只读或
    独立批处理 CLI 仍可复用同一装配根，但不得把 Web 的活动运行标为中断。
    """

    configured = _load_settings(
        settings,
        environ=environ,
        project_root=project_root,
    )

    return _build_container(
        configured, viewer_launcher, monitor_launcher, recover_runtime, engineering=False
    )


def create_engineering_container(settings: Settings) -> ApplicationContainer:
    """由工程服务持有组件、求解进程和工程数据库。"""
    return _build_container(settings, None, None, True, engineering=True)


def _build_container(
    configured, viewer_launcher, monitor_launcher, recover_runtime, *, engineering
):
    from engine_agent.engineering.compressor.component import (
        build_compressor_component,
    )
    from engine_agent.engineering.combustion import build_combustion_component
    from engine_agent.engineering.performance import build_performance_component
    from engine_agent.engineering.performance.runtime import (
        default_engine_cutaway_image_path,
    )
    from engine_agent.engineering.turbine import build_turbine_component
    from engine_agent.engineering.turbine.component import (
        request_turbine_stop_details,
    )

    if engineering:
        runtime_paths = RuntimePaths.for_engineering(configured)
        configured = replace(configured, data_dir=runtime_paths.data_dir)
    else:
        runtime_paths = RuntimePaths.from_settings(configured)
    runtime_owner = RuntimeOwner.acquire(runtime_paths.data_dir) if recover_runtime else None
    try:
        runtime_paths.ensure_layout()
        if engineering:
            from engine_agent.engineering.storage import EngineeringRepository
            from engine_agent.platform.maintenance import StorageMaintenance

            session_repository = EngineeringRepository(
                runtime_paths.state_db, runtime_root=runtime_paths.data_dir
            )
            run_manager = RunManager(runtime_paths, session_repository)
            session_repository.mark_running_interrupted()
            StorageMaintenance(
                runtime_paths, session_repository, run_manager=run_manager
            ).reconcile()
            session_repository.recover_calls()
            session_registry = None
        else:
            from engine_agent.agents.session import SessionRegistry, SqliteSessionRepository

            session_repository = SqliteSessionRepository(
                runtime_paths.state_db,
                runtime_root=runtime_paths.data_dir,
            )
            run_manager = RunManager(runtime_paths, session_repository)
            if recover_runtime:
                StartupCoordinator(
                    runtime_paths,
                    session_repository,
                    run_manager=run_manager,
                    owner=runtime_owner,
                ).recover()
            max_instances = max(
                1,
                int(
                    configured.environment_value(
                        "ENGINE_AGENT_MAX_MEMORY_INSTANCES",
                        "100",
                    )
                    or "100"
                ),
            )
            session_registry = SessionRegistry(
                session_repository,
                max_instances=max_instances,
            )

        runtime_holder: dict[str, Any] = {}

        def request_stop(
            session_id: str | None = None,
            scheme_index: int | None = None,
            run_id: str | None = None,
        ) -> Any:
            if run_id:
                record = session_repository.get_run(run_id)
                if isinstance(record, Mapping) and str(record.get("kind") or "") in {
                    "turbine_simulation",
                    "turbine_characteristic",
                }:
                    turbine_runtime = runtime_holder.get("turbine")
                    if turbine_runtime is None:
                        raise RuntimeError("涡轮 runtime 尚未完成装配")
                    return request_turbine_stop_details(
                        turbine_runtime,
                        session_repository,
                        session_id=session_id,
                        run_id=run_id,
                    )
            runtime = runtime_holder.get("compressor")
            if runtime is None:
                raise RuntimeError("压气机 runtime 尚未完成装配")
            summary = runtime.simulation_controller.request_stop_details(
                session_id=session_id,
                scheme_index=scheme_index,
                run_id=run_id,
            )
            return {
                "matched_stop_handles": summary.matched_count,
                "matched_run_ids": list(summary.matched_run_ids),
                "stop_state": summary.stop_state,
                "stop_confirm_timeout_seconds": (runtime.settings.cfx_stop_confirm_timeout_seconds),
            }

        selected_monitor_launcher = (
            _build_monitor_launcher(configured, stop_request=request_stop)
            if monitor_launcher is None
            else monitor_launcher
        )
        compressor_built = build_compressor_component(
            configured,
            runtime_paths,
            viewer_launcher=viewer_launcher,
            monitor_launcher=selected_monitor_launcher,
        )
        runtime_holder["compressor"] = compressor_built.runtime
        if viewer_launcher is None:
            compressor_built.runtime.viewer_launcher = _build_viewer_launcher(
                configured,
                runtime_paths,
                repository=session_repository,
            )

        performance_built = build_performance_component(
            configured,
            runtime_paths,
            image_path=default_engine_cutaway_image_path(),
        )
        turbine_built = build_turbine_component(
            configured,
            runtime_paths,
            monitor_launcher=selected_monitor_launcher,
            viewer_launcher=compressor_built.runtime.viewer_launcher,
        )
        runtime_holder["turbine"] = turbine_built.runtime
        combustion_built = build_combustion_component(configured, runtime_paths)

        registry = ToolRegistry()
        for component in (
            compressor_built,
            performance_built,
            turbine_built,
            combustion_built,
        ):
            registry.register_component(component.module)
        return ApplicationContainer(
            runtime_owner=runtime_owner,
            settings=configured,
            runtime_paths=runtime_paths,
            session_repository=session_repository,
            run_manager=run_manager,
            artifact_store=RuntimeArtifactStore(
                runtime_paths,
                session_repository,
                run_manager,
                component_categories={
                    "geometry": ArtifactCategory(
                        compressor_built.runtime.paths.geometry_dir,
                        "/geometry_generate",
                    )
                },
            ),
            session_registry=session_registry,
            tool_registry=registry,
            component_runtimes={
                "compressor": compressor_built.runtime,
                "performance": performance_built.runtime,
                "turbine": turbine_built.runtime,
                "combustion": combustion_built.runtime,
            },
            component_operations={
                "compressor": compressor_built.operations,
                "performance": performance_built.operations,
                "turbine": turbine_built.operations,
                "combustion": combustion_built.operations,
            },
        )
    except BaseException:
        if runtime_owner is not None:
            runtime_owner.close()
        raise


__all__ = ["ApplicationContainer", "create_application_container"]
