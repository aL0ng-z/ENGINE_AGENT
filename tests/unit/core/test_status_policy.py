"""core.workflow.status_policy 合同：TaskStatus 到 StageStatus 的唯一无损映射。"""

from __future__ import annotations

import pytest

from engine_agent.core.results import TaskStatus
from engine_agent.core.workflow.status_policy import task_status_to_stage_status
from engine_agent.core.workflow.model import StageStatus


@pytest.mark.parametrize(
    "task_status, expected",
    [
        (TaskStatus.PENDING, StageStatus.PENDING),
        (TaskStatus.RUNNING, StageStatus.RUNNING),
        (TaskStatus.SUCCESS, StageStatus.SUCCESS),
        (TaskStatus.PARTIAL, StageStatus.PARTIAL),
        (TaskStatus.ERROR, StageStatus.FAILED),
        (TaskStatus.STOPPED, StageStatus.STOPPED),
        (TaskStatus.WAITING_FOR_USER, StageStatus.WAITING_FOR_USER),
    ],
)
def test_every_task_status_maps_losslessly(task_status, expected):
    assert task_status_to_stage_status(task_status) is expected


def test_mapping_covers_all_seven_statuses_exactly_once():
    from engine_agent.core.workflow import status_policy

    table = status_policy._TASK_STATUS_TO_STAGE_STATUS
    assert len(table) == len(TaskStatus)
    assert set(table.values()) == {
        StageStatus.PENDING,
        StageStatus.RUNNING,
        StageStatus.SUCCESS,
        StageStatus.PARTIAL,
        StageStatus.FAILED,
        StageStatus.STOPPED,
        StageStatus.WAITING_FOR_USER,
    }


def test_skipped_is_not_a_tool_status_mapping_target():
    from engine_agent.core.workflow import status_policy

    assert StageStatus.SKIPPED not in status_policy._TASK_STATUS_TO_STAGE_STATUS.values()


def test_string_values_are_accepted_and_normalized():
    assert task_status_to_stage_status("running") is StageStatus.RUNNING
    with pytest.raises(ValueError):
        task_status_to_stage_status("skipped")


def test_status_policy_does_not_import_tooling_or_application_layers():
    import engine_agent.core.workflow.status_policy as module

    source = open(module.__file__, encoding="utf-8").read()
    assert "engine_agent.tooling" not in source
    assert "engine_agent.application" not in source
    assert "engine_agent.orchestration" not in source
