"""验证旧报告的显示排版和协作区摘要，不改动已保存的工程内容。"""

from pathlib import Path
import subprocess


SCRIPTS = Path(__file__).resolve().parents[2] / "src/engine_agent/web/static/js/app"


def test_assistant_report_rounds_display_values_and_preserves_exact_text(node_executable):
    script = r"""
const fs = require('fs'), vm = require('vm'), assert = require('assert/strict');
const source = fs.readFileSync(process.argv[1], 'utf8');
const start = source.indexOf('function escapeHtml(');
const end = source.indexOf("if (typeof DOMPurify !== 'undefined')", start);
const context = vm.createContext({});
vm.runInContext(source.slice(start, end), context);
const code = '```python\ns = "\\n\\n"\n# 【保持代码】1) a；2) b\n```';
const report = '【方案1】\n流量 0.8809467696558547 kg/s；压比 4.658295631408691。'
    + '\\n\\n【缺失指标】1) 功率；2) 喘振裕度\n\n' + code + '\n`C:\\new\\notes`';
const rendered = context.normalizeAssistantMarkdown(report);
assert.ok(rendered.startsWith('### 方案1\n\n'));
assert.ok(rendered.includes('0.88095 kg/s；压比 4.6583。'));
assert.ok(rendered.includes('### 缺失指标\n\n1. 功率\n2. 喘振裕度'));
assert.ok(rendered.includes(code));
assert.ok(rendered.includes('`C:\\new\\notes`'));
assert.equal(context.normalizeAssistantMarkdown('### 图片\\n- 方案1\\n- 方案2'), '### 图片\n- 方案1\n- 方案2');
assert.equal(context.normalizeAssistantMarkdown('目录 C:\\new\\notes'), '目录 C:\\new\\notes');
const table = '| 方案 | 流量 |\n| --- | --- |\n| 1 | 0.8809467696558547 |';
assert.equal(context.normalizeAssistantMarkdown(table), table.replace('0.8809467696558547', '0.88095'));
assert.ok(context.renderMarkdownSafe(table, {technicalDetailsRequested: true}).includes('0.8809467696558547'));
assert.ok(context.renderMarkdownSafe(table, {formatProse: false}).includes('0.8809467696558547'));
assert.equal(context.normalizeAssistantMarkdown('误差 +1.23456789e-8 N'), '误差 +1.2346e-8 N');
assert.equal(context.normalizeAssistantMarkdown('thrust:413.10980797848873N'), 'thrust:413.11N');
const boundary = '0.90000001 ≤ 0.90000002';
assert.equal(context.normalizeAssistantMarkdown(boundary), boundary);
assert.equal(context.normalizeAssistantMarkdown('    x = 0.90000001'), '    x = 0.90000001');
const exact = '`0.8809467696558547` [工况](results?id=0.8809467696558547) ' +
    'https://example.test/a/0.8809467696558547 v1.23456789 case_1.23456789.csv';
assert.equal(context.normalizeAssistantMarkdown(exact), exact);
assert.equal(context.renderMarkdownSafe('【用户原文】\\n\\n', {formatProse:false}), '【用户原文】\\n\\n');
assert.ok(context.renderMarkdownSafe('<script>alert(1)</script>').includes('&lt;script&gt;'));
const technical = 'run_id = `r_0123456789abcdef`\n| 方案 | candidate_id | 流量 |\n| --- | --- | --- |\n| 1 | 41 | 0.8809467696558547 |\n'
    + 'CSV：/api/artifacts/a_0123456789abcdef\n目录 C:\\work\\run';
const friendly = context.hideTechnicalDetails(technical);
assert.ok(!friendly.includes('run_id') && !friendly.includes('r_0123456789abcdef'));
assert.ok(!friendly.includes('candidate_id') && !friendly.includes('C:\\work'));
assert.ok(friendly.includes('| 1 | 0.8809467696558547 |'));
assert.ok(friendly.includes('[查看结果文件](/api/artifacts/a_0123456789abcdef)'));
assert.equal(context.hideTechnicalDetails('`/api/artifacts/a_0123456789abcdef`'), '[查看结果文件](/api/artifacts/a_0123456789abcdef)');
assert.ok(context.renderMarkdownSafe(technical, {technicalDetailsRequested:true}).includes('r_0123456789abcdef'));
console.log('verified');
"""
    result = subprocess.run([node_executable, "-e", script, str(SCRIPTS / "core.js")],
                            capture_output=True, text=True, encoding="utf-8", timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "verified" in result.stdout


def test_collaboration_shows_stage_instead_of_complete_report(node_executable):
    script = r"""
const fs = require('fs'), vm = require('vm'), assert = require('assert/strict');
class Element {
    constructor() {this.children=[];this.style={};this.classList={add(){},remove(){}};}
    append(...items) {for(const item of items){item.parent=this;this.children.push(item);}}
    appendChild(item) {this.append(item);}
    insertBefore(item) {item.parent=this;this.children.unshift(item);}
    after(item) {item.parent=this.parent;this.parent.children.splice(this.parent.children.indexOf(this)+1,0,item);}
    replaceChildren() {this.children=[];}
    setAttribute() {}
    querySelectorAll() {return [];}
    querySelector(selector) {return selector==='.current-task-status' ? status : this.children.find(c=>'.'+c.className===selector) || null;}
}
const status = new Element(), nodes = new Map();
for (const id of ['currentTaskDisplay','currentTaskAction','currentAgentIcon','currentAgentName',
    'taskQueueDisplay','collaborationTimeline','logPanel','node-design','node-component-compressor']) nodes.set(id,new Element());
const context = vm.createContext({console,
    document:{addEventListener(){},createElement:()=>new Element(),getElementById:id=>nodes.get(id),
        querySelectorAll:()=>[],querySelector:()=>status},
    window:{addEventListener(){}},userInput:{addEventListener(){}},
    componentDisplayName:()=> '压气机', getCurrentLang:()=> 'zh'
});
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), context);
const report = '预测流量 0.8350927233695984 kg/s，详细参数和全部分析。'.repeat(100);
context.handleNativeAgentStatus({role:'compressor',expert:'design',phase:'result',message:report});
assert.equal(nodes.get('currentTaskAction').textContent,'本阶段已返回结果，详见主对话或任务卡片');
const timeline = nodes.get('collaborationTimeline');
assert.ok(timeline.children[0].children[1].textContent.length < 80);
assert.ok(!timeline.children[0].children[1].textContent.includes('0.8350927233695984'));
context.finalizeAgentWorkflowStatus('partial',[report]);
assert.equal(status.textContent,'部分完成');
assert.equal(nodes.get('currentTaskAction').textContent,'部分要求未完成，详情见主对话或任务卡片。');
context.handleNativeAgentStatus({role:'compressor',expert:'design',phase:'tool_end',message:report});
assert.equal(nodes.get('currentTaskAction').textContent,'工具已返回，等待后续处理');
context.addTimelineItem('compressor','compressor.design',report);
assert.ok(timeline.children[0].children[1].textContent.length<=80);
context.resetCollaborationHistory();
const events = [1,2].map(n=>({event_id:'event_'+n,timestamp:'2026-11-16T02:00:00Z',role:'compressor',expert:'design',phase:'tool_end'}));
const task = {task_id:'task_one',display_title:'生成压气机方案',agent_events:events};
context.renderBackgroundTaskEvents(task);
context.renderBackgroundTaskEvents(task);
assert.equal(timeline.children.length,1);
assert.equal(timeline.children[0].children.length,3); // 标题加两个同文案、不同身份的事件。
context.resetAgentStatus();
context.renderBackgroundTaskEvents({...task,task_id:'task_two'});
assert.equal(timeline.children.length,2);
context.resetCollaborationHistory();
assert.equal(timeline.children.length,0);
context.renderBackgroundTaskEvents(task);
assert.equal(timeline.children[0].children.length,3);
console.log('verified');
"""
    result = subprocess.run([node_executable, "-e", script, str(SCRIPTS / "collaboration.js")],
                            capture_output=True, text=True, encoding="utf-8", timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "verified" in result.stdout
