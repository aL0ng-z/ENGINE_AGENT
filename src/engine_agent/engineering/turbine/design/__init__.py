"""Data-driven turbine performance prediction and inverse-design APIs."""

from engine_agent.engineering.turbine.config import TurbineDesignSettings

from .contracts import TurbineDesignResult
from .generator import GenerativeDesigner, generate_params_from_performance
from .model_paths import MissingModelFilesError
from .parameter_space import ParameterSpace, load_parameter_space
from .predictor import PerformancePredictor, predict_performance_from_params
from .ranking import rank_candidates
from .stage import generate_ranked_designs, run_turbine_design_stage
from .torch_utils import release_torch_memory

__all__ = [
    "GenerativeDesigner",
    "MissingModelFilesError",
    "ParameterSpace",
    "PerformancePredictor",
    "TurbineDesignResult",
    "TurbineDesignSettings",
    "generate_params_from_performance",
    "generate_ranked_designs",
    "load_parameter_space",
    "predict_performance_from_params",
    "rank_candidates",
    "release_torch_memory",
    "run_turbine_design_stage",
]
