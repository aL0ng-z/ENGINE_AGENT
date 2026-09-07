"""正式工具状态到阶段状态的唯一纯映射。

``TaskStatus``（core/results）到 ``StageStatus``（core/workflow/model）的一一
映射（PLAN.md 第五节表格）。``SKIPPED`` 由计划执行过程显式产生，不作为工具
返回值的映射目标。本模块是唯一实现，不依赖 tooling 或应用策略。
"""

from __future__ import annotations

from ..results import TaskStatus
from .model import StageStatus

_TASK_STATUS_TO_STAGE_STATUS: dict[TaskStatus, StageStatus] = {
    TaskStatus.PENDING: StageStatus.PENDING,
    TaskStatus.RUNNING: StageStatus.RUNNING,
    TaskStatus.SUCCESS: StageStatus.SUCCESS,
    TaskStatus.PARTIAL: StageStatus.PARTIAL,
    TaskStatus.ERROR: StageStatus.FAILED,
    TaskStatus.STOPPED: StageStatus.STOPPED,
    TaskStatus.WAITING_FOR_USER: StageStatus.WAITING_FOR_USER,
}


def task_status_to_stage_status(status: TaskStatus) -> StageStatus:
    """Map a formal tool status losslessly to its stage status."""

    return _TASK_STATUS_TO_STAGE_STATUS[TaskStatus(status)]


__all__ = ["task_status_to_stage_status"]
