from engine_agent.platform.design_identity import design_task_id_for_execution


def test_design_task_identity_is_stable_per_execution_and_task_ordinal():
    first = design_task_id_for_execution("task_20260722_120000_execution", 2)

    assert first == design_task_id_for_execution("task_20260722_120000_execution", 2)
    assert first.startswith("task_20260722_120000_design_2_")
    assert first != design_task_id_for_execution("task_20260722_120000_execution", 3)
    assert first != design_task_id_for_execution("task_20260722_120001_execution", 2)
