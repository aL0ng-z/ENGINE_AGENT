from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess

import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
WEB_ROOT = PROJECT_ROOT / "src" / "engine_agent" / "web"
NODE = shutil.which("node")


def _run_node(script: str, *args: Path) -> str:
    if NODE is None:
        pytest.skip("Node.js is required for frontend behavior tests")
    completed = subprocess.run(
        [NODE, "-e", script, *(str(path) for path in args)],
        cwd=PROJECT_ROOT,
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
    )
    assert completed.returncode == 0, completed.stderr or completed.stdout
    return completed.stdout.strip()


def test_session_restore_replays_collaboration_and_keeps_terminal_status():
    source = WEB_ROOT / "static" / "js" / "app" / "sessions.js"
    script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert/strict');
const source = fs.readFileSync(process.argv[1], 'utf8');
const start = source.indexOf('async function tryRestoreSession(');
const end = source.indexOf('async function startNewSession(', start);
const events = [{role: 'compressor', expert: 'geometry', phase: 'tool_end', message: 'geometry ready'}];
const seen = [];
let chosenMode = 'deep';
const context = vm.createContext({
    sessionRestoreRequest: 0, sessionViewEpoch: 0, sessionId: 'restored',
    fullAccessModeUpdateVersion: 0, isFullAccessModeSaving: () => false,
    activeComponentId: 'compressor', COMPONENT_CONFIG: {compressor: {}},
    PLANNING_MODES: ['fast', 'deep'], SESSION_ID_PATTERN: /^[a-z]+$/,
    sessionStorage: {getItem() { return null; }, setItem() {}},
    resetSessionBoundView() {}, resetWorkspaceBoundView() {}, persistActiveSession() {},
    setPlanningMode(mode) {chosenMode=mode;}, setFullAccessMode: async () => {}, updateComponentWorkspace() {},
    restoreConversationMessages() { return 0; },
    ensureCollaborationStatusFromResponse(logs, status) { seen.push({logs, status}); },
    fetch: async () => ({ok: true, json: async () => ({
        status: 'success', component_id: 'compressor', planning_mode: 'deep',
        conversation_history: [], collaboration_log: events, last_turn_status: 'succeeded'
    })}),
    console: {log() {}}, encodeURIComponent
});
vm.runInContext(source.slice(start, end), context);
(async () => {
    assert.equal(await vm.runInContext("tryRestoreSession('restored', {skipExistenceCheck: true})", context), true);
    assert.deepEqual(seen, [{logs: events, status: 'completed'}]);
    assert.equal(chosenMode,'fast');
    chosenMode='deep'; // 本次使用期间手动选择；切工作区不重新应用默认值。
    await vm.runInContext("tryRestoreSession('restored', {skipExistenceCheck: true, restoreConversation: false})", context);
    assert.equal(seen.length, 1);
    assert.equal(chosenMode,'deep');
    process.stdout.write('ok');
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
    assert _run_node(script, source) == "ok"


def test_solution_values_are_rounded_only_in_the_rendered_cells():
    scripts = WEB_ROOT / "static/js/app"
    script = r"""
const fs = require('fs'), vm = require('vm'), assert = require('node:assert/strict');
const core = fs.readFileSync(process.argv[1], 'utf8');
const context = vm.createContext({document: {addEventListener() {}}, escapeHtml: String});
vm.runInContext(core.slice(core.indexOf('function formatEngineeringNumber('),
    core.indexOf('function normalizeAssistantMarkdown(')), context);
vm.runInContext(core.slice(core.indexOf('function formatDesignParamValue('),
    core.indexOf('function appendComponentTargetNote(')), context);
vm.runInContext(fs.readFileSync(process.argv[2], 'utf8'), context);
const params = Object.freeze(Array(22).fill(0.0000123456789));
const cells = vm.runInContext('SolutionPreview', context).renderParamCells(params);
assert.ok(cells.includes('1.2346e-5') && !cells.includes('>0.00<'));
assert.equal(context.formatComponentTargetValue('efficiency', 0.8743), '87.43%');
assert.equal(context.formatComponentTargetValue('efficiency', null), '—');
assert.equal(context.formatDesignParamValue({thrust: 413.10980797848873}), 'thrust=413.11');
process.stdout.write('ok');
"""
    assert _run_node(script, scripts / "core.js", scripts / "solutions.js") == "ok"


def test_solution_refresh_keeps_trailing_commit_and_force_refreshes_immediately():
    source = WEB_ROOT / "static" / "js" / "app" / "solutions.js"
    script = r"""
const fs = require('fs');
const vm = require('vm');
const source = fs.readFileSync(process.argv[1], 'utf8');
let fetchCount = 0;
let payload = {
  status: 'success',
  total_tasks: 1,
  total_base_schemes: 1,
  total_versions: 1,
  solutions: [{task_id: 'task_1', schemes: [{scheme_index: 1, versions: [{version: 1}]}]}]
};
const context = vm.createContext({
  URLSearchParams,
  sessionId: 'frontend-refresh',
  fetch: async () => {
    fetchCount += 1;
    const snapshot = JSON.parse(JSON.stringify(payload));
    return {json: async () => snapshot};
  },
  window: {setTimeout, clearTimeout},
  setTimeout,
  clearTimeout,
  document: {
    getElementById: () => null,
    querySelectorAll: () => [],
    addEventListener: () => {}
  },
  escapeHtml: value => String(value),
  I18N: {currentLang: 'zh'},
  console: {log: () => {}, error: () => {}, warn: () => {}}
});
vm.runInContext(source, context);
const preview = vm.runInContext('SolutionPreview', context);
preview.minRefreshInterval = 80;
(async () => {
  await preview.loadCurrentSession({force: true});
  if (fetchCount !== 1 || preview.totalVersions !== 1) throw new Error('initial refresh failed');

  const trailing = preview.loadCurrentSession();
  setTimeout(() => {
    payload.total_versions = 2;
    payload.solutions[0].schemes[0].versions.push({version: 2});
  }, 20);
  await trailing;
  if (fetchCount !== 2 || preview.totalVersions !== 2) {
    throw new Error('trailing refresh was dropped');
  }

  payload.total_versions = 3;
  payload.solutions[0].schemes[0].versions.push({version: 3});
  await preview.loadCurrentSession({force: true});
  if (fetchCount !== 3 || preview.totalVersions !== 3) {
    throw new Error('forced refresh respected the stale throttle window');
  }
  if (preview.formatCounts(1, 3) !== '1 个基础方案 / 3 个版本') {
    throw new Error('dual counts are incorrect');
  }
  const labels = preview.renderVersionLabels({
    algorithm: 'ga',
    source_version: 1,
    selected: true
  });
  if (!labels.includes('GA') || !labels.includes('源 v1') || !labels.includes('综合最优')) {
    throw new Error('version labels are incomplete');
  }
  preview.reset();
  process.stdout.write('ok');
})().catch(error => {
  process.stderr.write(error.stack || String(error));
  process.exitCode = 1;
});
"""
    assert _run_node(script, source) == "ok"


def test_solution_refresh_ignores_a_response_from_the_previous_session():
    source = WEB_ROOT / "static" / "js" / "app" / "solutions.js"
    script = r"""
const fs = require('fs');
const vm = require('vm');
const source = fs.readFileSync(process.argv[1], 'utf8');
let releaseOld;
const oldResponse = new Promise(resolve => { releaseOld = resolve; });
const context = vm.createContext({
  URLSearchParams,
  sessionId: 'old-session',
  fetch: async url => {
    if (String(url).includes('old-session')) {
      await oldResponse;
      return {json: async () => ({
        status: 'success',
        total_tasks: 1,
        total_base_schemes: 1,
        total_versions: 99,
        solutions: [{task_id: 'old', schemes: []}]
      })};
    }
    return {json: async () => ({
      status: 'success',
      total_tasks: 1,
      total_base_schemes: 1,
      total_versions: 1,
      solutions: [{task_id: 'new', schemes: []}]
    })};
  },
  window: {setTimeout, clearTimeout},
  setTimeout,
  clearTimeout,
  document: {
    getElementById: () => null,
    querySelectorAll: () => [],
    addEventListener: () => {}
  },
  escapeHtml: value => String(value),
  I18N: {currentLang: 'zh'},
  console: {log: () => {}, error: () => {}, warn: () => {}}
});
vm.runInContext(source, context);
const preview = vm.runInContext('SolutionPreview', context);
(async () => {
  const stale = preview.loadCurrentSession({force: true});
  await new Promise(resolve => setTimeout(resolve, 0));
  context.sessionId = 'new-session';
  preview.reset();
  const current = preview.loadCurrentSession({force: true});
  releaseOld();
  await Promise.all([stale, current]);
  if (preview.totalVersions !== 1 || preview.solutions[0]?.task_id !== 'new') {
    throw new Error('stale response replaced the new session');
  }
  process.stdout.write('ok');
})().catch(error => {
  process.stderr.write(error.stack || String(error));
  process.exitCode = 1;
});
"""
    assert _run_node(script, source) == "ok"


def test_task_instance_labels_use_simulation_subtypes_in_both_languages():
    source = WEB_ROOT / "static" / "js" / "app" / "collaboration.js"
    script = r"""
const fs = require('fs');
const vm = require('vm');
const source = fs.readFileSync(process.argv[1], 'utf8');
let language = 'zh';
const context = vm.createContext({
  getCurrentLang: () => language,
  getAgentInfoMap: () => ({}),
  document: {
    addEventListener: () => {},
    getElementById: () => null,
    querySelectorAll: () => []
  },
  window: {addEventListener: () => {}},
  userInput: {addEventListener: () => {}},
  SolutionPreview: {init: () => {}},
  console: {log: () => {}, error: () => {}, warn: () => {}}
});
vm.runInContext(source, context);
const label = (task, subtypes) => vm.runInContext(
  `taskDisplayName(${JSON.stringify(task)}, ${JSON.stringify(subtypes)})`,
  context
);
if (label('simulate_2', {simulate_2: 'structural'}) !== '结构强度校核') {
  throw new Error('structural label is incorrect');
}
if (label('simulate_2', {simulate_2: 'cfd'}) !== 'CFD仿真') {
  throw new Error('second CFD task was mislabeled');
}
if (label('simulate_3', {simulate_3: 'characteristic'}) !== '特性线计算') {
  throw new Error('characteristic label is incorrect');
}
if (label('simulate_8', {simulate_8: 'weak_coupling'}) !== '总体0D弱耦合') {
  throw new Error('weak-coupling label is incorrect');
}
if (label('simulate_2', {}) !== 'simulate_2') {
  throw new Error('simulation instance without subtype was guessed');
}
if (label('unknown_2', {}) !== 'unknown_2') throw new Error('unknown fallback changed');
language = 'en';
if (label('simulate_2', {simulate_2: 'structural'}) !== 'Structural Check') {
  throw new Error('English structural label is incorrect');
}
if (label('simulate_8', {simulate_8: 'weak_coupling'}) !== 'Whole-engine 0-D Weak Coupling') {
  throw new Error('English weak-coupling label is incorrect');
}
process.stdout.write('ok');
"""
    assert _run_node(script, source) == "ok"


def test_characteristic_completion_advances_session_display_clock_once_per_event():
    source = WEB_ROOT / "static" / "js" / "app" / "core.js"
    script = r"""
const fs = require('fs');
const vm = require('vm');
const source = fs.readFileSync(process.argv[1], 'utf8');
const start = source.indexOf('const CHARACTERISTIC_DISPLAY_DURATION_MS');
const end = source.indexOf('const PLANNING_MODES', start);
if (start < 0 || end < 0) throw new Error('workflow clock helpers are missing');
const values = new Map();
const context = vm.createContext({
  sessionId: 'session-clock',
  sessionStorage: {
    getItem: key => values.has(key) ? values.get(key) : null,
    setItem: (key, value) => values.set(key, String(value))
  },
  Date,
  JSON,
  Number,
  String
});
vm.runInContext(source.slice(start, end), context);
const base = vm.runInContext("workflowDisplayDate('2026-01-01T00:00:00Z').getTime()", context);
const started = vm.runInContext(`advanceWorkflowDisplayTimeForCharacteristic({
  event_id: 'event-start', subtype: 'characteristic', phase: 'started'
})`, context);
if (started !== false) throw new Error('started event advanced the clock');
const first = vm.runInContext(`advanceWorkflowDisplayTimeForCharacteristic({
  event_id: 'event-compressor', subtype: 'characteristic', phase: 'completed'
})`, context);
const duplicate = vm.runInContext(`advanceWorkflowDisplayTimeForCharacteristic({
  event_id: 'event-compressor', subtype: 'characteristic', phase: 'completed'
})`, context);
const second = vm.runInContext(`advanceWorkflowDisplayTimeForCharacteristic({
  event_id: 'event-turbine', subtype: 'characteristic', phase: 'completed'
})`, context);
const shifted = vm.runInContext("workflowDisplayDate('2026-01-01T00:00:00Z').getTime()", context);
if (!first || duplicate || !second) throw new Error('event de-duplication is incorrect');
if (shifted - base !== 20 * 60 * 60 * 1000) {
  throw new Error('two characteristic tasks did not add twenty hours');
}
process.stdout.write('ok');
"""
    assert _run_node(script, source) == "ok"


def test_turbine_targets_render_the_same_cfd_progress_route_as_compressor():
    source = WEB_ROOT / "static" / "js" / "app" / "visualization.js"
    script = r"""
const fs = require('fs');
const vm = require('vm');
const source = fs.readFileSync(process.argv[1], 'utf8');
const start = source.indexOf('function showSimulationProgress');
const end = source.indexOf('// 隐藏仿真进度', start);
if (start < 0 || end < 0) throw new Error('simulation progress function is missing');
const makeClassList = () => ({
  values: new Set(),
  add(...items) { items.forEach(item => this.values.add(item)); },
  remove(...items) { items.forEach(item => this.values.delete(item)); },
  contains(item) { return this.values.has(item); }
});
const elements = {};
elements.simulationProgressContainer = {classList: makeClassList()};
for (const name of [
  'geometry', 'mesh_pre', 'solve', 'post', 'cfd_visualization',
  'structural_solve', 'structural_visualization', 'characteristic_line'
]) {
  const arrow = {style: {}, classList: makeClassList()};
  arrow.classList.add('simulation-step-arrow');
  elements['simStep_' + name] = {
    style: {}, classList: makeClassList(), nextElementSibling: arrow
  };
}
const context = vm.createContext({
  document: {
    getElementById: id => elements[id] || null,
    createElement: () => ({style: {}, classList: makeClassList()}),
  },
  console: {log: () => {}}
});
vm.runInContext(source.slice(start, end), context);
vm.runInContext("showSimulationProgress('turbine_cfd')", context);
if (elements.simStep_geometry.style.display !== '') {
  throw new Error('turbine geometry step is hidden');
}
if (!elements.simStep_cfd_visualization.classList.values.has('current')) {
  throw new Error('turbine CFD route did not reach the visualization step');
}
vm.runInContext("showSimulationProgress('turbine_characteristic')", context);
if (!elements.simStep_characteristic_line.classList.values.has('current')) {
  throw new Error('turbine characteristic target did not select its progress step');
}
process.stdout.write('ok');
"""
    assert _run_node(script, source) == "ok"


def test_live_engineering_events_sync_workspace_before_monitor_routing():
    progress = (WEB_ROOT / "static" / "js" / "app" / "progress.js").read_text(
        encoding="utf-8"
    )
    sync_index = progress.index("ENGINEERING_WORKSPACE_STAGES.has(data.stage)")
    simulation_index = progress.index("data.stage === 'simulation_start'")
    monitor_index = progress.index(
        "data.stage === 'solver_monitor_ready' && eventTargetsActiveWorkspace(data)"
    )

    assert sync_index < simulation_index < monitor_index
    assert "rememberExecutionComponent(data.component_id)" in progress
    assert "syncRoutedComponent(data.component_id)" in progress


def test_simulation_cards_offer_static_results_beside_monitor_and_viewer():
    visualization = (
        WEB_ROOT / "static" / "js" / "app" / "visualization.js"
    ).read_text(encoding="utf-8")

    assert "item.result_view" in visualization
    assert "结果图已就绪" in visualization
    assert "打开 CFD 结果图" in visualization
    assert "打开特性图" in visualization


def test_agent_updates_are_grouped_per_turn_inside_chat_and_restore_safely():
    source = WEB_ROOT / "static" / "js" / "app" / "progress.js"
    script = r"""
const fs = require('fs');
const vm = require('vm');
const source = fs.readFileSync(process.argv[1], 'utf8');
class Element {
  constructor(tag) {
    this.tagName = tag;
    this.children = [];
    this.dataset = {};
    this.style = {};
    this.className = '';
    this.textContent = '';
    this.innerHTML = '';
    this.scrollTop = 0;
    this.scrollHeight = 0;
    this.classList = {
      values: new Set(),
      add: (...items) => items.forEach(item => this.classList.values.add(item)),
      remove: (...items) => items.forEach(item => this.classList.values.delete(item))
    };
  }
  append(...items) { this.children.push(...items); }
  appendChild(item) { this.children.push(item); return item; }
  addEventListener() {}
}
const chat = new Element('div');
const context = vm.createContext({
  activeProgressTurnId: null,
  chatContainer: chat,
  sendButton: {addEventListener: () => {}},
  userInput: {addEventListener: () => {}},
  document: {
    createElement: tag => new Element(tag),
    getElementById: () => null,
    querySelectorAll: () => []
  },
  renderMarkdownSafe: value => `SAFE:${String(value)}`,
  I18N: {currentLang: 'zh'},
  console: {log: () => {}, error: () => {}, warn: () => {}},
  setTimeout,
  clearTimeout,
  URL,
  URLSearchParams
});
vm.runInContext(source, context);
vm.runInContext("showAgentUpdateMessage('分析任务', 'info', {turnId: 'turn-1'})", context);
vm.runInContext("showAgentUpdateMessage('<b>计划</b>', 'plan', {turnId: 'turn-1'})", context);
if (chat.children.length !== 1) throw new Error('same-turn updates were not grouped');
const firstItems = chat.children[0].children[0].children[1];
if (firstItems.children.length !== 2) throw new Error('group items are incomplete');
if (firstItems.children[1].children[1].innerHTML !== 'SAFE:<b>计划</b>') {
  throw new Error('plan update bypassed safe Markdown rendering');
}
vm.runInContext('finalizeAgentUpdateGroup()', context);
vm.runInContext("showAgentUpdateMessage('下一轮', 'success', {turnId: 'turn-2'})", context);
if (chat.children.length !== 2) throw new Error('different turns shared one group');
vm.runInContext('finalizeAgentUpdateGroup()', context);
vm.runInContext(`restoreAgentUpdateEvent({
  role: 'system',
  event_type: 'agent_update',
  presentation_type: 'warning',
  content: '恢复事件',
  turn_id: 'turn-3',
  timestamp: '2026-07-28T12:00:00'
})`, context);
if (chat.children.length !== 3) throw new Error('persisted update was not restored');
process.stdout.write('ok');
"""
    assert _run_node(script, source) == "ok"


def test_task_results_reveal_semantic_blocks_and_preserve_queue_order():
    source = WEB_ROOT / "static" / "js" / "app" / "progress.js"
    script = r"""
const fs = require('fs');
const vm = require('vm');
const source = fs.readFileSync(process.argv[1], 'utf8');
class Element {
  constructor(tag = 'div') {
    this.tagName = tag;
    this.children = [];
    this.dataset = {};
    this.style = {};
    this.className = '';
    this.textContent = '';
    this.innerHTML = '';
    this.scrollTop = 0;
    this.scrollHeight = 0;
    this.classList = {
      values: new Set(),
      add: (...items) => items.forEach(item => this.classList.values.add(item)),
      remove: (...items) => items.forEach(item => this.classList.values.delete(item))
    };
  }
  append(...items) { this.children.push(...items); }
  appendChild(item) { this.children.push(item); return item; }
  addEventListener() {}
  querySelector(selector) {
    if (selector === '.message-content') {
      return this.children.find(child => String(child.className).includes('message-content')) || null;
    }
    return null;
  }
}
const chat = new Element('div');
const context = vm.createContext({
  sessionId: 'session-progressive-result',
  activeProgressTurnId: 'turn-1',
  chatContainer: chat,
  sendButton: {addEventListener: () => {}},
  userInput: {addEventListener: () => {}},
  document: {
    createElement: tag => new Element(tag),
    getElementById: () => null,
    querySelectorAll: () => []
  },
  renderMarkdownSafe: value => `SAFE:${String(value)}`,
  I18N: {currentLang: 'zh'},
  console: {log: () => {}, error: () => {}, warn: () => {}},
  setTimeout,
  clearTimeout,
  URL,
  URLSearchParams
});
vm.runInContext(source, context);
vm.runInContext(`
const resultMarkdown = [
  '**总体 · 设计任务** (1/4) 完成',
  '',
  '目标：推力 425.982 N。',
  '',
  '| 方案 | 推力 | 排名 |',
  '| --- | ---: | ---: |',
  '| 1 | 425.1 | 2 |',
  '| 2 | 425.9 | 1 |',
  '| 3 | 426.2 | 3 |',
  '| 4 | 424.8 | 4 |',
  '| 5 | 424.2 | 5 |',
  '| 6 | 423.9 | 6 |',
  '',
  '**最优方案：方案 2**'
].join('\\n');
const frames = buildTaskResultRevealFrames(resultMarkdown);
if (frames.length !== 5) throw new Error('semantic frame count is incorrect: ' + frames.length);
if (frames[2].includes('| 5 |') || !frames[3].includes('| 6 |')) {
  throw new Error('table rows were not revealed in stable batches');
}
for (let index = 1; index < frames.length; index += 1) {
  if (!frames[index].startsWith(frames[index - 1])) {
    throw new Error('reveal frames do not grow monotonically');
  }
}
enqueueTaskResultReveal(resultMarkdown, {turnId: 'turn-1'});
enqueueTaskResultReveal('**压气机 · 设计任务**\\n\\n三个方案已完成。', {turnId: 'turn-1'});
if (chatContainer.children.length !== 1) throw new Error('queued result rendered before the active result');
flushTaskResultReveals();
if (chatContainer.children.length !== 2) throw new Error('flush did not preserve both result cards');
if (chatContainer.children[0].children[0].innerHTML !== 'SAFE:' + frames[frames.length - 1]) {
  throw new Error('first result did not finish in place');
}
if (!chatContainer.children[1].children[0].innerHTML.includes('三个方案已完成')) {
  throw new Error('second result did not stay behind the first result');
}
if (chatContainer.children.some(item => item.classList.values.has('task-result-revealing'))) {
  throw new Error('flush left a result in revealing state');
}
`, context);
process.stdout.write('ok');
"""
    assert _run_node(script, source) == "ok"


def test_stale_sse_events_cannot_update_the_next_session():
    source = WEB_ROOT / "static" / "js" / "app" / "progress.js"
    script = r"""
const fs = require('fs');
const vm = require('vm');
const source = fs.readFileSync(process.argv[1], 'utf8');
class Element {
  constructor() {
    this.children = [];
    this.dataset = {};
    this.style = {};
    this.className = '';
    this.textContent = '';
    this.innerHTML = '';
    this.scrollTop = 0;
    this.scrollHeight = 0;
    this.classList = {
      values: new Set(),
      add: (...items) => items.forEach(item => this.classList.values.add(item)),
      remove: (...items) => items.forEach(item => this.classList.values.delete(item))
    };
  }
  append(...items) { this.children.push(...items); }
  appendChild(item) { this.children.push(item); return item; }
  addEventListener() {}
}
class FakeEventSource {
  constructor(url) {
    this.url = url;
    FakeEventSource.instances.push(this);
  }
  close() { this.closed = true; }
}
FakeEventSource.instances = [];
const chat = new Element();
let agentStatusCalls = 0;
const context = vm.createContext({
  sessionId: 'old-session',
  activeProgressTurnId: null,
  progressEventSource: null,
  chatContainer: chat,
  sendButton: {addEventListener: () => {}},
  userInput: {addEventListener: () => {}},
  document: {
    createElement: () => new Element(),
    getElementById: () => null,
    querySelectorAll: () => []
  },
  EventSource: FakeEventSource,
  handleAgentStatus: () => { agentStatusCalls += 1; },
  renderMarkdownSafe: value => String(value),
  I18N: {currentLang: 'zh'},
  console: {log: () => {}, error: () => {}, warn: () => {}},
  setTimeout,
  clearTimeout,
  URL,
  URLSearchParams,
  encodeURIComponent
});
vm.runInContext(source, context);
vm.runInContext("connectProgressStream('turn-old')", context);
const staleSource = FakeEventSource.instances[0];
context.sessionId = 'new-session';
staleSource.onmessage({
  data: JSON.stringify({
    stage: 'thinking',
    message: 'old update',
    thinking_type: 'info'
  })
});
staleSource.onmessage({
  data: JSON.stringify({
    stage: 'agent_status',
    from_agent: 'old',
    to_agent: 'old'
  })
});
if (chat.children.length !== 0 || agentStatusCalls !== 0) {
  throw new Error('stale SSE event updated the next session');
}
process.stdout.write('ok');
"""
    assert _run_node(script, source) == "ok"


def test_generic_optimization_completion_does_not_refresh_before_commit_event():
    progress = (WEB_ROOT / "static" / "js" / "app" / "progress.js").read_text(encoding="utf-8")
    generic_start = progress.index("} else if (data.stage === 'optimization_complete') {")
    generic_end = progress.index("\n                    }", generic_start)
    generic_block = progress[generic_start:generic_end]

    assert "loadCurrentSession" not in generic_block
    assert "onOptimizationComplete" not in generic_block
    assert "data.stage === 'optimization_batch_selected'" in progress
    assert "loadCurrentSession({force: true})" in progress


def test_cfd_elapsed_clock_uses_timestamps_and_pending_iteration_text():
    source = WEB_ROOT / "static" / "js" / "cfd_monitor.js"
    script = r"""
const fs = require('fs');
const vm = require('vm');
const source = fs.readFileSync(process.argv[1], 'utf8');
const config = {
  current_dir_url: '/api/current_dir',
  change_dir_url: '/api/change_dir',
  snapshot_url: '/api/snapshot',
  refresh_interval_ms: 2000,
  registry_mode: true
};
const context = vm.createContext({
  document: {
    getElementById: id => id === 'cfd-monitor-config'
      ? {dataset: {config: JSON.stringify(config)}}
      : null,
    addEventListener: () => {}
  },
  window: {
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
    addEventListener: () => {},
    requestAnimationFrame: callback => callback()
  },
  AbortController,
  Date,
  URL,
  JSON,
  console: {log: () => {}, error: () => {}, warn: () => {}}
});
vm.runInContext(source, context);
const elapsed = vm.runInContext('elapsedSecondsFromTimestamps', context);
const iteration = vm.runInContext('iterationDisplay', context);
const running = elapsed({started_at: 110, finished_at: null, elapsed_seconds: 0}, 3771.9);
const finished = elapsed({started_at: 110, finished_at: 4000}, 5000);
if (Math.abs(running - 3661.9) > 1e-9) throw new Error('running elapsed time is stale');
if (Math.abs(finished - 3890) > 1e-9) throw new Error('finished elapsed time changed');
if (iteration({current_iteration: 149, pending_iteration: 150}) !== '当前 150 · 曲线完整到 149') {
  throw new Error('pending/current iteration text is incorrect');
}
if (iteration({current_iteration: 150, pending_iteration: null}) !== 150) {
  throw new Error('terminal iteration text is incorrect');
}
process.stdout.write('ok');
"""
    assert _run_node(script, source) == "ok"


def test_monitor_projection_contract_has_replay_fields():
    expected = {
        "activate_url": "string",
        "replay_available": "boolean",
    }
    matrix = json.loads(
        (PROJECT_ROOT / "tests" / "golden" / "web_api_matrix.json").read_text(encoding="utf-8")
    )
    activation = next(case for case in matrix["cases"] if case["id"] == "monitor_activate_success")
    assert activation["fields"]["activate_url"] == expected["activate_url"]
    assert activation["fields"]["replayed"] == "boolean"


def test_cfd_performance_charts_reuse_attached_nodes_and_reset_only_on_structure_change():
    source = WEB_ROOT / "static" / "js" / "cfd_monitor.js"
    script = r"""
const fs = require('fs');
const vm = require('vm');
const source = fs.readFileSync(process.argv[1], 'utf8');

class Element {
  constructor(tag) {
    this.tagName = tag;
    this.children = [];
    this.parentNode = null;
    this.dataset = {};
    this.className = '';
    this.textContent = '';
    this.scrollTop = 0;
    this._connected = false;
    this.classList = {
      contains: item => this.className.split(/\s+/).filter(Boolean).includes(item),
      add: (...items) => {
        const values = new Set(this.className.split(/\s+/).filter(Boolean));
        items.forEach(item => values.add(item));
        this.className = Array.from(values).join(' ');
      },
      remove: (...items) => {
        const removed = new Set(items);
        this.className = this.className
          .split(/\s+/)
          .filter(item => item && !removed.has(item))
          .join(' ');
      }
    };
  }
  get isConnected() {
    return this._connected || Boolean(this.parentNode && this.parentNode.isConnected);
  }
  append(...items) {
    items.forEach(item => this.appendChild(item));
  }
  appendChild(item) {
    item.parentNode = this;
    this.children.push(item);
    return item;
  }
  replaceChildren(...items) {
    this.children.forEach(item => { item.parentNode = null; });
    this.children = [];
    this.append(...items);
  }
  setAttribute(name, value) {
    this[name] = String(value);
  }
  querySelectorAll(selector) {
    if (selector !== '.js-plotly-plot') return [];
    const matches = [];
    const visit = node => {
      node.children.forEach(child => {
        if (child.classList.contains('js-plotly-plot')) matches.push(child);
        visit(child);
      });
    };
    visit(this);
    return matches;
  }
}

const ids = [
  'equationControls', 'equationControlsLabel', 'iterLabel', 'varCountLabel',
  'worstLabel', 'verdictLabel', 'iterValue', 'elapsedValue', 'varCount',
  'worstValue', 'verdictValue', 'updateTime', 'plot'
];
const elements = Object.fromEntries(ids.map(id => [id, new Element('div')]));
Object.values(elements).forEach(item => { item._connected = true; });
const config = {
  current_dir_url: '/api/current_dir',
  change_dir_url: '/api/change_dir',
  snapshot_url: '/api/snapshot',
  refresh_interval_ms: 2000,
  registry_mode: true
};
const configElement = {dataset: {config: JSON.stringify(config)}};
const reactCalls = [];
const purgeCalls = [];
const context = vm.createContext({
  document: {
    createElement: tag => new Element(tag),
    getElementById: id => id === 'cfd-monitor-config' ? configElement : elements[id],
    addEventListener: () => {}
  },
  window: {
    setTimeout,
    clearTimeout,
    setInterval,
    clearInterval,
    addEventListener: () => {},
    requestAnimationFrame: callback => callback()
  },
  Plotly: {
    react: (chart, traces, layout) => {
      if (!chart.isConnected) throw new Error('Plotly rendered a detached chart');
      chart.classList.add('js-plotly-plot');
      reactCalls.push({chart, traces, layout});
    },
    purge: chart => {
      purgeCalls.push(chart);
      chart.classList.remove('js-plotly-plot');
    },
    Plots: {resize: () => {}}
  },
  AbortController,
  Date,
  URL,
  JSON,
  console: {log: () => {}, error: () => {}, warn: () => {}}
});
vm.runInContext(source, context);

const selected = values => ({
  started_at: 100,
  finished_at: null,
  elapsed_seconds: 0,
  performance: {
    status: 'ready',
    updated_at: 200,
    row_count: values.length,
    sampled_count: values.length,
    x: {name: 'Iteration', unit: '', values: values.map((_, index) => index + 1)},
    series: [
      {
        name: 'USER POINT,Mass_in',
        header: 'USER POINT,Mass_in [kg s^-1]',
        unit: 'kg s^-1',
        values,
        latest: values.at(-1)
      },
      {
        name: 'USER POINT,Mass_out',
        header: 'USER POINT,Mass_out [kg s^-1]',
        unit: 'kg s^-1',
        values: values.map(value => -value),
        latest: -values.at(-1)
      }
    ],
    artifacts: {}
  }
});

vm.runInContext("currentCase = 'case-a'", context);
context.firstPayload = selected([14.0]);
vm.runInContext('renderPerformance(firstPayload)', context);
if (reactCalls.length !== 1) throw new Error('first performance chart was not rendered');
if (
  reactCalls[0].traces.length !== 2 ||
  reactCalls[0].traces.map(trace => trace.name).join('/') !== 'Mass_in/Mass_out'
) {
  throw new Error('Mass_in and Mass_out were not combined in one chart');
}
if (!reactCalls[0].layout.showlegend) {
  throw new Error('combined mass-flow chart did not show its legend');
}
const firstChart = reactCalls[0].chart;
const firstRevision = reactCalls[0].layout.uirevision;

context.secondPayload = selected([14.0, 14.5]);
vm.runInContext('renderPerformance(secondPayload)', context);
if (reactCalls.length !== 2 || reactCalls[1].chart !== firstChart) {
  throw new Error('same-series refresh replaced the chart node');
}
if (purgeCalls.length !== 0) throw new Error('same-series refresh purged the chart');
if (reactCalls[1].layout.uirevision !== firstRevision) {
  throw new Error('same-series refresh changed uirevision');
}
if (
  reactCalls[1].traces[0].y.length !== 2 ||
  reactCalls[1].traces[1].y.length !== 2
) {
  throw new Error('reused chart did not receive the latest data');
}

vm.runInContext("currentCase = 'case-b'", context);
vm.runInContext('renderPerformance(secondPayload)', context);
if (reactCalls.length !== 3 || reactCalls[2].chart === firstChart) {
  throw new Error('case change reused the previous case chart');
}
if (purgeCalls.length !== 1 || purgeCalls[0] !== firstChart) {
  throw new Error('case change did not purge exactly the previous chart');
}
if (reactCalls[2].layout.uirevision === firstRevision) {
  throw new Error('case change retained the previous uirevision');
}

vm.runInContext(
  "selectedPerformanceSeries.delete('USER POINT,Mass_in [kg s^-1]');" +
  "selectedPerformanceSeries.delete('USER POINT,Mass_out [kg s^-1]')",
  context
);
vm.runInContext('renderPerformance(secondPayload)', context);
if (purgeCalls.length !== 2 || reactCalls.length !== 3) {
  throw new Error('hiding a series did not remove exactly its chart');
}
vm.runInContext('renderPerformance(secondPayload)', context);
if (purgeCalls.length !== 2) {
  throw new Error('unchanged empty selection rebuilt the performance grid');
}
const samplingText = vm.runInContext(
  "performanceStatusText({status: 'sampling', error: 'old transient error'})",
  context
);
if (samplingText.includes('old transient error')) {
  throw new Error('sampling status displayed an error from the previous attempt');
}
const waitingText = vm.runInContext(
  "performanceStatusText({status: 'waiting', error: 'source not ready'})",
  context
);
if (!waitingText.includes('source not ready')) {
  throw new Error('waiting status hid the current source-readiness detail');
}
process.stdout.write('ok');
"""
    assert _run_node(script, source) == "ok"
