"""EngineAgent's stable Python package."""

# Keep source checkouts deterministic even when an older wheel is installed in
# the same environment.  Release validation separately checks wheel metadata.
__version__ = "0.3.0"


__all__ = ["__version__"]
