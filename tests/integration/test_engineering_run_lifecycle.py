from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from pydantic import BaseModel

from engine_agent.agents.session import ConversationMemory
from engine_agent.bootstrap import create_application_container
from engine_agent.engineering.compressor.component import _runtime_bound_spec
from engine_agent.engineering.compressor.characteristic.command_log import (
    record_characteristic_command,
)
from engine_agent.engineering.compressor.contracts import BLADE_22D_PARAM_BOUNDS
from engine_agent.platform import Settings
from engine_agent.tooling import (
    ExecutionCancelled,
    TaskResult,
    TaskStatus,
    ToolSpec,
)
from engine_agent.web.services import WebServices
from engine_agent.web.services.artifacts import ArtifactService


class _Input(BaseModel):
    value: int = 1


class _StructuralInput(_Input):
    # 结构入口在运行创建前解析转速来源；发布测试仍须提供此输入合同。
    rotation_speed: float | None = None


def _design_values(variant: int = 0) -> list[float]:
    """Return a distinct, in-bounds centrifugal 22D design for lifecycle tests."""

    fraction = 0.45 + 0.01 * variant
    return [
        lower + fraction * (upper - lower)
        for lower, upper in BLADE_22D_PARAM_BOUNDS
    ]


class _Progress:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def emit(self, event) -> None:
        self.events.append(dict(event))


def _container_and_context(tmp_path, *, session_id: str, turn_id: str):
    settings = Settings.from_env({}, project_root=tmp_path, warn_legacy=False)
    container = create_application_container(settings)
    with container.session_repository.unit_of_work() as uow:
        uow.save_memory(session_id, ConversationMemory(), expected_revision=0)
        uow.begin_turn(session_id, turn_id, status="running")
    progress = _Progress()
    context = container.execution_context(
        session_id=session_id,
        execution_id=f"exec_{session_id}",
        turn_id=turn_id,
        progress_sink=progress,
    )
    return container, context, progress


def _spec(name: str, handler) -> ToolSpec:
    return ToolSpec(
        name=name,
        component="compressor",
        capability="design" if name == "blade_design_tool" else "simulation",
        input_model=_StructuralInput if name == "structural_simulation_tool" else _Input,
        handler=handler,
    )


def _request_managed_presentation(managed, *, kind: str = "cfd") -> Path:
    run_context = managed.run_context
    assert run_context is not None
    geometry_root = Path(managed.metadata["compressor_paths"].geometry_dir)
    if kind == "cfd":
        folder = (
            geometry_root
            / "cfd_results"
            / run_context.design_task_id
            / f"scheme{run_context.scheme_index}_v{run_context.design_version}"
            / "flow_field"
        )
        folder.mkdir(parents=True)
        (folder / "0.5_flow.csv").write_text("x,y\n1,2\n", encoding="utf-8")
        (folder / "performance.txt").write_text("ok", encoding="utf-8")
    else:
        folder = (
            geometry_root
            / "structural_results"
            / run_context.design_task_id
            / f"scheme{run_context.scheme_index}_v{run_context.design_version}"
        )
        folder.mkdir(parents=True)
        (folder / "tecplot.plt").write_bytes(b"plot")
        (folder / f"scheme{run_context.scheme_index}_scaled.geomTurbo").write_text(
            "\n".join(
                (
                    "NI_BEGIN nirow",
                    "NAME impeller",
                    "TYPE normal",
                    "PERIODICITY 11",
                    "NI_END nirow",
                )
            ),
            encoding="utf-8",
        )
    managed.report(
        stage="visualization_pending",
        progress=98,
        message="waiting for publication",
        presentation_path=str(folder),
        viewer_base_url="http://127.0.0.1:9000",
        viz_type=kind,
        viewer_port=9000,
    )
    return folder


def test_managed_tool_publishes_once_then_marks_run_succeeded(tmp_path):
    container, context, progress = _container_and_context(
        tmp_path, session_id="session_success", turn_id="turn_success"
    )
    source = tmp_path / "curve.png"
    source.write_bytes(b"png-result")
    observed: dict[str, str] = {}

    def handler(_payload, managed):
        assert managed.run_context is not None
        run = container.session_repository.get_run(managed.run_context.run_id)
        assert run is not None and run["status"] == "running"
        pending = managed.publish_artifact(source, category="images")
        observed["pending"] = pending
        managed.report(stage="generated", image_path=pending)
        return TaskResult(TaskStatus.SUCCESS, data={"image_path": pending, "value": 7})

    runtime = container.component_runtime("compressor")
    result = _runtime_bound_spec(_spec("blade_design_tool", handler), runtime).invoke(
        {"value": 7}, context
    )

    assert observed["pending"].startswith("artifact-pending://")
    assert result.status is TaskStatus.SUCCESS
    assert result.data["image_path"].startswith("/api/artifacts/a_")
    assert result.artifacts["run_result"].startswith("/api/artifacts/a_")
    assert result.artifacts["result_manifest"].startswith("/api/artifacts/a_")
    generated_event = next(event for event in progress.events if event["stage"] == "generated")
    assert generated_event["image_path"] == result.data["image_path"]
    assert progress.events[0]["stage"] == "engineering_run_started"
    assert progress.events[-1]["stage"] == "engineering_run_completed"
    assert progress.events[-1]["status"] == "succeeded"

    runs = container.session_repository.list_runs(session_id="session_success")
    assert len(runs) == 1
    assert runs[0]["status"] == "succeeded"
    assert result.data["run_id"] == runs[0]["run_id"]
    assert result.data["design_task_id"] == runs[0]["design_task_id"]
    assert result.data["scheme_index"] == runs[0]["scheme_index"]
    assert result.data["design_version"] == runs[0]["design_version"]
    assert result.data["kind"] == runs[0]["kind"]
    run_event_types = [
        event["event_type"]
        for event in container.session_repository.list_run_events(runs[0]["run_id"])
    ]
    assert "engineering_run_started" in run_event_types
    assert "engineering_run_completed" in run_event_types
    artifacts = container.session_repository.list_artifacts(run_id=runs[0]["run_id"])
    assert artifacts
    assert all(artifact["status"] == "ready" for artifact in artifacts)
    assert all(artifact["run_id"] == runs[0]["run_id"] for artifact in artifacts)
    assert all(
        (container.runtime_paths.data_dir / artifact["relative_path"]).exists()
        for artifact in artifacts
    )
    assert not container.runtime_paths.outputs_dir.exists()
    assert not container.runtime_paths.sessions_dir.exists()
    assert not container.runtime_paths.run_dir(runs[0]["run_id"], "input", "presentation").exists()


def test_managed_partial_result_can_publish_resumable_artifacts_after_cancellation(
    tmp_path,
):
    container, context, progress = _container_and_context(
        tmp_path,
        session_id="session_partial_characteristic",
        turn_id="turn_partial_characteristic",
    )
    source = tmp_path / "completed-speed.csv"
    source.write_text("speed,flow\n1.0,2.4\n", encoding="utf-8")

    def handler(_payload, managed):
        pending = managed.publish_artifact(source, category="characteristic_file")
        managed.cancellation_token.cancel()
        return TaskResult(
            TaskStatus.PARTIAL,
            message="特性图已中断，已保留完成的转速线",
            data={
                "publish_partial": True,
                "interrupted": True,
                "successful_lines": 1,
                "failed_lines": 0,
                "csv_file": pending,
            },
        )

    runtime = container.component_runtime("compressor")
    result = _runtime_bound_spec(
        _spec("characteristic_line_tool", handler),
        runtime,
    ).invoke({"value": 1}, context)

    assert result.status is TaskStatus.PARTIAL
    assert result.data["interrupted"] is True
    assert result.data["csv_file"].startswith("/api/artifacts/a_")
    assert result.artifacts["result_manifest"].startswith("/api/artifacts/a_")
    runs = container.session_repository.list_runs(session_id="session_partial_characteristic")
    assert len(runs) == 1
    assert runs[0]["status"] == "succeeded"
    assert runs[0]["metadata"]["domain_status"] == "partial"
    assert runs[0]["metadata"]["publication_status"] == "succeeded"
    artifacts = container.session_repository.list_artifacts(run_id=runs[0]["run_id"])
    assert artifacts and all(item["status"] == "ready" for item in artifacts)
    assert progress.events[-1]["stage"] == "engineering_run_completed"
    assert progress.events[-1]["status"] == "partial"
    assert "partial results" in progress.events[-1]["message"]
    completed_event = next(
        event
        for event in container.session_repository.list_run_events(runs[0]["run_id"])
        if event["event_type"] == "completed"
    )
    assert completed_event["event_type"] == "completed"
    assert completed_event["status"] == "partial"
    assert completed_event["detail"]["publication_status"] == "succeeded"


