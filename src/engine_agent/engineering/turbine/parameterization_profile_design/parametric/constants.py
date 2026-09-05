"""Shared constants for 2D parametric blade profile design."""

from pathlib import Path

LIBRARY_ROOT = Path(__file__).resolve().parents[2] / "assets" / "profile_library" / "turbine"
GEOMETRY_MODE_PARAMETRIC = "parametric"
GEOMETRY_MODE_PARAMETRIC_LIBRARY = "parametric_library"
GEOMETRY_MODE_LIBRARY_SHAPE = "library_shape"
THROAT_MODE_LOCKED = "locked"
THROAT_MODE_FREE = "free"
THROAT_MODE_LOCKED_ACTUAL = "locked_actual"
BETA_MIN = 0.10
BETA_MAX = 0.80
DEFAULT_SUCTION_CONTROL_COUNT = 4
DEFAULT_PRESSURE_CONTROL_COUNT = 5
DEFAULT_PRESSURE_MID_CHORD_FRACTION = 0.0
DEFAULT_PRESSURE_MID_NORMAL_FRACTION = -0.010000
PRESSURE_MID_FRACTION_LIMIT = 0.20
DEFAULT_CANONICAL_BETAS = {
    "beta_25": 0.400000,
    "beta_52": 0.320000,
    "beta_53": 0.250000,
    "beta_35": 0.35,
    "beta_41": 0.42,
    "beta_14": 0.42,
}
LIBRARY_SHAPE_SAMPLE_COUNT = 240
LIBRARY_SHAPE_CONTROL_COUNT = 10
LIBRARY_SHAPE_DEGREE = 3
PARAMETRIC_LIBRARY_CONTROL_COUNT = 4
MIN_SYNCED_WEDGE_DEG = 0.1
BETA_KEYS = (
    "beta_25", "beta_52", "beta_53", "beta_35",
    "beta_41", "beta_14",
)
