from __future__ import annotations

import ast
import warnings
from pathlib import Path

import numpy as np
import pyvista as pv

from engine_agent.viewer.flow import FlowFieldProcessor
from engine_agent.viewer.structural import StructuralStrengthProcessor

PROJECT_ROOT = Path(__file__).resolve().parents[2]
VIEWER_ROOT = PROJECT_ROOT / "src" / "engine_agent" / "viewer"


class RecordingPlotter:
    def __init__(self) -> None:
        self.mesh_calls = []
        self.axes_calls = 0

    def add_mesh(self, mesh, **kwargs) -> None:
        self.mesh_calls.append((mesh, kwargs))

    def add_axes(self) -> None:
        self.axes_calls += 1


def _write_flow_slice(path: Path, pressure_offset: float) -> None:
    path.write_text(
        "\n".join(
            [
                "[Data]",
                (
                    "X [ m ],Y [ m ],Z [ m ],Mach Number,Pressure [ Pa ],"
                    "Static Entropy [ J kg^-1 K^-1 ],Wall Distance [ m ]"
                ),
                f"0,0,0,1.2,{100 + pressure_offset},10,0.003",
                f"1,0,0,1.1,{110 + pressure_offset},11,0.003",
                f"0,1,0,0.9,{120 + pressure_offset},12,0.003",
                "[Faces]",
                "0,1,2",
            ]
        ),
        encoding="utf-8",
    )


def _write_structural_plt(path: Path) -> None:
    nodes = [
        (0, 0, 0, 10),
        (1, 0, 0, 20),
        (1, 1, 0, 30),
        (0, 1, 0, 40),
        (0, 0, 1, 50),
        (1, 0, 1, 60),
        (1, 1, 1, 70),
        (0, 1, 1, 80),
    ]
    lines = [
        'VARIABLES = "X" "Y" "Z" "Smises"',
        "ZONE N=8, E=1, DATAPACKING=POINT, ZONETYPE=FEBRICK",
        *(" ".join(str(value) for value in node) for node in nodes),
        "1 2 3 4 5 6 7 8",
    ]
    path.write_text("\n".join(lines), encoding="utf-8")


def test_processor_facades_compose_real_layer_implementations():
    assert (
        set(FlowFieldProcessor.__dict__)
        & {
            "parse_file",
            "detect_shocks",
            "_render_to_plotter",
        }
        == set()
    )
    assert (
        set(StructuralStrengthProcessor.__dict__)
        & {
            "parse_plt_file",
            "_render_to_plotter",
        }
        == set()
    )

    assert FlowFieldProcessor.parse_file.__module__ == ("engine_agent.viewer.parsing.flow")
    assert FlowFieldProcessor.detect_shocks.__module__ == ("engine_agent.viewer.analysis.flow")
    assert FlowFieldProcessor.fit_line_to_points.__module__ == ("engine_agent.viewer.analysis.flow")
    assert FlowFieldProcessor._render_to_plotter.__module__ == ("engine_agent.viewer.rendering.flow")
    assert StructuralStrengthProcessor.parse_plt_file.__module__ == (
        "engine_agent.viewer.parsing.structural"
    )
    assert StructuralStrengthProcessor._render_to_plotter.__module__ == (
        "engine_agent.viewer.rendering.structural"
    )


def test_viewer_layers_have_one_way_static_dependencies():
    forbidden = {
        "parsing": {"analysis", "rendering", "flow", "structural"},
        "analysis": {"parsing", "rendering", "flow", "structural"},
        "rendering": {"parsing", "analysis", "flow", "structural"},
    }
    offenders = []
    for layer, names in forbidden.items():
        for source in (VIEWER_ROOT / layer).glob("*.py"):
            tree = ast.parse(source.read_text(encoding="utf-8"), filename=str(source))
            for node in ast.walk(tree):
                if not isinstance(node, ast.ImportFrom) or not node.module:
                    continue
                imported = node.module.split(".")[-1]
                if imported in names:
                    offenders.append((source.name, node.lineno, node.module))
    assert offenders == []


def test_flow_facade_preserves_parsing_defaults_ranges_and_rendering(tmp_path):
    _write_flow_slice(tmp_path / "0.5_flow.csv", 0)
    _write_flow_slice(tmp_path / "1.0_flow.csv", 100)
    (tmp_path / "performance.txt").write_text(
        "MassFlow Efficiency\n15.2[kg/s] 0.83[-]\n",
        encoding="utf-8",
    )

    processor = FlowFieldProcessor(str(tmp_path))

    assert processor.height_keys == ["0.5", "1.0"]
    assert processor.default_height == "0.5"
    assert processor.default_variable == "Mach Number"
    assert processor.performance_data == {"MassFlow": "15.2", "Efficiency": "0.83"}
    assert processor.global_ranges["Pressure [ Pa ]"] == (100.0, 220.0)
    assert np.allclose(processor.meshes["0.5"]["Mach Number"], [1.2, 1.1, 0.9])

    plotter = RecordingPlotter()
    processor._render_to_plotter(
        plotter,
        {
            "locations": ["0.5"],
            "variable": "Mach Number",
            "blade_count": 1,
            "use_global_range": True,
        },
    )
    assert len(plotter.mesh_calls) == 1
    assert plotter.mesh_calls[0][1]["scalars"] == "Mach Number"
    assert plotter.axes_calls == 1


def test_structural_facade_preserves_parsing_stats_defaults_and_rendering(tmp_path):
    _write_structural_plt(tmp_path / "blade_50.plt")
    (tmp_path / "应力计算结果.dat").write_text("7 80 10\n", encoding="utf-8")

    processor = StructuralStrengthProcessor(str(tmp_path))

    assert processor.height_keys == ["blade_50.plt"]
    assert processor.default_height == "blade_50.plt"
    assert processor.default_variable == "Smises"
    assert processor.stress_stats == {
        "Seq": {"max": 80.0, "min": 10.0},
        "Smises": {"max": 80.0, "min": 10.0},
    }
    assert processor.global_ranges["Smises"] == (10.0, 80.0)

    plotter = RecordingPlotter()
    with warnings.catch_warnings():
        warnings.simplefilter("error", pv.PyVistaFutureWarning)
        processor._render_to_plotter(
            plotter,
            {
                "locations": ["blade_50.plt"],
                "variable": "Smises",
                "blade_count": 1,
                "use_global_range": True,
            },
        )
    assert len(plotter.mesh_calls) == 1
    assert plotter.mesh_calls[0][1]["scalars"] == "Smises"
    assert plotter.axes_calls == 1