def test_managed_partial_result_without_opt_in_is_not_published(tmp_path):
    container, context, progress = _container_and_context(
        tmp_path,
        session_id="session_unpublished_partial",
        turn_id="turn_unpublished_partial",
    )
    source = tmp_path / "incomplete-speed.csv"
    source.write_text("speed,flow\n1.0,2.4\n", encoding="utf-8")

    def handler(_payload, managed):
        pending = managed.publish_artifact(source, category="characteristic_file")
        return TaskResult(
            TaskStatus.PARTIAL,
            message="结果尚未形成可恢复快照",
            data={"csv_file": pending},
        )

    runtime = container.component_runtime("compressor")
    result = _runtime_bound_spec(
        _spec("characteristic_line_tool", handler),
        runtime,
    ).invoke({"value": 1}, context)

    assert result.status is TaskStatus.PARTIAL
    assert result.data["csv_file"].startswith("artifact-pending://")
    runs = container.session_repository.list_runs(session_id="session_unpublished_partial")
    assert len(runs) == 1
    assert runs[0]["status"] == "failed"
    assert container.session_repository.list_artifacts(run_id=runs[0]["run_id"]) == []
    assert progress.events[-1]["stage"] == "engineering_run_completed"
    assert progress.events[-1]["status"] == "failed"


def test_managed_cancellation_without_recoverable_points_does_not_publish(tmp_path):
    container, context, _progress = _container_and_context(
        tmp_path,
        session_id="session_empty_cancel",
        turn_id="turn_empty_cancel",
    )

    def handler(_payload, managed):
        managed.cancellation_token.cancel()
        return TaskResult(
            TaskStatus.PARTIAL,
            message="尚无已完成工况",
            data={
                "publish_partial": False,
                "actual_points": 0,
                "resume_available": False,
            },
        )

    runtime = container.component_runtime("compressor")
    with pytest.raises(ExecutionCancelled):
        _runtime_bound_spec(
            _spec("characteristic_line_tool", handler),
            runtime,
        ).invoke({"value": 1}, context)

    runs = container.session_repository.list_runs(session_id="session_empty_cancel")
    assert len(runs) == 1
    assert runs[0]["status"] == "cancelled"
    assert container.session_repository.list_artifacts(run_id=runs[0]["run_id"]) == []


def test_managed_progress_streams_solve_start_but_defers_commit_events(tmp_path):
    container, context, progress = _container_and_context(
        tmp_path,
        session_id="session_realtime_progress",
        turn_id="turn_realtime_progress",
    )
    image = tmp_path / "realtime.png"
    image.write_bytes(b"png")
    viewer_calls = []

    def launch_viewer(**kwargs):
        artifact = container.session_repository.get_artifact(kwargs["artifact_id"])
        assert artifact is not None and artifact["status"] == "ready"
        viewer_calls.append(dict(kwargs))
        return True

    container.component_runtime("compressor").viewer_launcher = launch_viewer

    def handler(_payload, managed):
        managed.report(
            stage="simulation_solve_start",
            progress=60,
            message="solver running",
            web_monitor_port=5103,
            web_monitor_url="http://127.0.0.1:5103",
        )
        assert progress.events[-1]["stage"] == "simulation_solve_start"
        assert progress.events[-1]["run_id"].startswith("r_")
        assert progress.events[-1]["analysis_type"] == "cfd"

        image_token = managed.publish_artifact(image, category="images")
        managed.report(
            stage="visualization_image",
            progress=90,
            message="image ready",
            image_path=image_token,
        )
        _request_managed_presentation(managed)
        managed.report(
            stage="simulation_complete",
            progress=100,
            message="calculation complete",
        )
        assert [event["stage"] for event in progress.events] == [
            "engineering_run_started",
            "simulation_solve_start",
        ]
        return TaskResult(TaskStatus.SUCCESS, data={"image_path": image_token})

    result = _runtime_bound_spec(
        _spec("cfd_simulation_tool", handler),
        container.component_runtime("compressor"),
    ).invoke({"value": 1}, context)

    stages = [event["stage"] for event in progress.events]
    assert stages == [
        "engineering_run_started",
        "simulation_solve_start",
        "visualization_image",
        "visualization_interactive",
        "simulation_complete",
        "engineering_run_completed",
    ]
    image_event = next(
        event for event in progress.events if event["stage"] == "visualization_image"
    )
    viewer_event = next(
        event for event in progress.events if event["stage"] == "visualization_interactive"
    )
    assert image_event["image_path"].startswith("/api/artifacts/a_")
    assert viewer_event["viewer_status"] == "ready"
    assert viewer_calls == [
        {
            "port": 9000,
            "artifact_id": viewer_event["artifact_id"],
        }
    ]
    assert result.status is TaskStatus.SUCCESS
    assert result.data["presentation"]["status"] == "ready"
    presentation_artifact = container.session_repository.get_artifact(viewer_event["artifact_id"])
    assert "/result/cfd/engineering/cfd_results/" in presentation_artifact["relative_path"].replace(
        "\\", "/"
    )
    assert not container.runtime_paths.run_dir(
        viewer_event["run_id"], "input", "presentation"
    ).exists()


def test_structural_presentation_binds_final_result_artifact_after_commit(tmp_path):
    container, context, progress = _container_and_context(
        tmp_path,
        session_id="session_structural_presentation",
        turn_id="turn_structural_presentation",
    )
    viewer_calls = []
    services = WebServices.from_container(container)
    context = container.execution_context(
        session_id="session_structural_presentation",
        execution_id=context.execution_id,
        turn_id=context.turn_id,
        progress_sink=progress,
        metadata={
            "presentation_sink": services.callbacks.presentation_sink(
                context.session_id,
                context.turn_id,
            ),
        },
    )

    def launch_viewer(**kwargs):
        artifact = container.session_repository.get_artifact(kwargs["artifact_id"])
        run = container.session_repository.get_run(artifact["run_id"])
        assert artifact["status"] == "ready"
        assert run["status"] == "succeeded"
        viewer_calls.append(dict(kwargs))
        return True

    container.component_runtime("compressor").viewer_launcher = launch_viewer

    def handler(_payload, managed):
        _request_managed_presentation(managed, kind="structural")
        return TaskResult(TaskStatus.SUCCESS, data={"calculation": "complete"})

    result = _runtime_bound_spec(
        _spec("structural_simulation_tool", handler),
        container.component_runtime("compressor"),
    ).invoke({"value": 1}, context)

    event = next(item for item in progress.events if item["stage"] == "visualization_interactive")
    artifact = container.session_repository.get_artifact(event["artifact_id"])
    assert result.data["presentation"]["status"] == "ready"
    assert viewer_calls == [{"port": 9000, "artifact_id": event["artifact_id"]}]
    assert "/result/structural/engineering/structural_results/" in artifact[
        "relative_path"
    ].replace("\\", "/")
    run_root = container.runtime_paths.run_dir(event["run_id"])
    assert not (run_root / "input" / "presentation").exists()
    presentation = container.runtime_paths.data_dir / artifact["relative_path"]
    manifest = json.loads((presentation / "presentation.json").read_text(encoding="utf-8"))
    assert manifest["kind"] == "structural"
    assert manifest["run_id"] == event["run_id"]
    assert manifest["blade_periodicity"] == 11
    history = container.session_registry.get(context.session_id).visualization_history
    assert len(history) == 1
    assert history[0]["artifact_id"] == event["artifact_id"]
    assert history[0]["run_id"] == event["run_id"]


def test_viewer_failure_is_a_retryable_presentation_warning_after_publication(
    tmp_path,
):
    container, context, progress = _container_and_context(
        tmp_path,
        session_id="session_viewer_warning",
        turn_id="turn_viewer_warning",
    )
    container.component_runtime("compressor").viewer_launcher = lambda **_kwargs: False

    def handler(_payload, managed):
        _request_managed_presentation(managed)
        return TaskResult(TaskStatus.SUCCESS, data={"calculation": "complete"})

    result = _runtime_bound_spec(
        _spec("cfd_simulation_tool", handler),
        container.component_runtime("compressor"),
    ).invoke({"value": 1}, context)

    assert result.status is TaskStatus.SUCCESS
    assert result.data["calculation"] == "complete"
    assert result.data["presentation"]["status"] == "unavailable"
    assert result.data["presentation"]["retryable"] is True
    assert result.data["warnings"] == ["Viewer 未能加载已发布的可视化数据"]
    assert [event["stage"] for event in progress.events] == [
        "engineering_run_started",
        "visualization_unavailable",
        "engineering_run_completed",
    ]
    presentation_event = next(
        event for event in progress.events if event["stage"] == "visualization_unavailable"
    )
    artifact = container.session_repository.get_artifact(presentation_event["artifact_id"])
    assert artifact is not None and artifact["status"] == "ready"
    run = container.session_repository.get_run(presentation_event["run_id"])
    assert run is not None and run["status"] == "succeeded"


