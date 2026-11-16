"""执行真实 progress.js，注入 EventSource、网络和时钟替身。"""

from pathlib import Path
import subprocess

import pytest


@pytest.mark.parametrize("terminal_status", ["succeeded", "stopped"])
def test_reconnect_deduplicates_resyncs_and_never_reposts_accepted_chat(node_executable, terminal_status):
    script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert/strict');
const timers = new Map();
let timerId = 0;
function setTimer(fn, delay) { timers.set(++timerId, {fn, delay}); return timerId; }
function nextTimer(expected) {
  const [id, timer] = timers.entries().next().value;
  timers.delete(id);
  if (expected !== undefined) assert.equal(timer.delay, expected);
  timer.fn();
}
class Element {
  constructor() {
    this.children = []; this.dataset = {}; this.style = {}; this.value = ''; this.disabled = false;
    this.classList = {add() {}, remove() {}, contains() { return false; }};
  }
  appendChild(item) { this.children.push(item); return item; }
  append(...items) { this.children.push(...items); }
  replaceChildren(...items) { this.children = items; }
  querySelector() { return null; }
  querySelectorAll() { return []; }
  addEventListener() {}
  removeAttribute() {}
}
class Source {
  static instances = [];
  constructor(url) { this.url = url; Source.instances.push(this); }
  close() { this.closed = true; }
  frame(data) { this.onmessage({data: JSON.stringify(data)}); }
}
const tokens = [];
const requests = [];
let historyRestores = 0;
let snapshotStatus = 'succeeded';
let hidden = 0;
const terminalStates = [];
const input = new Element();
const context = vm.createContext({
  sessionId: 's', activeProgressTurnId: null, progressEventSource: null,
  isConfigured: true, isProcessing: false, workspaceSelectionPinned: false,
  streamOutputCompleted: false, activeComponentId: 'compressor', planningMode: 'deep', fullAccessMode: false,
  userInput: input, sendButton: new Element(), statusText: new Element(), statusIndicator: new Element(),
  chatContainer: new Element(),
  document: {getElementById() { return null; }, querySelectorAll() { return []; }, createElement() { return new Element(); }},
  EventSource: Source, console: {log() {}, error() {}, warn() {}},
  setTimeout: setTimer, clearTimeout: id => timers.delete(id),
  window: {setTimeout: setTimer, clearTimeout: id => timers.delete(id)},
  encodeURIComponent, URL, URLSearchParams, I18N: {currentLang: 'zh'},
  renderMarkdownSafe: value => String(value), startLLMStream() {}, appendLLMToken: value => tokens.push(value), endLLMStream() {},
  createProgressTurnId: () => 'posted-turn', resetAgentStatus() {}, addSessionDivider() {},
  restoreConversationMessages() { historyRestores++; }, restoreSimulationRuns() {},
  finalizeAgentWorkflowStatus: status => terminalStates.push(status),
  fetch: async (url, options) => {
    requests.push({url, method: options?.method || 'GET'});
    if (options?.method === 'POST') throw new TypeError('Failed to fetch');
    assert.ok(url.includes('/snapshot?turn_id='));
    return {ok: true, status: 200, json: async () => ({cursor: 7, turn_status: snapshotStatus, conversation_history: [], component_workspaces: {}, simulation_runs: []})};
  }
});
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), context);
context.hideProgress = () => hidden++;
context.showAgentUpdateMessage = () => {};
const settle = () => new Promise(resolve => setImmediate(resolve));
(async () => {
  vm.runInContext("connectProgressStream('t')", context);
  const first = Source.instances.at(-1);
  first.frame({stage: 'llm_stream_start', sequence: 1});
  first.frame({stage: 'llm_stream', sequence: 2, token: 'A'});
  first.frame({stage: 'llm_stream', sequence: 2, token: 'A'});
  assert.deepEqual(tokens, ['A']);
  first.onerror({});
  assert.equal(hidden, 0);
  nextTimer(1000);
  const second = Source.instances.at(-1);
  assert.ok(second.url.endsWith('after=2'));
  second.onerror({});
  nextTimer(2000);
  const third = Source.instances.at(-1);
  third.frame({stage: 'llm_stream', sequence: 3, token: 'B'});
  first.frame({stage: 'llm_stream', sequence: 3, token: 'stale'});
  assert.deepEqual(tokens, ['A', 'B']);
  third.frame({stage: 'llm_stream', sequence: 5, token: 'gap'});
  nextTimer(1000);
  await settle();
  assert.equal(historyRestores, 1);
  assert.equal(context.activeProgressTurnId, null);
  assert.equal(timers.size, 0);
  assert.deepEqual(tokens, ['A', 'B']);

  input.value = 'run once';
  snapshotStatus = 'running';
  await vm.runInContext('sendMessage()', context);
  assert.equal(context.isProcessing, true);
  nextTimer(1000);
  await settle();
  assert.equal(requests.filter(item => item.method === 'POST').length, 1);
  const resumed = Source.instances.at(-1);
  assert.ok(resumed.url.endsWith('after=7'));
  snapshotStatus = process.argv[2];
  resumed.frame({type: 'complete', stage: 'all_complete', sequence: 8});
  nextTimer(1000);
  await settle();
  assert.equal(context.isProcessing, false);
  assert.equal(context.sendButton.disabled, false);
  assert.equal(context.activeProgressTurnId, null);
  assert.equal(timers.size, 0);
  assert.equal(terminalStates.at(-1), snapshotStatus === 'stopped' ? 'stopped' : 'completed');
  assert.equal(requests.filter(item => item.method === 'POST').length, 1);

  vm.runInContext("connectProgressStream('old')", context);
  Source.instances.at(-1).onerror({});
  const pending = [...timers.values()][0].fn;
  context.sessionId = 'new-session';
  vm.runInContext("connectProgressStream('new')", context);
  const count = Source.instances.length;
  pending();
  assert.equal(Source.instances.length, count);
  assert.equal(timers.size, 0);
  console.log('__ENGINE_AGENT_JS_TEST_DONE__');
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
    root = Path(__file__).resolve().parents[2]
    result = subprocess.run(
        [
            node_executable,
            "-e",
            script,
            str(root / "src/engine_agent/web/static/js/app/progress.js"),
            terminal_status,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
    assert "__ENGINE_AGENT_JS_TEST_DONE__" in result.stdout.splitlines(), "JavaScript 断言未全部完成"
