"""跨工程对象共享的执行协议。"""

from .context import EngineeringContext, PresentationSink
from .contracts import (
    SimulationBackend,
    SimulationContext,
    SimulationRequest,
)

__all__ = [
    "EngineeringContext",
    "PresentationSink",
    "SimulationBackend",
    "SimulationContext",
    "SimulationRequest",
]
