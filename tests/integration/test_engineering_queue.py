"""受控 handler 验证服务端队列与独立授权，不启动工程软件。"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event

import pytest

from engine_agent.composition.container import create_engineering_container
from engine_agent.core.results import TaskResult
from engine_agent.engineering.service import EngineeringService
from engine_agent.platform.settings import Settings


def test_shared_queue_conflict_progress_and_cancellation(tmp_path):
    service = EngineeringService(
        create_engineering_container(Settings.from_env({}, project_root=tmp_path))
    )
    entered, release = Event(), Event()
    observed = []

    def controlled(payload, context):
        observed.append(payload.candidate_count)
        context.report(stage="test", message="started")
        entered.set()
        assert release.wait(15)
        return TaskResult("partial", "完成首项", {"completed": 1})

    name = "overall_design_tool"
    service.specs[name] = replace(service.specs[name], handler=controlled)
    repo = service.repo
    ctx1, ctx2 = [repo.create_context()["context_id"] for _ in range(2)]
    try:
        with ThreadPoolExecutor(max_workers=2) as clients:
            calls = list(clients.map(lambda _: service.submit(name, ctx1, "same"), range(2)))
        assert calls[0]["call_id"] == calls[1]["call_id"]
        assert entered.wait(15)
        call_id = calls[0]["call_id"]
        with pytest.raises(ValueError, match="conflict"):
            service.submit(name, ctx1, "same", {"candidate_count": 1})
        assert repo.list_call_events(ctx1, call_id)[0]["payload"]["stage"] == "test"
        assert service.envelope(repo.get_call(ctx1, call_id=call_id))["state"] == "running"
        queued = service.submit(name, ctx2, "other-client", {"candidate_count": 3})
        assert queued["state"] == "queued"
        assert service.cancel(ctx2, queued["call_id"])["state"] == "stopped"
        assert service.cancel(ctx1, call_id)["state"] == "running"
        release.set()
        service.worker.submit(lambda: None).result(timeout=10)
        terminal = service.submit(name, ctx1, "same")
        assert terminal["state"] == terminal["result"]["status"] == "partial"
        assert terminal["result"]["data"] == {"completed": 1}
        assert observed == [service.settings.overall_design_candidate_count]
    finally:
        release.set()
        service.close()


def test_confirmation_reconnect_uses_saved_parameters_and_records_failure(tmp_path):
    settings = Settings.from_env({}, project_root=tmp_path)
    service = EngineeringService(create_engineering_container(settings))
    name = "turbine_simulation_tool"
    ctx = service.repo.create_context()["context_id"]
    try:
        with pytest.raises(PermissionError):
            service.submit(name, ctx, "no-solver", constraints={"allow_solver": False})
        pending = service.submit(name, ctx, "pending")
        assert pending["state"] == "awaiting_confirmation"
        cores = pending["resolved_inputs"]["cores"]
        service.repo.set_full_access(ctx, True)
        assert service.submit(name, ctx, "pending") == pending
    finally:
        service.close()

    service = EngineeringService(
        create_engineering_container(replace(settings, cfx_solve_partitions=cores + 1))
    )
    received = []

    def controlled(payload, context):
        received.append(payload.cores)
        raise RuntimeError("controlled failure")

    service.specs[name] = replace(service.specs[name], handler=controlled)
    try:
        assert service.submit(name, ctx, "pending") == pending
        service.confirm(ctx, pending["call_id"], True)
        service.worker.submit(lambda: None).result(timeout=10)
        replay = service.submit(name, ctx, "pending")
        assert replay["state"] == "failed"
        assert replay["result"]["status"] == "error"
        assert replay["result"]["message"] == "controlled failure"
        assert received == [cores]
    finally:
        service.close()
