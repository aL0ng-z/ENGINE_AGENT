from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
VISUALIZATION_PATH = (
    PROJECT_ROOT / "src" / "engine_agent" / "web" / "static" / "js" / "app" / "visualization.js"
)
PROGRESS_PATH = (
    PROJECT_ROOT / "src" / "engine_agent" / "web" / "static" / "js" / "app" / "progress.js"
)


def _source() -> str:
    return VISUALIZATION_PATH.read_text(encoding="utf-8")


def _javascript_function(source: str, name: str) -> str:
    function_start = source.index(f"function {name}(")
    start = (
        function_start - len("async ")
        if source[function_start - len("async ") : function_start] == "async "
        else function_start
    )
    parameters = source.index("(", function_start)
    parameter_depth = 0
    parameter_end = None
    for offset in range(parameters, len(source)):
        if source[offset] == "(":
            parameter_depth += 1
        elif source[offset] == ")":
            parameter_depth -= 1
            if parameter_depth == 0:
                parameter_end = offset
                break
    if parameter_end is None:
        raise AssertionError(f"JavaScript parameters are incomplete: {name}")
    opening = source.index("{", parameter_end)
    depth = 0
    for offset in range(opening, len(source)):
        if source[offset] == "{":
            depth += 1
        elif source[offset] == "}":
            depth -= 1
            if depth == 0:
                return source[start : offset + 1]
    raise AssertionError(f"JavaScript function is incomplete: {name}")


def _run_node(script: str) -> None:
    completed = subprocess.run(
        [shutil.which("node"), "-e", script],
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
    )
    assert completed.returncode == 0, completed.stderr
    assert "__ENGINE_AGENT_JS_TEST_DONE__" in completed.stdout.splitlines(), "JavaScript 断言未全部完成"


def test_stop_assets_use_one_backend_owned_confirmation_window() -> None:
    source = _source()
    poller = _javascript_function(source, "waitForAcceptedSimulationStops")

    assert "暂停" not in source
    assert "停止求解" not in source
    pause = _javascript_function(source, "pauseSimulation")
    assert "result.message" in pause
    assert "自动强制终止" not in pause
    assert "提前结束，结果可用" in source
    assert "继续等待并保留结果" not in source
    assert "强制终止，可能无法获得结果" not in source
    assert "force_available" not in source
    assert "forceTerminateSimulationRun" not in source
    assert "window.confirm" not in source
    assert "force: true" not in source
    assert "force: false" not in source
    assert "'partial'," in source
    assert "item.stop?.status" in source
    assert "item.stop?.mode" in source
    assert "item.stop?.result_file_valid" in source
    assert "SIMULATION_STOP_POLL_INTERVAL_MS = 2000" in source
    assert "Date.now()" not in poller


def test_show_solve_ui_keeps_monitor_and_persistent_run_id_separate() -> None:
    source = _source()
    show_ui = _javascript_function(source, "showSimulationSolveUI")

    assert "persistentRunId = ''" in show_ui
    assert "run_id: persistentRunId || runId" in show_ui
    assert "monitor_id:" in show_ui
    assert source.index("data.run_id || data.runId") < source.index(
        "data.monitor_id || data.monitorId"
    )


