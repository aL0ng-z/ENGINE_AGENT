from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from engine_agent.agents.compressor.simulation import _resolve_cfd_target
from engine_agent.engineering.compressor.cfd import step_post, step_support
from engine_agent.engineering.compressor.structural import step as structural_step


class _RecordingSink:
    def __init__(self):
        self.events = []

    def emit(self, event):
        self.events.append(dict(event))


class _PresentationSink:
    def __init__(self, artifact_id="a_0123456789abcdef"):
        self.payloads = []
        self.artifact_id = artifact_id

    def record(self, payload):
        self.payloads.append(dict(payload))
        return {
            "artifact_id": self.artifact_id,
            "visualization_url": f"http://127.0.0.1:9000/?artifact_id={self.artifact_id}",
        }


@pytest.mark.parametrize(
    ("user_text", "proposed", "expected"),
    [
        ("再次运行CFD仿真，校验性能", "post", "cfd_visualization"),
        ("对方案1进行CFD验证", "solve", "cfd_visualization"),
        ("仅求解，不要后处理", "cfd_visualization", "solve"),
        ("仅后处理，不做可视化", "cfd_visualization", "post"),
        ("执行后处理", "post", "post"),
        ("仅生成网格", "mesh_pre", "mesh_pre"),
    ],
)
def test_cfd_target_defaults_to_visualization_except_explicit_early_stop(
    user_text, proposed, expected
):
    assert _resolve_cfd_target(user_text, proposed) == expected


def test_cfd_visualization_requires_ready_viewer(monkeypatch, tmp_path):
    from engine_agent.bootstrap import create_application_container
    from engine_agent.platform import Settings

    viewer_calls = []

    def reject_viewer(**kwargs):
        viewer_calls.append(dict(kwargs))
        return False

    container = create_application_container(
        Settings.from_env({}, project_root=tmp_path, warn_legacy=False),
        viewer_launcher=reject_viewer,
        monitor_launcher=lambda *_args, **_kwargs: None,
    )
    sink = _RecordingSink()
    presentation = _PresentationSink()
    context = container.execution_context(
        session_id="viewer-not-ready",
        task_id="task_20260720_180000",
        progress_sink=sink,
        metadata={"presentation_sink": presentation},
    )

    result = step_post.run_cfd_visualization(
        str(tmp_path),
        scheme_index=1,
        runtime=container.component_runtime("compressor"),
        context=context,
    )

    assert result["status"] == "success"
    assert result["presentation"]["status"] == "unavailable"
    assert result["warnings"]
    assert not any(event["stage"] == "visualization_interactive" for event in sink.events)
    assert presentation.payloads[0]["folder_path"] == str(tmp_path)
    assert viewer_calls == [{"port": 9000, "artifact_id": presentation.artifact_id}]


def test_cfd_visualization_returns_artifact_id_without_server_path(monkeypatch, tmp_path):
    from engine_agent.bootstrap import create_application_container
    from engine_agent.platform import Settings

    viewer_calls = []

    def launch_viewer(**kwargs):
        viewer_calls.append(dict(kwargs))
        return True

    container = create_application_container(
        Settings.from_env({}, project_root=tmp_path, warn_legacy=False),
        viewer_launcher=launch_viewer,
        monitor_launcher=lambda *_args, **_kwargs: None,
    )
    sink = _RecordingSink()
    presentation = _PresentationSink()
    context = container.execution_context(
        session_id="viewer-ready",
        task_id="task_20260720_180001",
        progress_sink=sink,
        metadata={"presentation_sink": presentation},
    )
    monkeypatch.setattr(
        step_post,
        "_get_visualization_endpoint",
        lambda: (9000, "http://127.0.0.1:9000"),
    )

    result = step_post.run_cfd_visualization(
        str(tmp_path),
        scheme_index=2,
        task_id="task_20260719_120000_test",
        version=3,
        runtime=container.component_runtime("compressor"),
        context=context,
    )

    assert result["status"] == "success"
    assert result["artifact_id"] == presentation.artifact_id
    assert "folder_path" not in result
    assert result["visualization_url"].startswith("http://127.0.0.1:9000/")
    assert viewer_calls == [{"port": 9000, "artifact_id": presentation.artifact_id}]
    interactive = next(
        event for event in sink.events if event["stage"] == "visualization_interactive"
    )
    assert interactive["artifact_id"] == result["artifact_id"]
    assert interactive["visualization_url"] == result["visualization_url"]
    assert "folder_path" not in interactive
    assert "html_path" not in interactive
    assert presentation.payloads[0]["folder_path"] == str(tmp_path)


