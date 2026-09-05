"""Reference-compatible 2D blade profile design tools.

Package-root exports are loaded lazily so importing the package does not pull in
geometry or desktop frontend dependencies unless a caller asks for them.
"""

from importlib import import_module

__all__ = [
    "Blade2DPointsFilepath",
    "BladeGenerator",
    "BodyCurveResult",
    "CurveSegment",
    "DesignInput2D",
    "EdgeConicResult",
    "Points2D",
    "TurbineBlade2DUnit",
    "apply_control_point_edit",
    "build_edge_conic",
    "build_editor_state",
    "evaluate_body_curve",
    "edge_shape_metrics",
    "resize_body_curve",
    "design_input_2d_from_radial_section",
]

_EXPORT_MODULES = {
    "Blade2DPointsFilepath": "engine_agent.engineering.turbine.parameterization_profile_design.schems",
    "BladeGenerator": "engine_agent.engineering.turbine.parameterization_profile_design.blade_2d",
    "BodyCurveResult": "engine_agent.engineering.turbine.parameterization_profile_design.curve_methods",
    "CurveSegment": "engine_agent.engineering.turbine.parameterization_profile_design.blade_2d",
    "DesignInput2D": "engine_agent.engineering.turbine.parameterization_profile_design.schems",
    "EdgeConicResult": "engine_agent.engineering.turbine.parameterization_profile_design.parametric.edge_conics",
    "Points2D": "engine_agent.engineering.turbine.parameterization_profile_design.schems",
    "TurbineBlade2DUnit": "engine_agent.engineering.turbine.parameterization_profile_design.blade_2d_unit",
    "apply_control_point_edit": "engine_agent.engineering.turbine.parameterization_profile_design.editor",
    "build_edge_conic": "engine_agent.engineering.turbine.parameterization_profile_design.parametric.edge_conics",
    "build_editor_state": "engine_agent.engineering.turbine.parameterization_profile_design.editor",
    "evaluate_body_curve": "engine_agent.engineering.turbine.parameterization_profile_design.curve_methods",
    "edge_shape_metrics": "engine_agent.engineering.turbine.parameterization_profile_design.parametric.edge_geometry",
    "resize_body_curve": "engine_agent.engineering.turbine.parameterization_profile_design.curve_methods",
    "design_input_2d_from_radial_section": (
        "engine_agent.engineering.turbine.parameterization_profile_design.radial_stacking_adapter"
    ),
}


def __getattr__(name: str):
    if name not in _EXPORT_MODULES:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module = import_module(_EXPORT_MODULES[name])
    value = getattr(module, name)
    globals()[name] = value
    return value