def test_partial_solve_end_continues_as_usable_instead_of_showing_failure() -> None:
    source = PROGRESS_PATH.read_text(encoding="utf-8")

    assert "solveSucceeded || data.solve_status === 'partial'" in source
    assert "else if (!solveUsable)" in source
    assert "已提前结束，结果可用，正在继续后处理" in source


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is unavailable")
def test_simulation_completion_event_keeps_partial_and_stopped_card_states() -> None:
    source = PROGRESS_PATH.read_text(encoding="utf-8")
    start = source.index("if (data.stage === 'simulation_complete') {")
    end = source.index("if (data.stage === 'simulation_error') {", start)
    _run_node(
        """
const assert = require('node:assert/strict');
const activeComponentId = 'turbine';
const statuses = [];
function hideSimulationProgress() {}
function eventTargetsActiveWorkspace() { return true; }
function hideSimulationSolveUI() {}
function artifactUrlFromPayload() { return ''; }
function upsertSimulationRun(data, updates) { statuses.push(updates.computationStatus); }
function renderSimulationRunCards() {}
function consume(data) {
"""
        + source[start:end]
        + """
}
for (const status of ['partial', 'stopped', 'success', undefined]) {
    consume({stage: 'simulation_complete', status, run_id: 'r_turbine'});
}
assert.deepEqual(statuses, ['partial', 'cancelled', 'completed', 'completed']);
console.log('__ENGINE_AGENT_JS_TEST_DONE__');
"""
    )


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is unavailable")
def test_cfd_run_card_formats_only_finite_structured_performance() -> None:
    source = _source()
    core = VISUALIZATION_PATH.with_name("core.js").read_text(encoding="utf-8")
    functions = "\n".join(
        _javascript_function(source, name)
        for name in (
            "finiteSimulationPerformanceMetric",
            "normalizeSimulationPerformance",
            "simulationPerformanceText",
        )
    )
    renderer = _javascript_function(source, "renderSimulationRunCards")
    assert "simulationPerformanceText(run.performance)" in renderer
    assert "simulation-monitor-performance" in renderer

    script = (
        "const assert = require('node:assert/strict');\n"
        f"{_javascript_function(core, 'formatEngineeringNumber')}\n"
        f"{functions}\n"
        "assert.equal(simulationPerformanceText({"
        "MassOut: 0.856123456789, IsEff2: 0.7608, PressRatio: 4.675"
        "}), '流量 0.85612 kg/s · 总压比 4.675 · 等熵效率 0.7608');\n"
        "assert.deepEqual(normalizeSimulationPerformance({"
        "MassOut: null, IsEff2: 'NaN', PressRatio: Infinity"
        "}), {});\n"
        "console.log('__ENGINE_AGENT_JS_TEST_DONE__');\n"
    )
    _run_node(script)


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is unavailable")
def test_stop_request_uses_persistent_run_without_force_and_shows_runtime_window() -> None:
    source = _source()
    pause = _javascript_function(source, "pauseSimulation")
    script = f"""
const assert = require('node:assert/strict');
const persistentRunId = 'r_1111111111111111';
let sessionId = 'session-stop';
let visualizationViewGeneration = 0;
function isCurrentVisualizationView(requestedSessionId, requestedGeneration) {{
  return (
    sessionId === requestedSessionId
    && visualizationViewGeneration === requestedGeneration
  );
}}
const requestBodies = [];
const messages = [];
const pauseButton = {{disabled: false, innerHTML: ''}};
const placeholder = {{innerHTML: ''}};
const document = {{
  getElementById(id) {{
    return id === 'simulationPauseBtn' ? pauseButton : placeholder;
  }}
}};
let simulationRunsById = {{
  [persistentRunId]: {{
    runId: persistentRunId,
    persistentRunId,
    monitorId: 'cfx-11111111111111111111',
    schemeIndex: 2,
    analysisType: 'cfd'
  }}
}};
function collectSimulationStopTargets() {{
  return [{{
    key: persistentRunId,
    persistentRunId,
    monitorId: 'cfx-11111111111111111111',
    schemeIndex: 2,
    analysisType: 'cfd',
    stopConfirmTimeoutSeconds: 60,
    resolved: false
  }}];
}}
async function hydrateSimulationStopTargets() {{}}
function markSimulationStopTargets() {{}}
function restoreSimulationStopRetry() {{}}
function ensureSimulationStopPolling() {{}}
function addMessage(_role, message) {{ messages.push(message); }}
async function fetch(url, options) {{
  assert.equal(url, '/api/simulation/stop');
  requestBodies.push(JSON.parse(options.body));
  return {{
    status: 202,
    async json() {{
      return {{
        status: 'accepted',
        matched_stop_handles: 1,
        stop_confirm_timeout_seconds: 75,
        message: '正在安全停止 CFX；若 75 秒内未退出，将自动强制终止。'
      }};
    }}
  }};
}}
{pause}
(async () => {{
  await pauseSimulation(2, persistentRunId);
  assert.deepEqual(requestBodies, [
    {{
      session_id: sessionId,
      scheme_index: 2,
      run_id: persistentRunId
    }}
  ]);
  assert.ok(messages.some(message => message.includes('75 秒内未退出')));
  console.log('__ENGINE_AGENT_JS_TEST_DONE__');
}})().catch(error => {{
  console.error(error);
  process.exitCode = 1;
}});
"""
    _run_node(script)


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is unavailable")
def test_stop_all_sends_each_exact_run_and_preserves_nullable_timeout():
    pause = _javascript_function(_source(), "pauseSimulation")
    script = f"""
const assert = require('node:assert/strict');
const sessionId = 'batch-stop';
const visualizationViewGeneration = 0;
const targets = [
  {{key: 'a', persistentRunId: 'r_1111111111111111', schemeIndex: 2}},
  {{key: 'b', persistentRunId: 'r_2222222222222222', schemeIndex: 2}}
];
const bodies = [], messages = [], marked = [], polled = [];
const document = {{getElementById: () => ({{disabled: false, innerHTML: ''}})}};
function isCurrentVisualizationView() {{ return true; }}
function collectSimulationStopTargets() {{ return targets; }}
async function hydrateSimulationStopTargets() {{}}
function markSimulationStopTargets(items, status) {{ marked.push([items[0].key, status]); }}
function restoreSimulationStopRetry() {{ throw new Error('unexpected stop failure'); }}
function ensureSimulationStopPolling(target) {{ polled.push(target.key); }}
function addMessage(role, message) {{ messages.push(message); }}
async function fetch(url, options) {{
  const body = JSON.parse(options.body);
  bodies.push(body);
  const fluent = body.run_id === targets[1].persistentRunId;
  return {{status: 202, json: async () => ({{
    status: 'accepted', matched_stop_handles: 1,
    stop_state: fluent ? 'stopped' : 'graceful_stopping',
    stop_confirm_timeout_seconds: null,
    message: fluent ? 'Fluent 已停止' : '等待涡轮求解结束'
  }})}};
}}
{pause}
(async () => {{
  await pauseSimulation(null);
  assert.deepEqual(bodies, targets.map(target => ({{
    session_id: sessionId, run_id: target.persistentRunId, scheme_index: 2
  }})));
  assert.deepEqual(marked, [['a', 'stopping'], ['b', 'confirmed']]);
  assert.deepEqual(polled, ['a', 'b']);
  assert.ok(targets.every(target => target.stopConfirmTimeoutSeconds === null));
  assert.deepEqual(messages, ['等待涡轮求解结束', 'Fluent 已停止']);
  console.log('__ENGINE_AGENT_JS_TEST_DONE__');
}})().catch(error => {{ console.error(error); process.exitCode = 1; }});
"""
    _run_node(script)


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is unavailable")
def test_refresh_restores_stopping_and_terminal_outcome_fields() -> None:
    source = _source()
    core = PROGRESS_PATH.with_name("core.js").read_text(encoding="utf-8")
    artifact_helpers = (
        next(line for line in core.splitlines() if line.startswith("const ARTIFACT_ID_PATTERN"))
        + "\n"
        + "\n".join(
            _javascript_function(core, name)
            for name in ("artifactDownloadUrl", "artifactUrlFromPayload")
        )
    )
    functions = "\n".join(
        _javascript_function(source, name)
        for name in (
            "simulationRunKey",
            "finiteSimulationPerformanceMetric",
            "normalizeSimulationPerformance",
            "upsertSimulationRun",
            "safeExternalHttpUrl",
            "safeMonitorActivationPath",
            "restoreSimulationRuns",
        )
    )
    script = f"""
const assert = require('node:assert/strict');
const persistentRunId = 'r_1111111111111111';
const monitorId = 'cfx-11111111111111111111';
const sessionId = 'session-refresh';
{artifact_helpers}
let visualizationViewGeneration = 0;
const resumed = [];
const window = {{
  location: {{origin: 'http://127.0.0.1:5000'}},
  simulationRunsById: null
}};
let simulationRunsById = {{}};
let runningSolves = {{}};
const SIMULATION_TERMINAL_STATUSES = new Set([
  'cancelled', 'failed', 'completed', 'partial', 'interrupted'
]);
function updateSimulationPauseButton() {{}}
function renderSimulationRunCards() {{}}
function ensureSimulationStopPolling(target) {{
  resumed.push({{...target}});
}}
{functions}
function projected(
  stopStatus,
  computationStatus = 'running',
  mode = null,
  usable = null,
  resultFileValid = null
) {{
  return {{
    run_id: persistentRunId,
    monitor_id: monitorId,
    analysis_type: 'cfd',
    scheme_index: 2,
    version: 3,
    computation: {{status: computationStatus}},
    stop: {{
      status: stopStatus,
      state: stopStatus,
      mode,
      usable,
      result_file_valid: resultFileValid,
      stop_confirm_timeout_seconds: 75,
      message: ''
    }},
    monitor: {{
      status: computationStatus === 'running' ? 'running' : 'ready',
      url: 'http://127.0.0.1:54321',
      port: 54321
    }},
    presentation: {{
      status: computationStatus === 'partial' ? 'ready' : 'pending',
      artifact_id: computationStatus === 'partial' ? 'artifact-1' : '',
      visualization_url: computationStatus === 'partial'
        ? 'http://127.0.0.1:5000/viewer'
        : '',
      retryable: false,
      message: ''
    }},
    performance: computationStatus === 'partial'
      ? {{MassOut: 0.856, IsEff2: 0.7608, PressRatio: 4.675}}
      : {{}}
  }};
}}
restoreSimulationRuns([projected('stopping')]);
assert.deepEqual(Object.keys(simulationRunsById), [persistentRunId]);
assert.equal(simulationRunsById[persistentRunId].persistentRunId, persistentRunId);
assert.equal(simulationRunsById[persistentRunId].monitorId, monitorId);
assert.equal(simulationRunsById[persistentRunId].stopStatus, 'stopping');
assert.equal(runningSolves[persistentRunId].stopping, true);
assert.equal(simulationRunsById[persistentRunId].stopConfirmTimeoutSeconds, 75);
assert.equal(resumed.length, 1);

restoreSimulationRuns([projected('stopping', 'interrupted')]);
assert.equal(simulationRunsById[persistentRunId].computationStatus, 'interrupted');
assert.equal(simulationRunsById[persistentRunId].stopStatus, 'stopping');
assert.equal(runningSolves[persistentRunId].stopping, true);
assert.equal(resumed.length, 2);

restoreSimulationRuns([projected('confirmed', 'cancelled', 'forced', false, false)]);
assert.deepEqual(Object.keys(runningSolves), []);
assert.equal(simulationRunsById[persistentRunId].stopMode, 'forced');
assert.equal(simulationRunsById[persistentRunId].stopUsable, false);
assert.equal(simulationRunsById[persistentRunId].resultFileValid, false);
assert.equal(resumed.length, 2);

restoreSimulationRuns([projected('confirmed', 'partial', 'graceful', true, true)]);
assert.equal(simulationRunsById[persistentRunId].computationStatus, 'partial');
assert.equal(simulationRunsById[persistentRunId].viewerStatus, 'ready');
assert.equal(simulationRunsById[persistentRunId].artifactId, 'artifact-1');
assert.deepEqual(simulationRunsById[persistentRunId].performance, {{
  MassOut: 0.856,
  IsEff2: 0.7608,
  PressRatio: 4.675
}});
assert.deepEqual(Object.keys(runningSolves), []);
assert.equal(resumed.length, 2);
console.log('__ENGINE_AGENT_JS_TEST_DONE__');
"""
    _run_node(script)
