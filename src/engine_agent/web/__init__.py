"""EngineAgent Web application package and packaged asset locations."""

from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parent
TEMPLATE_ROOT = PACKAGE_ROOT / "templates"
STATIC_ROOT = PACKAGE_ROOT / "static"

__all__ = ["PACKAGE_ROOT", "STATIC_ROOT", "TEMPLATE_ROOT"]
