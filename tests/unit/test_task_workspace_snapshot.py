"""任务API的当前工作区来自持久会话，不按任务创建顺序重放。"""

import pytest

from engine_agent.web.factory import create_app


@pytest.mark.parametrize("resume_result", ["new", "unchanged", "cancel"])
def test_task_snapshot_uses_authoritative_workspace(isolated_container, resume_result):
    app = create_app({"TESTING": True}, container=isolated_container, initialize=False)
    services = app.extensions["engine_agent.web_services"]
    count = 0

    def fact(value):
        return {
            "component": "turbine", "tool": "turbine_design_tool", "status": "success",
            "request_id": "request", "fact_id": value,
            "data": {"active_design_ref": {"source_run_id": value}},
        }

    first, later, resumed = fact("A-first"), fact("B-later"), fact("A-resumed")

    class Workflow:
        def run_turn(self, state, **kwargs):
            nonlocal count
            count += 1
            return {
                **state,
                "waiting_for_user": count == 1,
                "user_question": "confirm?" if count == 1 else "",
                "workflow_status": "completed",
                "final_result": "done",
                "tool_results": (
                    [first] if count == 1 else [later] if count == 2
                    else [first, resumed] if resume_result == "new" else [first]
                ),
            }

    services.runtime_config.workflow = Workflow()

    def drain():
        services.background_tasks.executor.submit(lambda: None).result(timeout=5)

    client = app.test_client()
    try:
        state = {"session_id": "ordered", "user_input": "design", "workspace_component_id": "turbine"}
        a = services.background_tasks.submit(state, "A")["task_id"]
        drain()
        b = services.background_tasks.submit(state, "B")["task_id"]
        drain()
        action = "cancel" if resume_result == "cancel" else "reply"
        response = client.post(f"/api/tasks/{a}/{action}", json={"session_id": "ordered", "message": "confirm"})
        assert response.status_code == 200
        drain()
        snapshot = client.get("/api/tasks?session_id=ordered").json
        assert [task["task_id"] for task in snapshot["tasks"]] == [b, a]
        expected = "A-resumed" if resume_result == "new" else "B-later"
        assert snapshot["component_workspaces"]["turbine"]["active_design_ref"] == {"source_run_id": expected}
        persisted = isolated_container.session_repository.load("ordered")["current_state"]["component_workspaces"]
        assert snapshot["component_workspaces"] == persisted
        other = client.get("/api/tasks?session_id=other").json
        assert other["tasks"] == []
        assert not other["component_workspaces"].get("turbine")
    finally:
        services.close()