def test_publication_failure_keeps_recoverable_presentation_without_ready_artifact(
    tmp_path,
    monkeypatch,
):
    from engine_agent.platform.maintenance import StorageMaintenance, StorageSafetyError

    container, context, progress = _container_and_context(
        tmp_path,
        session_id="session_publication_recovery",
        turn_id="turn_publication_recovery",
    )
    viewer_calls = []
    services = WebServices.from_container(container)
    context = container.execution_context(
        session_id="session_publication_recovery",
        execution_id=context.execution_id,
        turn_id=context.turn_id,
        progress_sink=progress,
        metadata={
            "presentation_sink": services.callbacks.presentation_sink(
                context.session_id,
                context.turn_id,
            ),
        },
    )
    container.component_runtime("compressor").viewer_launcher = (
        lambda **kwargs: viewer_calls.append(dict(kwargs)) or True
    )
    original_publish = container.run_manager.publish_from_work

    def fail_publish(*_args, **_kwargs):
        raise PermissionError("simulated publication failure")

    monkeypatch.setattr(container.run_manager, "publish_from_work", fail_publish)

    def handler(_payload, managed):
        _request_managed_presentation(managed, kind="structural")
        return TaskResult(TaskStatus.SUCCESS, data={"calculation": "complete"})

    with pytest.raises(PermissionError, match="simulated publication failure"):
        _runtime_bound_spec(
            _spec("structural_simulation_tool", handler),
            container.component_runtime("compressor"),
        ).invoke({"value": 1}, context)

    run = container.session_repository.list_runs(session_id="session_publication_recovery")[0]
    assert run["status"] == "failed"
    assert viewer_calls == []
    assert not any(
        item["status"] in {"ready", "published", "available"}
        for item in container.session_repository.list_artifacts(run_id=run["run_id"])
    )
    assert not any(
        event["event_type"] == "presentation_ready"
        for event in container.session_repository.list_run_events(run["run_id"])
    )
    assert container.session_registry.get(context.session_id).visualization_history == []
    candidate_manifests = list(
        container.runtime_paths.run_dir(run["run_id"], "work", "publication").rglob(
            "presentation.json"
        )
    )
    assert len(candidate_manifests) == 1
    assert not container.runtime_paths.run_dir(run["run_id"], "input", "presentation").exists()

    monkeypatch.setattr(container.run_manager, "publish_from_work", original_publish)
    maintenance = StorageMaintenance(
        container.runtime_paths,
        container.session_repository,
        run_manager=container.run_manager,
        viewer_launcher=lambda **kwargs: viewer_calls.append(dict(kwargs)) or True,
    )
    manifest_path = candidate_manifests[0]
    original_manifest = manifest_path.read_text(encoding="utf-8")
    identity_mismatch = json.loads(original_manifest)
    identity_mismatch["design_version"] += 1
    manifest_path.write_text(
        json.dumps(identity_mismatch, ensure_ascii=False),
        encoding="utf-8",
    )
    with pytest.raises(
        StorageSafetyError,
        match="design_version does not match source run",
    ):
        maintenance.recover_visualizations(
            session_id="session_publication_recovery",
            run_ids=[run["run_id"]],
        )
    manifest_path.write_text(original_manifest, encoding="utf-8")

    signature_mismatch = json.loads(original_manifest)
    signature_mismatch["signature"]["plt_count"] += 1
    manifest_path.write_text(
        json.dumps(signature_mismatch, ensure_ascii=False),
        encoding="utf-8",
    )
    with pytest.raises(
        StorageSafetyError,
        match="signature does not match manifest",
    ):
        maintenance.recover_visualizations(
            session_id="session_publication_recovery",
            run_ids=[run["run_id"]],
        )
    manifest_path.write_text(original_manifest, encoding="utf-8")

    dry_run = maintenance.recover_visualizations(
        session_id="session_publication_recovery",
        run_ids=[run["run_id"]],
    )
    assert dry_run["items"][0]["source_mode"] == "publication_candidate"
    assert dry_run["items"][0]["source_artifact_id"] is None
    recovered = maintenance.recover_visualizations(
        session_id="session_publication_recovery",
        run_ids=[run["run_id"]],
        apply=True,
    )
    assert recovered["items"][0]["action"] == "published"
    assert recovered["items"][0]["presentation"]["viewer_status"] == "ready"
    repeated = maintenance.recover_visualizations(
        session_id="session_publication_recovery",
        run_ids=[run["run_id"]],
        apply=True,
    )
    assert repeated["items"][0]["action"] == "reused"
    plot = next(candidate_manifests[0].parent.glob("*.plt"))
    plot.write_bytes(plot.read_bytes() + b"tampered")
    with pytest.raises(
        StorageSafetyError,
        match="checksum does not match manifest",
    ):
        maintenance.recover_visualizations(
            session_id="session_publication_recovery",
            run_ids=[run["run_id"]],
        )


@pytest.mark.parametrize(
    ("mode", "expected_status", "raised"),
    [
        ("exception", "failed", RuntimeError),
        ("cancel", "cancelled", ExecutionCancelled),
    ],
)
def test_managed_tool_exception_and_cancel_reach_terminal_state(
    tmp_path, mode, expected_status, raised
):
    container, context, progress = _container_and_context(
        tmp_path, session_id=f"session_{mode}", turn_id=f"turn_{mode}"
    )

    def handler(_payload, managed):
        source = tmp_path / f"{mode}.png"
        source.write_bytes(b"uncommitted")
        observed = managed.publish_artifact(source, category="images")
        assert observed.startswith("artifact-pending://")
        _request_managed_presentation(managed)
        if mode == "cancel":
            managed.cancellation_token.cancel()
            managed.check_cancelled()
        raise RuntimeError("engineering failure")

    runtime = container.component_runtime("compressor")
    with pytest.raises(raised):
        _runtime_bound_spec(_spec("blade_design_tool", handler), runtime).invoke(
            {"value": 1}, context
        )

    runs = container.session_repository.list_runs(session_id=f"session_{mode}")
    assert len(runs) == 1
    assert runs[0]["status"] == expected_status
    assert runs[0]["finished_at"]
    assert [event["stage"] for event in progress.events] == [
        "engineering_run_started",
        "engineering_run_completed",
    ]
    assert progress.events[-1]["status"] == expected_status
    assert progress.events[-1]["run_id"] == runs[0]["run_id"]
    structured = [
        event
        for event in container.session_repository.list_run_events(runs[0]["run_id"])
        if event["event_type"].startswith("engineering_run_")
    ]
    assert [event["event_type"] for event in structured] == [
        "engineering_run_started",
        "engineering_run_completed",
    ]
    assert structured[-1]["status"] == expected_status
    assert not any(
        artifact["status"] in {"ready", "published", "available"}
        for artifact in container.session_repository.list_artifacts(run_id=runs[0]["run_id"])
    )
    assert not container.runtime_paths.run_dir(runs[0]["run_id"], "input", "presentation").exists()


def test_managed_error_result_returns_run_identity_and_terminal_event(tmp_path):
    container, context, progress = _container_and_context(
        tmp_path,
        session_id="session_error_result",
        turn_id="turn_error_result",
    )
    result = _runtime_bound_spec(
        _spec(
            "blade_design_tool",
            lambda _payload, _managed: TaskResult(
                TaskStatus.ERROR,
                message="deterministic failure",
                data={"status": "error"},
            ),
        ),
        container.component_runtime("compressor"),
    ).invoke({"value": 1}, context)

    run = container.session_repository.list_runs(session_id="session_error_result")[0]
    assert result.status is TaskStatus.ERROR
    assert result.data["run_id"] == run["run_id"]
    assert result.data["design_task_id"] == run["design_task_id"]
    assert result.data["scheme_index"] == run["scheme_index"]
    assert result.data["design_version"] == run["design_version"]
    assert result.data["kind"] == run["kind"]
    assert run["status"] == "failed"
    assert progress.events[-1]["stage"] == "engineering_run_completed"
    assert progress.events[-1]["status"] == "failed"


