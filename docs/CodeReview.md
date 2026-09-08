# EngineAgent Clean Architecture 重构 — 代码审查与 PLAN.md 对照报告

> 审查日期：2026-09-08  
> 审查分支/HEAD：`main` @ `9000d82`  
> 审查范围：全部 712 个 tracked 文件  
> 对照基准：`docs/PLAN.md`（v1.1，审阅提交 `cd9af52`）  
> 审查方法：10 个维度并行审查（core / 工具调用生命周期 / 应用工作流 / chat-turn 用例 / 编排 planning / LangGraph adapter / presentation+observers / 四个工程组件 / composition+web+platform / compatibility+facades），每个发现由 2 名独立复核员按「正确性」与「行为保持/合同」两个视角逐条读码反驳；另按 14 项 PLAN.md 合同逐条核对源码，最后由完整性批判补齐覆盖缺口。  
> 判定口径：**确认（confirmed）** = 2/2 复核员一致认定；**存疑（plausible）** = 1/2 认定（文中已注明，部分经主审独立复核补充确认）。共 30 项有效发现（4 项被驳回未收录）、14 项合同核对、8 项覆盖缺口。

---

## 一、总体结论

**结构重构是真实的，但「行为保持的单一执行机制」这一核心目标没有在生产路径上达成。**

1. **依赖规则基本立住**：`core` 仅依赖标准库、`application` 不依赖 flask/langgraph/langchain/sqlite/torch/orchestration/web/agents、`orchestration/planning` 无 Flask、LangGraph 只在 `orchestration/adapters/langgraph`、四个组件都有可辨识的 domain/application/adapter 边界、公开 facade 全部可解析、14 阶段测试结果与 Phase 0 基线逐项一致。这些是真实的工程成果（见第五节合同核对表）。

2. **但新建的执行层是「死代码」**：Phase 5/6 建立的 `ExecuteComponentPlan` / `ExecuteWholeEnginePlan` / `ExecuteCrossComponentPlan` / `ExecutePlan` 以及 `Performance/Combustion/TurbineStageExecutor`、`ComponentCatalog`、`LegacyStateMapper`、`ProgressObserver`，**在生产 LangGraph 节点里没有任何调用者**。生产节点 `component_expert_node` 仍走 `run_component_workflow → tool_request / run_cross_component`（即搬进 `orchestration/adapters/langgraph/execution.py` 的旧逻辑），从未经过新执行器。因此 PLAN.md 的 Definition of Done 第 3 条（「单部件、跨部件和整机共用 plan/outcome 模型与执行机制」）**实际未满足**——存在两套并行的执行实现，新的一套未被接通，且已出现漂移（见 H2、M7）。

3. **即使有人去接线，也会立刻崩溃**：`ExecutePlan` 以 3 个参数调用 `ComponentExecutor.execute(stage, context, payload)`，而端口与所有真实执行器只声明 2 个参数；`# type: ignore[call-arg]` 压下了矛盾，测试 fake 用 3 参签名掩盖了它（见 H1）。

---

## 二、高危发现

### H1. `ExecutePlan` 违反执行端口合同：3 参调用 vs 2 参声明（确认，correctness）

- 位置：`src/engine_agent/application/workflows/execute_plan.py:99`
- 证据：

  ```python
  payload = self._resolve_payload(stage, context)
  outcome = self._executor.execute(stage, context, payload)  # type: ignore[call-arg]
  ```

  端口为 2 参：`application/ports/component_executor.py:63-67` `ComponentExecutor.execute(self, stage, context)`；真实执行器同为 2 参：`PerformanceStageExecutor.execute(self, stage, context)`（`engineering/performance/application/stage_executor.py:129-133`，payload 自行从 `stage.parameters` 重推），Combustion/Turbine 同。测试里的 `_FakeOverallExecutor.execute(self, stage, context, payload)` 按 3 参编写（`tests/unit/application/test_execute_plan.py:64`），故测试全绿。

- 后果：一旦把真实执行器接进 `ExecuteComponentPlan`（PLAN Phase 5A 明示的 `LangGraph node → ExecuteComponentPlan → ComponentExecutor → 正式入口 → ToolRegistry` 方向），第一阶段即 `TypeError: execute() takes 3 positional arguments but 4 were given`。这是核心编排路径上的确定性崩溃；`# type: ignore[call-arg]` 恰恰证明作者知道签名不匹配。附带问题：resolver 的解析结果对真实执行器是死数据（真实执行器忽略传入 payload、只读 `stage.parameters`）。

