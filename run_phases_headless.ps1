#requires -Version 5.1

<#
  EngineAgent Clean Architecture 行为保持型重构 —— 逐 Phase headless 执行器（方案 B）

  用法：
    .\run_phases_headless.ps1                        # 顺序执行剩余全部 8 个阶段
    .\run_phases_headless.ps1 -Phases 'Phase 9'      # 只执行指定阶段（可逗号分隔多个）
    .\run_phases_headless.ps1 -Model opus            # 模型（默认已固定 fable，可改 opus/sonnet）
    .\run_phases_headless.ps1 -Effort max            # effort（默认已固定 ultracode，可改 low/medium/high/xhigh/max）
    .\run_phases_headless.ps1 -DryRun                # 只预览，不真正调用 claude

  原理：
    每个 Phase 用 `claude -p`（headless/非交互）跑独立进程，全新上下文；
    进度靠 docs/PLAN.md 的「执行状态 + 当前阶段」与 docs/DevLog.md 外置交接，不依赖会话记忆。

  安全提示：
    脚本以 --permission-mode bypassPermissions 运行，等价于 --dangerously-skip-permissions，
    将跳过所有权限确认。仅在可信仓库、且你已接受自动化改写文件/跑测试的前提下使用。
    脚本本身不 commit / push（各阶段提示词亦明确禁止）。
#>

param(
    [string[]]$Phases = @('Phase 9','Phase 10','Phase 11A','Phase 11B','Phase 11C','Phase 11D','Phase 12','Phase 13'),
    [string]$RepoRoot = 'E:\Work\Postdoc\Test\03_LLM\ENGINE_AGENT',
    [string]$Model = 'fable',
    [string]$Effort = 'ultracode',
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'

# 强制 UTF-8：claude -p 输出 UTF-8，避免 PowerShell 5.1 用本地 GBK 误解码产生乱码
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8
$OutputEncoding = [System.Text.Encoding]::UTF8
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)

# 提示词模板：单引号 here-string，原样保留，仅替换 <Phase X>
$PromptTemplate = @'
你是 EngineAgent Clean Architecture 行为保持型重构的执行代理。本会话只完成 <Phase X>，通过该阶段 Gate 后更新文档、输出交接报告并停止；不进入后续阶段。

## 环境
- 仓库：E:\Work\Postdoc\Test\03_LLM\ENGINE_AGENT（git main，HEAD cd9af52，工作区前序未提交成果完整保留，绝不 commit/push）
- Python：C:\Users\DTRC-ZXL\miniconda3\envs\turbo-agent\python.exe（禁用系统 Python）
- 禁止启动商业求解器；不修改 .env 与 var/assets；black 只跑本批次触及文件；Python 脚本用 -X utf8

## 第一步（文档即交接，以文件为准）
1. docs/PLAN.md：执行状态块 + 第六节统一 Gate + 本阶段章节全文（含该阶段"实际变更与验证结果"记录区）
2. docs/DevLog.md 顶部 5 条（上一会话的批次记录与执行陷阱教训）
3. AGENTS.md 工作规则

## 基线 Gate（违反即失败）
- 每批迁移前：pytest -q tests/contract/test_agent_routing.py = 162 passed
- 全量：pytest -q --ignore=tests/external = 18 failed / 1781 passed（18 项既有失败见 docs/architecture/clean-architecture.md 第 6 节，只允许保留、不得新增，按 node ID 逐项对照不只比数量）
- 行为保持：正则/默认值/提示词/工具 payload/路由/checkpoint 六阶段合同不变；只移动代码
- 文本锚点定位（src.index('def xxx(')）；下游依赖同批迁移或旧位置保留

## 执行陷阱（前序实测教训，必读 DevLog 对应条目）
- 夹带迁移：锚点删除段中间夹的函数/常量会被一并带走——删后用 AST 对照新旧文件顶层符号，逐一确认 re-import
- 正则/导入遗漏：_NUMBER、math、deepcopy、MultiAgentState 注解——迁后先 compileall + import spot check 再跑测试
- 新文件未被 git 跟踪，写坏无法 git checkout 恢复——生成脚本必须幂等
- heredoc 转义会吃掉 \b——用 chr(92) 构造，写后 repr() 验证 + 运行时行为对照
- 测试直接调用的旧私有名是公开合同——旧位置保留薄 wrapper

## 完成条件
本阶段 PLAN Gate 全项通过 + DevLog 新条目置顶（含实际测试数字）+ PLAN 执行状态更新 + 结构断言同步迁移 + 交接报告（已完成/当前状态/剩余工作/下一会话起点），绝不带红色状态停止。
'@

# 定位 claude
$claudeCmd = Get-Command claude -ErrorAction SilentlyContinue
if (-not $claudeCmd) {
    Write-Error '未找到 claude 命令。请确认 Claude Code CLI 已安装且位于 PATH。'
    exit 1
}

# 进入仓库根目录
if (-not (Test-Path -LiteralPath $RepoRoot)) {
    Write-Error "仓库根目录不存在：$RepoRoot"
    exit 1
}
Set-Location -LiteralPath $RepoRoot

# 日志目录（var/ 已被 .gitignore 覆盖，不污染 git status）
$logDir = Join-Path $RepoRoot 'var\phase-logs'
if (-not (Test-Path -LiteralPath $logDir)) {
    New-Item -ItemType Directory -Force -Path $logDir | Out-Null
}

Write-Host 'claude CLI 版本: ' -NoNewline
claude --version
Write-Host "仓库: $RepoRoot"
Write-Host "模型: $Model"
Write-Host "effort: $Effort"
Write-Host ("将依次执行 {0} 个阶段: {1}" -f $Phases.Count, ($Phases -join ' -> '))
Write-Host ''

$modelArgs = @()
if ($Model) { $modelArgs = @('--model', $Model) }

foreach ($phase in $Phases) {
    $logFile = Join-Path $logDir ("{0}.log" -f ($phase -replace '\s+', '_'))
    $prompt = $PromptTemplate.Replace('<Phase X>', $phase)

    Write-Host ("===== 开始 {0} =====" -f $phase) -ForegroundColor Cyan
    Write-Host ("日志: {0}" -f $logFile)

    if ($DryRun) {
        Write-Host ("[DryRun] 将执行: claude -p <提示词 {0} 字符> --model {1} --effort {2} --permission-mode bypassPermissions --permission-prompts none" -f $prompt.Length, $Model, $Effort)
        continue
    }

    claude -p $prompt @modelArgs --effort $Effort --permission-mode bypassPermissions --permission-prompts none |
        ForEach-Object { [System.IO.File]::AppendAllText($logFile, $_.ToString() + [Environment]::NewLine, $utf8NoBom); $_ }
    $code = $LASTEXITCODE

    if ($code -ne 0) {
        Write-Host ("===== {0} 退出码 {1}，停止后续阶段；请查看日志 {2} =====" -f $phase, $code, $logFile) -ForegroundColor Red
        exit $code
    }
    Write-Host ("===== {0} 完成（退出码 0） =====" -f $phase) -ForegroundColor Green
}

Write-Host ''
Write-Host '全部阶段执行完毕。' -ForegroundColor Green
