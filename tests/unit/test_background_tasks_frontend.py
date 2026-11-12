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
    constructor() { this.children = []; this.dataset = {}; this.listeners = {}; this.value = ''; }
    append(...children) { this.children.push(...children); }
    appendChild(child) { this.append(child); }
    replaceChildren(...children) { this.children = children; }
    setAttribute() {}
    addEventListener(name, handler) { this.listeners[name] = handler; }
}
const nodes = new Map(['backgroundTasks', 'backgroundTaskList'].map(id => [id, new Element()]));
const posts = [], messages = [];
const chatImages = [], galleryItems = [];
let renders = 0;
let tasks = [{task_id: 'task_A', turn_id: 'turn_A', goal: '优化', status: 'running', updated_at: '2026-01-01', event: {message: '迭代1'}}];
let resolveFetch;
let defer = false;
const context = vm.createContext({
    sessionId: 'main', isProcessing: false,
    sendButton: {disabled: false}, userInput: {value: '我的主对话草稿'},
    progressEventSource: {id: 'main-stream'}, activeProgressTurnId: 'main-turn',
    document: {getElementById: id => nodes.get(id), createElement: () => new Element()},
    window: {addEventListener() {}, setInterval() {}}, console, Date,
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
        return {ok: true, json: async () => ({tasks})};
    }
});
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), context);
(async () => {
    await context.pollBackgroundTasks();
    const list = nodes.get('backgroundTaskList');
    assert.equal(list.children.length, 1);
    const card = list.children[0];
    const [input, reply] = card.children[3].children;
    input.value = '任务草稿';
    tasks = [{...tasks[0], event: {message: '迭代2'}}];
    await context.pollBackgroundTasks();
    assert.equal(input.value, '任务草稿');
    assert.equal(context.userInput.value, '我的主对话草稿');
    assert.equal(context.sendButton.disabled, false);
    assert.equal(context.progressEventSource.id, 'main-stream');
    assert.equal(context.activeProgressTurnId, 'main-turn');
    tasks = [{...tasks[0], status: 'waiting', message: '是否启动求解？', updated_at: '2026-01-02', messages: [{role: 'assistant', content: '是否启动求解？'}]}];
    context.isProcessing = true;
    await context.pollBackgroundTasks();
    assert.equal(messages.length, 0); // 前台回复期间不插入任务通知。
    assert.equal(input.hidden, false);
    context.isProcessing = false;
    await context.pollBackgroundTasks();
    assert.equal(messages.length, 1);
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
    const before = renders;
    await context.pollBackgroundTasks();
    assert.equal(renders, before);
    assert.equal(chatImages.length, 0);
    assert.equal(galleryItems.length, 1);
    assert.equal(galleryItems[0].component, 'compressor');
    context.isProcessing = false;
    await context.pollBackgroundTasks();
    assert.equal(renders, before + 1);
    assert.deepEqual(chatImages, [{id: 'a_1111111111111111', label: '叶高云图'}]);
    await context.pollBackgroundTasks();
    assert.equal(chatImages.length, 1);
    assert.equal(renders, before + 1);
    defer = true;
    const pending = context.pollBackgroundTasks();
    context.sessionId = 'different';
    resolveFetch({ok: true, json: async () => ({tasks: [{...tasks[0], goal: '旧会话结果'}]})});
    await pending;
    assert.ok(!card.children[0].textContent.includes('旧会话结果'));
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
