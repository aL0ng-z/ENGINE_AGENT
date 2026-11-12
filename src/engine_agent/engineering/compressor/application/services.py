"""压气机请求级应用服务（PLAN.md Phase 11D，从 component.py 原样下移）。

``CompressorServices`` 以类型化方法取代 ``metadata["component_operations"][name]``
字符串服务定位；``operations()`` 保留字符串投影仅供旧 ``invoke_component_operation``
adapter 使用。函数体与相对/绝对导入逐字保留，仅将捕获变量改为 ``self.*``。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
import hashlib
from pathlib import Path
from types import MappingProxyType
from typing import Any

from engine_agent.engineering.compressor.cfd.performance import (
    resolve_cfd_performance_artifact,
    resolve_latest_cfd_performance_artifact,
)
from engine_agent.engineering.compressor.context import (
    CompressorRuntime,
    current_compressor_runtime,
)
from engine_agent.engineering.compressor.design.references import (
    describe_design_version as describe_design_version_reference,
    read_design_version_params as read_design_version_parameters,
    resolve_design_version_csv as resolve_design_version_csv_path,
)
from engine_agent.engineering.compressor.domain.identity import COMPONENT_ID
from engine_agent.engineering.compressor.geometry.step import save_versioned_scheme_csv
from engine_agent.engineering.compressor.run_lifecycle import invoke_managed_operation
from engine_agent.engineering.turbomachinery_postprocess import (
    public_image_payloads,
    render_b2b_contours,
    request_from_payload,
)
from engine_agent.tooling.contracts import ExecutionContext


def build_compressor_services(runtime: CompressorRuntime) -> "CompressorServices":
    """构建压气机类型化请求级服务。"""

    return CompressorServices(runtime)


class CompressorServices:
    """压气机请求级非 ToolSpec 服务的类型化集合。"""

    def __init__(self, runtime: CompressorRuntime) -> None:
        self.runtime = runtime

    def _run_manager(self, execution: ExecutionContext) -> Any:
        manager = execution.metadata.get("run_manager")
        if manager is None:
            raise RuntimeError("design artifact operations require a RunManager")
        return manager

    def bind_tool_inputs(self, execution: ExecutionContext, *, spec, payload, input_refs):
        """原生适配器先解析来源，再交给正式 registry 做完整 Pydantic 校验。"""
        from ..run_lifecycle import _bind_source_design, _resolve_design_csv_input

        context = replace(execution, metadata={**execution.metadata, "input_refs": input_refs})
        partial = spec.input_model.model_construct(**dict(payload))
        partial, context = _bind_source_design(self.runtime, spec, partial, context)
        partial, _context = _resolve_design_csv_input(self.runtime, partial, context)
        return partial.model_dump(mode="python", exclude_unset=True)

    def resolve_design_version_csv(
        self,
        execution: ExecutionContext,
        task_id: str,
        scheme_idx: int,
        version: int,
        *,
        legacy_reference: str | None = None,
    ):
        return resolve_design_version_csv_path(
            self.runtime,
            self._run_manager(execution),
            task_id,
            scheme_idx,
            version,
            session_id=execution.session_id,
            legacy_reference=legacy_reference,
        )

    def resolve_published_cfd_source_identity(
        self,
        execution: ExecutionContext,
        task_id: str,
        scheme_idx: int,
        version: int,
    ) -> dict[str, Any] | None:
        from engine_agent.engineering.compressor.characteristic.service import (
            resolve_published_cfd_source_identity as resolve_source,
        )

        with self.runtime.bind(execution):
            return resolve_source(task_id, scheme_idx, version)

    def resolve_cfd_performance(
        self,
        execution: ExecutionContext,
        *,
        run_id: str | None = None,
        artifact_reference: str | None = None,
        design_task_id: str | None = None,
        scheme_index: int | None = None,
        design_version: int | None = None,
    ) -> dict[str, float]:
        """Resolve current or legacy CFD performance through trusted run artifacts."""

        manager = self._run_manager(execution)
        if run_id is not None:
            return resolve_cfd_performance_artifact(
                manager,
                session_id=execution.session_id,
                run_id=run_id,
                artifact_reference=artifact_reference,
            )
        if not design_task_id or scheme_index is None or design_version is None:
            raise ValueError(
                "legacy CFD performance lookup requires design task, scheme, and version"
            )
        return resolve_latest_cfd_performance_artifact(
            manager,
            session_id=execution.session_id,
            design_task_id=design_task_id,
            scheme_index=scheme_index,
            design_version=design_version,
        )

    def read_design_version_params(
        self,
        execution: ExecutionContext,
        task_id: str,
        scheme_idx: int,
        version: int,
        *,
        legacy_reference: str | None = None,
    ) -> list[float]:
        return read_design_version_parameters(
            self.runtime,
            self._run_manager(execution),
            task_id,
            scheme_idx,
            version,
            session_id=execution.session_id,
            legacy_reference=legacy_reference,
        )

    def describe_design_version(
        self,
        execution: ExecutionContext,
        task_id: str,
        scheme_idx: int,
        version: int,
        *,
        legacy_reference: str | None = None,
    ) -> dict[str, Any]:
        return describe_design_version_reference(
            self.runtime,
            self._run_manager(execution),
            task_id,
            scheme_idx,
            version,
            session_id=execution.session_id,
            legacy_reference=legacy_reference,
        )

    def write_versioned_scheme_csv(
        self,
        execution: ExecutionContext,
        *args: Any,
        **kwargs: Any,
    ) -> str:
        task_id = args[0] if len(args) > 0 else kwargs.get("task_id")
        scheme_idx = args[1] if len(args) > 1 else kwargs.get("scheme_idx")
        version = args[2] if len(args) > 2 else kwargs.get("version")
        identity = {
            "design_task_id": task_id,
            "scheme_index": scheme_idx,
            "design_version": version,
        }
        return invoke_managed_operation(
            self.runtime,
            execution,
            name="write_versioned_scheme_csv",
            kind="design",
            identity=identity,
            operation=lambda _managed: save_versioned_scheme_csv(*args, **kwargs),
        )

    def visualize_schemes_versioned(
        self,
        execution: ExecutionContext,
        *args: Any,
        **kwargs: Any,
    ) -> dict[str, Any]:
        from engine_agent.engineering.compressor.visualization.service import (
            visualize_schemes_versioned as operation,
        )

        task_id = args[0] if len(args) > 0 else kwargs.get("task_id")
        schemes = tuple(args[1] if len(args) > 1 else kwargs.get("scheme_indices", ()))
        versions = args[2] if len(args) > 2 else kwargs.get("scheme_versions", {})
        legacy_references = kwargs.get("legacy_references", {})
        first_scheme = int(next(iter(schemes), 1))
        first_version = int(versions.get(first_scheme, 1))
        resolved_csv_paths: dict[int, Any] = {}
        for scheme in schemes:
            normalized_scheme = int(scheme)
            resolved_csv_paths[normalized_scheme] = resolve_design_version_csv_path(
                self.runtime,
                self._run_manager(execution),
                task_id,
                normalized_scheme,
                int(versions.get(normalized_scheme, 1)),
                session_id=execution.session_id,
                legacy_reference=legacy_references.get(normalized_scheme),
            )
        identity = {
            "design_task_id": task_id,
            "scheme_index": first_scheme,
            "design_version": first_version,
        }
        return invoke_managed_operation(
            self.runtime,
            execution,
            name="visualize_schemes_versioned",
            kind="visualization_batch_versioned",
            identity=identity,
            operation=lambda managed: operation(
                task_id,
                schemes,
                versions,
                runtime=current_compressor_runtime(),
                context=managed,
                resolved_csv_paths=resolved_csv_paths,
                generation_id=kwargs.get("generation_id"),
            ),
        )

    def visualize_schemes_from_csv(
        self,
        execution: ExecutionContext,
        *args: Any,
        **kwargs: Any,
    ) -> dict[str, Any]:
        from engine_agent.engineering.compressor.visualization.service import (
            visualize_schemes_from_csv as operation,
        )

        csv_path = args[0] if len(args) > 0 else kwargs.get("csv_path", "")
        schemes = args[1] if len(args) > 1 else kwargs.get("scheme_indices", ())
        first_scheme = int(next(iter(schemes), 1))
        digest = hashlib.sha256(f"{execution.execution_id}|{csv_path}".encode("utf-8")).hexdigest()[
            :12
        ]
        identity = {
            "design_task_id": f"task_19700101_000000_csv_{digest}",
            "scheme_index": first_scheme,
            "design_version": 1,
        }
        return invoke_managed_operation(
            self.runtime,
            execution,
            name="visualize_schemes_from_csv",
            kind="visualization_batch_csv",
            identity=identity,
            operation=lambda managed: operation(
                *args,
                runtime=current_compressor_runtime(),
                context=managed,
                **kwargs,
            ),
        )

    def render_b2b_contour(
        self,
        execution: ExecutionContext,
        *,
        task_id: str | None,
        scheme_index: int,
        version: int,
        variable_keys: Iterable[str],
        spans: Iterable[float],
        source_text: str = "",
        source_run_id: str | None = None,
    ) -> dict[str, Any]:
        """Render span contours from the latest trusted CFD result only."""

        from engine_agent.engineering.turbomachinery_postprocess import (
            public_image_payloads,
            render_b2b_contours,
            request_from_payload,
        )

        manager = self._run_manager(execution)
        source_identity = None
        result_path: Path | None = None
        if task_id and not source_run_id:
            source_identity = self.resolve_published_cfd_source_identity(
                execution,
                task_id,
                int(scheme_index),
                int(version),
            )
        if isinstance(source_identity, Mapping):
            artifact_id = source_identity.get("artifact_id")
            result_name = source_identity.get("result_file")
            if isinstance(artifact_id, str) and isinstance(result_name, str):
                artifact = manager.repository.get_artifact(artifact_id)
                if artifact is not None:
                    source_root = Path(manager.verify_artifact_record(artifact)).resolve()
                    candidate = (
                        source_root
                        if source_root.is_file()
                        else (source_root / result_name).resolve()
                    )
                    if source_root.is_dir():
                        try:
                            candidate.relative_to(source_root)
                        except ValueError as exc:
                            raise RuntimeError("CFD 结果文件超出已发布 Artifact 范围") from exc
                    if candidate.is_file() and candidate.suffix.casefold() == ".res":
                        result_path = candidate

        if result_path is None:
            repository = manager.repository
            explicit = repository.get_run(source_run_id) if source_run_id else None
            if source_run_id and not isinstance(explicit, Mapping):
                raise RuntimeError("明确指定的 CFD 来源运行不存在")
            runs = (
                [explicit]
                if isinstance(explicit, Mapping)
                else list(repository.list_runs(session_id=execution.session_id))
            )
            eligible: list[Mapping[str, Any]] = []
            for record in runs:
                if not isinstance(record, Mapping):
                    continue
                metadata = record.get("metadata")
                metadata = metadata if isinstance(metadata, Mapping) else {}
                kind = str(record.get("kind") or "").casefold()
                if (
                    record.get("session_id") != execution.session_id
                    or record.get("status") not in {"succeeded", "recovered"}
                    or not (
                        kind in {"cfd", "compressor_cfd", "compressor_simulation"}
                        or (
                            metadata.get("component_id") == COMPONENT_ID
                            and metadata.get("analysis_type") == "cfd"
                        )
                    )
                ):
                    continue
                eligible.append(record)
            eligible.sort(
                key=lambda record: (
                    record.get("scheme_index") == int(scheme_index),
                    record.get("design_version") == int(version),
                    record.get("finished_at")
                    or record.get("updated_at")
                    or record.get("created_at")
                    or "",
                    str(record.get("run_id") or ""),
                ),
                reverse=True,
            )
            for record in eligible:
                verified: list[tuple[Any, Path]] = []
                for artifact in repository.list_artifacts(run_id=record["run_id"]):
                    if artifact.get("status") not in {
                        "ready",
                        "published",
                        "available",
                    }:
                        continue
                    try:
                        artifact_path = Path(manager.verify_artifact_record(artifact)).resolve()
                    except (OSError, TypeError, ValueError):
                        continue
                    if artifact_path.is_file() and artifact_path.suffix.casefold() == ".res":
                        verified.append((artifact, artifact_path))
                if not verified:
                    continue
                verified.sort(
                    key=lambda item: (
                        "design_point" in item[1].as_posix().casefold(),
                        "centrifugal" in item[1].name.casefold(),
                        item[1].name.casefold(),
                    ),
                    reverse=True,
                )
                artifact, result_path = verified[0]
                source_identity = {
                    "run_id": record.get("run_id"),
                    "artifact_id": artifact.get("artifact_id"),
                    "design_task_id": record.get("design_task_id"),
                    "scheme_index": record.get("scheme_index"),
                    "design_version": record.get("design_version"),
                    "result_file": result_path.name,
                }
                break

        if result_path is None or not isinstance(source_identity, Mapping):
            raise RuntimeError("当前会话没有可用于后处理的已发布压气机 CFD .res 结果")

        task_id = str(source_identity.get("design_task_id") or task_id or execution.execution_id)
        scheme_index = int(source_identity.get("scheme_index") or scheme_index)
        version = int(source_identity.get("design_version") or version)

        request = request_from_payload(
            variable_keys=tuple(variable_keys),
            spans=tuple(spans),
            source_text=source_text,
        )
        identity = {
            "design_task_id": task_id,
            "scheme_index": int(scheme_index),
            "design_version": int(version),
        }

        def operation(managed: ExecutionContext) -> dict[str, Any]:
            managed.report(
                type="simulation_progress",
                stage="simulation_step",
                progress=10,
                message="正在读取已有 CFX 结果并生成二维叶高云图",
                component_id=COMPONENT_ID,
                analysis_type="postprocess",
                target_task="b2b_postprocess",
                source_run_id=source_identity.get("run_id"),
            )
            scratch = Path(managed.metadata["run_scratch_root"]) / "b2b_postprocess"
            rendered = render_b2b_contours(
                component_id=COMPONENT_ID,
                result_file=result_path,
                output_dir=scratch,
                request=request,
                cfx_post_executable=Path(
                    self.runtime.settings.cfx_post_executable
                    or r"C:\Program Files\ANSYS Inc\v212\CFX\bin\cfx5post.exe"
                ),
                command_runner=self.runtime.command_runner,
                timeout_seconds=self.runtime.settings.command_timeout_seconds,
            )
            entries: list[dict[str, Any]] = []
            public_metadata = public_image_payloads(rendered.images)
            for image, image_metadata in zip(rendered.images, public_metadata, strict=True):
                image_url = managed.publish_artifact(
                    image.path,
                    category="b2b_contour",
                    name=image.path.name,
                )
                label = f"方案{scheme_index} · {image.span * 100:g}%叶高 · {image.label_zh}"
                entry = {
                    **image_metadata,
                    "image_path": image_url,
                    "label": label,
                    "scheme_index": int(scheme_index),
                    "version": int(version),
                }
                entries.append(entry)
                managed.report(
                    type="visualization",
                    stage="visualization_image",
                    progress=90,
                    message=f"{label}已生成",
                    component_id=COMPONENT_ID,
                    analysis_type="postprocess",
                    target_task="b2b_postprocess",
                    image_path=image_url,
                    label=label,
                    display_target="chat_only",
                    scheme_index=int(scheme_index),
                    version=int(version),
                    source_run_id=source_identity.get("run_id"),
                )
            manifest_url = managed.publish_artifact(
                rendered.manifest_path,
                category="b2b_contour_metadata",
                name=rendered.manifest_path.name,
            )
            return {
                "status": "success",
                "component_id": COMPONENT_ID,
                "run_id": managed.run_context.run_id if managed.run_context else None,
                "source_run_id": source_identity.get("run_id"),
                "source_result_name": rendered.source_result_name,
                "scheme_index": int(scheme_index),
                "version": int(version),
                "analysis_type": "postprocess",
                "target_task": "b2b_postprocess",
                "solver_started": False,
                "elapsed_seconds": rendered.elapsed_seconds,
                "images": entries,
                "visualization_path": entries[0]["image_path"],
                "result_image_path": entries[0]["image_path"],
                "metadata_path": manifest_url,
                "message": f"已从现有 CFD 结果生成 {len(entries)} 张二维叶高云图。",
            }

        return invoke_managed_operation(
            self.runtime,
            execution,
            name="render_b2b_contour",
            kind="b2b_postprocess",
            identity=identity,
            operation=operation,
        )

    def operations(self) -> Mapping[str, Callable[..., Any]]:
        """字符串服务定位器兼容投影（invoke_component_operation adapter）。"""

        return MappingProxyType(
            {
                "bind_tool_inputs": self.bind_tool_inputs,
                "write_versioned_scheme_csv": self.write_versioned_scheme_csv,
                "resolve_design_version_csv": self.resolve_design_version_csv,
                "resolve_published_cfd_source_identity": self.resolve_published_cfd_source_identity,
                "resolve_cfd_performance": self.resolve_cfd_performance,
                "read_design_version_params": self.read_design_version_params,
                "describe_design_version": self.describe_design_version,
                "visualize_schemes_versioned": self.visualize_schemes_versioned,
                "visualize_schemes_from_csv": self.visualize_schemes_from_csv,
                "render_b2b_contour": self.render_b2b_contour,
            }
        )


__all__ = ["CompressorServices", "build_compressor_services"]
