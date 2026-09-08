## 结论

**不建议直接用一句“执行整个 `PLAN.md`”开始开发。**

这份 [PLAN.md](/E:/Work/Postdoc/Test/03_LLM/ENGINE_AGENT/PLAN.md) 已经是一次版本级改造：

- 400 多行、6 个大阶段、约 18 项 HTTP 接口合同。
- 同时改动认证、数据库 schema、安全权限、密钥管理、异步任务、并发调度、存储、Viewer、前端和生产部署。
- 包含 `var/runtime` 永久清空、商业求解器验收等高风险操作。
- 当前干净工作区的非 external 基线是 **780 passed、8 failed**。其中涉及 SSE golden、前端打包、Artifact 合同，以及一个 Tk 环境错误，必须先归因，否则后续无法可靠判断回归来源。

整份一次性执行并非“做不了”，但容易造成：

- 跨层合同遗漏或实现不一致；
- 大量改动堆积后才发现架构问题；
- 测试失败难以归因；
- diff 太大，人工审查效果下降；
- 意外跨越 reset、外部求解器等授权边界。

当前六个“开发阶段”更适合作为 **Epic**，还不是单次执行任务。

## 推荐方案

建议采用：

> **一次 `/plan` 执行化拆分 → 每个里程碑单独 `/goal` → 完成后人工审查 → 再进入下一项**

大致拆成 12～14 个任务卡：

1. 基线 8 项失败归因并恢复全绿。
2. schema v2 与 principal 基础设施。
3. 所有权过滤、授权矩阵与审计。
4. 系统 LLM profile、加密与管理 API。
5. 浏览器配置、不可变会话绑定与临时凭据。
6. turn 持久化、状态机与重启 reconciliation。
7. Dispatcher、公平队列与取消。
8. HTTP 202、SSE 重连及前端恢复流程。
9. ResourceScheduler 与工程 stage 接入。
10. 动态配置和管理员任务视图。
11. 存储配额、reconcile 与 purge。
12. Viewer 所有权和 CFD 内嵌监控。
13. 生产入口、文档及 fake runner 验收。
14. runtime reset 和真实外部软件验收——**单独明确授权后执行**。

每张任务卡都应包含：

- 范围与明确不做的内容；
- 数据库/API/前端合同；
- 预期修改面；
- 依赖和风险；
- 自动化验收标准；
- 停止条件；
- 是否涉及 golden 合同变更。

官方建议大型任务明确写出目标、上下文、约束和完成标准；更长的多阶段任务可使用 ExecPlan 模板。[Codex 最佳实践](https://learn.chatgpt.com/guides/best-practices.md)、[ExecPlan 指南](https://developers.openai.com/cookbook/articles/codex_exec_plans)。

## 推荐的第一条指令

```text
/plan

只审查 PLAN.md 和当前代码，不修改任何文件。

请把 PLAN.md 从架构计划拆成可独立实施、测试和审查的任务卡。
先运行并分析当前非 external 测试基线，逐项处置现有失败。

要求：
1. 每张任务卡只维护一个主要不变量。
2. 写明范围、非目标、依赖、预期修改面和完成标准。
3. 合同/golden 变更必须单独标识，不能让测试自动跟随实现。
4. runtime reset、tests/external 和商业软件启动必须作为独立的人工授权门。
5. 给出任务依赖顺序和每阶段的停止审查点。
6. 本轮只输出执行方案，不开始实现。
```

计划确认后，每个任务卡使用类似指令：

```text
/goal 完成任务卡 M01，且仅完成 M01。

以 PLAN.md 和 M01 任务卡为合同，遵守 AGENTS.md。

约束：
- 不进入下一任务卡；
- 不运行 tests/external；
- 不执行 runtime reset；
- 不改动 var/assets 或 var/runtime；
- 不通过放宽测试或自动改 golden 掩盖失败；
- 每次代码修改更新 docs/DevLog.md；
- 默认不创建 Git commit，等待人工审查。

完成条件：
- M01 的新增测试通过；
- 全量非 external 测试通过；
- 完成 git diff 自审；
- 报告修改内容、测试结果、遗留风险，然后停止等待审查。
```

## 是否需要 Goal 模式

**需要，但应当“每个任务卡一个 goal”，不要把整份 PLAN 设成一个无边界 goal。**

Goal 模式适合这里的原因：

- 任务跨多轮，目标能够持续保留；
- 可以暂停、恢复和中途调整；
- 可以把测试结果作为明确完成条件；
- 适合持续执行一个已经定义清楚的里程碑。

但 Goal 模式不会自动解决范围过大，也不会扩大授权；遇到 reset、外部软件或需要决策的事项仍应暂停。官方也建议：目标尚不清楚时先用 `/plan`，明确 outcome、constraints 和 verification 后再用 `/goal`。[Long-running work](https://learn.chatgpt.com/docs/long-running-work.md)

因此，最合适的组合是：

> **现在先不用 goal 执行整份计划；先 `/plan` 做基线归因和任务卡拆分，随后逐卡启用 `/goal`。**