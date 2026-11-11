"""压气机独立参数生成与现有 geomTurbo 导入工具。"""

from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from engine_agent.engineering.geometry_references import resolve_geometry_reference
from engine_agent.tooling.contracts import ExecutionCancelled, TaskResult, TaskStatus, ToolSpec

from .assembly import parse_centrifugal_assembly
from .step import generate_geometry_from_params


class CompressorGeometryInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    params_22d: list[float] = Field(min_length=22, max_length=22)
    scheme_name: str = Field(default="custom", pattern=r"^[A-Za-z0-9_-]{1,64}$")


class CompressorGeometryImportInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    geomturbo_path: str = Field(min_length=1)


def build_tool_specs(runtime):
    def generate(payload, context):
        generated = generate_geometry_from_params(payload.params_22d, payload.scheme_name)
        if generated.get("status") != "success":
            return TaskResult(
                TaskStatus.ERROR, message=generated.get("message", "几何生成失败"), data=generated
            )
        geometry = context.publish_artifact(Path(generated["geomturbo_file"]), category="geometry")
        return TaskResult(
            TaskStatus.SUCCESS,
            message="压气机几何已生成，尚未绘图或求解",
            data={
                **generated,
                "geometry_reference": geometry,
                "params_22d": payload.params_22d,
                "solver_started": False,
            },
            artifacts={"geometry": geometry},
        )

    def import_geometry(payload, context):
        try:
            source = resolve_geometry_reference(
                payload.geomturbo_path, context, component="compressor"
            )
            assembly = parse_centrifugal_assembly(str(source))
            reference = context.publish_artifact(source, category="geometry")
            return TaskResult(
                TaskStatus.SUCCESS,
                message="现有压气机几何已导入，原文件未修改",
                data={
                    "geometry_reference": reference,
                    "source_name": source.name,
                    "compatibility": {
                        "assembly_schema": assembly["schema_version"],
                        "components": assembly["component_order"],
                    },
                    "solver_started": False,
                },
                artifacts={"geometry": reference},
            )
        except ExecutionCancelled:
            raise
        except (ValueError, OSError) as exc:
            return TaskResult(TaskStatus.ERROR, message=str(exc), data={"error": str(exc)})

    return (
        ToolSpec(
            "compressor_geometry_tool",
            "compressor",
            "geometry",
            CompressorGeometryInput,
            generate,
            "将完整22维参数原值生成geomTurbo几何；不调用设计模型、不绘图、不求解。",
        ),
        ToolSpec(
            "compressor_geometry_import_tool",
            "compressor",
            "geometry",
            CompressorGeometryImportInput,
            import_geometry,
            "复制用户明确指定的现有geomTurbo为受管理几何Artifact，读取兼容性；保留源文件。",
        ),
    )
