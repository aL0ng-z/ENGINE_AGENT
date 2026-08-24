import math

import pytest

from engine_agent.engineering.compressor.contracts import (
    BLADE_PARAMETER_BOUNDS,
    BLADE_PARAMETER_DEFAULTS,
    BLADE_PARAMETER_NAMES,
    BLADE_PARAMETER_SPECS,
    validate_blade_parameters,
)


def test_canonical_blade_contract_has_stable_21d_order_and_bounds():
    assert len(BLADE_PARAMETER_NAMES) == 21
    assert BLADE_PARAMETER_NAMES[:3] == (
        "root_Angle_in",
        "root_Angle_out",
        "root_Chord",
    )
    assert BLADE_PARAMETER_NAMES[-1] == "tip_BOWA"
    assert len(BLADE_PARAMETER_BOUNDS) == len(BLADE_PARAMETER_DEFAULTS) == 21
    assert validate_blade_parameters(BLADE_PARAMETER_DEFAULTS) == BLADE_PARAMETER_DEFAULTS


def test_blade_contract_validates_mapping_order_and_reports_dimension():
    mapping = dict(reversed(list(zip(BLADE_PARAMETER_NAMES, BLADE_PARAMETER_DEFAULTS))))
    assert validate_blade_parameters(mapping) == BLADE_PARAMETER_DEFAULTS
    with pytest.raises(ValueError, match="21 values"):
        validate_blade_parameters([1.0] * 20)


@pytest.mark.parametrize("invalid", [math.nan, math.inf, True, "not-a-number"])
def test_blade_contract_rejects_non_finite_or_non_numeric_values(invalid):
    values = list(BLADE_PARAMETER_DEFAULTS)
    values[0] = invalid
    with pytest.raises(ValueError, match="root_Angle_in"):
        validate_blade_parameters(values)


def test_blade_contract_can_validate_shape_without_training_bounds():
    values = list(BLADE_PARAMETER_DEFAULTS)
    values[0] = 1000
    with pytest.raises(ValueError, match="outside"):
        validate_blade_parameters(values)
    assert validate_blade_parameters(values, strict_bounds=False)[0] == 1000


def test_agent_parser_numeric_metadata_is_derived_from_domain_contract():
    pytest.importorskip("langchain_core")
    pytest.importorskip("langchain_openai")
    pytest.importorskip("langgraph")
    from engine_agent.agents.compressor.planning import BLADE_21D_PARAMS

    for spec in BLADE_PARAMETER_SPECS:
        metadata = BLADE_21D_PARAMS[spec.name]
        assert metadata["range"] == (spec.minimum, spec.maximum)
        assert metadata["default"] == spec.default
        assert metadata["unit"] == spec.unit
