import pytest

from engine_agent.agents.compressor import simulation
from engine_agent.engineering.compressor.contracts.simulation import (
    CFD_STAGES,
    STRUCTURAL_STAGES,
    SimulationTargetError,
    stages_through,
)


def test_cfd_and_structural_stage_policy_preserves_execution_order():
    assert stages_through("solve", CFD_STAGES) == ("geometry", "mesh_pre", "solve")
    assert stages_through("structural_visualization", STRUCTURAL_STAGES) == (
        "geometry",
        "structural_solve",
        "structural_visualization",
    )


@pytest.mark.parametrize("target", ["", None, "unknown"])
def test_stage_policy_rejects_unknown_target(target):
    with pytest.raises(SimulationTargetError):
        stages_through(target, CFD_STAGES)


def test_public_artifact_urls_are_never_probed_as_local_files(monkeypatch):
    def forbidden_probe(value):
        if str(value).startswith("/api/artifacts/"):
            raise AssertionError("public artifact URL reached a filesystem probe")
        return False

    monkeypatch.setattr(simulation.os.path, "isfile", forbidden_probe)
    monkeypatch.setattr(simulation.os.path, "isdir", forbidden_probe)

    assert simulation._local_result_file("/api/artifacts/a_1111111111111111") is None
    assert simulation._local_result_directory("/api/artifacts/a_2222222222222222") is None
