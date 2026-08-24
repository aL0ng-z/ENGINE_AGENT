"""EngineAgent Web Blueprint registry."""

from .artifacts import blueprint as artifacts_blueprint
from .chat import blueprint as chat_blueprint
from .config import blueprint as config_blueprint
from .progress import blueprint as progress_blueprint
from .sessions import blueprint as sessions_blueprint
from .simulation import blueprint as simulation_blueprint

BLUEPRINTS = (
    chat_blueprint,
    sessions_blueprint,
    progress_blueprint,
    config_blueprint,
    artifacts_blueprint,
    simulation_blueprint,
)


__all__ = ["BLUEPRINTS"]
