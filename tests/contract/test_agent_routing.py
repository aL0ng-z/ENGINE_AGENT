"""Stable coordinator/expert routing contract."""

import pytest

pytest.importorskip("langgraph")
pytest.importorskip("langchain_core")

from langgraph.graph import END

from engine_agent.agents.state import AgentNames, EdgeConditions
from engine_agent.agents.workflow import route_from_coordinator, route_from_expert


@pytest.mark.parametrize(
    ("target", "edge"),
    [
        (AgentNames.DESIGN_EXPERT, EdgeConditions.TO_DESIGN),
        (AgentNames.EVALUATION_EXPERT, EdgeConditions.TO_EVALUATION),
        (AgentNames.VISUALIZATION_EXPERT, EdgeConditions.TO_VISUALIZATION),
        (AgentNames.OPTIMIZATION_EXPERT, EdgeConditions.TO_OPTIMIZATION),
        (AgentNames.SIMULATION_EXPERT, EdgeConditions.TO_SIMULATION),
        (AgentNames.CHAT_EXPERT, EdgeConditions.TO_CHAT),
    ],
)
def test_coordinator_routes_each_stable_agent_name(target, edge):
    assert route_from_coordinator({"target_agent": target}) == edge


def test_coordinator_wait_and_error_precedence():
    assert route_from_coordinator({"waiting_for_user": True, "error_message": "late error"}) == END
    assert route_from_coordinator({"error_message": "failed"}) == EdgeConditions.TO_ERROR


def test_expert_error_precedes_result_and_sequence_continues_via_coordinator():
    assert (
        route_from_expert({"error_message": "failed", "final_result": "rendered message"})
        == EdgeConditions.TO_ERROR
    )
    assert route_from_expert({"next_action": "to_coordinator"}) == "to_coordinator"
    assert route_from_expert({"final_result": "done"}) == END