def test_status_tool_does_not_create_a_run(tmp_path):
    container, context, _progress = _container_and_context(
        tmp_path, session_id="session_status", turn_id="turn_status"
    )
    runtime = container.component_runtime("compressor")
    result = _runtime_bound_spec(
        _spec(
            "cfd_status_check_tool",
            lambda _payload, _context: TaskResult(TaskStatus.SUCCESS, data={"idle": True}),
        ),
        runtime,
    ).invoke({"value": 1}, context)

    assert result.status is TaskStatus.SUCCESS
    assert container.session_repository.list_runs(session_id="session_status") == []


def test_production_cfd_preflight_reports_all_missing_executables_without_a_run(
    tmp_path,
):
    container, context, _progress = _container_and_context(
        tmp_path,
        session_id="session_cfd_preflight",
        turn_id="turn_cfd_preflight",
    )
    spec = container.tool_registry.get("compressor", "cfd_simulation_tool")

    result = spec.invoke(
        {
            "csv_path": "verified-internal-placeholder.csv",
            "scheme_index": 3,
            "task_id": "task_20260722_070000",
            "version": 2,
        },
        context,
    )

    assert result.status is TaskStatus.ERROR
    assert result.data["status"] == "error"
    assert result.data["code"] == "external_prerequisite_missing"
    assert result.data["missing_configuration"] == [
        "ENGINE_AGENT_NUMECA_EXE",
        "ENGINE_AGENT_CFX_PRE_EXE",
        "ENGINE_AGENT_CFX_SOLVE_EXE",
        "ENGINE_AGENT_CFX_POST_EXE",
        "ENGINE_AGENT_CFX_STOP_EXE",
    ]
    assert container.session_repository.list_runs(session_id="session_cfd_preflight") == []


def test_waiting_tool_resumes_same_attempt_and_publishes(tmp_path):
    container, context, _progress = _container_and_context(
        tmp_path, session_id="session_waiting", turn_id="turn_waiting"
    )
    context = container.execution_context(
        session_id="session_waiting",
        execution_id="exec_session_waiting",
        turn_id="turn_waiting",
        progress_sink=_Progress(),
        metadata={"design_task_id": "task_20260721_220000"},
    )
    calls = 0

    def handler(_payload, managed):
        nonlocal calls
        calls += 1
        if calls == 1:
            return TaskResult(TaskStatus.WAITING_FOR_USER, message="need confirmation")
        return TaskResult(TaskStatus.SUCCESS, data={"confirmed": True})

    bound = _runtime_bound_spec(
        _spec("blade_design_tool", handler),
        container.component_runtime("compressor"),
    )
    first = bound.invoke({"value": 1}, context)
    first_run = container.session_repository.list_runs(session_id="session_waiting")[0]
    assert first.status is TaskStatus.WAITING_FOR_USER
    assert first.data["run_id"] == first_run["run_id"]
    assert first.data["kind"] == first_run["kind"]
    assert first_run["status"] == "waiting"

    with container.session_repository.unit_of_work() as uow:
        uow.begin_turn("session_waiting", "turn_waiting_followup", status="running")
    followup = container.execution_context(
        session_id="session_waiting",
        execution_id="exec_waiting_followup",
        turn_id="turn_waiting_followup",
        progress_sink=_Progress(),
        metadata={"design_task_id": "task_20260721_220000"},
    )
    second = bound.invoke({"value": 1}, followup)
    runs = container.session_repository.list_runs(session_id="session_waiting")
    assert second.status is TaskStatus.SUCCESS
    assert second.data["run_id"] == first_run["run_id"]
    assert len(runs) == 1
    assert runs[0]["run_id"] == first_run["run_id"]
    assert runs[0]["attempt"] == 1
    assert runs[0]["status"] == "succeeded"


def test_successful_tool_rerun_creates_new_immutable_attempt(tmp_path):
    container, context, _progress = _container_and_context(
        tmp_path, session_id="session_rerun", turn_id="turn_rerun"
    )
    bound = _runtime_bound_spec(
        _spec(
            "blade_design_tool",
            lambda _payload, _managed: TaskResult(TaskStatus.SUCCESS, data={"ok": True}),
        ),
        container.component_runtime("compressor"),
    )
    assert bound.invoke({"value": 1}, context).status is TaskStatus.SUCCESS
    first = container.session_repository.list_runs(session_id="session_rerun")[0]
    assert bound.invoke({"value": 1}, context).status is TaskStatus.SUCCESS
    runs = sorted(
        container.session_repository.list_runs(session_id="session_rerun"),
        key=lambda run: run["attempt"],
    )
    assert [run["attempt"] for run in runs] == [1, 2]
    assert runs[0]["run_id"] == first["run_id"]
    assert runs[1]["run_id"] != first["run_id"]
    assert runs[1]["parent_run_id"] == first["run_id"]
    assert all(run["status"] == "succeeded" for run in runs)


def test_managed_result_replaces_manifested_runtime_paths_and_rejects_untracked_paths(
    tmp_path,
):
    container, context, _progress = _container_and_context(
        tmp_path, session_id="session_paths", turn_id="turn_paths"
    )

    def tracked_handler(_payload, managed):
        scoped = managed.metadata["compressor_paths"]
        cfd_dir = Path(scoped.cfd.CFD_RESULTS_DIR)
        cfd_dir.mkdir(parents=True)
        result_path = cfd_dir / "flow.dat"
        result_path.write_text("flow", encoding="utf-8")
        return TaskResult(
            TaskStatus.SUCCESS,
            data={"result_path": str(result_path), "result_dir": cfd_dir},
        )

    runtime = container.component_runtime("compressor")
    tracked = _runtime_bound_spec(_spec("cfd_simulation_tool", tracked_handler), runtime)
    result = tracked.invoke({"value": 1}, context)
    assert result.data["result_path"].startswith("/api/artifacts/a_")
    assert result.data["result_dir"].startswith("/api/artifacts/a_")
    run = container.session_repository.list_runs(session_id="session_paths")[0]
    manifest = next(
        artifact
        for artifact in container.session_repository.list_artifacts(run_id=run["run_id"])
        if artifact["name"] == "result.json"
    )
    document = (container.runtime_paths.data_dir / manifest["relative_path"]).read_text(
        encoding="utf-8"
    )
    assert str(tmp_path) not in document

    other_context = container.execution_context(
        session_id="session_paths",
        execution_id="exec_untracked",
        turn_id="turn_untracked",
        progress_sink=_Progress(),
    )
    with container.session_repository.unit_of_work() as uow:
        uow.begin_turn("session_paths", "turn_untracked", status="running")
    outside = tmp_path / "untracked.res"
    outside.write_text("untracked", encoding="utf-8")
    untracked = _runtime_bound_spec(
        _spec(
            "cfd_simulation_tool",
            lambda _payload, _managed: TaskResult(
                TaskStatus.SUCCESS, data={"result_path": str(outside)}
            ),
        ),
        runtime,
    )
    with pytest.raises(ValueError, match="unmanifested absolute result path"):
        untracked.invoke({"value": 2}, other_context)
    assert container.session_repository.list_runs(session_id="session_paths", status="failed")


