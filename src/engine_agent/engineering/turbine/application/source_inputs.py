"""从当前会话已发布涡轮设计产物补全原生工具输入。"""

import csv
import json
from collections.abc import Mapping
from types import SimpleNamespace

from engine_agent.engineering.turbine.design.parameter_space import load_parameter_space


def bind_tool_inputs(context, *, spec, payload, input_refs, _resolved_source=None):
    result = dict(payload)
    if (
        spec.name
        not in {
            "turbine_performance_evaluation_tool",
            "turbine_optimization_tool",
            "turbine_geometry_tool",
            "turbine_simulation_tool",
            "turbine_characteristic_line_tool",
        }
        or result.get("params_66d") is not None
        or result.get("geometry_reference")
    ):
        return result
    refs = input_refs or {}
    reference = refs.get("turbine", refs.get("source_design_ref", refs.get("design_ref", refs)))
    if not isinstance(reference, Mapping):
        return result
    run_id = reference.get("source_run_id") or reference.get("run_id")
    if not run_id:
        return result
    if reference.get("component_id", "turbine") != "turbine":
        raise ValueError("设计引用不属于涡轮部件")
    manager = context.metadata["run_manager"]
    record = manager.repository.get_run(run_id)
    if (
        not record
        or record.get("session_id") != context.session_id
        or record.get("kind") not in {"turbine_design", "turbine_optimization"}
        or record.get("status") not in {"succeeded", "recovered"}
        or (record.get("metadata") or {}).get("domain_status", "success") != "success"
    ):
        raise ValueError("需要当前会话已发布的涡轮设计或优化结果")
    artifacts = manager.repository.list_artifacts(run_id=run_id)

    def published_file(name):
        matches = [
            item
            for item in artifacts
            if item.get("name") == name
            and not item.get("is_directory")
            and item.get("status") in {"ready", "published", "available"}
        ]
        if len(matches) != 1:
            raise ValueError(f"涡轮设计来源缺少唯一产物：{name}")
        return manager.verify_artifact_record(matches[0])

    candidate_id = reference.get("candidate_id")
    scheme_index = result.get("scheme_index") or reference.get("scheme_index")
    if candidate_id is None and scheme_index is None:
        raise ValueError("请明确涡轮来源 candidate_id 或 scheme_index")
    if record["kind"] == "turbine_design":
        with published_file("ranked_top_k.csv").open(encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
        rows = [
            row
            for row in rows
            if (candidate_id is None or int(row["candidate_id"]) == int(candidate_id))
            and (scheme_index is None or int(row["rank"]) == int(scheme_index))
        ]
        if len(rows) != 1:
            raise ValueError("涡轮设计引用没有唯一匹配的候选方案")
        selected = rows[0]
        candidate_id = int(selected["candidate_id"])
        params = [float(selected[name]) for name in load_parameter_space().names]
        scheme_index = int(selected["rank"])
        target = json.loads(published_file("target.json").read_text(encoding="utf-8"))
    else:
        if (
            candidate_id is not None
            and int(candidate_id) != 1
            or scheme_index is not None
            and int(scheme_index) != 1
        ):
            raise ValueError("涡轮优化运行仅有一个已选方案")
        selected = json.loads(
            published_file("optimization_result.json").read_text(encoding="utf-8")
        )
        params, target, scheme_index = selected["params_66d"], selected["target"], 1
        candidate_id = 1
    result["params_66d"] = params
    for key, value in {
        "mass_flow_kg_s": target["mass_flow"],
        "expansion_ratio": target["expansion_ratio"],
        "isentropic_efficiency": target["efficiency"],
        "scheme_index": scheme_index,
    }.items():
        if key in spec.input_model.model_fields and result.get(key) is None:
            result[key] = value
    if _resolved_source is not None:
        _resolved_source.update(
            component_id="turbine",
            source_run_id=run_id,
            candidate_id=candidate_id,
            scheme_index=scheme_index,
        )
    return result


def parameter_source_metadata(context, payload):
    """只记录与实际输入参数相同的可信来源；显式新参数不假标继承。"""
    actual = getattr(payload, "params_66d", None)
    references = context.metadata.get("input_refs") or {}
    if actual is None or not references or getattr(payload, "geometry_reference", None):
        return {}
    source = {}
    try:
        values = bind_tool_inputs(
            context,
            spec=SimpleNamespace(
                name="turbine_performance_evaluation_tool", input_model=type(payload)
            ),
            payload=payload.model_dump(exclude={"params_66d"}, exclude_unset=True),
            input_refs=references,
            _resolved_source=source,
        )
    except (ValueError, OSError, KeyError):
        # 有完整显式参数时，失效的旧引用不能阻断新输入或成为其来源。
        return {}
    if source and list(actual) == values.get("params_66d"):
        return {"source_design_ref": source}
    return {}