### H2. 新建应用执行层是死代码；生产仍走旧单体分派（确认，plan_conformance_gap）

- 位置：`src/engine_agent/orchestration/adapters/langgraph/nodes.py:1835`（分派根）
- 证据：`component_expert_node` → `run_component_workflow(...)`（`nodes.py:1102`）→ 直接调 `tool_request(...)`（`orchestration/adapters/langgraph/execution.py:3020`）与 `run_cross_component(...)`（`nodes.py:1289`）。全仓 grep `build_whole_engine_use_case` / `build_cross_component_use_case` / `Execute*Plan`：这些工厂函数与用例只在 `composition/services.py` 自身定义 + `__all__` 和单元测试中出现，**没有任何生产模块 import 它们**。

- 后果：`ExecuteComponentPlan`、`ExecuteWholeEnginePlan`、`ExecuteCrossComponentPlan`、三个 `StageExecutor`、`ComponentCatalog`、`LegacyStateMapper` 在生产中是孤岛。PLAN 声称的「共用执行机制 / 单一行为来源」不成立——对旧分派路径（`execution.py`）的任何修改不被那些单元测试覆盖，反之亦然，两套实现必然漂移（实例见 M7：涡轮执行器 `seed=42` vs `execution.py` 的 `generation_seed=20260829+sequence`）。这是**最根本的 conformance 缺口**，本报告多数中/低危发现（M2/M3/M4/M7、L2/L3/L7/L8/L10/L14）都由此派生。

### H3. `import web.app` 在导入时即建容器并触发破坏性冷启动恢复（存疑，主审已复核代码路径存在）

- 位置：`src/engine_agent/web/app.py:10`
- 证据（主审逐行复核）：

  ```python
  # web/app.py:10
  app = create_app(initialize=False)
  # web/factory.py:58 —— 未注入 container 时：
  container = container or create_application_container()
  # composition/container.py:303 / :338-343 —— 默认参数与恢复调用：
  recover_runtime: bool = True
  if recover_runtime:
      StartupCoordinator(runtime_paths, session_repository, run_manager=run_manager).recover()
  # composition/startup.py:29-37 —— recover() 内容：
  self.session_repository.mark_running_interrupted()
  StorageMaintenance(...).reconcile()
  ```

  `initialize=False` 只跳过 LLM 的 `initialize_from_env`（`factory.py:79`），**不跳过恢复**。

- 后果：任何 `import engine_agent.web.app`（包括测试里 `from engine_agent.web import app as web_module`）都会对真实 SQLite 库执行 `mark_running_interrupted`（把 `accepted/running` 的 turn 标为中断）与 `reconcile`。CLI 已被改成不 import `web.app`（Phase 10 正确方向），`web/app.py` 的 docstring 也承认「CLI 路径不再 import 本模块以免产生多余的全局 app 副作用」，但该模块本身仍是导入期破坏性副作用点。建议把 `app = create_app(...)` 惰性化，或至少让恢复触发点显式、可控。

---

## 三、中危发现

### 架构违例（真实边界被穿透）

#### M8. 涡轮 `component.py`「纯装配 facade」内含后处理业务 handler 且直连 CFX 求解器（确认，architecture_violation）

- 位置：`src/engine_agent/engineering/turbine/component.py:226`
- 证据（主审复核）：`component.py:210-249` 为一段完整业务 handler——`context.report(...)` 进度事件、`run.run_context.work_path(...)`、`render_b2b_contours(... cfx_post_executable=_path(runtime.settings.cfx_post_executable, r"C:\Program Files\ANSYS Inc\v212\CFX\bin\cfx5post.exe"), command_runner=CommandRunner(), ...)`、`publish_component_run(...)` 发布 artifact。
- 后果：与 Phase 11C「component.py 只装配、商业求解器 subprocess 只在 outbound adapter」的声明直接冲突；更换后处理适配器必须改装配入口。

#### M9. 燃烧室 application 层直接 `subprocess.Popen` 启动 Fluent 求解器（存疑，主审已复核代码路径存在）

- 位置：`src/engine_agent/engineering/combustion/application/simulate.py:98-100`
- 证据（主审复核）：

  ```python
  def launch(command: list[str], **kwargs: Any) -> subprocess.Popen[bytes]:
      process = subprocess.Popen(command, **kwargs)
      runtime.register_process(run.run_id, process)
      return process
  # 传入 run_case(prepared, ..., popen_factory=launch)，fluent_path=runtime.fluent_executable
  ```