def test_characteristic_scheme_root_is_manifested_as_an_artifact_url(tmp_path):
    container, context, _progress = _container_and_context(
        tmp_path,
        session_id="session_characteristic_paths",
        turn_id="turn_characteristic_paths",
    )

    def handler(_payload, managed):
        scoped = managed.metadata["compressor_paths"]
        scheme_root = Path(
            scoped.versioned.get_versioned_characteristic_dir(
                "task_20260722_120000",
                1,
                1,
            )
        )
        speed_root = Path(
            scoped.versioned.get_characteristic_speed_dir(
                "task_20260722_120000",
                1,
                1,
                0.9,
            )
        )
        merged_plot = scheme_root / "multi_speed_characteristic_1.png"
        speed_plot = speed_root / "characteristic_line_1.png"
        merged_plot.write_bytes(b"merged")
        speed_plot.write_bytes(b"single")
        record_characteristic_command(
            "post",
            SimpleNamespace(
                returncode=0,
                stdout="post output",
                stderr="",
                duration_seconds=0.2,
                timed_out=False,
                terminated=False,
                launch_error=None,
                missing_outputs=(),
            ),
            executable="cfx5post.exe",
            pressure=6000,
            timeout_seconds=600,
            case_id=1,
        )
        return TaskResult(
            TaskStatus.SUCCESS,
            data={
                "characteristic_dir": str(scheme_root),
                "multi_speed_plot": str(merged_plot),
                "speed_results": {
                    "0.9": {
                        "status": "success",
                        "plot_file": str(speed_plot),
                    }
                },
            },
        )

    result = _runtime_bound_spec(
        _spec("characteristic_line_tool", handler),
        container.component_runtime("compressor"),
    ).invoke({"value": 1}, context)

    assert result.status is TaskStatus.SUCCESS
    assert result.data["characteristic_dir"].startswith("/api/artifacts/a_")
    assert result.data["multi_speed_plot"].startswith("/api/artifacts/a_")
    assert result.data["speed_results"]["0.9"]["plot_file"].startswith("/api/artifacts/a_")

    run = container.session_repository.list_runs(session_id="session_characteristic_paths")[0]
    artifacts = container.session_repository.list_artifacts(run_id=run["run_id"])
    png_artifacts = {
        artifact["name"]: artifact for artifact in artifacts if artifact["name"].endswith(".png")
    }
    log_artifact = next(
        artifact for artifact in artifacts if artifact["kind"] == "characteristic_logs"
    )
    assert log_artifact["role"] == "log"
    assert log_artifact["status"] == "ready"
    commands = json.loads(
        (
            container.runtime_paths.run_dir(run["run_id"], "logs", "characteristic")
            / "commands.json"
        ).read_text(encoding="utf-8")
    )
    assert commands["commands"][0]["operation"] == "post"
    assert set(png_artifacts) == {
        "characteristic_line_1.png",
        "multi_speed_characteristic_1.png",
    }
    assert all(
        (container.runtime_paths.data_dir / artifact["relative_path"]).is_file()
        for artifact in png_artifacts.values()
    )

    result_manifest = next(artifact for artifact in artifacts if artifact["name"] == "result.json")
    result_document = (
        container.runtime_paths.data_dir / result_manifest["relative_path"]
    ).read_text(encoding="utf-8")
    assert str(tmp_path) not in result_document
    assert "artifact-manifest://" not in result_document
    document = json.loads(result_document)
    published_root = (container.runtime_paths.data_dir / result_manifest["relative_path"]).parent
    assert (published_root / document["result"]["data"]["multi_speed_plot"]).is_file()


def test_versioned_design_operation_registers_directory_and_key_file(tmp_path):
    container, context, _progress = _container_and_context(
        tmp_path, session_id="session_design", turn_id="turn_design"
    )
    csv_path = container.invoke_component_operation(
        "compressor",
        "write_versioned_scheme_csv",
        "task_20260721_210000",
        1,
        1,
        _design_values(),
        context=context,
    )

    assert Path(csv_path).is_file()
    runs = container.session_repository.list_runs(session_id="session_design")
    assert len(runs) == 1
    assert runs[0]["status"] == "succeeded"
    artifacts = container.session_repository.list_artifacts(run_id=runs[0]["run_id"])
    kinds = {artifact["kind"] for artifact in artifacts}
    assert "design_version" in kinds
    assert "design_file" in kinds
    assert any(artifact["relative_path"].endswith(".csv") for artifact in artifacts)


def _production_design_batch_handler(task_id: str, scheme_count: int = 5):
    from engine_agent.engineering.compressor.geometry.step import (
        save_versioned_scheme_csv,
    )

    def handler(_payload, _managed):
        scheme_csv_paths = {}
        result = {
            "task_id": task_id,
            "scheme_count": scheme_count,
        }
        for scheme_index in range(1, scheme_count + 1):
            values = _design_values(scheme_index)
            csv_path = save_versioned_scheme_csv(
                task_id,
                scheme_index,
                1,
                values,
            )
            scheme_csv_paths[scheme_index] = csv_path
            result[f"第{scheme_index}个设计结果"] = {
                "predicted_efficiency": 0.80 + scheme_index / 100,
            }
        result["csv_path"] = scheme_csv_paths[1]
        result["csv_dir"] = str(Path(scheme_csv_paths[1]).parent)
        result["scheme_csv_paths"] = scheme_csv_paths
        return TaskResult(TaskStatus.SUCCESS, data=result)

    return handler


def _batch_context(container, session_id: str, turn_id: str, task_id: str):
    return container.execution_context(
        session_id=session_id,
        execution_id=f"exec_{turn_id}",
        turn_id=turn_id,
        progress_sink=_Progress(),
        metadata={"design_task_id": task_id},
    )


def _nested_strings(value):
    if isinstance(value, dict):
        for item in value.values():
            yield from _nested_strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _nested_strings(item)
    elif isinstance(value, str):
        yield value


def test_production_top5_design_batch_publishes_one_identity_and_five_versions(tmp_path):
    task_id = "task_20260722_071500"
    session_id = "session_design_top5"
    container, _context, _progress = _container_and_context(
        tmp_path,
        session_id=session_id,
        turn_id="turn_design_top5",
    )
    context = _batch_context(
        container,
        session_id,
        "turn_design_top5",
        task_id,
    )
    bound = _runtime_bound_spec(
        _spec(
            "blade_design_tool",
            _production_design_batch_handler(task_id),
        ),
        container.component_runtime("compressor"),
    )

    result = bound.invoke({"value": 5}, context)

    assert result.status is TaskStatus.SUCCESS
    assert result.data["task_id"] == task_id
    assert result.data["design_ref"]["design_task_id"] == task_id
    assert [item["scheme_index"] for item in result.data["design_ref"]["schemes"]] == [
        1,
        2,
        3,
        4,
        5,
    ]
    assert all(
        value.startswith("/api/artifacts/")
        for value in [
            result.data["csv_dir"],
            result.data["csv_path"],
            *result.data["scheme_csv_paths"].values(),
        ]
    )
    assert not any(Path(value).is_absolute() for value in _nested_strings(result.data))

    runs = container.session_repository.list_runs(
        session_id=session_id,
        design_task_id=task_id,
        kind="design",
    )
    assert len(runs) == 1
    assert runs[0]["status"] == "succeeded"
    assert runs[0]["design_task_id"] == task_id
    artifacts = container.session_repository.list_artifacts(run_id=runs[0]["run_id"])
    versions = [artifact for artifact in artifacts if artifact["kind"] == "design_version"]
    assert len(versions) == 5
    assert {artifact["scheme_index"] for artifact in versions} == {1, 2, 3, 4, 5}
    assert all(artifact["design_task_id"] == task_id for artifact in versions)

    for scheme_index in range(1, 6):
        params = container.invoke_component_operation(
            "compressor",
            "read_design_version_params",
            task_id,
            scheme_index,
            1,
            context=context,
        )
        assert params == pytest.approx(_design_values(scheme_index))
        version_dir = Path(
            container.component_runtime("compressor").paths.versioned.get_design_version_dir(
                task_id,
                scheme_index,
                1,
                create=False,
            )
        )
        assert (version_dir / "manifest.json").is_file()


def test_design_batch_registration_failure_rolls_back_all_schemes_then_retries(
    tmp_path, monkeypatch
):
    from engine_agent.engineering.compressor import run_lifecycle

    task_id = "task_20260722_072000"
    session_id = "session_design_batch_rollback"
    container, _context, _progress = _container_and_context(
        tmp_path,
        session_id=session_id,
        turn_id="turn_design_batch_fail",
    )
    bound = _runtime_bound_spec(
        _spec(
            "blade_design_tool",
            _production_design_batch_handler(task_id),
        ),
        container.component_runtime("compressor"),
    )
    original_register = run_lifecycle._register_design_artifacts

    def fail_registration(*_args, **_kwargs):
        raise RuntimeError("simulated batch registration failure")

    monkeypatch.setattr(run_lifecycle, "_register_design_artifacts", fail_registration)
    with pytest.raises(RuntimeError, match="simulated batch registration failure"):
        bound.invoke(
            {"value": 5},
            _batch_context(
                container,
                session_id,
                "turn_design_batch_fail",
                task_id,
            ),
        )

    storage_id = container.component_runtime("compressor").paths.versioned.get_design_storage_id(
        task_id
    )
    canonical_task = container.runtime_paths.designs_dir / storage_id
    assert not canonical_task.exists()
    assert not any(
        artifact["status"] in {"ready", "published", "available"}
        for artifact in container.session_repository.list_artifacts()
        if artifact.get("design_task_id") == task_id
    )

    monkeypatch.setattr(run_lifecycle, "_register_design_artifacts", original_register)
    with container.session_repository.unit_of_work() as uow:
        uow.begin_turn(session_id, "turn_design_batch_retry", status="running")
    retry = bound.invoke(
        {"value": 5},
        _batch_context(
            container,
            session_id,
            "turn_design_batch_retry",
            task_id,
        ),
    )

    assert retry.status is TaskStatus.SUCCESS
    assert [child.name for child in sorted(canonical_task.glob("scheme_*"))] == [
        f"scheme_{index:04d}" for index in range(1, 6)
    ]
    runs = sorted(
        container.session_repository.list_runs(
            session_id=session_id,
            design_task_id=task_id,
            kind="design",
        ),
        key=lambda item: item["attempt"],
    )
    assert [(run["attempt"], run["status"]) for run in runs] == [
        (1, "failed"),
        (2, "succeeded"),
    ]


