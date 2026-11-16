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


@pytest.mark.parametrize("first_snapshot_status", ["succeeded", "running"])
def test_interrupted_submission_recovers_background_task_lifecycle(
    node_executable, first_snapshot_status
):
    """首次任务从无轮询恢复，继续显示运行、确认和结果，且不重发主请求。"""
    script = r"""
const fs=require('fs'),path=require('path'),vm=require('vm'),assert=require('assert/strict');
class Element {
  constructor(){this.children=[];this.dataset={};this.style={};this.listeners={};this.value='';
    this.disabled=false;this.classList={add(){},remove(){},contains(){return false;}};}
  append(...items){this.children.push(...items);}
  appendChild(item){this.append(item);return item;}
  replaceChildren(...items){this.children=items;}
  querySelector(){return null;}
  querySelectorAll(){return [];}
  setAttribute(){}
  removeAttribute(){}
  addEventListener(name,handler){this.listeners[name]=handler;}
}
class Source {
  static instances=[];
  constructor(url){this.url=url;Source.instances.push(this);}
  close(){this.closed=true;}
  frame(data){this.onmessage({data:JSON.stringify(data)});}
}
const nodes=new Map(['backgroundTasks','backgroundTaskList'].map(id=>[id,new Element()]));
const timers=new Map(),posts=[],notices=[];
let timerId=0,queries=0,inFlightQueries=0,maxInFlightQueries=0;
let tasks=[],snapshotStatus=process.argv[2],snapshotCode=200,savingMode=false;
let deferSnapshot=false,resolveSnapshot;
const setTimer=(fn,delay)=>{timers.set(++timerId,{fn,delay});return timerId;};
const settle=()=>new Promise(resolve=>setImmediate(resolve));
async function nextTimer(delay){
  assert.equal(timers.size,1);
  const [id,timer]=timers.entries().next().value;
  assert.equal(timer.delay,delay);timers.delete(id);timer.fn();await settle();
}
const snapshot=()=>({ok:snapshotCode===200,status:snapshotCode,json:async()=>({
  cursor:7,turn_status:snapshotStatus,conversation_history:[],component_workspaces:{},simulation_runs:[]})});
const context=vm.createContext({
  sessionId:'s',activeProgressTurnId:null,progressEventSource:null,isConfigured:true,isProcessing:false,
  activeComponentId:'performance',planningMode:'fast',fullAccessMode:false,
  workspaceSelectionPinned:false,streamOutputCompleted:false,
  userInput:new Element(),sendButton:new Element(),statusIndicator:new Element(),statusText:new Element(),
  chatContainer:new Element(),isFullAccessModeSaving:()=>savingMode,
  document:{getElementById:id=>nodes.get(id),createElement:()=>new Element(),querySelectorAll:()=>[]},
  window:{addEventListener(){},setTimeout:setTimer,clearTimeout:id=>timers.delete(id)},
  setTimeout:setTimer,clearTimeout:id=>timers.delete(id),EventSource:Source,
  console:{log(){},warn(){},error(){}},Date,encodeURIComponent,URL,URLSearchParams,
  I18N:{currentLang:'zh'},renderMarkdownSafe:value=>String(value),
  createProgressTurnId:()=> 'submitted-turn',restoreConversationMessages(){},restoreSimulationRuns(){},
  replaceLiveComponentWorkspaces:()=>[],fetchPersistedSimulationRuns:async()=>[],
  renderLiveComponentWorkspace(){},finalizeAgentWorkflowStatus(){},
  fetch:async(url,options)=>{
    if(options?.method==='POST'){
      posts.push({url,body:JSON.parse(options.body)});
      if(url==='/api/conversation')throw new TypeError('Failed to fetch');
      assert.equal(url,'/api/tasks/task_A/reply');
      tasks=[{...tasks[0],status:'running',updated_at:'v3'}];
      return {ok:true,json:async()=>({})};
    }
    if(url.startsWith('/api/tasks?')){
      queries++;inFlightQueries++;maxInFlightQueries=Math.max(maxInFlightQueries,inFlightQueries);
      return {ok:true,json:async()=>{inFlightQueries--;return {tasks,component_workspaces:{}};}};
    }
    assert.ok(url.includes('/snapshot?turn_id='));
    return deferSnapshot ? await new Promise(resolve=>resolveSnapshot=resolve) : snapshot();
  }
});
for(const name of ['progress.js','background_tasks.js']){
  vm.runInContext(fs.readFileSync(path.join(process.argv[1],name),'utf8'),context);
}
context.hideProgress=()=>{};context.showAgentUpdateMessage=()=>{};
context.addMessage=(_role,message)=>notices.push(message);
(async()=>{
  await context.pollBackgroundTasks();
  assert.equal(queries,1);assert.equal(timers.size,0);assert.equal(nodes.get('backgroundTasks').hidden,true);
  tasks=[{task_id:'task_A',turn_id:'background-turn',goal:'工程任务',status:'running',updated_at:'v1'}];
  context.userInput.value='生成方案';
  await context.sendMessage();
  assert.equal(context.isProcessing,true);
  // 模式保存与恢复不能互相解禁发送按钮。
  savingMode=true;
  await nextTimer(1000);
  if(snapshotStatus==='running'){
    assert.equal(queries,1);
    snapshotStatus='succeeded';
    Source.instances.at(-1).frame({type:'complete',stage:'all_complete',sequence:8});
    await nextTimer(1000);
  }
  assert.equal(context.isProcessing,false);assert.equal(context.sendButton.disabled,true);
  assert.equal(queries,2,'终态快照必须恢复后台任务查询');
  const list=nodes.get('backgroundTaskList');
  assert.equal(list.children.length,1);assert.equal(nodes.get('backgroundTasks').hidden,false);
  const card=list.children[0],input=card.children[2].children[0],reply=card.children[2].children[1];
  assert.ok(card.children[0].textContent.startsWith('执行中'));
  assert.equal(input.hidden,true);
  // 同时触发刷新只沿用现有轮询调度，不会积累多个计时器或并行查询。
  await Promise.all([context.pollBackgroundTasks(),context.pollBackgroundTasks()]);
  await nextTimer(0);
  assert.equal(maxInFlightQueries,1);assert.equal(timers.size,1);
  tasks=[{...tasks[0],status:'waiting',updated_at:'v2',message:'是否启动求解？'}];
  await nextTimer(2000);
  assert.equal(input.hidden,false);assert.equal(reply.hidden,false);assert.equal(card.open,true);
  assert.ok(card.children[3].innerHTML.includes('是否启动求解？'));assert.equal(timers.size,0);
  input.value='确认';await reply.listeners.click();
  assert.deepEqual(posts.at(-1).body,{session_id:'s',message:'确认'});
  tasks=[{...tasks[0],status:'completed',updated_at:'v4',message:'方案已经完成'}];
  await nextTimer(2000);
  assert.ok(card.children[0].textContent.startsWith('已完成'));
  assert.ok(card.children[3].innerHTML.includes('方案已经完成'));
  assert.ok(notices.some(message=>message.includes('方案已经完成')));
  assert.equal(timers.size,0);
  assert.equal(posts.filter(item=>item.url==='/api/conversation').length,1);
  const recoveredQueries=queries;
  // 旧会话中途返回的快照不能开始新会话的后台刷新。
  context.connectProgressStream('old-turn');
  deferSnapshot=true;
  const recovering=context.recoverProgressSnapshot(vm.runInContext('progressRecovery',context));
  context.sessionId='new';context.closeProgressStream();
  resolveSnapshot(snapshot());await recovering;
  assert.equal(queries,recoveredQueries);
  // 未确认受理的404仍不尝试刷新或重发任务。
  deferSnapshot=false;snapshotCode=404;
  context.connectProgressStream('missing-turn');
  vm.runInContext('progressRecovery.requestInterrupted=true',context);
  context.isProcessing=true;
  await context.recoverProgressSnapshot(vm.runInContext('progressRecovery',context));
  assert.equal(queries,recoveredQueries);assert.equal(context.isProcessing,false);
  assert.equal(context.sendButton.disabled,true);assert.equal(timers.size,0);
  assert.equal(posts.filter(item=>item.url==='/api/conversation').length,1);
  console.log('__ENGINE_AGENT_JS_TEST_DONE__');
})().catch(error=>{console.error(error);process.exitCode=1});
"""
    source = Path(__file__).resolve().parents[2] / "src/engine_agent/web/static/js/app"
    result = subprocess.run(
        [node_executable, "-e", script, str(source), first_snapshot_status],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "__ENGINE_AGENT_JS_TEST_DONE__" in result.stdout.splitlines(), "JavaScript 断言未全部完成"