- 后果：商业求解器 subprocess 落在 application 业务层而非 `adapters/outbound`，违反「Fluent 处于业务规则之外」（PLAN 一.1）与依赖规则。

#### M10. 涡轮 application 层直接调用结构求解器并硬编码 cfx5solve.exe（存疑，主审已复核代码路径存在）

- 位置：`src/engine_agent/engineering/turbine/application/structural.py:106`
- 证据（主审复核）：`structural.py:78-93` 用 `_path(runtime.settings.cfx_solve_executable, r"C:\Program Files\ANSYS Inc\v212\CFX\bin\cfx5solve.exe")` 与 `cfx5export.exe` 组装 argv，`:106` `structural_service.main(argv)` 运行结构求解。
- 后果：与 M9 同类——结构求解器调用应下沉 `adapters/outbound`。

#### M11. `platform` 反向依赖 `agents`，进而拖入 `langchain_core`（确认，architecture_violation）

- 位置：`src/engine_agent/platform/session_trash.py:12`
- 证据（主审复核）：

  ```python
  # platform/session_trash.py:12
  from engine_agent.agents.session import validate_session_id
  # platform/__init__.py:21 —— 集中 import，任何 platform.* 都会执行到
  from .session_trash import SessionTrashError, SessionTrashManager
  # agents/session/__init__.py:26 → codec.py:11
  from langchain_core.messages import BaseMessage, messages_from_dict, messages_to_dict
  ```

- 后果：`import engine_agent.platform.settings`（如 CLI `storage inspect`）会拉起 LangChain。注意 `validate_run_id`/`validate_design_id` 已迁到 `core/identifiers.py`，唯独 `validate_session_id` 漏迁——这是该反向依赖的根因，迁入 `core` 即可解除。

### 行为合同缺口（PLAN 声明 vs 实际）

#### M1. `core` 嵌套 Mapping 只做浅拷贝，「只读投影」对嵌套容器不成立（确认，plan_conformance_gap）

- 位置：`src/engine_agent/core/workflow/model.py:55-56`
- 证据：

  ```python
  def _read_only_mapping(value: Mapping[str, Any] | None) -> Mapping[str, Any]:
      return MappingProxyType(dict(value or {}))   # 浅拷贝：嵌套 dict/list 仍共享且可变
  ```

- 后果：构造 `StageOutcome(data={'results': {'thrust': 100.0}})` 后，外部修改 `data['results']['thrust']` 会静默改变冻结模型的可视数据（反之亦然），与模块 docstring「嵌套 mapping 隔离为只读投影」及 PLAN Phase 2「隔离实际使用的嵌套容器引用」冲突。

#### M2. 阶段执行器协议入口恒以 `state=None` 调工具，丢失 checkpoint 生命周期与 `_turn_run_ids` 收集（存疑，plan_conformance_gap）

- 位置：`src/engine_agent/engineering/performance/application/stage_executor.py:150-161`（combustion `:61-66`、turbine `:67-72` 同）
- 证据：协议入口 `execute(stage, context)` 丢弃 context，硬编码 `state=None` 调 `RequestToolExecution.invoke_tool(...)`。正式入口要求 mapping state 才能写 planned/before_tool/after_tool checkpoint 与收集 run ID（`append_turn_run_id` 对非 mapping state 静默跳过）。
- 后果：新路径要么在注入 checkpoint_callback 时直接 TypeError 崩溃，要么静默丢失持久化合同（不写 checkpoint、不收集 `_turn_run_ids`）。单元测试只覆盖了带显式 `state=` 的专名方法（`execute_design(..., state=...)`），从未覆盖协议入口。

#### M3. `ExecuteComponentPlan` 算完逐阶段 workspace 投影后丢弃，「per-stage write-back」是静默 no-op（确认，plan_conformance_gap）

- 位置：`src/engine_agent/application/workflows/execute_component_plan.py:72-86`
- 证据（主审复核）：`runner.execute(...)` 返回 `outcome` 后，逐阶段 `self._projector.apply(...)` 的结果只更新局部变量 `workspaces`/`component_state`，`_update` 被丢弃，函数只 `return outcome`。
- 后果：下游 resolver 永远读不到本 turn 的投影结果；「每个阶段结束后生成新 workspace snapshot 供下一阶段读取」（PLAN Phase 5A）未兑现。