def test_managed_visualization_rejects_prepublication_directory_registration(tmp_path):
    from engine_agent.bootstrap import create_application_container
    from engine_agent.platform import Settings
    from engine_agent.web.services import WebServices

    settings = Settings.from_env({}, project_root=tmp_path, warn_legacy=False)
    container = create_application_container(
        settings,
        viewer_launcher=lambda **_kwargs: True,
        monitor_launcher=lambda *_args, **_kwargs: None,
    )
    services = WebServices.from_container(container)
    session_id = "session-in-process-viz"
    turn_id = "turn-in-process-viz"
    execution_id = "task_20260720_180002"
    container.session_repository.begin_turn(session_id, turn_id)
    run_context = container.run_manager.start(
        session_id=session_id,
        turn_id=turn_id,
        execution_id=execution_id,
        design_task_id="task_20260719_120000_test",
        scheme_index=2,
        design_version=3,
        kind="cfd",
    )
    result_folder = run_context.work_path(
        container.runtime_paths,
        "engineering",
        "cfd",
        "flowfield",
    )
    result_folder.mkdir(parents=True)
    context = container.execution_context(
        session_id=session_id,
        execution_id=execution_id,
        turn_id=turn_id,
        run_context=run_context,
        metadata={
            "presentation_sink": services.callbacks.presentation_sink(session_id, turn_id),
        },
    )
    runtime = container.component_runtime("compressor")
    with runtime.bind(context):
        with pytest.raises(
            RuntimeError,
            match="must be bound after result publication",
        ):
            step_support._record_visualization_result(
                "cfd",
                str(result_folder),
                2,
                3,
                "task_20260719_120000_test",
            )

    history = container.session_registry.get(session_id).visualization_history
    assert history == []
    assert container.session_repository.list_artifacts(run_id=run_context.run_id) == []
    assert not run_context.input_path(
        container.runtime_paths,
        "presentation",
    ).exists()


def test_structural_visualization_launches_directory_artifact_without_path_projection(
    monkeypatch, tmp_path
):
    from engine_agent.bootstrap import create_application_container
    from engine_agent.platform import Settings

    viewer_calls = []

    def launch_viewer(**kwargs):
        viewer_calls.append(dict(kwargs))
        return True

    container = create_application_container(
        Settings.from_env({}, project_root=tmp_path, warn_legacy=False),
        viewer_launcher=launch_viewer,
        monitor_launcher=lambda *_args, **_kwargs: None,
    )
    sink = _RecordingSink()
    presentation = _PresentationSink("a_fedcba9876543210")
    context = container.execution_context(
        session_id="structural-viewer-ready",
        task_id="task_20260720_180003",
        progress_sink=sink,
        metadata={"presentation_sink": presentation},
    )
    monkeypatch.setattr(
        structural_step,
        "_get_visualization_endpoint",
        lambda: (9000, "http://127.0.0.1:9000"),
    )

    result = structural_step.run_structural_visualization(
        str(tmp_path),
        scheme_index=4,
        task_id="task_20260719_120000_test",
        version=2,
        runtime=container.component_runtime("compressor"),
        context=context,
    )

    assert result["status"] == "success"
    assert result["artifact_id"] == presentation.artifact_id
    assert "folder_path" not in result
    assert viewer_calls == [{"port": 9000, "artifact_id": presentation.artifact_id}]
    interactive = next(
        event for event in sink.events if event["stage"] == "visualization_interactive"
    )
    assert interactive["artifact_id"] == presentation.artifact_id
    assert interactive["visualization_url"] == result["visualization_url"]
    assert "folder_path" not in interactive
    assert presentation.payloads[0]["folder_path"] == str(tmp_path)


