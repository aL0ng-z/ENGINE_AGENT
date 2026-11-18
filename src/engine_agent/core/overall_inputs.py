"""将明确选中的总体候选事实无损交给部件工具，不由模型重算目标。"""

from copy import deepcopy


def bind_overall_inputs(component, tool_name, payload, input_refs, facts):
    values, refs = dict(payload), deepcopy(dict(input_refs or {}))
    source_run = refs.get("overall_run_id")
    candidate_id = refs.get("candidate_id")
    if not source_run or candidate_id is None:
        return values, refs
    candidates = []
    for fact in facts:
        if fact.get("component") != "performance" or fact.get("tool") != "overall_design_tool":
            continue
        data = fact.get("data") or {}
        if data.get("run_id") == source_run:
            candidates.extend(data.get("candidates") or [])
    selected = next((item for item in candidates if item.get("candidate_id") == candidate_id), None)
    if selected is None or not selected.get("target_bridge"):
        raise ValueError("指定总体候选不存在或没有可继承的有效目标")
    bridge = selected["target_bridge"]
    targets = dict(bridge.get(component) or {})
    boundaries = dict(bridge.get("component_simulation_boundaries", {}).get(component) or {})
    controls = dict(bridge.get("component_simulation_controls", {}).get(component) or {})
    if component == "combustion":
        # 已发布候选可能在更新固定CFD参数后遗漏派生controls；只读修正候选自身的值。
        fixed = bridge.get("combustion_fixed_cfd") or {}
        controls.update({key: fixed[key] for key in ("cores", "iterations") if key in fixed})
    refs["overall_design_requirements"] = targets
    refs["overall_simulation_boundaries"] = boundaries
    refs["overall_simulation_controls"] = controls
    refs["target_bridge_version"] = bridge.get("bridge_version")
    if tool_name in {
        "blade_design_tool",
        "turbine_design_tool",
        "combustion_design_tool",
    }:
        # 绑定总体候选即继承其计算指标，不能被模型抄回的原始总体目标覆盖。
        values.update(targets)
    elif tool_name in {
        "turbine_optimization_tool",
        "turbine_geometry_tool",
    }:
        for key, value in targets.items():
            values.setdefault(key, value)
    elif tool_name == "blade_optimization_tool":
        config = values.get("optimization_config")
        if hasattr(config, "model_dump"):
            config = config.model_dump(exclude_unset=True)
        config = dict(config or {})
        for metric in ("MassOut", "PressRatio"):
            if metric in targets:
                config.setdefault(f"{metric}_value", targets[metric])
        values["optimization_config"] = config
    elif tool_name in {"turbine_simulation_tool", "turbine_characteristic_line_tool"}:
        for key, value in {**targets, **boundaries, **controls}.items():
            values.setdefault(key, value)
    elif tool_name in {"combustion_simulation_tool", "combustion_preflight_tool"}:
        for key, value in {**boundaries, **controls}.items():
            values.setdefault(key, value)
    elif tool_name in {"cfd_simulation_tool", "compressor_preflight_tool"}:
        for source, key in (("cores", "partition"), ("maximum_iterations", "max_iterations")):
            if source in controls:
                values.setdefault(key, controls[source])
        for source, key in (
            ("MassOut", "target_mass_flow"),
            ("PressRatio", "target_pressure_ratio"),
            ("IsEff2", "target_efficiency"),
        ):
            if source in targets and tool_name == "cfd_simulation_tool":
                values.setdefault(key, targets[source])
        if "outlet_static_pressure_pa" in boundaries:
            values.setdefault("outlet_pressure", boundaries["outlet_static_pressure_pa"] / 101325.0)
    return values, refs