#### M4. `ExecutePlan` 从不把本轮 outcome 写进 `StageExecutionContext.completed`（确认，plan_conformance_gap）

- 位置：`src/engine_agent/application/workflows/execute_plan.py:79,98,111`
- 证据（主审复核）：`results: dict[str, StageOutcome] = dict(completed or {})` 是局部字典，`context` 原样传给 resolver/executor，`results[stage.stage_id] = outcome` 只写局部。
- 后果：`StageExecutionContext.completed` 文档声称保存「本轮已经返回的结果（含 RUNNING/PENDING）」，实际只含恢复期结果；`ComponentTargetBridge` 这类「后一阶段解析前一阶段 outcome」的动态输入解析要么 `KeyError` 要么读到旧值。

#### M5. 应用层缺少 Phase 9 要求的类型化错误分类，直接硬编码 HTTP 码与 header（确认，plan_conformance_gap）

- 位置：`src/engine_agent/application/turns/responses.py:9-19,41-49`；`application/turns/handle_chat_turn.py:432,487`
- 证据：`ChatTurnResponse(status_code: int, payload, headers)` 直接携带 HTTP 语义（`busy()` 返回 `409` + `{'Retry-After': '5'}`）；`handle_chat_turn.py:432` `return ChatTurnResponse(422 if final_error else 200, ...)`、`:487` `ChatTurnResponse(500, payload)`。`InvalidRequest/TurnConflict/Busy/WaitingForUser/WorkflowFailed/InternalFailure` 六个类型化错误类不存在。
- 后果：应用层把 HTTP 语义写死，PLAN「应用层返回类型化错误、Presenter 映射状态码」未实现；任何非 HTTP 调用方都要重新解释 409/422/500。

#### M6. LangGraph adapter 仍持有 PLAN 明令禁止的业务逻辑（确认，plan_conformance_gap）

- 位置：`src/engine_agent/orchestration/adapters/langgraph/execution.py:3034`
- 证据：`execution.py:3034` `if component == "performance":`、`:3127` `if component == "combustion":`、`:3289` `# Turbine`（无守卫直落）；`run_whole_engine_pipeline`（`execution.py:351-1794`）内联拼装全部工具 payload；`nodes.py` 中 `_detect_action`（`:564`，正则链）、`_updated_target`（`:507`）、`_turbine_boundary_confirmation_message`/`_combustion_boundary_confirmation_message`（`:432/:462`，markdown）、`:1403-1426` 内联 pending-confirmation payload。
- 后果：Phase 7「节点只读 state → 调一个用例 → 返回 patch」未实现——`execution.py` 3553 行、`nodes.py` 1852 行，God Module 只是从 `component_expert.py`（10097→801 行）搬进了 adapter 层；「不再通过不断增长的 if/elif 特判接入」（PLAN 一.3）同样未达成。

#### M7. 死执行器与 live 分派已是两份不同的 payload 逻辑（确认，plan_conformance_gap）

- 位置：`src/engine_agent/engineering/performance/application/stage_executor.py:84` vs `orchestration/adapters/langgraph/execution.py:3081-3095`
- 证据：`stage_executor.py` 的总体设计 payload 带 `seed=42`；`execution.py` live 路径用 `generation_sequence = int(component_state.get("generation_sequence") or 0) + 1; generation_seed = 20260829 + generation_sequence; ... "seed": generation_seed`。Grep 确认三个 `StageExecutor`/`ComponentCatalog`/`Execute*Plan` 只出现在自身文件与测试中，`composition/`、`web/`、`orchestration/adapters/langgraph/` 均无引用。
- 后果：只改其中一份（测试会误导地变绿）而另一份不变，行为静默漂移。

---

## 四、低危发现

