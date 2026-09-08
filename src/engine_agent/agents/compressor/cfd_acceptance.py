"""Compatibility module alias; implementation is canonical."""

import sys
from importlib import import_module

_implementation = import_module(
    "engine_agent.orchestration.adapters.langgraph.compressor.cfd_acceptance"
)
sys.modules[__name__] = _implementation
