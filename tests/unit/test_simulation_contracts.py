from pathlib import Path

import pytest

from engine_agent.engineering.shared.contracts import SimulationRequest


def test_simulation_request_is_immutable_and_resolves_working_directory(tmp_path):
    request = SimulationRequest(
        component="compressor",
        analysis="cfd",
        working_directory=Path("case"),
        parameters={"scheme": 1},
    )

    assert request.working_directory.is_absolute()
    assert request.parameters == {"scheme": 1}
    with pytest.raises(TypeError):
        request.parameters["scheme"] = 2


@pytest.mark.parametrize("field", ["Bad-Component", "../escape", ""])
def test_simulation_request_rejects_invalid_identifiers(tmp_path, field):
    with pytest.raises(ValueError):
        SimulationRequest(field, "cfd", tmp_path)
