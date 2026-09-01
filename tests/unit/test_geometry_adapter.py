from __future__ import annotations

import csv
import json

import numpy as np
import pytest

from engine_agent.engineering.compressor.contracts import (
    BLADE_22D_BASELINE,
    BLADE_22D_PARAM_NAMES,
    params_to_csv_row,
)
from engine_agent.engineering.compressor.geometry.step import (
    _parameter_row_index,
    _parameterized_template,
    _write_parameter_bundle,
)
from engine_agent.engineering.compressor.geometry.assembly import (
    _displayed_section_indices as compressor_displayed_section_indices,
    _section_plane_coordinates,
)
from engine_agent.engineering.turbine.geometry_preview import (
    _displayed_section_indices as turbine_displayed_section_indices,
    _section_profile_coordinates as turbine_section_profile_coordinates,
)


def _span_template():
    return {
        "angle_in_metal": 0.0,
        "angle_out_metal": 0.0,
        "stack_offset_y": 0.0,
        "thickness": {
            "max_thickness": 0.0,
            "max_thick_pos": 0.0,
            "rcir_LE": 0.0,
            "rcir_TE": 0.0,
        },
        "camber": {
            "angle_in_metal": 0.0,
            "angle_out_metal": 0.0,
            "coefficient": [0.0, 0.0, 0.0, 0.0, 0.0],
        },
    }


def test_parameterized_geometry_json_maps_all_22_model_columns():
    template = [_span_template(), _span_template()]
    values = params_to_csv_row(BLADE_22D_BASELINE)

    result = _parameterized_template(template, values)

    assert result[0]["angle_in_metal"] == values["span=0.angle_in_metal"]
    assert result[0]["camber"]["angle_in_metal"] == values["span=0.angle_in_metal"]
    assert result[0]["thickness"]["rcir_TE"] == values["span=0.thickness.rcir_TE"]
    assert result[1]["camber"]["coefficient"][4] == values[
        "span=1.camber.coefficient[4]"
    ]
    assert template[0]["angle_in_metal"] == 0.0


def test_geometry_parameter_bundle_uses_one_authoritative_22d_order(tmp_path):
    csv_path, json_path, sampling_path = _write_parameter_bundle(
        tmp_path, BLADE_22D_BASELINE
    )

    with csv_path.open("r", encoding="utf-8", newline="") as stream:
        row = next(csv.DictReader(stream))
    assert tuple(row) == BLADE_22D_PARAM_NAMES
    assert [float(row[name]) for name in BLADE_22D_PARAM_NAMES] == list(
        BLADE_22D_BASELINE
    )

    payload = json.loads(json_path.read_text(encoding="utf-8"))
    assert tuple(payload) == BLADE_22D_PARAM_NAMES
    sampling_header = sampling_path.read_text(encoding="utf-8").splitlines()[0].split("\t")
    assert sampling_header == ["Index", *BLADE_22D_PARAM_NAMES]


def test_geometry_scheme_row_selection_never_falls_back_to_first_csv_row():
    assert _parameter_row_index(1, row_count=2, versioned_input=False) == 0
    assert _parameter_row_index(2, row_count=2, versioned_input=False) == 1
    assert _parameter_row_index(7, row_count=1, versioned_input=True) == 0

    with pytest.raises(ValueError, match="exceeds CSV row count"):
        _parameter_row_index(3, row_count=2, versioned_input=False)
    with pytest.raises(ValueError, match="positive integer"):
        _parameter_row_index(0, row_count=2, versioned_input=False)


def test_section_views_follow_each_components_real_parameterized_sections():
    expected_two = [(0, "叶根"), (1, "叶尖")]
    expected_three = [(0, "叶根"), (1, "叶中"), (2, "叶尖")]

    assert compressor_displayed_section_indices(2) == expected_two
    assert compressor_displayed_section_indices(3) == [(0, "叶根"), (2, "叶尖")]
    assert turbine_displayed_section_indices(2) == expected_two
    assert turbine_displayed_section_indices(3) == expected_three


def test_centrifugal_radial_section_uses_reference_radial_tangential_plane():
    suction_xyz = np.asarray(
        [[0.0, 10.0, 0.0], [1.0, 11.0, 0.0], [2.0, 12.0, 0.0]]
    )
    pressure_xyz = np.asarray(
        [[0.0, 10.0, 0.0], [-1.0, 11.0, 0.0], [-2.0, 12.0, 0.0]]
    )

    suction, pressure = _section_plane_coordinates(
        suction_xyz,
        pressure_xyz,
        radial=True,
    )

    np.testing.assert_allclose(suction, [[12.0, 2.0], [11.0, 1.0], [10.0, 0.0]])
    np.testing.assert_allclose(pressure, [[10.0, 0.0], [11.0, -1.0], [12.0, -2.0]])


def test_centrifugal_mixed_section_uses_reference_mt_projection_without_normalizing():
    suction_xyz = np.asarray(
        [[0.0, 10.0, 0.0], [-1.0, 11.0, 1.0], [-2.0, 12.0, 2.0], [-3.0, 13.0, 3.0]]
    )
    pressure_xyz = np.asarray(
        [[0.0, 10.0, 0.0], [1.0, 11.0, 1.0], [2.0, 12.0, 2.0], [3.0, 13.0, 3.0]]
    )

    suction, pressure = _section_plane_coordinates(suction_xyz, pressure_xyz)

    assert suction[-1] == pytest.approx(pressure[0])
    assert np.ptp(np.vstack((suction, pressure))[:, 0]) > 3.0
    assert np.ptp(np.vstack((suction, pressure))[:, 1]) > 5.0


def test_turbine_section_uses_the_same_mt_projection_in_millimetres():
    suction_internal = np.asarray(
        [[0.0, 0.0, 0.010], [0.001, -0.001, 0.011], [0.002, -0.002, 0.012], [0.003, -0.003, 0.013]]
    )
    pressure_internal = np.asarray(
        [[0.0, 0.0, 0.010], [0.001, 0.001, 0.011], [0.002, 0.002, 0.012], [0.003, 0.003, 0.013]]
    )
    expected_suction, expected_pressure = _section_plane_coordinates(
        suction_internal[:, [1, 2, 0]] * 1000.0,
        pressure_internal[:, [1, 2, 0]] * 1000.0,
    )

    profile = turbine_section_profile_coordinates(
        suction_internal,
        pressure_internal,
    )

    expected = np.vstack((expected_suction, expected_pressure[1:]))
    np.testing.assert_allclose(profile, expected)