| ID | 位置 | 类别 | 判定 | 摘要 |
|---|---|---|---|---|
| L1 | `core/workflow/model.py:196` | correctness | 存疑 | `WorkflowOutcome` 不拒绝重复 stage_id（静默丢结果）；未知 stage_id 抛裸 `KeyError` 而非别处统一的 `ValueError` |
| L2 | `application/ports/clock.py:12` | code_quality | 确认 | `Clock.new_turn_id` 端口是死代码——`HandleChatTurn` 只调 `clock.now()`，turn id 实际由 controller 模块级 `_new_turn_id()` 生成，注入链被绕过 |
| L3 | `orchestration/component_catalog.py:57` | code_quality | 确认 | `supports_action` 拿 `Action` 动词（`'simulate'`）比对 ToolRegistry 的 capability 名词（`'simulation'`），对真实 action 恒 False；单测用非真实的 `'simulate'` capability 构造 descriptor 掩盖了失配 |
| L4 | `orchestration/adapters/langgraph/nodes.py:827` | architecture_violation | 确认 | `component_requirement_node` 内联拼最终回复 markdown（`:868-917` 组装 lines → `:941` `final_result`），违反 Phase 7「拼 Markdown」禁令 |
| L5 | `orchestration/adapters/langgraph/state.py:205` | code_quality | 确认 | `_component_requirement_query` 在 `MultiAgentState` 中声明两次（`:73` 与 `:205`），Phase 8 合并残留 |
| L6 | `orchestration/adapters/langgraph/nodes.py:33` | architecture_violation | 确认 | 新层反向 import 旧 agents 层（`agents.compressor.planning` 为 Phase 11D 声明的遗留；但 `agents.pending_actions.classify_pending_reply`、`agents.shared.callbacks._send_task_result`、`agents.tool_execution.invoke_component_operation` 不在遗留清单内，且 `invoke_component_operation` 是死 import——实际调用都用注入的 `invoke_operation` 参数） |
| L7 | `orchestration/observers/progress.py:16` | plan_conformance_gap | 确认 | `ProgressObserver`/`CollaborationRecorder` 从未被实例化（`ExecutePlan` 默认 `observers=()`），observer 机制死代码 |
| L8 | `orchestration/observers/progress.py:66-76` | behavior_regression | 确认 | 若被接通，task_result/thinking 事件缺 `result`/`task_index`/`total_tasks`/`progress`/`image_path`/`json_path` 字段，与 legacy `_send_task_result` 合同不符（前端会拿到空 result 与 0/0 索引） |
| L9 | `orchestration/presentation/workspace_projection.py:106` | code_quality | 存疑 | 对 `Mapping` 注解的参数原地 `state["component_state"] = ...` 赋值（`:106/:131/:417`），违反「presenter 不改 state」，传真 immutable mapping 会 TypeError |
| L10 | `engineering/turbine/application/stage_executor.py:67-73` | code_quality | 确认 | 协议入口 `execute()` 直传 `dict(stage.parameters)`，与 `execute_design()`（`:82-93`，补 `batch_size=200/sampling_steps=200/seed=42`）对同一 `Action.DESIGN` 产出不同 payload；combustion 同款 |
| L11 | `engineering/compressor/component.py:161` | code_quality | 存疑 | 装配 facade 里 `_runtime_bound_spec` 对 `cfd_simulation_tool` 按名称特判并手工返回 `external_prerequisite_missing` 的 ERROR `TaskResult`——特性策略泄漏进装配 |
| L12 | `composition/container.py:83-93` | code_quality | 确认 | `ApplicationContainer.close()` 无任何调用点（src/ 中 0 处），monitor 资源实际靠 `web/cfd_monitor_launcher.py:122` 的 `atexit` 释放 |
| L13 | `agents/component_expert.py:473-489` | code_quality | 确认 | facade 残留死逻辑：`_ACTION_TASK_CONTRACT` 全量副本（与 `orchestration/domain/task_plan.py` 逐字相同但会静默分叉）、死正则、`_CHINESE_DIGITS = _CHINESE_DIGITS` 自赋值、`_ARTIFACT_ID` 被本地正则覆盖 re-import |
| L14 | `application/workflows/execute_cross_component_plan.py:108` | plan_conformance_gap | 存疑 | 跨部件 `phase = "failed" if error else "completed"` 规则在 executor 内重写了一份，PLAN 要求该规则只在 `compatibility/legacy_execution_policy.py` 一处 |

---

## 五、PLAN.md 合同核对结果