def test_successful_design_batch_rerun_is_idempotent(tmp_path):
    task_id = "task_20260722_072500"
    session_id = "session_design_batch_idempotent"
    container, _context, _progress = _container_and_context(
        tmp_path,
        session_id=session_id,
        turn_id="turn_design_batch_first",
    )
    bound = _runtime_bound_spec(
        _spec(
            "blade_design_tool",
            _production_design_batch_handler(task_id),
        ),
        container.component_runtime("compressor"),
    )
    first = bound.invoke(
        {"value": 5},
        _batch_context(
            container,
            session_id,
            "turn_design_batch_first",
            task_id,
        ),
    )
    storage_id = container.component_runtime("compressor").paths.versioned.get_design_storage_id(
        task_id
    )
    canonical_task = container.runtime_paths.designs_dir / storage_id
    original_digest = container.run_manager._directory_digest(canonical_task)

    with container.session_repository.unit_of_work() as uow:
        uow.begin_turn(session_id, "turn_design_batch_rerun", status="running")
    second = bound.invoke(
        {"value": 5},
        _batch_context(
            container,
            session_id,
            "turn_design_batch_rerun",
            task_id,
        ),
    )

    assert first.data["design_ref"]["design_task_id"] == task_id
    assert second.data["design_ref"]["design_task_id"] == task_id
    assert container.run_manager._directory_digest(canonical_task) == original_digest
    runs = container.session_repository.list_runs(
        session_id=session_id,
        design_task_id=task_id,
        kind="design",
    )
    assert sorted((run["attempt"], run["status"]) for run in runs) == [
        (1, "succeeded"),
        (2, "succeeded"),
    ]


def test_design_reference_boundary_never_treats_artifact_url_as_a_local_path(tmp_path, monkeypatch):
    from engine_agent.engineering.compressor.design import references

    task_id = "task_20260722_073000"
    session_id = "session_design_reference_url"
    container, context, _progress = _container_and_context(
        tmp_path,
        session_id=session_id,
        turn_id="turn_design_reference_url",
    )
    container.invoke_component_operation(
        "compressor",
        "write_versioned_scheme_csv",
        task_id,
        1,
        1,
        _design_values(),
        context=context,
    )
    csv_artifact = next(
        artifact
        for artifact in container.session_repository.list_artifacts(session_id=session_id)
        if artifact["kind"] == "design_file"
        and artifact["relative_path"].endswith("scheme1_v1.csv")
    )
    public_url = f"/api/artifacts/{csv_artifact['artifact_id']}"
    original_exists = references.os.path.exists

    def guarded_exists(value):
        assert not str(value).startswith("/api/artifacts/")
        return original_exists(value)

    monkeypatch.setattr(references.os.path, "exists", guarded_exists)
    resolved = container.invoke_component_operation(
        "compressor",
        "resolve_design_version_csv",
        task_id,
        1,
        1,
        legacy_reference=public_url,
        context=context,
    )
    assert Path(resolved).name == "scheme1_v1.csv"


def test_design_reference_boundary_rejects_an_unregistered_canonical_csv(tmp_path):
    from engine_agent.engineering.compressor.design.references import DesignReferenceError

    task_id = "task_20260722_073500"
    session_id = "session_design_reference_missing"
    container, context, _progress = _container_and_context(
        tmp_path,
        session_id=session_id,
        turn_id="turn_design_reference_missing",
    )
    container.invoke_component_operation(
        "compressor",
        "write_versioned_scheme_csv",
        task_id,
        1,
        1,
        _design_values(),
        context=context,
    )
    csv_artifact = next(
        artifact
        for artifact in container.session_repository.list_artifacts(session_id=session_id)
        if artifact["kind"] == "design_file"
        and artifact["relative_path"].endswith("scheme1_v1.csv")
    )
    container.session_repository.save_artifact(
        artifact_id=csv_artifact["artifact_id"],
        status="missing",
    )

    with pytest.raises(DesignReferenceError, match="not registered"):
        container.invoke_component_operation(
            "compressor",
            "read_design_version_params",
            task_id,
            1,
            1,
            context=context,
        )


def test_design_identity_has_one_verified_owner_across_versions(tmp_path):
    task_id = "task_20260721_211000"
    container, first_context, _progress = _container_and_context(
        tmp_path, session_id="session_identity_owner", turn_id="turn_identity_v1"
    )
    parameters = _design_values()
    container.invoke_component_operation(
        "compressor",
        "write_versioned_scheme_csv",
        task_id,
        1,
        1,
        parameters,
        context=first_context,
    )
    with container.session_repository.unit_of_work() as uow:
        uow.begin_turn("session_identity_owner", "turn_identity_v2", status="running")
    second_context = container.execution_context(
        session_id="session_identity_owner",
        execution_id="exec_identity_v2",
        turn_id="turn_identity_v2",
        progress_sink=_Progress(),
    )
    container.invoke_component_operation(
        "compressor",
        "write_versioned_scheme_csv",
        task_id,
        1,
        2,
        parameters,
        context=second_context,
    )

    identities = [
        artifact
        for artifact in container.session_repository.list_artifacts()
        if artifact["kind"] == "design_identity"
    ]
    assert len(identities) == 1
    assert identities[0]["status"] == "ready"
    identity_path = container.run_manager.verify_artifact_record(identities[0])
    assert identity_path.name == "design.json"
    versions = [
        artifact
        for artifact in container.session_repository.list_artifacts()
        if artifact["kind"] == "design_version" and artifact["status"] == "ready"
    ]
    assert {artifact["design_version"] for artifact in versions} == {1, 2}


def test_design_promotion_rejects_linked_task_ancestor_without_external_writes(
    tmp_path,
):
    task_id = "task_20260721_211500"
    container, context, _progress = _container_and_context(
        tmp_path, session_id="session_linked_design", turn_id="turn_linked_design"
    )
    storage_id = container.component_runtime("compressor").paths.versioned.get_design_storage_id(
        task_id
    )
    outside = tmp_path / "outside_design_target"
    outside.mkdir()
    linked_task = container.runtime_paths.designs_dir / storage_id
    linked_task.parent.mkdir(parents=True, exist_ok=True)
    try:
        linked_task.symlink_to(outside, target_is_directory=True)
    except (NotImplementedError, OSError) as exc:
        pytest.skip(f"directory symlink creation is unavailable: {exc}")

    with pytest.raises(ValueError, match="symlink/reparse point is forbidden"):
        container.invoke_component_operation(
            "compressor",
            "write_versioned_scheme_csv",
            task_id,
            1,
            1,
            _design_values(),
            context=context,
        )

    assert list(outside.iterdir()) == []
    assert linked_task.is_symlink()


def test_visualization_batch_operations_use_distinct_run_scoped_engineering_roots(
    tmp_path, monkeypatch
):
    from engine_agent.engineering.compressor.visualization import service

    container, first_context, _progress = _container_and_context(
        tmp_path, session_id="session_batch_1", turn_id="turn_batch_1"
    )
    observed: list[Path] = []

    def fake_operation(_csv_path, _schemes, *, runtime, context, **_kwargs):
        root = runtime.paths.geometry_dir
        assert root == context.metadata["compressor_paths"].geometry_dir
        target = Path(runtime.paths.cfd.get_task_dir("20260721_220000")) / "fake.dat"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(context.session_id, encoding="utf-8")
        observed.append(root)
        return {"status": "success", "artifact": str(target)}

    monkeypatch.setattr(service, "visualize_schemes_from_csv", fake_operation)
    first = container.invoke_component_operation(
        "compressor",
        "visualize_schemes_from_csv",
        "design.csv",
        [1],
        context=first_context,
    )

    with container.session_repository.unit_of_work() as uow:
        uow.save_memory("session_batch_2", ConversationMemory(), expected_revision=0)
        uow.begin_turn("session_batch_2", "turn_batch_2", status="running")
    second_context = container.execution_context(
        session_id="session_batch_2",
        execution_id="exec_session_batch_2",
        turn_id="turn_batch_2",
        progress_sink=_Progress(),
    )
    second = container.invoke_component_operation(
        "compressor",
        "visualize_schemes_from_csv",
        "design.csv",
        [1],
        context=second_context,
    )

    assert first["status"] == second["status"] == "success"
    assert len(observed) == 2 and observed[0] != observed[1]
    assert all("/work/publication/engineering" in path.as_posix() for path in observed)
    runs = container.session_repository.list_runs(kind="visualization_batch_csv")
    assert len(runs) == 2
    final_files = [
        container.runtime_paths.run_dir(
            run["run_id"], "result", "visualization_batch_csv", "engineering"
        )
        for run in runs
    ]
    assert all(root.is_dir() for root in final_files)
    assert not (container.runtime_paths.data_dir / "components").exists()


