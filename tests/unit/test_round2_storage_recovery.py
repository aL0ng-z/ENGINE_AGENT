"""后台任务使用正式task标识时的重启、清理和等待恢复合同。"""

from types import SimpleNamespace
import pytest

from engine_agent.composition.container import create_application_container
from engine_agent.orchestration.adapters.langgraph.native_graph import NativeAgentWorkflow
from engine_agent.platform.maintenance import StorageMaintenance
from engine_agent.web.services import WebServices
from test_native_graph import ScriptedModel, call, report, turn_report


def workflow(container, responses):
    chief = ScriptedModel(responses=responses)
    unused = ScriptedModel(responses=[report()])
    return NativeAgentWorkflow(
        settings=container.settings,
        checkpoint_path=container.runtime_paths.graph_state_db,
        model_factory=lambda identity, mode: chief if identity == "chief" else unused,
    )


def test_waiting_task_survives_real_startup_and_resumes(isolated_container):
    c = isolated_container
    c.session_registry.save("restart")
    services = WebServices.from_container(c)
    first = workflow(c, [call("ask_user", {"question": "continue?"})])
    services.runtime_config.workflow = first
    services.runtime_config.initialized = True
    try:
        task = services.background_tasks.submit(
            {"session_id": "restart", "user_input": "ask before continuing"}, "ask before continuing"
        )
        services.background_tasks.executor.submit(lambda: None).result(timeout=10)
        assert c.session_repository.get_run(task["task_id"])["status"] == "waiting"
        before = first.checkpointer.get_tuple({"configurable": {"thread_id": task["task_id"]}})
        assert before is not None
    finally:
        services.background_tasks.close()
        first.close()
    restarted = create_application_container(c.settings, recover_runtime=True)
    resumed_services = WebServices.from_container(restarted)
    resumed = workflow(restarted, [turn_report("resumed")])
    resumed_services.runtime_config.workflow = resumed
    resumed_services.runtime_config.initialized = True
    try:
        assert restarted.session_repository.get_run(task["task_id"])["status"] == "waiting"
        after = resumed.checkpointer.get_tuple({"configurable": {"thread_id": task["task_id"]}})
        assert after.checkpoint == before.checkpoint
        resumed_services.background_tasks.reply("restart", task["task_id"], "continue")
        resumed_services.background_tasks.executor.submit(lambda: None).result(timeout=10)
        record = restarted.session_repository.get_run(task["task_id"])
        assert record["status"] == "succeeded", record
        assert record["metadata"]["message"] == "resumed"
    finally:
        resumed_services.background_tasks.close()
        resumed.close()
        restarted.close()


def test_prune_ignores_expired_business_tasks_but_keeps_engineering_candidates(
    isolated_container, monkeypatch
):
    c = isolated_container
    c.session_registry.save("prune")
    services = WebServices.from_container(c)
    services.runtime_config.workflow = SimpleNamespace()
    services.runtime_config.initialized = True
    monkeypatch.setattr(services.background_tasks, "_enqueue", lambda *args: None)
    task_ids = []
    try:
        for status in ("failed", "stopped", "interrupted", "succeeded"):
            task = services.background_tasks.submit(
                {"session_id": "prune", "user_input": status}, status
            )
            task_ids.append(task["task_id"])
            c.session_repository.update_run(
                task["task_id"], status=status, finished_at="2000-01-01T00:00:00+00:00"
            )
        run = c.run_manager.start(
            session_id="prune", turn_id=None, execution_id="engineering",
            design_task_id="engineering", scheme_index=1, design_version=1, kind="images"
        )
        c.session_repository.update_run(
            run.run_id, status="failed", finished_at="2000-01-01T00:00:00+00:00"
        )
        maintenance = StorageMaintenance(c.runtime_paths, c.session_repository, run_manager=c.run_manager)
        result = maintenance.prune(apply=False)
        assert any(item.get("run_id") == run.run_id for item in result["candidates"])
        assert not any("task_" in item["path"] for item in result["candidates"])
        assert all(c.session_repository.get_run(task_id) for task_id in task_ids)
        assert c.runtime_paths.run_dir(run.run_id).exists()
    finally:
        services.background_tasks.close()


def test_invalid_engineering_identifier_is_not_hidden(isolated_container):
    c = isolated_container
    c.session_registry.save("invalid")
    c.session_repository.save_run(
        run_id="task_not_an_engineering_id", session_id="invalid", kind="cfd", status="interrupted"
    )
    maintenance = StorageMaintenance(c.runtime_paths, c.session_repository, run_manager=c.run_manager)
    with pytest.raises(ValueError, match="run_id must match"):
        maintenance.reconcile()
