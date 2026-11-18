"""受控工程调用验证原生图重开后的稳定身份、授权与结果回填。"""

from threading import Event, Thread

from engine_agent.engineering.client import RemoteRegistry, RemoteTool
from engine_agent.orchestration.adapters.langgraph.native_graph import WorkflowDetached
from engine_agent.tooling.adapters.agent_execution import bind_tool_execution
from engine_agent.tooling.contracts import ExecutionContext
from test_native_graph import call, report, setup_graph, state, turn_report


class ControlledService:
    def __init__(self, initial_state):
        self.state = initial_state
        self.accepted = Event()
        self.requests = []
        self.confirmations = []

    async def acall(self, name, args):
        if name == "controlled_tool":
            self.requests.append(args)
            self.accepted.set()
        elif name == "host_confirm":
            self.confirmations.append(args)
            self.state = "succeeded"
        elif name == "call_events":
            return {"events": []}
        else:
            assert name == "call_get"
        return {
            "call_id": "controlled-call",
            "context_id": "s_test",
            "state": self.state,
            "resolved_inputs": {"value": 5},
            "result": (
                {"status": "success", "message": "完成", "data": {"value": 5}, "artifacts": {}}
                if self.state == "succeeded"
                else None
            ),
        }


def setup_remote(tmp_path, service, first):
    spec = RemoteTool(
        "controlled_tool",
        "受控工程工具",
        "performance",
        "simulation",
        "simulation",
        {"type": "object", "properties": {"value": {"type": "integer"}}},
        (),
        (),
    )
    registry = RemoteRegistry(service, {(spec.component, spec.name): spec})
    scripts = {"chief": [turn_report()], "chief.simulation": [report()]}
    if first:
        scripts["chief"].insert(
            0, call("delegate_chief_simulation", {"goal": "计算", "allow_solver": True})
        )
        scripts["chief.simulation"].insert(0, call("controlled_tool", {"value": 5}))
    return setup_graph(tmp_path, scripts)[0], registry


def run_task(workflow, registry, text, *, recovering=False):
    with bind_tool_execution(
        registry,
        ExecutionContext("s_test", "e_test", "t_test", metadata={"resume_pending": recovering}),
    ):
        return workflow.run_turn(state(text))


def test_remote_confirmation_restores_exact_call(tmp_path):
    service = ControlledService("awaiting_confirmation")
    workflow, registry = setup_remote(tmp_path, service, True)
    try:
        first = run_task(workflow, registry, "求解")
        assert first["pending_interaction"]["payload"] == {"value": 5}
    finally:
        workflow.close()
    workflow, registry = setup_remote(tmp_path, service, False)
    try:
        pending = run_task(workflow, registry, "求解", recovering=True)
        assert pending["pending_interaction"] == first["pending_interaction"]
        assert not service.confirmations
        result = run_task(workflow, registry, "确认")
        assert result["tool_results"][0]["data"] == {"value": 5}
        assert len(service.requests) == 2
        assert service.requests[0] == service.requests[1]
        assert service.confirmations == [
            {"call_id": "controlled-call", "context_id": "s_test", "approved": True}
        ]
    finally:
        workflow.close()


def test_service_completion_while_web_closed_reconnects_once(tmp_path):
    service = ControlledService("running")
    workflow, registry = setup_remote(tmp_path, service, True)
    detached = Event()

    def consume():
        try:
            run_task(workflow, registry, "计算")
        except WorkflowDetached:
            detached.set()

    task = Thread(target=consume)
    task.start()
    try:
        assert service.accepted.wait(10)
        workflow.request_shutdown()
        task.join(10)
        assert detached.is_set()
    finally:
        workflow.close()
    service.state = "succeeded"
    workflow, registry = setup_remote(tmp_path, service, False)
    try:
        result = run_task(workflow, registry, "计算", recovering=True)
        assert result["tool_results"][0]["data"] == {"value": 5}
        # 若 Web 的任务终态写入丢失，直接从已完成的图恢复。
        assert (
            run_task(workflow, registry, "计算", recovering=True)["tool_results"]
            == result["tool_results"]
        )
        assert len(service.requests) == 2
        assert service.requests[0] == service.requests[1]
    finally:
        workflow.close()