def test_simulation_memory_projection_uses_viewer_artifact_id():
    source = Path(__file__).resolve().parents[2] / "src/engine_agent/orchestration/adapters/langgraph/compressor/simulation.py"
    script = source.read_text(encoding="utf-8")

    assert 'viz_reference = viz_data.get("artifact_id")' in script
    assert 'viz_data.get("folder_path")' not in script
    assert 'viz_data.get("output_dir")' not in script


def test_frontend_cfd_delivery_contract_uses_turns_and_real_terminal_states():
    root = Path(__file__).resolve().parents[2]
    web_root = root / "src" / "engine_agent" / "web"
    core = (web_root / "static/js/app/core.js").read_text(encoding="utf-8")
    progress = (web_root / "static/js/app/progress.js").read_text(encoding="utf-8")
    visualization = (web_root / "static/js/app/visualization.js").read_text(encoding="utf-8")
    template = (web_root / "templates/index_multi_agent.html").read_text(encoding="utf-8")

    assert "createProgressTurnId" in core
    assert "?turn_id=" in progress
    assert "turn_id: turnId" in progress
    assert "simulation_solve_end" in progress
    assert "if (data.stage === 'all_complete' || data.type === 'complete')" in progress
    assert "if (data.stage === 'error' || data.type === 'error')" in progress
    assert "const monitorKey = data.monitor_id || data.run_id || data.scheme_index" in progress
    assert "Boolean(data.monitor_id)" in progress
    assert "showSimulationSolveUI(" in progress
    assert progress.count("data.monitor_id || data.run_id") >= 2
    assert progress.count("data.run_id || ''") >= 2
    assert "simulationRunsById" in visualization
    assert "window.removeEventListener('resize', onWindowResize3D)" in visualization
    assert "requiredGalleryDom" in visualization
    assert "打开收敛曲线" in visualization
    assert "打开结构后处理" in visualization
    assert "打开 CFD 后处理" in visualization
    assert "function isSimulationSolveRunning" in visualization
    assert "resetWorkspace = true" in visualization
    assert "交互式3D视图正在生成中" not in visualization
    assert "simulationMonitorFrame" not in template


def test_frontend_task_result_phases_only_advance_after_completed():
    root = Path(__file__).resolve().parents[2]
    progress = (
        root / "src/engine_agent/web/static/js/app/progress.js"
    ).read_text(encoding="utf-8")

    assert "const taskPhase = String(data.phase || 'completed').toLowerCase()" in progress
    assert "const isCompletedPhase = taskPhase === 'completed'" in progress
    assert "partial: '提前结束，结果可用'" in progress
    assert "waiting: '等待用户选择'" in progress
    assert "skipped: '已跳过'" in progress
    assert "cancelled: '已取消'" in progress
    assert "failed: '失败'" in progress
    assert "if (isCompletedPhase && data.task_index < data.total_tasks)" in progress
    assert "&& data.task === 'design'" in progress
    assert "!isStartedPhase" not in progress


def test_frontend_stop_waits_for_persisted_terminal_state_by_exact_run_identity():
    root = Path(__file__).resolve().parents[2]
    visualization = (
        root / "src/engine_agent/web/static/js/app/visualization.js"
    ).read_text(encoding="utf-8")

    assert "SIMULATION_STOP_POLL_INTERVAL_MS = 2000" in visualization
    assert "SIMULATION_STATUS_REQUEST_TIMEOUT_MS = 15000" in visualization
    assert "SIMULATION_STOP_TIMEOUT_MS" not in visualization
    assert "'cancelled'," in visualization
    assert "'failed'," in visualization
    assert "'completed'," in visualization
    assert "'interrupted'" in visualization
    assert "response.status === 202" in visualization
    assert "result.status === 'accepted'" in visualization
    assert "Number(result.matched_stop_handles) > 0" in visualization
    assert (
        "`/api/sessions/${encodeURIComponent(requestedSessionId)}/simulation-runs`"
        in visualization
    )
    assert "String(item.run_id || '') === target.persistentRunId" in visualization
    assert "String(item.monitor_id || '') === target.monitorId" in visualization
    assert "persistentRunId: run.persistentRunId" in visualization
    assert "info.persistentRunId === requestedKey" in visualization
    assert "hideSimulationSolveUI(target.key, false)" in visualization
    assert "hideSimulationSolveUI(target.schemeIndex" not in visualization
    assert "restoreSimulationStopRetry(stopTargets, '')" in visualization
    assert "restoreSimulationStopRetry([])" not in visualization
    assert (
        "target.key && !Object.prototype.hasOwnProperty.call(runningSolves, target.key)"
        not in visualization
    )
    assert "['cfd', 'characteristic'].includes" in visualization
    assert "提前结束尚未确认" in visualization
    assert "result.status === 'success' || result.status === 'ok'" not in visualization


