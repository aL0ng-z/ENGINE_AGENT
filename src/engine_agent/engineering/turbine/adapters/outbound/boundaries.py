"""从已配置的涡轮模板读取边界条件。"""

from engine_agent.engineering.turbine.full_pipeline import read_turbine_design_boundary_conditions
from engine_agent.engineering.turbine.pipeline import load_resource_bundle
from engine_agent.engineering.turbine.runtime import _pipeline_settings


def read_design_boundary_conditions(runtime, context):
    settings = _pipeline_settings(runtime, runtime.runtime_paths.runs_dir)
    resources = load_resource_bundle(settings=settings)
    return read_turbine_design_boundary_conditions(settings, resources.cfx_template)
