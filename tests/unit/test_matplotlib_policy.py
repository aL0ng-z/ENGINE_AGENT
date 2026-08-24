from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import subprocess
import sys

from engine_agent.engineering.compressor.characteristic.artifacts import (
    plot_characteristics,
)


def test_plotting_import_orders_always_select_agg():
    project_root = Path(__file__).resolve().parents[2]
    module_orders = (
        (
            "engine_agent.engineering.compressor.geometry.plot",
            "engine_agent.engineering.compressor.visualization.service",
        ),
        (
            "engine_agent.engineering.compressor.visualization.service",
            "engine_agent.engineering.compressor.geometry.plot",
        ),
    )
    for first, second in module_orders:
        script = (
            f"import {first}; import {second}; "
            "import matplotlib,sys; "
            "assert matplotlib.get_backend().lower() == 'agg'; "
            "assert 'tkinter' not in sys.modules"
        )
        environment = dict(os.environ)
        environment["PYTHONPATH"] = os.fspath(project_root / "src")
        completed = subprocess.run(
            [sys.executable, "-c", script],
            cwd=project_root,
            env=environment,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        assert completed.returncode == 0, completed.stderr


def test_worker_thread_generates_nonempty_png_without_gui(tmp_path):
    data = [
        {"MassFlow": 15.0, "PressureRatio": 1.50, "Efficiency": 0.85},
        {"MassFlow": 15.2, "PressureRatio": 1.48, "Efficiency": 0.84},
    ]
    with ThreadPoolExecutor(max_workers=2) as executor:
        paths = list(
            executor.map(
                lambda case_id: plot_characteristics(data, case_id, os.fspath(tmp_path)),
                (1, 2),
            )
        )
    assert all(Path(path).stat().st_size > 0 for path in paths)
    assert "tkinter" not in sys.modules
