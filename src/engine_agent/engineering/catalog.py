"""将服务端 ToolSpec 投影为 MCP 工具目录及输入合同。"""

from engine_agent.tooling.engineering_catalog import TOOL_OWNERS, starts_solver

CONFIG_FIELDS = {
    "overall_design_tool": {
        "candidate_count": "overall_design_candidate_count",
        "top_k": "overall_design_top_k",
        "batch_size": "overall_design_batch_size",
        "sampling_steps": "overall_design_sampling_steps",
    },
    "blade_design_tool": {
        "top_k": "design_top_k",
        "batch_size": "design_batch_size",
        "timesteps": "design_timesteps",
    },
    "turbine_design_tool": {
        key: "turbine_design_" + key for key in ("candidate_count", "batch_size", "sampling_steps")
    },
}
for name in ("cfd_simulation_tool", "compressor_preflight_tool"):
    CONFIG_FIELDS[name] = {
        "partition": "cfx_solve_partitions",
        "max_iterations": "cfx_max_iterations",
    }
for name in ("turbine_simulation_tool", "turbine_characteristic_line_tool"):
    CONFIG_FIELDS[name] = {
        "cores": "cfx_solve_partitions",
        "maximum_iterations": "cfx_max_iterations",
    }
for name in ("combustion_preflight_tool", "combustion_simulation_tool"):
    CONFIG_FIELDS[name] = {"cores": "fluent_solve_cores", "iterations": "fluent_iterations"}

SOURCE_FIELDS = {
    "combustion_visualization_tool": {"geometry_id", "scheme_index"},
    "combustion_geometry_tool": {"geometry_id", "scheme_index"},
    "blade_visualization_tool": {"geometry_reference"},
    "turbine_visualization_tool": {"geometry_reference"},
    "compressor_geometry_import_tool": {"geomturbo_path"},
    "blade_design_tool": {"IsEff2", "MassOut", "PressRatio"},
    "cfd_simulation_tool": {
        "target_mass_flow",
        "target_pressure_ratio",
        "target_efficiency",
        "outlet_pressure",
    },
    "compressor_preflight_tool": {"task_id", "scheme_index", "version", "outlet_pressure"},
    "combustion_design_tool": {
        "efficiency_target",
        "pressure_loss_target_pct",
        "temperature_rise_target_k",
        "air_mass_flow_kg_s",
    },
}
for name in ("combustion_simulation_tool", "combustion_preflight_tool"):
    SOURCE_FIELDS[name] = {
        "air_mass_flow_kg_s",
        "fuel_mass_flow_kg_s",
        "air_temperature_k",
        "operating_pressure_pa",
        "fuel_temperature_k",
        "fuel_lower_heating_value_j_kg",
        "geometry_id",
        "scheme_index",
    }
for name in (
    "turbine_design_tool",
    "turbine_optimization_tool",
    "turbine_geometry_tool",
    "turbine_simulation_tool",
    "turbine_characteristic_line_tool",
):
    SOURCE_FIELDS[name] = {"mass_flow_kg_s", "expansion_ratio", "isentropic_efficiency"}
for name in ("turbine_simulation_tool", "turbine_characteristic_line_tool"):
    SOURCE_FIELDS[name] |= {
        "inlet_total_temperature_k",
        "inlet_total_pressure_pa",
        "outlet_static_pressure_pa",
        "rotation_speed_rpm",
    }


def metadata(spec):
    fields = set(spec.input_model.model_fields)
    inherited = {
        "params_22d",
        "params_66d",
        "csv_path",
        "design_csv_path",
        "run_id",
        "source_run_id",
    }
    return {
        "component": spec.component,
        "specialty": TOOL_OWNERS[spec.key],
        "capability": spec.capability,
        "contract_version": 1,
        "execution_mode": (
            "immediate"
            if any(key in spec.name for key in ("_stop_", "_status_", "_preflight_"))
            else "background"
        ),
        "solver_policy": "conditional" if starts_solver(spec.component, spec.name, {}) else "none",
        "configuration_fields": sorted(CONFIG_FIELDS.get(spec.name, {})),
        "source_fields": sorted(fields & (SOURCE_FIELDS.get(spec.name, set()) | inherited)),
    }


def input_schema(spec, meta):
    arguments = spec.input_model.model_json_schema()
    definitions = arguments.pop("$defs", {})
    optional = set(meta["source_fields"] + meta["configuration_fields"])
    arguments["required"] = [key for key in arguments.get("required", ()) if key not in optional]
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["context_id", "request_id"],
        "properties": {
            "context_id": {"type": "string", "minLength": 1},
            "request_id": {"type": "string", "minLength": 1},
            "arguments": arguments,
            "input_refs": {
                "type": "object",
                "description": "总体候选、设计版本、来源 Run 或 Artifact 的引用。",
            },
            "constraints": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "allow_solver": {"type": "boolean"},
                    "defer_confirmation": {"type": "boolean"},
                    "execution_id": {"type": "string"},
                    "turn_id": {"type": "string"},
                },
            },
        },
        **({"$defs": definitions} if definitions else {}),
    }
