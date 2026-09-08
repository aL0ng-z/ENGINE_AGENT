"""Compatibility module alias; implementation is canonical."""

import sys
from importlib import import_module

_implementation = import_module("engine_agent.tooling.adapters.agent_execution")
sys.modules[__name__] = _implementation
