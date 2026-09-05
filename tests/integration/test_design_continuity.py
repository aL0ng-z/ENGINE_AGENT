from __future__ import annotations

import pytest

from engine_agent.agents.compressor.design_state import (
    persist_manual_design,
    read_design_params,
    record_evaluated_performance,
    select_performance_superlative,
)
from engine_agent.agents.session import ConversationMemory
from engine_agent.bootstrap import create_application_container
from engine_agent.engineering.compressor.contracts import (
    BLADE_22D_BASELINE,
    BLADE_22D_PARAM_NAMES,
)
from engine_agent.platform import Settings
from engine_agent.web.blueprints.chat import _initial_state


class _Progress:
    def emit(self, _event) -> None:
        return None


def _container(tmp_path, session_id: str, turn_id: str):
    container = create_application_container(
        Settings.from_env({}, project_root=tmp_path, warn_legacy=False)
    )
    with container.session_repository.unit_of_work() as uow:
        uow.save_memory(session_id, ConversationMemory(), expected_revision=0)
        uow.begin_turn(session_id, turn_id, status="running")
    return container


@pytest.mark.integration
def test_manual_centrifugal_22d_design_survives_a_new_turn(tmp_path):
    session_id = "session_manual_centrifugal"
    first_turn = "turn_manual_evaluation"
    container = _container(tmp_path, session_id, first_turn)
    params = dict(zip(BLADE_22D_PARAM_NAMES, BLADE_22D_BASELINE, strict=True))
    state = _initial_state(
        "评估这组完整的离心压气机 22 维参数",
        "zh",
        None,
        session_id=session_id,
        turn_id=first_turn,
        execution_id="task_20260825_081000",
    )

    with container.agent_execution_scope(
        session_id=session_id,
        execution_id="task_20260825_081000",
        turn_id=first_turn,
        progress_sink=_Progress(),
    ):
        design = persist_manual_design(state, params)

    assert design["parameter_contract"] == "centrifugal-22d-v1"
    assert design["designs"][0]["params_by_name"] == params
    assert len(design["designs"][0]["params_22d"]) == 22

    second_turn = "turn_manual_optimize"
    with container.session_repository.unit_of_work() as uow:
        uow.begin_turn(session_id, second_turn, status="running")
    next_state = _initial_state(
        "继续用 DE 算法优化",
        "zh",
        state,
        session_id=session_id,
        turn_id=second_turn,
        execution_id="task_20260825_081500",
    )
    reference = design["design_ref"]["schemes"][0]

    with container.agent_execution_scope(
        session_id=session_id,
        execution_id="task_20260825_081500",
        turn_id=second_turn,
        progress_sink=_Progress(),
    ):
        restored = read_design_params(
            design["task_id"],
            reference["scheme_index"],
            reference["design_version"],
        )

    assert next_state["design_params"]["parameter_contract"] == "centrifugal-22d-v1"
    assert next_state["active_design_ref"] == design["design_ref"]
    assert next_state["selected_scheme_indices"] == [1]
    assert restored == pytest.approx(BLADE_22D_BASELINE)


@pytest.mark.integration
def test_native_performance_fields_keep_scheme_identity_and_selection():
    state = {}
    design_params = {
        "parameter_contract": "centrifugal-22d-v1",
        "designs": [
            {
                "rank": 1,
                "params_22d": list(BLADE_22D_BASELINE),
                "predicted_performance": {
                    "IsEff2": 0.75,
                    "MassOut": 0.84,
                    "PressRatio": 4.6,
                },
            },
            {
                "rank": 2,
                "params_22d": list(BLADE_22D_BASELINE),
                "predicted_performance": {
                    "IsEff2": 0.77,
                    "MassOut": 0.82,
                    "PressRatio": 4.7,
                },
            },
        ],
    }
    evaluated = record_evaluated_performance(
        state,
        [3, 7],
        {
            "predictions": [
                {
                    "performance": {
                        "IsEff2": 0.76,
                        "MassOut": 0.83,
                        "PressRatio": 4.65,
                    }
                },
                {
                    "performance": {
                        "IsEff2": 0.78,
                        "MassOut": 0.81,
                        "PressRatio": 4.72,
                    }
                },
            ]
        },
    )

    assert set(evaluated["3"]) == {"IsEff2", "MassOut", "PressRatio"}
    assert select_performance_superlative("选择效率最高的方案", design_params) == 2
    assert (
        select_performance_superlative(
            "选择 PressRatio 最大的方案", design_params, evaluated
        )
        == 7
    )