| # | 合同项 | 结论 | 说明 |
|---|---|---|---|
| 1 | `core` 仅依赖标准库 | ✅ 确认 | 7 个文件全部 stdlib（re/dataclasses/enum/typing），无第三方、无 core 外 `engine_agent.*` |
| 2 | `application` 不依赖 flask/langgraph/langchain/sqlite/torch/orchestration/web/agents | ✅ 确认 | grep 零命中；仅 stdlib + `engine_agent.core.*` + `engine_agent.application.*` |
| 3 | `engineering/<c>/domain` 不依赖 ToolRegistry/Web/求解器，仅 stdlib+numpy/scipy | ⚠️ 部分 | 禁项清单全部遵守；但 `combustion/domain/flow_contract.py:13` 与 `performance/domain/target.py:15` import `engineering.combustion.common`（跨组件依赖 + 非 stdlib），违反「仅 stdlib+numpy/scipy」字面 |
| 4 | `planning` 无 Flask/Web；LangGraph 只在 langgraph adapter | ✅ 确认 | 无 flask/web import；langgraph 仅 nodes/routing/state/state_factory |
| 5 | web/viewer/cli 只调应用用例，不直接碰 engineering | ⚠️ 部分 | controller 子项成立（无 `engineering.*` import）；但 `web/blueprints/progress.py:11`、`web/services/simulation_runs.py:8`、`web/services/artifacts.py:137`、`viewer/parsing/flow.py:13,16` 仍直接 import engineering 模块 |
| 6 | `component_expert.py` 无业务逻辑（19 个 def 皆 wrapper） | ✅ 确认 | 全部薄 wrapper/re-export；但见 L13 的死逻辑残留（非业务、需清理） |
| 7 | `web/controllers/chat.py` 无事务/工作流逻辑 | ✅ 确认 | 只做 HTTP 校验 + `ChatTurnCommand` + 用例调用 + presenter 映射 |
| 8 | 四组件经 ComponentCatalog 注册、无 if/elif、capability 单一来源 | ⚠️ 部分 | 机制正确（`from_registry` 遍历注册、无分支）；但 `ComponentCatalog` 生产零实例化——`composition/container.py:429-436` 直接 `registry.register_component(...)`，PLAN「所有组件经 catalog 注册」未体现 |
| 9 | ToolRegistry 仍是唯一正式工具注册入口 | ✅ 确认 | 全部组件的 `register_tools` 汇入 `ToolRegistry.register` |
| 10 | 六阶段 checkpoint 名/时机/revision 链不变 | ✅ 确认 | `repository.py:62` CHECK 约束六名；accepted/waiting/terminal 在 `handle_chat_turn.py:165/306/367/444`，planned 一次 + before/after 在 `request_execution.py:114/156`，revision 链经 `expected_revision` |
| 11 | 工具合同不变（performance 4、compressor 11、turbine/combustion 集合） | ✅ 确认 | 逐文件核实：performance 4、compressor 11 全在、turbine 11、combustion 5，名称与注册顺序一致 |
| 12 | 公开导入可解析（workflow/component_expert/state 清单） | ✅ 确认 | `create_multi_agent_app`/`route_*`/`component_entry_node`/`component_expert_node`/`resolve_component_intent`/`MultiAgentState` 全部经 facade 导出 |
| 13 | Phase 11D 已知后续 ①②③ 确为「未做」而非「悄悄完成」 | ✅ 确认 | ①compressor 六专家仍是旧图、无 StageSpec/StageOutcome；②`nodes.py:24-30` 仍从 `agents.compressor.planning` 注入；③`agents/compressor/planning.py` 仍保留 ~1500 行计划逻辑 |
| 14 | 无重复执行实现 / 无旧 facade 反向导入 | ⚠️ 部分 | `task_result_to_legacy_payload` 只在兼容边界 ✅；`component_operations` 字符串定位仅 legacy ✅；但 `nodes.py` 反向 import `agents.*`（见 L6/M6）✗ |

---

## 六、本次审查未覆盖、应优先补查的缺口

以下 8 项是审查的覆盖边界，其中 1/2/8 对应「行为保持」的核心合同，而现有测试恰好没有锁住这三处 live 路径：

