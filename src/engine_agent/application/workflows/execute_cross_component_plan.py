"""跨部件计划复用统一执行和恢复合同。"""

from engine_agent.application.workflows.execute_component_plan import ExecuteComponentPlan

SolverActions = frozenset({"simulate", "structural", "characteristic"})


class ExecuteCrossComponentPlan:
    def __init__(self, *, executor, policy, resolvers=None, observers=(), projector=None):
        self._runner = ExecuteComponentPlan(
            executor=executor,
            policy=policy,
            resolvers=resolvers,
            observers=observers,
            projector=projector,
        )

    def execute(self, plan, context, *, completed=None):
        return self._runner.execute(plan, context, completed=completed)


__all__ = ["ExecuteCrossComponentPlan", "SolverActions"]
