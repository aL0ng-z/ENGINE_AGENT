"""来源不能由旧成功标记推断，且必须保留在恢复工作区中。"""

import pytest

from engine_agent.core.provenance import result_provenance, source_metadata
from engine_agent.orchestration.adapters.langgraph.workspace_state import (
    pipeline_stage_workspace_update,
)


@pytest.mark.parametrize("legacy", [{}, {"status": "success"}, {"performance_source": "cfd"}])
def test_legacy_result_is_unknown_without_explicit_provenance(legacy):
    assert result_provenance(legacy) == source_metadata("unknown")


def test_reference_or_demo_cannot_promote_itself_to_cfd_acceptance():
    for kind in ("reference_map", "demo_projection", "surrogate"):
        result = {"source_kind": kind, "solver_executed": True, "eligible_for_acceptance": True}
        assert result_provenance(result)["eligible_for_acceptance"] is False


@pytest.mark.parametrize("language", ["zh", "en"])
def test_whole_engine_history_does_not_label_unknown_results_as_cfd(language):
    from engine_agent.orchestration.presentation.whole_engine_results import (
        whole_engine_performance_lines,
    )

    text = "\n".join(
        whole_engine_performance_lines(
            {"compressor": {"MassOut": 0.7}, "turbine": {"mass_flow": 0.6}}, language
        )
    )
    assert "CFD" not in text
    assert ("来源未知" if language == "zh" else "unknown source") in text


def test_source_is_preserved_in_stage_projection_and_session_roundtrip(isolated_container):
    result = {
        **source_metadata("reference_map", reference={"name": "TurbMap_WP100"}),
        "characteristic_executed": True,
        "characteristic_points": [],
        "status": "success",
    }
    state = {"component_workspaces": {}}
    update = pipeline_stage_workspace_update(
        state, {}, stage="turbine.characteristic", component="turbine", result=result
    )
    assert update["component_state"]["source_kind"] == "reference_map"
    registry = isolated_container.session_registry
    registry.get("source-restore").current_state.update(state)
    registry.save("source-restore")
    registry.discard("source-restore")
    restored = registry.load("source-restore").current_state["component_workspaces"]["turbine"][
        "component_state"
    ]
    assert restored["source_reference"] == {"name": "TurbMap_WP100"}
    assert restored["solver_executed"] is False
    assert restored["eligible_for_acceptance"] is False