def test_failed_design_removes_only_claimed_version_and_retry_can_publish(tmp_path):
    from engine_agent.engineering.compressor.context import current_compressor_runtime

    task_id = "task_20260721_230000"
    container, _context, _progress = _container_and_context(
        tmp_path, session_id="session_design_retry", turn_id="turn_design_fail"
    )
    first_context = container.execution_context(
        session_id="session_design_retry",
        execution_id="exec_design_fail",
        turn_id="turn_design_fail",
        progress_sink=_Progress(),
        metadata={"design_task_id": task_id},
    )
    calls = 0

    def handler(_payload, _managed):
        nonlocal calls
        calls += 1
        paths = current_compressor_runtime().paths.versioned
        version_dir = Path(paths.get_design_version_dir(task_id, 1, 1))
        (version_dir / "scheme1_v1.csv").write_text("design", encoding="utf-8")
        if calls == 1:
            raise RuntimeError("design failed")
        return TaskResult(TaskStatus.SUCCESS, data={"created": True})

    bound = _runtime_bound_spec(
        _spec("blade_design_tool", handler),
        container.component_runtime("compressor"),
    )
    with pytest.raises(RuntimeError, match="design failed"):
        bound.invoke({"value": 1}, first_context)

    version_dir = Path(
        container.component_runtime("compressor").paths.versioned.get_design_version_dir(
            task_id, 1, 1, create=False
        )
    )
    assert not version_dir.exists()

    with container.session_repository.unit_of_work() as uow:
        uow.begin_turn("session_design_retry", "turn_design_retry", status="running")
    retry_context = container.execution_context(
        session_id="session_design_retry",
        execution_id="exec_design_retry",
        turn_id="turn_design_retry",
        progress_sink=_Progress(),
        metadata={"design_task_id": task_id},
    )
    result = bound.invoke({"value": 1}, retry_context)

    assert result.status is TaskStatus.SUCCESS
    assert (version_dir / "scheme1_v1.csv").is_file()
    runs = sorted(
        container.session_repository.list_runs(
            session_id="session_design_retry", design_task_id=task_id, kind="design"
        ),
        key=lambda run: run["attempt"],
    )
    assert [(run["attempt"], run["status"]) for run in runs] == [
        (1, "failed"),
        (2, "succeeded"),
    ]


@pytest.mark.parametrize(
    ("tool_name", "expected_kind", "relative_output"),
    [
        ("geometry_preprocessing_tool", "geomturbo", "geomturbo_files/main.geomTurbo"),
        (
            "cfd_simulation_tool",
            "cfd",
            "cfd_results/task_20260721_235000/scheme1_v1/solve/main.res",
        ),
        (
            "structural_simulation_tool",
            "structural",
            "structural_results/task_20260721_235000/scheme1_v1/main.plt",
        ),
    ],
)
def test_engineering_writers_publish_under_run_result(
    tmp_path, tool_name, expected_kind, relative_output
):
    from engine_agent.engineering.compressor.context import current_compressor_runtime

    task_id = "task_20260721_235000"
    container, _context, _progress = _container_and_context(
        tmp_path, session_id=f"session_{expected_kind}", turn_id=f"turn_{expected_kind}"
    )
    base_paths = container.component_runtime("compressor").paths.versioned
    design_dir = Path(base_paths.get_design_version_dir(task_id, 1, 1))
    (design_dir / "scheme1_v1.csv").write_text("input", encoding="utf-8")
    context = container.execution_context(
        session_id=f"session_{expected_kind}",
        execution_id=f"exec_{expected_kind}",
        turn_id=f"turn_{expected_kind}",
        progress_sink=_Progress(),
        metadata={"design_task_id": task_id},
    )

    def handler(_payload, _managed):
        root = current_compressor_runtime().paths.geometry_dir
        target = root / relative_output
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(expected_kind, encoding="utf-8")
        return TaskResult(TaskStatus.SUCCESS, data={"output_path": str(target)})

    result = _runtime_bound_spec(
        _spec(tool_name, handler), container.component_runtime("compressor")
    ).invoke({"value": 1}, context)

    assert result.data["output_path"].startswith("/api/artifacts/a_")
    run = container.session_repository.list_runs(
        session_id=f"session_{expected_kind}", kind=expected_kind
    )[0]
    artifacts = container.session_repository.list_artifacts(run_id=run["run_id"])
    assert any(artifact["kind"] == expected_kind for artifact in artifacts)
    assert all(
        artifact["relative_path"].startswith(f"runs/{run['run_id']}/result/")
        for artifact in artifacts
        if artifact["role"] == "result" and not artifact["relative_path"].startswith("designs/")
    )
    assert not (container.runtime_paths.data_dir / "components").exists()


def test_official_direct_invocation_auto_persists_session_turn_and_run(tmp_path):
    container = create_application_container(
        Settings.from_env({}, project_root=tmp_path, warn_legacy=False)
    )
    context = container.execution_context(
        session_id="session_direct",
        execution_id="task_20260722_010000",
        turn_id="turn_direct",
        progress_sink=_Progress(),
    )

    def handler(_payload, managed):
        target = managed.metadata["compressor_paths"].geometry_dir / "direct.dat"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("managed", encoding="utf-8")
        return TaskResult(TaskStatus.SUCCESS, data={"result_path": str(target)})

    result = _runtime_bound_spec(
        _spec("cfd_simulation_tool", handler),
        container.component_runtime("compressor"),
    ).invoke({"value": 1}, context)

    assert result.data["result_path"].startswith("/api/artifacts/a_")
    assert container.session_repository.get_session_revision("session_direct") is not None
    assert container.session_repository.get_turn("turn_direct")["session_id"] == "session_direct"
    assert (
        container.session_repository.list_runs(session_id="session_direct")[0]["status"]
        == "succeeded"
    )
    assert not (container.runtime_paths.data_dir / "components").exists()


def test_writing_tool_without_manager_is_fail_closed_unless_explicitly_compatible(tmp_path):
    from engine_agent.engineering.compressor.component import build_compressor_runtime
    from engine_agent.platform import RuntimePaths
    from engine_agent.tooling import ExecutionContext

    settings = Settings.from_env({}, project_root=tmp_path, warn_legacy=False)
    runtime = build_compressor_runtime(settings, RuntimePaths.from_settings(settings))
    bound = _runtime_bound_spec(
        _spec(
            "cfd_simulation_tool",
            lambda _payload, _context: TaskResult(TaskStatus.SUCCESS, data={"ok": True}),
        ),
        runtime,
    )
    with pytest.raises(RuntimeError, match="require a RunManager"):
        bound.invoke(
            {"value": 1},
            ExecutionContext(session_id="session_closed", task_id="task_20260722_020000"),
        )

    compatible = bound.invoke(
        {"value": 1},
        ExecutionContext(
            session_id="session_compat",
            task_id="task_20260722_020001",
            metadata={"allow_unmanaged_engineering": True},
        ),
    )
    assert compatible.data == {"ok": True}