| # | 缺口 | 建议起点 |
|---|---|---|
| G1 | **live 的 `HandleChatTurn`（490 行）从未与旧 `web/blueprints/chat.py` 事务逐字段 diff**——waiting/terminal checkpoint 字段、`update_turn(error=...)` 形状、terminal failed/succeeded 映射、token_usage 形状、`_component_intermediate_results` 合并、recover-to-last-successful-node 语义 | `application/turns/handle_chat_turn.py` |
| G2 | **live 正式工具入口 `RequestToolExecution` 与旧 `agents/tool_execution.py` 的 checkpoint/生命周期等价性未验证**——planned/before/after 摘要字段值、`_turn_run_ids` 去重排序、after_tool-on-error 语义、`append_turn_run_id` 读的 `result.data['run_id']` 是否与 legacy 一致 | `tooling/adapters/request_execution.py` |
| G3 | **`agents → engineering` 反向依赖**：`agents/component_expert.py:16` import `engineering.turbomachinery_postprocess`；`engineering/*/application/` 仍 import `engineering.component_runtime`/`turbomachinery_characteristics`/`turbomachinery_geometry`/`performance_projection` 等扁平遗留模块——与「Agent 不拥有工程算法」（PLAN 一.2）直接冲突 | `agents/component_expert.py` |
| G4 | **turbine/combustion 工具 schema 未逐项枚举**——PLAN 只对 performance/compressor 列了具体清单，turbine/combustion 是「以当前注册集合为准」，Pydantic 字段名/默认值/范围未被核对 | `engineering/turbine/adapters/inbound/tool_specs.py` |
| G5 | **engineering 扁平遗留模块 vs 新 `application/` 的重复未判明**——`combustion/simulate.py`、`fluent_runner.py`、`postprocess.py`、`performance/calculate_design_points.py`、`generate_schemes.py`、`run_pipeline.py`、`sort_schemes.py` 与新 `application/` 并存，谁是 live 分派、是否重复未确定 | `engineering/combustion/simulate.py` |
| G6 | **Web 只读与 SSE 合同未复核**——`/api/history`、`/api/sessions`、restore/archive/trash、artifact、visualization 路由及 SSE 事件名/stage/顺序 | `web/blueprints/sessions.py` |
| G7 | **Composition 恢复唯一所有权与非 Web 入口未复核**——`cli.py` 等入口是否经 `create_application_container` 且 `recover_runtime` 正确；`web/services/runtime.py`/`cfd_monitor_launcher` 是否独立 reconcile | `composition/startup.py` |
| G8 | **planning 正则/默认任务计划/匹配优先级 parity**——被 defer 为 Phase 11D 后续项，但「不改变解析规则与匹配优先级」（PLAN 二）从未在搬走的 `orchestration/planning` 与仍活的 `agents/compressor/planning.py` 之间核对 | `orchestration/planning/intent_router.py` |

---

## 七、建议优先级

1. **先修 H1**（`execute_plan.py:99` 3 参→2 参：删除多余 payload 参数，把 resolver 结果并入 `stage.parameters` 或让端口真正接收 payload）。这是把死代码救活的必要前提，且是纯修复不涉及行为。
2. **决策并排期 H2**：要么真正把生产节点切到 `Execute*Plan`（这正是 PLAN 声称 Phase 7 已完成的接线，实际未落地），要么在 PLAN/DevLog 中显式把「执行层未接线」记为未完成项，并删除/冻结这批死代码（连同 M2/M3/M4/M7/L2/L7/L8/L10/L14 一起处置），避免两套实现继续漂移。建议优先选择后者（显式记录 + 冻结），因为切生产路径属于行为改动，需要 G1/G2/G8 先行补齐对照证据。
3. **收敛反向依赖**：`validate_session_id` 迁入 `core`（解除 M11）；清掉 `nodes.py` 对 `agents.*` 的非遗留 import 与死 import（L6）。
4. **把求解器子进程从 facade/application 下沉到 outbound adapter**（M8/M9/M10）。
5. **补做 G1/G2/G8 三处 live-path 等价性对照**——它们是「行为保持」核心合同，现有全绿测试恰好未锁住。
6. 低危项（L1–L14）可随上述批次顺手清理，其中 L3（`supports_action` 词表失配）与 L13（facade 死副本）建议尽快修，因为它们是「看起来有用、实际错误/误导」的接口。

---

## 附：审查方法说明

- 维度与文件划分见文首「审查方法」；原始发现数据（含 4 项被驳回项、全部复核意见）留存于 `var/_review_summary.json`、`var/_review_details.txt`、`var/_review_conf.txt`（运行数据，不入 Git）。
- 本报告的所有「确认」项均由 2 名独立复核员读码确认；主审对 H1/H2/H3、M1、M3、M4、M8、M9、M10、M11 的代码路径做了二次独立复核（已标注）。
- 审查全程未运行任何商业求解器；未修改 `.env`、`var/assets` 与运行数据；未创建 commit/push。
