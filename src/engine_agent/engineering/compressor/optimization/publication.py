"""正式优化工具提交不可变方案版本；旧智能体仅消费提交后的引用。"""

from __future__ import annotations

from dataclasses import replace

from ..application.services import CompressorServices
from engine_agent.tooling.contracts import ExecutionCancelled


def publish_optimization_versions(runtime, context, values, result):
    if not result.get("success") or context.run_context is None:
        return result
    manager = context.metadata.get("run_manager")
    if manager is None:
        return result
    identity = context.run_context
    task_id, scheme = identity.design_task_id, identity.scheme_index
    source_version = values.design_version
    # 每个版本沿用现有独立 design Run 发布，避免与优化历史共用一个可变目录。
    child_context = replace(
        context,
        run_context=None,
        metadata={
            **context.metadata,
            "design_version_provenance": {
                "source_optimization_run_id": identity.run_id,
                "source_version": source_version,
            },
        },
    )
    services = CompressorServices(runtime)

    def registered_versions():
        return [
            int(item["design_version"])
            for item in manager.repository.list_artifacts(session_id=context.session_id)
            if item.get("design_task_id") == task_id
            and item.get("scheme_index") == scheme
            and item.get("kind") == "design_version"
            and item.get("status") in {"ready", "published", "available"}
        ]

    existing = registered_versions()
    if source_version not in existing:
        if existing:
            raise ValueError("优化来源版本不存在")
        services.write_versioned_scheme_csv(
            child_context, task_id, scheme, source_version, values.params_22d
        )
        existing = [source_version]
    next_version = max(existing) + 1
    committed = []
    algorithms = [dict(item) for item in result.get("algorithm_results", ())]
    if not algorithms:
        algorithms = [
            {
                "algorithm": result.get("selected_algorithm", result.get("algorithm")),
                "status": "success",
                "optimized_design": result["optimized_design"],
                "feasible": result.get("feasible", True),
            }
        ]
    for item in algorithms:
        if item.get("status") != "success" or (
            result.get("constraint_mode") == "hard" and not item.get("feasible")
        ):
            continue
        try:
            version_context = replace(
                child_context,
                metadata={
                    **child_context.metadata,
                    "design_version_provenance": {
                        **child_context.metadata["design_version_provenance"],
                        "algorithm": item["algorithm"],
                    },
                },
            )
            services.write_versioned_scheme_csv(
                version_context, task_id, scheme, next_version, item["optimized_design"]
            )
            reference = services.describe_design_version(
                child_context, task_id, scheme, next_version
            )
        except ExecutionCancelled:
            raise
        except Exception as exc:
            item.update(status="error", success=False, error=f"优化版本发布失败: {exc}")
            next_version = max(registered_versions(), default=source_version) + 1
            continue
        artifact = manager.repository.get_artifact(reference["artifact_id"])
        item.update(
            version=next_version,
            source_version=source_version,
            design_ref={"design_task_id": task_id, "schemes": [reference]},
            run_id=artifact["run_id"],
        )
        committed.append(dict(item))
        next_version += 1
    if not committed:
        return {
            **result,
            "success": False,
            "status": "error",
            "algorithm_results": algorithms,
            "all_results": algorithms,
            "message": "优化完成，但没有可发布的新方案版本",
            "committed_versions": [],
        }
    fallback = min(
        committed,
        key=lambda item: (
            (
                float(item.get("constraint_violation", 0))
                if result.get("constraint_mode") == "hard"
                else 0
            ),
            float(item.get("objective", float("inf"))),
        ),
    )
    selected = next(
        (
            item
            for item in committed
            if item.get("algorithm") == result.get("selected_algorithm", result.get("algorithm"))
        ),
        fallback,
    )
    failures = [item for item in algorithms if item.get("status") == "error"]
    performance = selected.get("optimized_performance", result.get("optimized_performance"))
    initial = result.get("initial_performance") or {}
    improvement = {
        field: {
            "before": initial[field],
            "after": performance[field],
            "change": performance[field] - initial[field],
            "percent": (
                (performance[field] - initial[field]) / abs(initial[field]) * 100
                if initial[field]
                else 0
            ),
        }
        for field in initial
        if performance is not None and field in performance
    }
    return {
        **result,
        "algorithm_results": algorithms,
        "all_results": algorithms,
        "status": "partial" if failures else result["status"],
        "selected_algorithm": selected["algorithm"],
        "algorithm": selected["algorithm"],
        "selected_output": selected,
        "optimized_design": selected["optimized_design"],
        "optimized_performance": performance,
        "improvement": improvement,
        "message": f"离心压气机优化完成，选用 {selected['algorithm'].upper()}"
        + (f"；{len(failures)} 个算法执行或发布失败" if failures else ""),
        "warnings": [
            *result.get("warnings", ()),
            *(item.get("error", "算法失败") for item in failures),
        ],
        "committed_versions": committed,
        "source_version": source_version,
        "design_ref": selected["design_ref"],
        "active_design_ref": selected["design_ref"],
        "selected_version": selected["version"],
        "selected_scheme_indices": [scheme],
    }