def test_design_publication_failure_leaves_no_final_version_and_retry_succeeds(
    tmp_path, monkeypatch
):
    from engine_agent.platform.maintenance import StorageMaintenance

    task_id = "task_20260722_030000"
    container, context, progress = _container_and_context(
        tmp_path, session_id="session_design_crash", turn_id="turn_design_crash"
    )
    original_publish = container.run_manager.publish_from_work

    def fail_publish(*_args, **_kwargs):
        raise RuntimeError("simulated publication crash")

    monkeypatch.setattr(container.run_manager, "publish_from_work", fail_publish)
    with pytest.raises(RuntimeError, match="simulated publication crash"):
        container.invoke_component_operation(
            "compressor",
            "write_versioned_scheme_csv",
            task_id,
            1,
            1,
            _design_values(),
            context=context,
        )
    assert [event["stage"] for event in progress.events] == [
        "engineering_run_started",
        "simulation_error",
        "engineering_run_completed",
    ]
    publication_error = next(
        event for event in progress.events if event["stage"] == "simulation_error"
    )
    assert publication_error["error_code"] == "artifact_publication_failed"
    assert progress.events[-1]["status"] == "failed"

    canonical = Path(
        container.component_runtime("compressor").paths.versioned.get_design_version_dir(
            task_id, 1, 1, create=False
        )
    )
    assert not canonical.exists()
    task_dir = canonical.parents[1]
    assert not task_dir.exists()
    assert (
        StorageMaintenance(
            container.runtime_paths,
            container.session_repository,
            run_manager=container.run_manager,
        ).inspect()["unregistered_directories"]["designs"]
        == []
    )
    failed_run = container.session_repository.list_runs(
        session_id="session_design_crash", kind="design"
    )[0]
    staged = container.runtime_paths.run_dir(
        failed_run["run_id"],
        "work",
        "publication",
        "designs",
    )
    assert staged.is_dir()

    monkeypatch.setattr(container.run_manager, "publish_from_work", original_publish)
    with container.session_repository.unit_of_work() as uow:
        uow.begin_turn("session_design_crash", "turn_design_retry_2", status="running")
    retry = container.execution_context(
        session_id="session_design_crash",
        execution_id="exec_design_retry_2",
        turn_id="turn_design_retry_2",
        progress_sink=_Progress(),
    )
    container.invoke_component_operation(
        "compressor",
        "write_versioned_scheme_csv",
        task_id,
        1,
        1,
        _design_values(),
        context=retry,
    )
    assert (canonical / "scheme1_v1.csv").is_file()
    assert (canonical / "manifest.json").is_file()


def test_identity_write_followed_by_copy_oserror_rolls_back_immediately(tmp_path, monkeypatch):
    from engine_agent.engineering.compressor import run_lifecycle
    from engine_agent.platform.maintenance import StorageMaintenance

    task_id = "task_20260722_035000"
    container, context, _progress = _container_and_context(
        tmp_path, session_id="session_identity_oserror", turn_id="turn_identity_oserror"
    )

    def fail_copy(*_args, **_kwargs):
        raise OSError("simulated copy failure after identity write")

    monkeypatch.setattr(run_lifecycle.shutil, "copytree", fail_copy)
    with pytest.raises(OSError, match="simulated copy failure"):
        container.invoke_component_operation(
            "compressor",
            "write_versioned_scheme_csv",
            task_id,
            1,
            1,
            _design_values(),
            context=context,
        )

    storage_id = container.component_runtime("compressor").paths.versioned.get_design_storage_id(
        task_id
    )
    task_dir = container.runtime_paths.designs_dir / storage_id
    run = container.session_repository.list_runs(
        session_id="session_identity_oserror", kind="design"
    )[0]
    marker = container.runtime_paths.run_dir(run["run_id"], "work", ".design-promotion.json")
    maintenance = StorageMaintenance(
        container.runtime_paths,
        container.session_repository,
        run_manager=container.run_manager,
    )
    assert not task_dir.exists()
    assert not marker.exists()
    assert maintenance.inspect()["unregistered_directories"]["designs"] == []


def test_successful_design_version_is_never_overwritten_by_rerun(tmp_path):
    from engine_agent.engineering.compressor.paths import DesignVersionConflictError

    task_id = "task_20260722_040000"
    container, context, _progress = _container_and_context(
        tmp_path, session_id="session_design_immutable", turn_id="turn_design_initial"
    )
    initial = _design_values()
    container.invoke_component_operation(
        "compressor", "write_versioned_scheme_csv", task_id, 1, 1, initial, context=context
    )
    canonical = Path(
        container.component_runtime("compressor").paths.versioned.get_versioned_csv_path(
            task_id, 1, 1
        )
    )
    original = canonical.read_bytes()

    with container.session_repository.unit_of_work() as uow:
        uow.begin_turn("session_design_immutable", "turn_design_changed", status="running")
    rerun = container.execution_context(
        session_id="session_design_immutable",
        execution_id="exec_design_changed",
        turn_id="turn_design_changed",
        progress_sink=_Progress(),
    )
    changed = list(initial)
    changed[0] = _design_values(1)[0]
    with pytest.raises(DesignVersionConflictError, match="immutable design version already exists"):
        container.invoke_component_operation(
            "compressor", "write_versioned_scheme_csv", task_id, 1, 1, changed, context=rerun
        )
    assert canonical.read_bytes() == original
    changed_run = container.session_repository.list_runs(
        session_id="session_design_immutable", kind="design"
    )[-1]
    assert not container.runtime_paths.run_dir(
        changed_run["run_id"], "work", ".design-promotion.json"
    ).exists()


def test_reconcile_cleans_hard_crash_design_promotion_window(tmp_path, monkeypatch):
    from engine_agent.platform.maintenance import StorageMaintenance

    task_id = "task_20260722_050000"
    container, context, _progress = _container_and_context(
        tmp_path, session_id="session_design_hard_crash", turn_id="turn_design_hard_crash"
    )
    original_publish = container.run_manager.publish_from_work

    def hard_crash(*_args, **_kwargs):
        raise KeyboardInterrupt("simulated process death after design rename")

    monkeypatch.setattr(container.run_manager, "publish_from_work", hard_crash)
    with pytest.raises(KeyboardInterrupt):
        container.invoke_component_operation(
            "compressor",
            "write_versioned_scheme_csv",
            task_id,
            1,
            1,
            _design_values(),
            context=context,
        )

    canonical = Path(
        container.component_runtime("compressor").paths.versioned.get_design_version_dir(
            task_id, 1, 1, create=False
        )
    )
    run = container.session_repository.list_runs(
        session_id="session_design_hard_crash", kind="design"
    )[0]
    marker = container.runtime_paths.run_dir(run["run_id"], "work", ".design-promotion.json")
    assert canonical.is_dir() and marker.is_file()
    container.session_repository.update_run(run["run_id"], status="interrupted")

    report = StorageMaintenance(
        container.runtime_paths,
        container.session_repository,
        run_manager=container.run_manager,
    ).reconcile()

    assert report["cleaned_design_promotions"] == [
        canonical.relative_to(container.runtime_paths.data_dir).as_posix()
    ]
    assert not canonical.exists()
    assert not marker.exists()

    monkeypatch.setattr(container.run_manager, "publish_from_work", original_publish)
    with container.session_repository.unit_of_work() as uow:
        uow.begin_turn("session_design_hard_crash", "turn_design_after_crash", status="running")
    retry = container.execution_context(
        session_id="session_design_hard_crash",
        execution_id="exec_design_after_crash",
        turn_id="turn_design_after_crash",
        progress_sink=_Progress(),
    )
    container.invoke_component_operation(
        "compressor",
        "write_versioned_scheme_csv",
        task_id,
        1,
        1,
        _design_values(),
        context=retry,
    )
    assert canonical.is_dir()


def test_reconcile_cleans_identity_write_before_version_rename(tmp_path, monkeypatch):
    from engine_agent.engineering.compressor import run_lifecycle
    from engine_agent.platform.maintenance import StorageMaintenance

    task_id = "task_20260722_060000"
    container, context, _progress = _container_and_context(
        tmp_path, session_id="session_identity_crash", turn_id="turn_identity_crash"
    )
    original_identity_publish = run_lifecycle._publish_task_identity

    def crash_after_identity(source, destination, **kwargs):
        original_identity_publish(source, destination, **kwargs)
        raise KeyboardInterrupt("simulated death after identity write")

    monkeypatch.setattr(run_lifecycle, "_publish_task_identity", crash_after_identity)
    with pytest.raises(KeyboardInterrupt):
        container.invoke_component_operation(
            "compressor",
            "write_versioned_scheme_csv",
            task_id,
            1,
            1,
            _design_values(),
            context=context,
        )

    storage_id = container.component_runtime("compressor").paths.versioned.get_design_storage_id(
        task_id
    )
    task_dir = container.runtime_paths.designs_dir / storage_id
    final_version = task_dir / "scheme_0001" / "v0001"
    run = container.session_repository.list_runs(
        session_id="session_identity_crash", kind="design"
    )[0]
    marker = container.runtime_paths.run_dir(run["run_id"], "work", ".design-promotion.json")
    assert (task_dir / "design.json").is_file()
    assert not final_version.exists()
    assert marker.is_file()
    container.session_repository.update_run(run["run_id"], status="interrupted")

    maintenance = StorageMaintenance(
        container.runtime_paths,
        container.session_repository,
        run_manager=container.run_manager,
    )
    report = maintenance.reconcile()

    assert report["cleaned_design_promotions"] == [
        final_version.relative_to(container.runtime_paths.data_dir).as_posix()
    ]
    assert not task_dir.exists()
    assert not marker.exists()
    assert maintenance.inspect()["unregistered_directories"]["designs"] == []
