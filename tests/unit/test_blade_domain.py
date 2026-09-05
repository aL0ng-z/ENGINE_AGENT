import math

import pytest

from engine_agent.engineering.compressor.contracts import (
    BLADE_22D_BASELINE,
    BLADE_22D_PARAM_BOUNDS,
    BLADE_22D_PARAM_NAMES,
    BLADE_22D_PARAMETER_SPECS,
    params_to_csv_row,
    validate_blade_parameters,
    validate_params_22d,
)


def test_canonical_centrifugal_contract_has_stable_22d_order_and_bounds():
    assert len(BLADE_22D_PARAM_NAMES) == 22
    assert BLADE_22D_PARAM_NAMES[:3] == (
        "span=0.angle_in_metal",
        "span=0.angle_out_metal",
        "span=0.stack_offset_y",
    )
    assert BLADE_22D_PARAM_NAMES[-1] == "span=1.camber.coefficient[4]"
    assert len(BLADE_22D_PARAM_BOUNDS) == len(BLADE_22D_BASELINE) == 22
    assert validate_blade_parameters(BLADE_22D_BASELINE) == BLADE_22D_BASELINE


def test_contract_serializes_mapping_in_model_order_and_rejects_21d():
    reversed_mapping = dict(
        reversed(list(zip(BLADE_22D_PARAM_NAMES, BLADE_22D_BASELINE, strict=True)))
    )
    assert validate_blade_parameters(reversed_mapping) == BLADE_22D_BASELINE
    assert list(params_to_csv_row(reversed_mapping)) == list(BLADE_22D_PARAM_NAMES)
    assert validate_params_22d(BLADE_22D_BASELINE) == list(BLADE_22D_BASELINE)

    with pytest.raises(ValueError, match="22 values"):
        validate_blade_parameters([1.0] * 21)
    with pytest.raises(ValueError, match="missing"):
        validate_blade_parameters(dict(list(reversed_mapping.items())[1:]))


@pytest.mark.parametrize("invalid", [math.nan, math.inf, True, "not-a-number"])
def test_contract_rejects_non_finite_or_non_numeric_values(invalid):
    values = list(BLADE_22D_BASELINE)
    values[0] = invalid
    with pytest.raises(ValueError, match="span=0.angle_in_metal"):
        validate_blade_parameters(values)


def test_contract_can_validate_shape_without_training_bounds():
    values = list(BLADE_22D_BASELINE)
    values[0] = 1000
    with pytest.raises(ValueError, match="outside"):
        validate_blade_parameters(values)
    assert validate_blade_parameters(values, strict_bounds=False)[0] == 1000


def test_agent_parser_metadata_is_derived_from_the_same_contract():
    pytest.importorskip("langchain_core")
    pytest.importorskip("langchain_openai")
    pytest.importorskip("langgraph")
    from engine_agent.agents.compressor.planning import BLADE_22D_PARAMS
    from engine_agent.agents.state import (
        BLADE_22D_PARAM_NAMES as AGENT_PARAM_NAMES,
        BLADE_22D_PARAMETER_SPECS as AGENT_PARAMETER_SPECS,
    )

    assert AGENT_PARAM_NAMES == BLADE_22D_PARAM_NAMES
    assert AGENT_PARAMETER_SPECS == tuple(
        (spec.name, spec.unit, spec.minimum, spec.maximum, spec.default)
        for spec in BLADE_22D_PARAMETER_SPECS
    )

    for spec in BLADE_22D_PARAMETER_SPECS:
        metadata = BLADE_22D_PARAMS[spec.name]
        assert metadata["range"] == (spec.minimum, spec.maximum)
        assert metadata["default"] == spec.default
        assert metadata["unit"] == spec.unit


def test_default_performance_target_is_the_original_centrifugal_design_point():
    from engine_agent.agents.state import DEFAULT_PERFORMANCE_TARGETS

    assert DEFAULT_PERFORMANCE_TARGETS == pytest.approx(
        {
            "IsEff2": 0.754687190055847,
            "MassOut": 0.879786372184753,
            "PressRatio": 4.68271732330322,
        }
    )
