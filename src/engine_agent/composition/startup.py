"""冷启动恢复副作用的唯一所有者（Phase 10）。

把 ``mark_running_interrupted`` + ``StorageMaintenance.reconcile`` 从纯对象
装配中分离。迁移兼容期由 ``create_application_container(recover_runtime=...)``
委托；未来 Web 进程启动路径应直接构造并显式调用，避免多个装配入口各自恢复。
"""

from __future__ import annotations

from typing import Any

from engine_agent.platform.maintenance import StorageMaintenance
from engine_agent.platform.runtime_owner import RuntimeOwner


class StartupCoordinator:
    """一次冷启动的恢复动作边界。"""

    def __init__(
        self,
        runtime_paths: Any,
        session_repository: Any,
        *,
        run_manager: Any,
        owner: RuntimeOwner,
    ) -> None:
        self.runtime_paths = runtime_paths
        self.session_repository = session_repository
        self.run_manager = run_manager
        self.owner = owner

    def recover(self) -> None:
        """把 Web 进程的活动运行标为中断并 reconcile 一次。"""

        self.owner.assert_owned(self.runtime_paths.data_dir)
        self.session_repository.mark_running_interrupted()
        for status in ("queued", "stopping"):
            for task in self.session_repository.list_runs(kind="agent_task", status=status):
                with self.session_repository.unit_of_work() as uow:
                    uow.save_run(run_id=task["run_id"], status="interrupted")
                    uow.update_turn(task["turn_id"], status="interrupted")
        StorageMaintenance(
            self.runtime_paths,
            self.session_repository,
            run_manager=self.run_manager,
        ).reconcile()


__all__ = ["StartupCoordinator"]
