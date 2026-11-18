"""执行真实任务面板脚本，验证后台刷新不占用或重置主对话。"""

from pathlib import Path
import subprocess

import pytest


def test_task_progress_preserves_chat_drafts_and_routes_task_reply(node_executable):
    source = (
        Path(__file__).resolve().parents[2]
        / "src/engine_agent/web/static/js/app/background_tasks.js"
    )
    script = r"""
const fs = require('fs'), vm = require('vm'), assert = require('assert/strict');
class Element {
    constructor() { this.children = []; this.dataset = {}; this.listeners = {}; this.value = ''; this.style = {}; }
    append(...children) { this.children.push(...children); }
    appendChild(child) { this.append(child); }
    replaceChildren(...children) { this.children = children; }
    setAttribute() {}
    addEventListener(name, handler) { this.listeners[name] = handler; }
}
const nodes = new Map(['backgroundTasks', 'backgroundTaskList', 'currentTaskDisplay', 'taskQueueDisplay'].map(id => [id, new Element()]));
const posts = [], messages = [];
const chatImages = [], galleryItems = [];
const agentUpdates = [], terminalStates = [];
let solutionLoads = 0, solutionRenders = 0;
let renders = 0;
const timers = new Map(); let timerId = 0, runQueries = 0;
const longGoal = '总体方案与部件边界提取\n' + '压气机优化及建模；'.repeat(30);
let tasks = [{task_id: 'task_A', turn_id: 'turn_A', goal: longGoal, status: 'running', updated_at: '2026-01-01', event: {message: '迭代1'}}];
let componentWorkspaces = {};
let resolveFetch;
let defer = false;
const context = vm.createContext({
    sessionId: 'main', isProcessing: false, activeComponentId: 'compressor',
    COMPONENT_CONFIG: {compressor:{},turbine:{},performance:{},combustion:{}},
    liveComponentWorkspaceCache: new Map(),
    completedAgents: new Set(), addedTimelineKeys: new Set(),
    handleNativeAgentStatus: (event, options) => agentUpdates.push({event, ...options}),
    finalizeAgentWorkflowStatus: status => terminalStates.push(status),
    SolutionPreview: {solutions: [],
        async loadCurrentSession() {solutionLoads++;this.solutions=[{schemes:[1,2]}];return true;},
        render() {solutionRenders++;}},
    sendButton: {disabled: false}, userInput: {value: '我的主对话草稿'},
    progressEventSource: {id: 'main-stream'}, activeProgressTurnId: 'main-turn',
    document: {getElementById: id => nodes.get(id), createElement: () => new Element(), querySelectorAll: () => []},
    window: {addEventListener() {},
        setTimeout(fn, delay) { timers.set(++timerId, {fn, delay}); return timerId; },
        clearTimeout(id) { timers.delete(id); }}, console, Date,
    fetchPersistedSimulationRuns: async () => { runQueries++; return []; },
    restoreSimulationRuns() {},
    renderMarkdownSafe: text => text,
    rememberLiveComponentWorkspace() {},
    rememberLiveComponentGalleryItem: (component, item) => galleryItems.push({component, ...item}),
    renderLiveComponentWorkspace: () => renders++,
    artifactUrlFromPayload: value => value.image_path || value.json_path || null,
    addImage: (id, label) => chatImages.push({id, label}),
    addMessage: (role, text) => messages.push(text),
    fetch: async (url, options) => {
        if (options) {
            posts.push({url, body: JSON.parse(options.body)});
            tasks = [{...tasks[0], status: 'queued', updated_at: '2026-01-03'}];
            return {ok: true, json: async () => ({})};
        }
        if (defer) return await new Promise(resolve => resolveFetch = resolve);
        return {ok: true, json: async () => ({tasks, component_workspaces:componentWorkspaces})};
    }
});
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), context);
const core = fs.readFileSync(require('path').join(require('path').dirname(process.argv[1]), 'core.js'), 'utf8');
vm.runInContext(core.slice(core.indexOf('function replaceLiveComponentWorkspaces('), core.indexOf('function rememberLiveComponentGalleryItem(')), context);
const collaboration = fs.readFileSync(require('path').join(require('path').dirname(process.argv[1]), 'collaboration.js'), 'utf8');
vm.runInContext(collaboration.slice(collaboration.indexOf('function resetAgentStatus('), collaboration.indexOf('function finalizeAgentWorkflowStatus(')), context);
(async () => {
    await context.pollBackgroundTasks();
    assert.equal(timers.size, 1);
    const list = nodes.get('backgroundTaskList');
    assert.equal(list.children.length, 1);
    const card = list.children[0];
    const [input, reply] = card.children[2].children;
    assert.equal(card.children[0].textContent.split(' · ')[1].length, 80);
    assert.ok(card.children[0].textContent.endsWith('…'));
    assert.equal(card.children[4].textContent, longGoal);
    assert.equal(context.hasActiveBackgroundTasks(), true);
    card.open = true;
    input.value = '任务草稿';
    tasks = [{...tasks[0], event: {message: '迭代2'}}];
    await context.pollBackgroundTasks();
    assert.equal(input.value, '任务草稿');
    assert.equal(card.open, true);
    assert.equal(context.userInput.value, '我的主对话草稿');
    assert.equal(context.sendButton.disabled, false);
    assert.equal(context.progressEventSource.id, 'main-stream');
    assert.equal(context.activeProgressTurnId, 'main-turn');
    // 设计工具已返回、模型仍等待：刷新既有方案预览，不能误报整个任务完成。
    tasks = [{...tasks[0], updated_at:'2026-01-01T00:00:01',
        agent_event:{sequence:17,phase:'tool_end',active_agent:'compressor.design'},
        result:{component_workspaces:{compressor:{component_state:{designs:[{rank:1},{rank:2}]}}}}}];
    componentWorkspaces = tasks[0].result.component_workspaces;
    await context.pollBackgroundTasks();
    assert.ok(card.children[0].textContent.includes('工具已返回，等待智能体继续处理'));
    assert.equal(context.hasActiveBackgroundTasks(), true);
    assert.equal(solutionLoads, 1);
    assert.equal(solutionRenders, 1);
    assert.equal(terminalStates.length, 0);
    // 普通聊天清空展示后，同一事件必须补绘，但不重复追加时间线。
    context.isProcessing = true;
    context.resetAgentStatus();
    await context.pollBackgroundTasks();
    assert.equal(agentUpdates.length, 1);
    context.isProcessing = false;
    await context.pollBackgroundTasks();
    assert.equal(agentUpdates.length, 2);
    assert.equal(agentUpdates[1].recordTimeline, false);
    assert.equal(solutionLoads, 1);
    tasks = [{...tasks[0], status: 'waiting', message: '是否启动求解？', updated_at: '2026-01-02', messages: [{role: 'assistant', content: '是否启动求解？'}]}];
    context.isProcessing = true;
    await context.pollBackgroundTasks();
    assert.equal(messages.length, 0); // 前台回复期间不插入任务通知。
    assert.equal(input.hidden, false);
    context.isProcessing = false;
    await context.pollBackgroundTasks();
    assert.equal(messages.length, 1);
    assert.equal(context.hasActiveBackgroundTasks(), true);
    input.value = '确认';
    await reply.listeners.click();
    assert.equal(posts[0].url, '/api/tasks/task_A/reply');
    assert.deepEqual(posts[0].body, {session_id: 'main', message: '确认'});
    assert.equal(input.value, '');
    assert.equal(context.userInput.value, '我的主对话草稿');
    context.isProcessing = true;
    tasks = [{...tasks[0], status: 'completed', updated_at: '2026-01-04', result: {
        component_workspaces: {compressor: {component_state: {design_task_id: 'new_design'}}},
        _visualization_all_schemes: [
            {component_id: 'turbine', image_path: '/api/artifacts/a_1111111111111111', display_target: 'chat_only', label: '叶高云图'},
            {component_id: 'compressor', image_path: '/api/artifacts/a_2222222222222222', display_target: 'gallery', label: '几何'}
        ]
    }}];
    componentWorkspaces = tasks[0].result.component_workspaces;
    const before = renders;
    await context.pollBackgroundTasks();
    assert.equal(renders, before);
    assert.equal(context.hasActiveBackgroundTasks(), false);
    assert.equal(chatImages.length, 0);
    assert.equal(galleryItems.length, 1);
    assert.equal(galleryItems[0].component, 'compressor');
    context.isProcessing = false;
    const finalRunQueries = runQueries;
    await context.pollBackgroundTasks();
    assert.equal(renders, before + 1);
    assert.equal(terminalStates.at(-1), 'completed');
    assert.equal(timers.size, 0);
    assert.equal(runQueries, finalRunQueries);
    assert.deepEqual(chatImages, [{id: 'a_1111111111111111', label: '叶高云图'}]);
    await context.pollBackgroundTasks();
    assert.equal(chatImages.length, 1);
    assert.equal(renders, before + 1);
    // A先等待，B较早完成，A最后恢复完成；任务排序不决定当前方案。
    context.activeComponentId = 'performance';
    const workspace = marker => ({component_state:{marker}});
    tasks = [
        {task_id:'B',status:'completed',updated_at:'v2',result:{component_workspaces:{performance:workspace('B-old')}}},
        {task_id:'A',status:'completed',updated_at:'v3',result:{component_workspaces:{performance:workspace('A-new')}}}
    ];
    componentWorkspaces = {performance:workspace('A-new')};
    const gallery = [{path:'/api/artifacts/a_3333333333333333'}];
    context.liveComponentWorkspaceCache.set('performance',{component_state:{marker:'stale'},design_params:[1],gallery_items:gallery});
    await context.pollBackgroundTasks();
    assert.equal(context.liveComponentWorkspaceCache.get('performance').component_state.marker,'A-new');
    assert.equal(context.liveComponentWorkspaceCache.get('performance').design_params,null);
    assert.equal(context.liveComponentWorkspaceCache.get('performance').gallery_items,gallery);
    // A恢复/取消但没有新工程事实：权威工作区仍是B，不能重放A的旧结果。
    tasks[1] = {...tasks[1],status:'stopped',updated_at:'v4'};
    componentWorkspaces = {performance:workspace('B-current')};
    await context.pollBackgroundTasks();
    assert.equal(context.liveComponentWorkspaceCache.get('performance').component_state.marker,'B-current');
    defer = true;
    const pending = context.pollBackgroundTasks();
    context.sessionId = 'different';
    resolveFetch({ok: true, json: async () => ({tasks: [{...tasks[0], goal: '旧会话结果'}], component_workspaces: {compressor:{component_state:{design_task_id:'stale'}}}})});
    await pending;
    assert.ok(!card.children[0].textContent.includes('旧会话结果'));
    assert.equal(context.liveComponentWorkspaceCache.get('performance').component_state.marker,'B-current');
    assert.equal(timers.size, 1);
    assert.equal([...timers.values()][0].delay, 0);
    defer = false; tasks = [];
    await context.pollBackgroundTasks();
    assert.equal(list.children.length, 0);
    assert.equal(nodes.get('backgroundTasks').hidden, true);
    console.log('__ENGINE_AGENT_JS_TEST_DONE__');
})().catch(error => { console.error(error); process.exitCode = 1; });
"""
    completed = subprocess.run(
        [node_executable, "-e", script, str(source)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "__ENGINE_AGENT_JS_TEST_DONE__" in completed.stdout.splitlines(), "JavaScript 断言未全部完成"


def test_pending_poll_cannot_pass_frontend_assertions(monkeypatch, node_executable):
    run = subprocess.run

    def pending_poll(command, **kwargs):
        command = list(command)
        marker = "vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), context);"
        assert command[2].count(marker) == 1
        command[2] = command[2].replace(
            marker,
            marker + "\ncontext.pollBackgroundTasks = () => new Promise(() => {});",
        )
        completed = run(command, **kwargs)
        assert completed.returncode == 0
        assert completed.stdout == ""
        return completed

    monkeypatch.setattr(subprocess, "run", pending_poll)
    with pytest.raises(AssertionError, match="JavaScript 断言未全部完成"):
        test_task_progress_preserves_chat_drafts_and_routes_task_reply(node_executable)


def test_final_artifact_refresh_retries_and_recovers_on_focus(node_executable):
    source = Path(__file__).parents[2] / "src/engine_agent/web/static/js/app/background_tasks.js"
    script = r"""
const fs = require('fs'), vm = require('vm'), assert = require('assert/strict');
class Element {
    constructor() {this.children = []; this.dataset = {}; this.listeners = {};}
    append(...items) {this.children.push(...items);}
    appendChild(item) {this.append(item);}
    replaceChildren() {this.children = [];}
    setAttribute() {}
    addEventListener(name, fn) {this.listeners[name] = fn;}
}
const panel = new Element(), list = new Element(), timers = new Map(), listeners = {};
const requests = [];
let timerId = 0, queries = 0, restored = [], fail = true, tasks = [
    {task_id:'task_A',status:'completed',goal:'geometry',updated_at:'v1',messages:[]}
];
const context = vm.createContext({
    sessionId:'owner', isProcessing:false, Date, console,
    window:{addEventListener:(name,fn)=>listeners[name]=fn,
        setTimeout:(fn,delay)=>{timers.set(++timerId,{fn,delay});return timerId;},
        clearTimeout:id=>timers.delete(id)},
    document:{createElement:()=>new Element(),getElementById:id=>id==='backgroundTaskList'?list:panel},
    renderMarkdownSafe:x=>x, addMessage(){}, replaceLiveComponentWorkspaces(){return [];},
    renderLiveComponentWorkspace(){}, artifactUrlFromPayload(){return null;},
    fetch:async url=>{requests.push(url);return {ok:true,json:async()=>({tasks,component_workspaces:{}})};},
    fetchPersistedSimulationRuns:async()=>{queries++;if(fail)throw Error('temporary 503');return [{run_id:'current'}];},
    restoreSimulationRuns:runs=>restored.push(runs)
});
vm.runInContext(fs.readFileSync(process.argv[1],'utf8'),context);
async function fire(expectedDelay) {
    assert.equal(timers.size,1);
    const [id,item]=[...timers][0];timers.delete(id);
    assert.equal(item.delay,expectedDelay);await item.fn();
}
(async()=>{
    await context.pollBackgroundTasks();
    await fire(2000);await fire(4000);await fire(8000);
    assert.equal(queries,4);assert.equal(timers.size,0);assert.equal(restored.length,0);
    assert.equal(panel.children[0].hidden,false);
    fail=false;await listeners.focus();
    assert.equal(queries,5);assert.equal(restored.length,1);assert.equal(timers.size,0);
    assert.equal(panel.children[0].hidden,true);
    await context.pollBackgroundTasks();assert.equal(queries,5);

    // 活跃任务不受终态三次同步上限限制，产物故障时仍更新任务状态。
    tasks=[{...tasks[0],status:'running',updated_at:'v2',revision:2}];fail=true;
    await context.pollBackgroundTasks();
    for(let i=0;i<5;i++)await fire(2000);
    assert.equal(timers.size,1);
    tasks=[{...tasks[0],status:'completed',revision:3,message:'结果已更新'}];fail=false;
    await fire(2000);assert.equal(timers.size,0);
    assert.ok(list.children[0].children[0].textContent.includes('已完成'));
    assert.ok(list.children[0].children[3].innerHTML.includes('结果已更新'));

    // 空增量保留现有卡片，焦点刷新在增量请求飞行中仍读取完整快照。
    const completed=tasks;
    tasks=[];
    await context.pollBackgroundTasks({restart:false});
    assert.ok(requests.at(-1).includes('&since=v2'));
    assert.equal(panel.hidden,false);
    let resolveDelta;
    const fetchTasks=context.fetch;
    context.fetch=url=>{
        requests.push(url);
        return new Promise(resolve=>resolveDelta=resolve);
    };
    const delta=context.pollBackgroundTasks({restart:false});
    assert.ok(requests.at(-1).includes('&since=v2'));
    await listeners.focus();
    context.fetch=fetchTasks;
    tasks=completed;
    resolveDelta({ok:true,json:async()=>({tasks:[],component_workspaces:{}})});
    await delta;
    await fire(0);
    assert.ok(!requests.at(-1).includes('&since='));
    assert.equal(panel.hidden,false);

    // 切会话时旧的终态产物请求尚未完成，不能把旧列表应用到新会话。
    let resolveOld;
    tasks=[{...tasks[0],updated_at:'v4',revision:4}];
    context.fetchPersistedSimulationRuns=()=>new Promise(resolve=>resolveOld=resolve);
    const pending=context.pollBackgroundTasks();
    await new Promise(resolve=>setImmediate(resolve));
    assert.equal(typeof resolveOld,'function');
    context.sessionId='new-owner';await context.pollBackgroundTasks();
    resolveOld([{run_id:'stale'}]);await pending;
    assert.equal(restored.length,1);
    tasks=[];await fire(0);assert.equal(timers.size,0);
    console.log('artifact-refresh-verified');
})().catch(error=>{console.error(error);process.exitCode=1});
"""
    result = subprocess.run([node_executable, "-e", script, str(source)], capture_output=True, text=True, encoding="utf-8", timeout=10)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "artifact-refresh-verified" in result.stdout


def test_component_switch_preserves_background_progress_but_session_switch_clears_it(node_executable):
    scripts = Path(__file__).parents[2] / "src/engine_agent/web/static/js/app"
    script = r"""
const fs = require('fs'), path = require('path'), vm = require('vm'), assert = require('assert/strict');
class Element {
    constructor() {this.children=[];this.dataset={};this.style={};this.classList={remove(){}};}
    append(...items) {this.children.push(...items);}
    appendChild(item) {this.append(item);}
    replaceChildren() {this.children=[];}
    setAttribute() {}
    addEventListener() {}
}
const nodes = new Map(['backgroundTasks','backgroundTaskList','collaborationTimeline',
    'currentTaskDisplay','componentSelector'].map(id=>[id,new Element()]));
let task = {task_id:'task_A',status:'running',goal:'工程任务',updated_at:'v1',
    agent_event:{sequence:1,active_agent:'compressor.geometry'}};
let closedStreams=0, clearedMessages=0, resetViews=0;
const context = vm.createContext({
    sessionId:'owner',isProcessing:false,activeComponentId:'performance',workspaceSelectionPinned:false,
    COMPONENT_CONFIG:{performance:{},compressor:{},turbine:{},combustion:{}},
    activeProgressTurnId:'turn_main',liveComponentWorkspaceCache:new Map(),console,Date,
    sessionStorage:{setItem(){}},persistActiveSession(){},updateComponentWorkspace(){},
    renderLiveComponentWorkspace(){return true;},replaceLiveComponentWorkspaces(){return [];},
    closeProgressStream(){closedStreams++;},resetDisplayedMessages(){clearedMessages++;},
    resetVisualizationState(){resetViews++;},renderMarkdownSafe:x=>x,addMessage(){},
    tryRestoreSession:async(_sid,options)=>{assert.equal(options.preserveLiveProgress,true);return true;},
    handleNativeAgentStatus(){nodes.get('collaborationTimeline').innerHTML='正在生成几何';},
    finalizeAgentWorkflowStatus(){},
    resetCollaborationHistory(){nodes.get('collaborationTimeline').innerHTML='';nodes.get('currentTaskDisplay').style.display='none';},
    document:{getElementById:id=>nodes.get(id),createElement:()=>new Element()},
    window:{addEventListener(){},setTimeout(){return 1;},clearTimeout(){}},
    fetch:async()=>({ok:true,json:async()=>({tasks:[task],component_workspaces:{}})})
});
vm.runInContext(fs.readFileSync(path.join(process.argv[1],'background_tasks.js'),'utf8'),context);
const core=fs.readFileSync(path.join(process.argv[1],'core.js'),'utf8');
const start=core.indexOf('async function changeActiveComponent(');
const end=core.indexOf("document.addEventListener('DOMContentLoaded'",start);
assert.ok(start>=0 && end>start);
vm.runInContext(core.slice(start,end),context);
const sessions=fs.readFileSync(path.join(process.argv[1],'sessions.js'),'utf8');
const resetStart=sessions.indexOf('let sessionViewEpoch =');
const resetEnd=sessions.indexOf('async function persistedSessionExists(',resetStart);
assert.ok(resetStart>=0 && resetEnd>resetStart);
vm.runInContext(sessions.slice(resetStart,resetEnd),context);
(async()=>{
    // 同一事件序号不会再次补绘，必须在切部件时保留原进度。
    for (const [index,status] of ['running','waiting','queued','stopping','completed','partial'].entries()) {
        context.isProcessing=index%2===0;
        task={...task,status,updated_at:status};
        await context.pollBackgroundTasks();
        const before=nodes.get('collaborationTimeline').innerHTML;
        const next=index%2?'turbine':'compressor';
        await context.changeActiveComponent(next);
        await context.pollBackgroundTasks();
        assert.equal(nodes.get('collaborationTimeline').innerHTML,before);
        assert.equal(nodes.get('currentTaskDisplay').style.display,undefined);
        if (context.isProcessing || context.hasActiveBackgroundTasks()) {
            assert.equal(context.syncRoutedComponent('combustion'),false);
        }
        assert.equal(context.activeComponentId,next);
        assert.equal(context.sessionId,'owner');
        assert.equal(context.activeProgressTurnId,'turn_main');
        assert.equal(closedStreams,0);
        assert.equal(clearedMessages,0);
        assert.equal(resetViews,index+1);
    }
    context.sessionId='another';
    assert.equal(context.hasActiveBackgroundTasks(),false);
    context.resetSessionBoundView();
    assert.equal(nodes.get('collaborationTimeline').innerHTML,'');
    assert.equal(nodes.get('currentTaskDisplay').style.display,'none');
    assert.equal(context.activeProgressTurnId,null);
    assert.equal(closedStreams,1);
    assert.equal(clearedMessages,1);
    assert.equal(resetViews,7);
    console.log('component-switch-verified');
})().catch(error=>{console.error(error);process.exitCode=1});
"""
    result = subprocess.run(
        [node_executable, "-e", script, str(scripts)],
        capture_output=True, text=True, encoding="utf-8", timeout=15,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "component-switch-verified" in result.stdout