def _javascript_function(source: str, name: str) -> str:
    start = source.index(f"function {name}(")
    opening = source.index("{", start)
    depth = 0
    for offset in range(opening, len(source)):
        if source[offset] == "{":
            depth += 1
        elif source[offset] == "}":
            depth -= 1
            if depth == 0:
                return source[start : offset + 1]
    raise AssertionError(f"JavaScript function is incomplete: {name}")


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is unavailable")
def test_frontend_stop_retry_enables_button_and_all_stop_excludes_structural():
    root = Path(__file__).resolve().parents[2]
    source = (
        root / "src/engine_agent/web/static/js/app/visualization.js"
    ).read_text(encoding="utf-8")
    functions = "\n".join(
        _javascript_function(source, name)
        for name in (
            "updateSimulationPauseButton",
            "collectSimulationStopTargets",
            "markSimulationStopTargets",
            "simulationRunsMatchingStopTarget",
            "restoreSimulationStopRetry",
        )
    )
    script = f"""
const assert = require('node:assert/strict');
const cfdKey = 'monitor:cfx-11111111111111111111';
const structuralKey = 'r_2222222222222222';
let runningSolves = {{
  [cfdKey]: {{
    runId: cfdKey,
    persistentRunId: 'r_1111111111111111',
    monitorId: 'cfx-11111111111111111111',
    analysisType: 'cfd',
    schemeIndex: 2,
    stopping: true
  }},
  [structuralKey]: {{
    runId: structuralKey,
    persistentRunId: structuralKey,
    analysisType: 'structural',
    schemeIndex: 3,
    stopping: false
  }}
}};
let simulationRunsById = {{
  [cfdKey]: {{stopStatus: 'stopping'}},
  [structuralKey]: {{stopStatus: ''}}
}};
const pauseButton = {{
  disabled: true,
  innerHTML: '',
  onclick: null,
  classList: {{add() {{}}, remove() {{}}}}
}};
const document = {{getElementById: () => pauseButton}};
function hasRunningSimulationSolves() {{ return Object.keys(runningSolves).length > 0; }}
function renderSimulationMonitorUI() {{}}
function showPauseOptions() {{}}
function pauseSimulation() {{}}
{functions}
const allTargets = collectSimulationStopTargets(null, null);
assert.deepEqual(allTargets.map(target => target.key), [cfdKey]);
const exactTargets = collectSimulationStopTargets(2, 'r_1111111111111111');
assert.deepEqual(exactTargets.map(target => target.key), [cfdKey]);
const persistedRuns = [
  {{
    run_id: 'r_1111111111111111',
    monitor_id: 'cfx-11111111111111111111',
    analysis_type: 'cfd',
    scheme_index: 2,
    computation: {{status: 'running'}}
  }},
  {{
    run_id: 'r_3333333333333333',
    monitor_id: 'cfx-11111111111111111111',
    analysis_type: 'characteristic',
    scheme_index: 2,
    computation: {{status: 'cancelled'}}
  }}
];
assert.deepEqual(
  simulationRunsMatchingStopTarget(persistedRuns, exactTargets[0])
    .map(item => item.run_id),
  ['r_1111111111111111']
);
restoreSimulationStopRetry(exactTargets, '');
assert.equal(runningSolves[cfdKey].stopping, false);
assert.equal(simulationRunsById[cfdKey].stopStatus, '');
assert.equal(pauseButton.disabled, false);
runningSolves[cfdKey].stopping = true;
restoreSimulationStopRetry(exactTargets);
assert.equal(runningSolves[cfdKey].stopping, false);
assert.equal(simulationRunsById[cfdKey].stopStatus, 'unconfirmed');
assert.equal(pauseButton.disabled, false);
"""
    completed = subprocess.run(
        [shutil.which("node"), "-e", script],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )

    assert completed.returncode == 0, completed.stderr
