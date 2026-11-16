"""部分完成经过实际协作显示函数，不能显示为全部成功或失败。"""

from pathlib import Path
import subprocess


def test_partial_collaboration_status_and_unresolved_issue(node_executable):
    script = r"""
const fs = require('fs');
const vm = require('vm');
const assert = require('assert/strict');
const status = {textContent: ''};
const action = {textContent: ''};
const display = {style: {display: ''}, querySelector() { return status; }};
const node = {classList: {remove() {}, add() { throw new Error('partial marked completed'); }}};
const context = vm.createContext({
  console, Set, Map, window: {addEventListener() {}}, getCurrentLang: () => 'zh', userInput: {addEventListener() {}},
  document: {
    getElementById(id) { return id === 'currentTaskDisplay' ? display : id === 'currentTaskAction' ? action : null; },
    querySelectorAll() { return [node]; }, addEventListener() {},
  },
});
vm.runInContext(fs.readFileSync(process.argv[1], 'utf8'), context);
vm.runInContext("ensureCollaborationStatusFromResponse([], 'partial', ['第二个方案缺少几何'])", context);
assert.equal(status.textContent, '部分完成');
assert.equal(action.textContent, '部分要求未完成，详情见主对话或任务卡片。');
"""
    root = Path(__file__).resolve().parents[2]
    result = subprocess.run(
        [
            node_executable,
            "-e",
            script,
            str(root / "src/engine_agent/web/static/js/app/collaboration.js"),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=20,
    )
    assert result.returncode == 0, result.stderr
