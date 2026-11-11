from __future__ import annotations

from dataclasses import replace
import json

from engine_agent.agents.compressor.design import (
    _execute_parameter_sweep,
)
from engine_agent.agents.compressor.planning import (
    BLADE_22D_PARAMS,
    BLADE_22D_PARAMS_ORDER,
)
from engine_agent.agents.tool_execution import current_tool_execution
from engine_agent.bootstrap import create_application_container
from engine_agent.engineering.compressor.contracts import (
    TASK_ID_PATTERN,
    TaskResult,
    TaskStatus,
)
from engine_agent.platform import Settings
from engine_agent.tooling import CancellationToken
from engine_agent.web.app import create_app


class _ExpertWorkflow:
    def run_turn(self, state, **_kwargs):
        state["messages"] = []  # 本测试直接调用兼容参数扫描函数，其协议消息不写入业务投影。
        base = {parameter: metadata["default"] for parameter, metadata in BLADE_22D_PARAMS.items()}
        swept_parameter = BLADE_22D_PARAMS_ORDER[-1]
        minimum, maximum = BLADE_22D_PARAMS[swept_parameter]["range"]
        completed = _execute_parameter_sweep(
            state,
            base,
            swept_parameter,
            base[swept_parameter],
            minimum,
            maximum,
            3,
            resumed_from_followup=False,
            send_result_callback=False,
            log_completion=False,
            skip_contiguous_only=True,
            log_evaluation_failure=True,
        )
        assert completed
        state["intent"] = "design"
        state["waiting_for_user"] = False
        state["error_message"] = None
        return state


def test_web_expert_tool_call_uses_registry_context_progress_and_artifact_store(
    monkeypatch,
    tmp_path,
):
    settings = Settings.from_env(
        {},
        project_root=tmp_path,
        warn_legacy=False,
    )
    container = create_application_container(settings)
    original = container.registry.get("compressor", "blade_performance_evaluation_tool")
    key = ("compressor", "blade_performance_evaluation_tool")
    captured = []
    checkpoint_writes = []
    source = tmp_path / "registry-probe.txt"
    source.write_text("registry artifact", encoding="utf-8")

    save_checkpoint = container.session_repository.save_checkpoint

    def observe_checkpoint(session_id, state, stage, *, expected_revision=None):
        checkpoint_writes.append(
            (session_id, stage, dict(state.get('_tool_checkpoint', {})))
        )
        return save_checkpoint(
            session_id,
            state,
            stage,
            expected_revision=expected_revision,
        )

    monkeypatch.setattr(
        container.session_repository,
        'save_checkpoint',
        observe_checkpoint,
    )

    def probe_handler(payload, context):
        captured.append((payload, context))
        context.report(
            stage="registry_probe",
            progress=50,
            message="registry execution reached",
        )
        artifact_url = context.publish_artifact(source, category="images")
        return TaskResult(
            TaskStatus.SUCCESS,
            data={"registry_probe": True},
            artifacts={"probe": artifact_url},
        )

    container.registry._tools[key] = replace(original, handler=probe_handler)

    app = create_app(
        {"TESTING": True},
        initialize=False,
        container=container,
    )
    services = app.extensions["engine_agent.web_services"]
    services.runtime_config.workflow = _ExpertWorkflow()
    services.runtime_config.initialized = True

    response = app.test_client().post(
        "/api/chat",
        json={
            "message": "probe the registered evaluation tool",
            "session_id": "registry-web",
            "language": "en",
        },
    )

    assert response.status_code == 200
    assert len(captured) == 1
    payload, context = captured[0]
    assert len(payload.params_22d) == 3
    assert all(len(parameters) == 22 for parameters in payload.params_22d)
    assert context.session_id == "registry-web"
    assert TASK_ID_PATTERN.fullmatch(context.task_id)
    assert context.artifact_store is container.artifact_store
    assert isinstance(context.cancellation_token, CancellationToken)
    assert not context.cancellation_token.is_cancelled
    assert context.progress_sink.session_id == "registry-web"

    artifact_url = response.get_json()["evaluation_results"]["artifacts"]["probe"]
    assert artifact_url.startswith("/api/artifacts/a_")
    artifact_id = artifact_url.rsplit("/", 1)[-1]
    artifact = container.session_repository.get_artifact(artifact_id)
    assert artifact is not None
    expected_artifact = container.runtime_paths.data_dir / artifact["relative_path"]
    assert expected_artifact.read_text(encoding="utf-8") == "registry artifact"
    assert artifact_url in response.get_data(as_text=True)

    turn_id = response.get_json()["turn_id"]
    events = [
        json.loads(event)
        for event in services.progress.backlogs[("registry-web", turn_id)]
    ]
    assert any(
        event.get("stage") == "registry_probe"
        and event.get("progress") == 50
        and event.get("message") == "registry execution reached"
        for event in events
    )
    assert current_tool_execution() is None
    assert checkpoint_writes == [
        (
            'registry-web',
            'planned',
            {
                'tool': 'compressor/blade_performance_evaluation_tool',
                'status': 'planned',
            },
        ),
        (
            'registry-web',
            'before_tool',
            {
                'tool': 'compressor/blade_performance_evaluation_tool',
                'status': 'running',
            },
        ),
        (
            'registry-web',
            'after_tool',
            {
                'tool': 'compressor/blade_performance_evaluation_tool',
                'status': 'success',
            },
        ),
    ]
    assert all(
        set(summary) <= {'tool', 'status', 'error'}
        for _session_id, _stage, summary in checkpoint_writes
    )
    terminal_checkpoint = container.session_repository.get_checkpoint('registry-web')
    assert terminal_checkpoint['stage'] == 'terminal'
    assert '_tool_checkpoint' not in terminal_checkpoint['state']
