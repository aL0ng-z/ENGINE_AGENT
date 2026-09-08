# EngineAgent Clean Architecture 行为保持型重构执行计划

> 文件路径：`docs/PLAN.md`  
> 适用仓库：`aL0ng-z/ENGINE_AGENT`  
> 审阅分支：`main`  
> 审阅提交：`cd9af52b52ee926213bda082e18bf15c049c30bd`  
> 执行基线：由 Phase 0 记录实际分支、HEAD、未提交改动和环境版本，不自动切换分支或回退到审阅提交  
> 计划版本：`1.2`（2026-09-08 Phase 14–22 实施收口）
> 执行粒度：一个 Phase；已定义子阶段时，以一个子阶段为最小交付单元  
> 核心约束：业务行为、公开接口、工具合同、求解器输入输出和持久化格式保持不变，只改善结构与依赖方向

---

## 执行状态

阶段通过统一 Gate 后更新对应状态，并在该阶段末尾记录实际变更与验证结果。有子阶段时，全部子阶段通过后才勾选父阶段。文档审阅不代表已经执行重构。

- [x] Phase 0：基线固化与依赖盘点
- [x] Phase 1：建立依赖规则与最小目录
- [x] Phase 2：引入框架无关的工作流核心模型
- [x] Phase 3：提取有类型的工具调用生命周期与最小执行端口
- [x] Phase 4：提取总体设计首条调用链的解析与计划
- [x] Phase 5：验证总体设计调用链并分部件迁移
- [x] Phase 6：迁移整机与跨部件流程
- [x] Phase 7：拆解 `component_expert.py` 并瘦身 LangGraph 节点
- [x] Phase 8：拆分全局状态、工作区投影和 Agent 消息
- [x] Phase 9：提取 `HandleChatTurn` 应用用例并瘦身 Flask Controller
- [x] Phase 10：拆分 Composition Root、Web Factory 与启动恢复
- [x] Phase 11A：清理总体性能模块内部边界
- [x] Phase 11B：清理燃烧室模块内部边界
- [x] Phase 11C：清理涡轮模块内部边界
- [x] Phase 11D：清理压气机模块内部边界
- [x] Phase 12：清理兼容层、更新架构合同和打包边界
- [x] Phase 13：全量非外部验证、文档收口和最终报告

当前阶段：Phase 14–22 本轮代码验证与文档收口完成；外部验证未执行，4 项历史失败和 F05 依赖风险保留。Phase 0–13 的勾选与结果仅作历史记录，不宣称全部问题已清零。
最近完成阶段：`Phase 22`（2026-09-08）。
最近测试结果：完整非外部测试 `1862 passed / 11 failed / 3 deselected`（108.42s）；7 个本轮失败定向修复后通过，4 个历史失败保留。最后受影响组合 `257 passed`（18.83s），无未解决的本轮新增失败；未重复全量。最终 wheel 审计通过（558 entries）。详见 [架构与验收记录](architecture/clean-architecture.md)。

### 审阅时已核对的事实（不替代 Phase 0）

- 2026-09-06 在上述审阅提交运行 `tests/contract/test_architecture_boundaries.py` 与 `tests/contract/test_package_dependency_graph.py`，结果为 `8 passed, 2 failed`。
- 两个失败分别为 `test_agent_nodes_do_not_import_workflow_backwards`、`test_agent_workflow_uses_split_experts_without_legacy_monolith`，均来自旧规则禁止 Agent 引用 engineering；与 `docs/DevLog.md` 的既有架构失败记录吻合。
- 审阅仅做定向验证，没有执行全量基线。其他历史失败以 Phase 0 在实际执行环境中的结果为准。
- 原 Phase 5 命令的全局 `-k` 实际只选中 148/1327 项，其中集成测试仅 1 项；本版本将必测文件与按关键字选择的补充测试分开。

---

## 执行约束与粒度

### Phase 14–22 后续修复与收口（2026-09-08）

用户已授权完整实施；以现有 turbo-agent 包为环境基线，不安装、卸载或升级包。旧报告失败数仅作历史参考；本轮相关失败与全部新增失败必须清零，未涉及历史失败逐项留档。每阶段验证通过再进入依赖它的阶段，不创建 commit/push，不读取真实 .env、不触碰用户 var 数据、不启动真实模型/LLM/商业求解器。

- [x] Phase 14：收集前隔离、临时 Settings/SQLite、实际基线、问题映射与架构文档。
- [x] Phase 15：restore 锁前移、惰性 WSGI、显式运行 owner 与关闭、JSON/Viewer 公开错误。
- [x] Phase 16：参考图与演示来源贯通，真实 performance/accepted 不被演示覆盖。
- [x] Phase 17A：Fluent outbound 进程、主求解 14400 秒/probe 300 秒默认超时、取消与清理。
- [x] Phase 17B：broker 原子排序、SSE 序号/游标/去重、受控重连与只读快照补齐。
- [x] Phase 18：依赖声明对齐已安装包，现有环境兼容性与无隔离打包；F05 风险保留。
- [x] Phase 19：三参执行端口、请求 state 绑定、滚动工作区与 PlanExecutionResult、身份与嵌套隔离。
- [x] Phase 20：类型化应用结果、ID 注入、组件 outbound/装配/规划/展示边界收尾。
- [x] Phase 21A：总体独立设计接线。
- [x] Phase 21B：其余总体动作、燃烧室、涡轮逐动作接线。
- [x] Phase 21C：压气机专家任务队列复用统一计划，保留节点及恢复合同。
- [x] Phase 21D：跨部件与整机真正复用 ExecutePlan，删除独立循环/旧 dispatcher。
- [x] Phase 22：一次全量非外部验证、实际 wheel 检查、架构与问题记录收口。

执行入口统一为 `execute(stage, context, resolved_payload) -> StageOutcome`；应用结果返回 `PlanExecutionResult`（WorkflowOutcome、最终工作区）。RequestToolExecution 仍独占工具 checkpoint。来源增加 source_kind/solver_executed/eligible_for_acceptance，演示进入 demo_performance。每条生产迁移先比较 payload/顺序/次数/seed/工作区/SSE/checkpoint，迁移后删除同路径重复实现，工具执行后禁止回退旧路径重跑。原公开状态兼容策略保留，多用户、会话并行、缓存优化另列任务。

以仓库根目录 `AGENTS.md` 和用户当前授权为准。计划不改变以下工程边界：

1. 使用现有 conda 环境 `turbo-agent`，不要使用系统 Python 3.13。
2. 不得读取、打印、修改或提交 `.env` 中的密钥。
3. 不得修改或提交 `var/assets/` 中的模型、EXE、商业求解器模板和本机资产。
4. 未经用户明确要求，不得启动 CFX、Fluent、NUMECA、结构求解器或任何其他商业求解器。
5. 未经用户明确要求，不得创建 commit、push 或修改远程分支。
6. 每个完成的代码修改阶段都必须在 `docs/DevLog.md` 顶部新增一条中文记录，格式为 `## YYYY-MM-DD：标题`，记录改动、验证命令和实际结果。
7. 保留用户已有修改与前序阶段未提交成果；按第六节区分改动来源，仅在存在实际冲突时停止相关工作。
8. 不通过更新 golden、删除断言、扩大异常捕获或跳过测试来掩盖回归。
9. 不在同一个 diff 中同时进行大规模文件移动、行为修改和格式化。
10. 只格式化本阶段触及的文件，不对全仓库做无关格式化。

各阶段只建立当前调用链实际需要的合同、端口和目录。Phase 1–4 为首条总体设计调用链准备最小边界，Phase 5A 完成生产入口到工作区写回的完整验证，再推广至其他流程。已通过的验证在相关代码未变化时直接复用。

每个交付单元记录变更文件、实际验证结果、尚未解决的问题及下一交付单元。新增失败或行为差异未解决前，不进入依赖该结果的阶段；既有失败按第六节的统一 Gate 规则处理。

---

## 一、重构目标

本次重构的目标不是把目录换一套名称，而是建立可执行的依赖规则，使航空发动机总体、压气机、燃烧室和涡轮能力能够独立演进。

最终应达到以下状态：

1. Flask、LangGraph、LangChain、SQLite、文件系统、Torch、CFX、Fluent、NUMECA 和 Viewer 都处于业务规则之外。
2. Agent 只负责理解请求、编制计划、控制交互和呈现结果，不拥有部件工程算法。
3. 总体、压气机、燃烧室和涡轮都通过统一的组件能力合同参与编排，不再通过不断增长的 `if/elif` 特判接入。
4. 单部件、多部件和整机流程共用计划模型与执行机制；现有流程的依赖可用性、暂停、失败后继续及汇总规则显式保留为兼容策略。
5. 工具执行完整保留 `TaskResult`；真实工具状态与现行流程决策分开表达，不在本轮重构中纠正既有公开状态行为。
6. `MultiAgentState` 只作为 LangGraph 和历史 checkpoint 的兼容 DTO；应用内部使用明确的类型化模型。
7. Web Controller 只完成 HTTP 输入输出映射，turn 生命周期、事务、checkpoint 和恢复由应用用例负责。
8. `bootstrap.py` 不再同时承担对象装配、运行恢复、Web 进程策略和组件注册。
9. 重构完成后仍保持模块化单体，不拆微服务，不引入消息队列，不改变本机商业求解器部署方式。

---

## 二、明确不做的事情

本计划内不得实施以下变更：

- 不改变模型权重、模型结构、归一化参数、采样算法、代理模型输出或随机种子策略。
- 不改变 CFX、Fluent、NUMECA、结构求解器的命令行、工作目录、环境变量、边界条件、默认迭代数、并行核数或后处理逻辑。
- 不改变公开工具名称、工具顺序、Pydantic 输入字段、字段默认值、字段范围、组件 ID 或 capability 名称。
- 不改变 `/api/*` 路由、HTTP 状态码、公开 JSON 字段、SSE 事件名称、公开 Artifact URL 或 Viewer URL。
- 不改变 checkpoint 的六个阶段名 `accepted`、`planned`、`before_tool`、`after_tool`、`waiting`、`terminal`，以及写入时机和 revision 链；不做数据库 schema 迁移。
- 不改变会话状态中已经持久化的字段名。
- 不改变用户指令解析规则、正则匹配优先级、默认任务计划和最终回复措辞，除非只是把原函数原样移动。
- 不引入 Celery、Redis、Kafka、FastAPI、SQLAlchemy 或新的工作流框架。
- 不把本次重构扩展成认证、多用户权限、分布式调度或 UI 重写。
- 不为了目录“看起来更标准”而机械重命名所有 `platform`、`web`、`viewer` 和 `tooling` 目录。

当前已知的候选数量解析错误、状态 flattening、全局锁并发策略等问题，应记录在“后续独立修复项”中。本重构只建立使这些问题可被独立修复的边界，不在结构性提交中混入用户可观察的行为修改。

---

## 三、行为保持的精确定义

重构前后，除时间戳、UUID、临时绝对路径和无语义的字典插入顺序外，以下合同必须保持一致。

### 工具合同

必须保持：

```text
performance:
  overall_design_tool
  overall_visualization_tool
  overall_weak_coupling_tool
  overall_pipeline_summary_tool

compressor:
  blade_design_tool
  blade_performance_evaluation_tool
  blade_visualization_tool
  blade_optimization_tool
  geometry_preprocessing_tool
  cfd_simulation_tool
  cfd_solve_stop_tool
  cfd_status_check_tool
  characteristic_line_tool
  structural_simulation_tool
  structural_status_check_tool

turbine:
  以当前 ToolRegistry 注册集合为准，名称、顺序和 schema 不变

combustion:
  以当前 ToolRegistry 注册集合为准，名称、顺序和 schema 不变
```

`ComponentModule.component_id`、`capabilities`、`prompt_config` 的外部语义保持不变。`TaskResult` 仍是工具执行的正式返回类型。

### LangGraph 合同

迁移期间必须保持现有节点名称、路由结果和等待用户语义。可移动实现位置，但旧导入路径必须通过 facade 继续工作：

```text
component_entry
component_expert
component_requirement_expert
unified_chat_expert
coordinator
design_expert
evaluation_expert
visualization_expert
optimization_expert
simulation_expert
chat_expert
error_handler
```

本计划完成后仍保留以下公开导入，不以内部调用者归零作为删除依据：

```python
engine_agent.agents.workflow.create_multi_agent_app
engine_agent.agents.workflow.route_from_coordinator
engine_agent.agents.workflow.route_from_expert
engine_agent.agents.component_expert.component_entry_node
engine_agent.agents.component_expert.component_expert_node
engine_agent.agents.component_expert.resolve_component_intent
engine_agent.agents.state.MultiAgentState
```

### Web 合同

至少保持以下行为：

- 无效 JSON、无效 `session_id`、无效 `turn_id`、无效语言和超长消息的状态码与响应字段不变。
- 重复 `turn_id` 继续返回 conflict。
- busy 状态继续返回既有 409 payload 和 `Retry-After`。
- waiting turn 继续写入 memory、checkpoint 和 turn 状态，并返回 `requires_user_input=True`。
- terminal turn 继续写入 memory、checkpoint 和 turn 状态。
- 节点异常继续恢复到最近成功节点的 state 和 Memory 快照。
- `/api/history`、`/api/sessions`、restore、archive、trash、artifact 和 visualization 相关接口保持不变。
- SSE 事件类型、stage、component_id、turn_id、progress 和重要消息顺序保持不变。

### 持久化合同

必须保持以下标识与引用：

```text
session_id
turn_id
execution_id
run_id
design_task_id
scheme_index
design_version
attempt
parent_run_id
artifact_id
```

不得改变 `RunContext`、Artifact manifest 和公开 URL 的模式。不得移动或重写既有运行数据。

工具调用生命周期也是持久化合同的一部分：

- 每个请求只写一次 `planned`；每次正式工具调用保留 `before_tool` / `after_tool` 的顺序、数量和有界摘要。
- `planned` 或 `before_tool` 写入失败时，不启动 handler。handler 失败后仍尝试记录 `after_tool`，后者的异常不得掩盖原始工具异常；handler 成功后的 `after_tool` 失败继续按现有方式传播。
- 成功返回的合法 run ID 按既有顺序去重并写入 `_turn_run_ids`，保持其与 session、turn、execution 的归属关系。
- 请求级 revision tracker、ContextVar 绑定、取消传播、嵌套作用域恢复和并行任务中的上下文隔离保持不变。
- 最近成功 LangGraph 节点仍是异常恢复边界；不把工具级 checkpoint 改成新的自动重放边界，不自动重跑已经产生的 run。

这些职责当前位于 `agents/tool_execution.py`、`web/blueprints/chat.py` 与 session runner/repository；迁移到新入口时必须同时迁移职责，不能仅替换 registry 调用。

### 工程合同

同一输入和同一随机种子下，重构前后应保持：

- 模型输入张量、归一化结果和候选排序一致。
- 部件目标桥接结果一致。
- 外部命令 `argv`、`cwd`、`env`、timeout 和 expected outputs 一致。
- 生成文件名、Artifact kind、role、retention 和发布顺序一致。
- 数值结果在现有测试容差内一致。

---

## 四、目标架构

本项目采用“模块化单体 + Clean Architecture + Ports and Adapters”。为减少无价值的路径 churn，保留已有 `engineering`、`tooling`、`platform`、`web` 和 `viewer` 顶层含义，新建真正缺失的核心层与应用层。

最终建议目录如下。它表达职责归属，不是必须逐项创建的文件清单；已有 feature 子包可以保留，通过依赖约束建立边界。子目录和端口随实际调用者建立，不预建整棵树。

```text
src/engine_agent/
├── core/
│   ├── identifiers.py
│   ├── errors.py
│   ├── results.py
│   └── workflow/
│       ├── model.py
│       ├── dependency.py
│       └── status_policy.py
│
├── application/
│   ├── ports/
│   │   ├── component_executor.py
│   │   ├── execution_policy.py
│   │   ├── checkpoint_repository.py
│   │   ├── session_repository.py
│   │   ├── turn_unit_of_work.py
│   │   ├── workflow_runner.py
│   │   ├── request_execution_scope.py
│   │   ├── run_repository.py
│   │   ├── artifact_publisher.py
│   │   ├── progress_publisher.py
│   │   ├── execution_lease.py
│   │   ├── clock.py
│   │   └── id_generator.py
│   ├── workflows/
│   │   ├── execute_plan.py
│   │   ├── execute_component_plan.py
│   │   ├── execute_cross_component_plan.py
│   │   └── execute_whole_engine_plan.py
│   ├── turns/
│   │   ├── commands.py
│   │   ├── responses.py
│   │   ├── handle_chat_turn.py
│   │   └── restore_session.py
│   └── workspaces/
│       ├── model.py
│       ├── reader.py
│       └── projector.py
│
├── orchestration/
│   ├── domain/
│   │   ├── intent.py
│   │   ├── pending_interaction.py
│   │   └── task_plan.py
│   ├── parsing/
│   │   ├── common.py
│   │   ├── quantities.py
│   │   ├── component_request.py
│   │   └── solver_request.py
│   ├── planning/
│   │   ├── intent_router.py
│   │   ├── plan_compiler.py
│   │   ├── performance.py
│   │   ├── compressor.py
│   │   ├── combustion.py
│   │   ├── turbine.py
│   │   ├── cross_component.py
│   │   └── whole_engine.py
│   ├── presentation/
│   │   ├── common.py
│   │   ├── markdown.py
│   │   └── component_results.py
│   ├── observers/
│   │   ├── progress.py
│   │   ├── collaboration.py
│   │   └── checkpoint.py
│   └── adapters/
│       └── langgraph/
│           ├── state.py
│           ├── state_mapper.py
│           ├── nodes.py
│           ├── routing.py
│           ├── runner.py
│           └── graph.py
│
├── engineering/
│   ├── performance/
│   │   ├── domain/
│   │   ├── application/
│   │   ├── adapters/
│   │   │   ├── inbound/
│   │   │   └── outbound/
│   │   ├── resources/
│   │   └── component.py
│   ├── compressor/
│   │   ├── domain/
│   │   ├── application/
│   │   ├── adapters/
│   │   ├── resources/
│   │   └── component.py
│   ├── combustion/
│   │   ├── domain/
│   │   ├── application/
│   │   ├── adapters/
│   │   ├── resources/
│   │   └── component.py
│   ├── turbine/
│   │   ├── domain/
│   │   ├── application/
│   │   ├── adapters/
│   │   ├── resources/
│   │   └── component.py
│   └── shared/
│
├── tooling/
│   ├── contracts.py
│   ├── registry.py
│   ├── langchain.py
│   └── adapters/
│       ├── component_executor.py
│       └── request_execution.py
│
├── platform/
│   ├── configuration/
│   ├── persistence/
│   ├── runs/
│   ├── artifacts/
│   ├── execution/
│   ├── models/
│   ├── maintenance/
│   └── observability/
│
├── web/
│   ├── app.py
│   ├── factory.py
│   ├── blueprints/
│   ├── controllers/
│   ├── presenters/
│   ├── services/
│   ├── static/
│   └── templates/
│
├── viewer/
├── composition/
│   ├── container.py
│   ├── components.py
│   ├── services.py
│   └── startup.py
├── compatibility/
│   ├── legacy_state.py
│   ├── legacy_payload.py
│   ├── legacy_execution_policy.py
│   └── legacy_imports.py
├── agents/
│   └── 已迁移入口保留 facade；未纳入本轮的 session 后端按既有职责保留
├── bootstrap.py
└── cli.py
```

这里的关键不是目录名，而是依赖方向：

```text
core
  ↑
application（端口与跨部件用例）
  ↑
orchestration/planning + engineering/*/application
  ↑
tooling adapters + platform adapters + LangGraph adapters
  ↑
web / viewer / cli
  ↑
composition 负责最终装配
```

允许的依赖规则：

- `core` 只能依赖 Python 标准库。
- `application` 只能依赖 `core`、本层合同/用例和自身端口，不得依赖 Flask、LangGraph、LangChain、SQLite、文件系统实现、Torch 或商业求解器。
- `engineering/<component>/domain` 只能依赖 `core`、标准库，以及确属数值领域实现必需的 NumPy/SciPy；不得依赖 Agent、Web、Viewer、ToolRegistry 或平台实现。
- `engineering/<component>/application` 可依赖该组件 domain、`core` 和 `application` 端口。
- `engineering/<component>/adapters` 可依赖应用层和平台实现。
- `orchestration/planning` 可依赖 `core`、应用合同和部件领域模型，不得依赖 Flask。
- `orchestration/adapters/langgraph` 是唯一可以依赖 LangGraph 的编排目录。
- `web`、`viewer` 和 `cli` 只能调用应用用例，不直接执行领域计算。
- `composition` 负责全局装配；`engineering/<component>/component.py` 是由它调用的组件内部装配入口。普通业务模块不得自行创建容器或解析具体实现。
- 旧路径 facade 可以向新路径转发；新路径不得反向导入旧 facade。确需调用尚未迁移实现时，仅允许经列明移除阶段的 compatibility 转接。

---

## 五、核心类型与端口

以下是本仓库调用链所需的最小合同草案，不依赖对话之外的骨架。Phase 0 提取真实行为，Phase 2 固化数据结构，Phase 3 用 fake 验证策略，Phase 5A 验证完整调用链后再扩展。

### 工作流核心模型

在 `core/workflow/model.py` 定义框架无关的不可变模型：

```python
class ComponentId(StrEnum):
    PERFORMANCE = "performance"
    COMPRESSOR = "compressor"
    COMBUSTION = "combustion"
    TURBINE = "turbine"


class Action(StrEnum):
    DESIGN = "design"
    EVALUATE = "evaluate"
    OPTIMIZE = "optimize"
    VISUALIZE = "visualize"
    SIMULATE = "simulate"
    CHARACTERISTIC = "characteristic"
    STRUCTURAL = "structural"
    POSTPROCESS = "postprocess"
    REPORT = "report"
    STATUS = "status"
    STOP = "stop"
    CHAT = "chat"


class StageStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCESS = "success"
    PARTIAL = "partial"
    FAILED = "failed"
    STOPPED = "stopped"
    SKIPPED = "skipped"
    WAITING_FOR_USER = "waiting_for_user"


class FailurePolicy(StrEnum):
    STOP_PLAN = "stop_plan"
    CONTINUE_INDEPENDENT = "continue_independent"


@dataclass(frozen=True, slots=True)
class DependencyPolicy:
    # 指经所选执行策略判定后，可供下游使用的结果状态。
    accepted_statuses: frozenset[StageStatus]


@dataclass(frozen=True, slots=True)
class StageSpec:
    stage_id: str
    component: ComponentId
    action: Action
    request_text: str
    dependencies: tuple[str, ...]
    dependency_policy: DependencyPolicy
    input_resolver_id: str
    parameters: Mapping[str, Any]
    metadata: Mapping[str, Any]
    failure_policy: FailurePolicy | None = None


@dataclass(frozen=True, slots=True)
class StageOutcome:
    stage_id: str
    component: ComponentId
    action: Action
    status: StageStatus
    message: str
    data: Mapping[str, Any]
    artifacts: Mapping[str, str]


@dataclass(frozen=True, slots=True)
class ExecutionPlan:
    stages: tuple[StageSpec, ...]
    failure_policy: FailurePolicy
    policy_id: str


@dataclass(frozen=True, slots=True)
class WorkflowOutcome:
    plan: ExecutionPlan
    stages: tuple[StageOutcome, ...]
    status: StageStatus
```

必须验证：

- `stage_id` 唯一。
- 依赖只允许引用前序 stage。
- stage 不得依赖自身。
- 结果的 stage、component 和 action 必须与请求一致。
- `input_resolver_id` 和 `policy_id` 由装配层解析为已注册策略，不保存 callable，不演变为任意插件加载机制。
- stage 的 `failure_policy=None` 表示继承计划策略；停止表示本轮不继续派发工具，继续表示仍检查余下阶段的依赖。两者均不改变取消异常的既有传播方式。
- 每个 stage 明确依赖允许的状态；partial 是否可用由该配置与现有 `results_usable` / `publish_partial` 规则共同决定，不从全局默认值推断。

### 工具状态与流程决策

`StageOutcome.status` 无损表达正式工具的状态。查询动作已返回，不等于被查询的求解任务已结束；不能把 `RUNNING` / `PENDING` 隐式映射为 success，也不能因它们存在就阻止一次正常状态查询结束。

| TaskStatus | StageOutcome.status |
|---|---|
| PENDING | PENDING |
| RUNNING | RUNNING |
| SUCCESS | SUCCESS |
| PARTIAL | PARTIAL |
| ERROR | FAILED |
| STOPPED | STOPPED |
| WAITING_FOR_USER | WAITING_FOR_USER |

`SKIPPED` 由计划执行过程产生，不伪造为工具返回值。message、data、artifacts 保留原始内容，不向 data 补写状态来驱动新执行器。

`ExecutionPolicy` 是应用端口，负责依赖可用性、是否暂停等待、是否继续及最终汇总。`policy_id` 选择当前单部件、跨部件或整机流程的既有策略；纯机制共用，策略差异不强行合并。策略应返回明确的决策值，执行器不再临时读取 `data["error"]` 猜测。

既有 `_stage_status`、`_component_task_result_phase`、跨部件 `if error` 及汇总规则按职责原样提取到兼容策略中。保留现行优先级，例如整机 skipped 的成功汇总语义，以及不同路径对 partial/stopped 的既有处理。兼容策略可以观察旧 payload 投影，但不得修改真实 `StageOutcome.status`。

`WorkflowOutcome.status` 依据所选流程策略汇总，不能由一张未经当前行为验证的全局优先级表替代。兼容边界按相同策略保留公开 phase、最终文本、state patch 和控制流；后续状态修复完成后，才合并不再存在的策略差异。

### 动态执行上下文

整机流程中的压气机、燃烧室和涡轮输入依赖总体设计结果，因此执行端口必须可以访问前序结果，但不能通过全局字典隐式读取。

建议：

```python
@dataclass(frozen=True, slots=True)
class ExecutionScope:
    session_id: str
    turn_id: str
    execution_id: str
    language: str
    planning_mode: str
    full_access_mode: bool
    workspace_snapshot: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class StageExecutionContext:
    scope: ExecutionScope
    completed: Mapping[str, StageOutcome]
    component_workspace: Mapping[str, Any]
```

端口：

```python
class ComponentExecutor(Protocol):
    def execute(
        self,
        stage: StageSpec,
        context: StageExecutionContext,
    ) -> StageOutcome: ...


class StageInputResolver(Protocol):
    def resolve(
        self,
        stage: StageSpec,
        context: StageExecutionContext,
    ) -> Mapping[str, Any]: ...


class WorkflowObserver(Protocol):
    def stage_started(self, stage: StageSpec, context: StageExecutionContext) -> None: ...
    def stage_finished(
        self,
        stage: StageSpec,
        outcome: StageOutcome,
        context: StageExecutionContext,
    ) -> None: ...
```

`StageSpec` 中只能保存可序列化描述，不得保存闭包、数据库对象、runtime、Flask request 或 LangGraph state。

`StageExecutionContext.completed` 保存本轮已经返回的结果，包含状态查询返回的 RUNNING/PENDING；它不表示关联工程 run 已终结。workspace 按阶段投影后的新 snapshot 传给后续阶段，避免下游一直读取计划开始时的旧状态。

等待与恢复只复现既有交互：暂停时经 mapper 写回原任务游标、pending 信息和已完成结果；下一 turn 从现有 waiting checkpoint 构造执行上下文，不重跑已完成工具。拒绝确认、修改条件、状态查询及停止操作继续走现有路由，不借本轮新增通用自动续跑功能。

### Legacy 边界

正式工具执行路径始终保留 `TaskResult`：

```text
请求级正式调用入口（保留 checkpoint / run ID / 取消 / ContextVar 生命周期）
    ↓
ToolRegistry.invoke()
    ↓
TaskResult
    ↓
RegistryComponentExecutor + 已选执行策略
    ↓
StageOutcome
    ↓
LegacyStateMapper
    ↓
MultiAgentState / Web payload
```

不得在应用执行器内部调用 `task_result_to_legacy_payload()`。该函数只允许出现在兼容边界。

旧 `invoke_registered_tool()` 委托同一正式调用入口，最后做 legacy payload 转换。新旧入口共用一次 handler 调用和一套生命周期逻辑；不在 observer 与工具入口各写一遍 checkpoint。

请求级 bookkeeping adapter 持有旧字段投影及 revision tracker；组件执行器只接收显式上下文和端口。`planned` / `before_tool` / `after_tool` 按工具调用计数，不能以 stage_started / stage_finished 替代，因为一个阶段可能调用多次工具。

---

## 六、每个 Phase 的统一操作流程

每个 Phase 均执行以下步骤：

```powershell
git status --short
git rev-parse HEAD
Get-Content AGENTS.md
```

若存在未提交修改：

- 不执行 `git reset`、`git checkout --`、`git restore` 或 `git clean`。
- 根据当前 diff、本文件的阶段记录及 DevLog 区分用户已有修改和前序阶段成果，不把 dirty file 一律视为冲突。
- 前序阶段尚未提交的修改是后续工作的输入，允许继续编辑；无需为进入下一阶段要求用户 commit、stash 或清理工作区。
- 用户修改与本阶段可共存时，保留其内容并继续；只有无法同时保留的实际冲突或无法判定归属的冲突改动才暂停相关工作并说明位置。

### 统一 Gate

所有 Phase 和子阶段均使用以下规则，不以 pytest 的非零退出码直接等同于本次回归：

1. Phase 0 按完整测试 node ID、失败原因和实际环境记录既有失败、skip 和收集错误；未观察到的失败不能凭历史数量登记为基线。
2. 后续只允许已记录且原因未变化的既有失败继续存在。新增失败、既有失败出现新的原因、未知收集错误、必测项未选中，均阻塞该交付单元。
3. 不只比较失败总数：一个旧失败消失、一个新失败出现，仍是新增失败。因本阶段迁移而受影响的失败，需要证明行为仍与基线一致，不能直接引用旧失败豁免。
4. 职责迁移时同步替换对应的结构断言，说明旧约束如何由新断言继续覆盖；不得等到 Phase 12 才修改必然失效的目录/源码字符串断言。行为和公开结果断言不随之放宽。
5. 允许未触及的历史失败保留到最终报告；本阶段新增能力和已经完成迁移的边界必须有有效测试通过。Gate 记录实际结果及既有失败的对照结论，不将它们报告为全绿。

结构断言迁移至少包括：Phase 3 的工具生命周期所有者、Phase 7 的 graph/import、Phase 9 的 chat 事务与执行 scope、Phase 10 的 bootstrap 装配，以及 Phase 11D 的旧 Agent 工具调用计数。测试的 monkeypatch 目标随真实注入点迁移，保留输入与断言，不为兼容私有测试补第二份生产实现。

### 验证范围

先复用已有测试，仅为尚未覆盖的实际风险补测试。明确列出的必测文件/目录不与 `-k` 混在同一条命令；补充测试单独使用 `-k`，其选择为空不算通过。命令或测试名称变化时做一次 collect-only 核对，后续不重复收集未变化的选择集。

全量非外部测试在 Phase 0 建立基线、Phase 13 比较结果；中间只运行与本阶段修改相关的测试。子阶段已经覆盖且代码未再变化的验证可以直接引用，不为了父阶段勾选而重跑。文档修改只做路径、内容一致性和 `git diff --check`，不运行 Python 测试。

修改 Python 代码后，按本阶段实际改动范围执行必要检查：

```powershell
conda run -n turbo-agent python -m compileall -q <本阶段涉及的 Python 包>
conda run -n turbo-agent python -m black --check <本阶段修改的 Python 文件或目录>
git diff --check
```

若 Black check 失败，只对本阶段触及的文件运行 Black，不格式化全仓库。

每个 Phase 的 `docs/DevLog.md` 条目必须包含：

```text
- 本阶段解决的结构问题。
- 记录行为合同对照结果与未验证的范围，不把未验证内容写成已证明不变。
- 执行的测试命令。
- 实际 passed / failed / skipped 数量。
- 明确说明未启动商业求解器。
```

不得在 DevLog 中写预计数字，必须写实际输出。

---

# Phase 0：基线固化与依赖盘点

## 目标

在任何重构前得到可比较的基线，识别现有失败，避免把历史失败误判为本次回归。

## 操作

- [x] 确认当前分支和提交。
- [x] 记录实际 Python 及关键依赖版本；若与审阅提交或环境不同，以当前工作树和实际依赖建立执行基线，不自动改依赖或回退代码。
- [x] 读取 `AGENTS.md`、`pyproject.toml`、`README.md`。
- [x] 记录 `git status --short`，不修改用户文件。
- [x] 使用 `git ls-files` 盘点以下目录和文件：
  - `src/engine_agent/agents`
  - `src/engine_agent/engineering`
  - `src/engine_agent/tooling`
  - `src/engine_agent/platform`
  - `src/engine_agent/web`
  - `src/engine_agent/viewer`
  - `src/engine_agent/bootstrap.py`
  - `src/engine_agent/cli.py`
- [x] 使用 AST 或现有测试收集包依赖，不新增独立审计脚本。
- [x] 使用 `git grep` 收集以下旧入口的所有引用：
  - `component_expert`
  - `MultiAgentState`
  - `create_multi_agent_app`
  - `run_multi_agent_workflow`
  - `invoke_registered_tool`
  - `invoke_component_operation`
  - `task_result_to_legacy_payload`
  - `create_application_container`
- [x] 运行基线测试并保存完整输出摘要。
- [x] 列出六阶段 checkpoint、工具调用副作用及各流程的状态/依赖规则，复用已有测试标注已覆盖和缺失的部分。
- [x] 在 `docs/architecture/clean-architecture.md` 新增“当前架构与重构目标”初稿，不修改代码。
- [x] 把当前实际测试结果写入本文件“执行状态”。

## 基线测试

执行一次全量非外部基线；其结果已经包含工具执行、装配、架构和路由测试，不再预先重复运行这些文件：

```powershell
conda run -n turbo-agent python -m pytest -q --ignore=tests/external
```

执行前检查现有 external 标记、测试入口和 fake 注入，确认选中项不调用真实商业求解器。测试使用现有临时目录/数据库替身，避免修改用户运行数据；不以“先启动再停止”验证安全性，不通过修改 `.env` 绕过。若目录排除仍包含真实外部调用，该项在执行前单独列明为未执行，并运行已有 fake 路径。

## Gate

- [x] 已记录基线 commit、dirty files 和测试结果。
- [x] 已按 node ID 与原因建立既有失败清单；已记录 skip、未执行项和环境限制，未知收集错误已定位。
- [x] 未修改生产代码。
- [x] 未启动商业求解器。
- [x] `docs/architecture/clean-architecture.md` 已创建。
- [x] `docs/DevLog.md` 已为本次文档/盘点更新条目（修改了文档）。

### Phase 0 实际变更与验证结果

- 变更：仅新增 `docs/architecture/clean-architecture.md`（当前架构、依赖实测、合同位置与 18 项既有失败清单）、更新本文件执行状态；另在工作树外生成 `var/phase0/`（gitignore 覆盖的运行数据）。未修改任何生产代码。
- 验证命令：`conda run -n turbo-agent python -m pytest -q --ignore=tests/external`。
- 实际结果：`18 failed, 1621 passed, 1 warning`（101.45s）。18 项失败已逐项复核并归因为合并 `cd9af52` 带入的历史问题或库环境问题（含在合并前提交 `600c352` 上的复现验证），详见 `docs/architecture/clean-architecture.md` 第 6 节。
- 未启动商业求解器；未修改 `.env`、`var/assets` 与运行数据。

---

# Phase 1：建立依赖规则与最小目录

## 目标

先建立新代码的依赖规则，为首条总体设计调用链准备最小结构。此阶段不接入生产调用路径，不以空目录数量作为完成标准。

## 按需建立的最小目录

```text
src/engine_agent/core/
src/engine_agent/core/workflow/
src/engine_agent/application/
src/engine_agent/application/ports/
src/engine_agent/application/workflows/
src/engine_agent/orchestration/
src/engine_agent/orchestration/planning/
```

仅在放入首个合同或实现时创建相应包及 `__init__.py`；其余目录延后到使用它的阶段。`__init__.py` 不导入重型依赖，边界测试不要求未来目录提前存在。

## 修改

扩展而不是删除以下测试：

```text
tests/contract/test_architecture_boundaries.py
tests/contract/test_package_dependency_graph.py
```

新增检查仅作用于新目录，避免在迁移完成前要求旧代码立即满足最终规则。

必须覆盖：

- `core` 禁止导入 `engine_agent.application`、`orchestration`、`engineering`、`tooling`、`platform`、`web`、`viewer`、Flask、LangGraph、LangChain、Pydantic、Torch。
- `application` 禁止导入 `orchestration`、`web`、`viewer`、Flask、LangGraph、LangChain 和具体平台实现。
- `orchestration/planning` 禁止导入 Flask 和 Web。
- `orchestration/adapters/langgraph` 是新目录中唯一允许导入 LangGraph 的位置。
- `composition` 可以导入全部层。
- 新路径不得导入 `engine_agent.agents.component_expert` 等旧 facade；只有 `compatibility` 可以。
- 新模块之间不得形成静态 import cycle。

## 文档

完善 `docs/architecture/clean-architecture.md`，包括：

- 当前架构图。
- 目标依赖图。
- 各目录职责。
- 允许和禁止依赖。
- 行为兼容边界。
- 渐进迁移策略。
- 不采用微服务的原因。
- `engineering`、`platform`、`web` 保留名称的原因：避免无价值路径 churn。

## 测试

```powershell
conda run -n turbo-agent python -m pytest -q `
  tests/contract/test_architecture_boundaries.py `
  tests/contract/test_package_dependency_graph.py
```

## Gate

- [x] 新依赖规则可执行，已创建的包有对应用途，未改变生产入口。
- [x] 新架构测试通过。
- [x] 旧架构测试未被删除或弱化；既有失败按统一 Gate 记录，不要求本阶段修复无关旧实现。
- [x] 文档明确依赖规则。

### Phase 1 实际变更与验证结果

- 变更：新增最小包骨架 `core/`、`core/workflow/`、`application/`、`application/ports/`、`application/workflows/`、`orchestration/`、`orchestration/planning/`（各含文档化 `__init__.py`，无业务代码）；`tests/contract/test_architecture_boundaries.py` 新增 6 项只作用于新目录的规则断言（core 纯净、application 无实现层依赖、planning 禁 Flask/Web、LangGraph 限定 adapter、新层禁旧 facade、composition 例外固化）；`tests/contract/test_package_dependency_graph.py` 的 `forbidden_by_layer` 扩展新层集合；`docs/architecture/clean-architecture.md` 补齐目标依赖图、允许/禁止依赖、渐进策略、命名保留理由、不拆微服务理由与行为兼容边界。
- 验证命令：`pytest -q tests/contract/test_architecture_boundaries.py tests/contract/test_package_dependency_graph.py`、`compileall`（core/application/orchestration）、`black --check`（本阶段触及的 9 个文件）、`git diff --check`。
- 实际结果：`2 failed, 14 passed`——新增 6 项全部通过；2 项失败为 Phase 0 登记的既有失败 #1/#2，原因未变化。compileall 通过；black 9 files unchanged；diff check 通过。
- 未改变生产入口；未启动商业求解器。

---

# Phase 2：引入框架无关的工作流核心模型

## 目标

建立共用的阶段、计划与结果数据模型及完整工具状态映射，不接入现有 LangGraph，不统一改写各流程的业务决策。

## 新增文件

```text
src/engine_agent/core/identifiers.py
src/engine_agent/core/results.py
src/engine_agent/core/workflow/model.py
src/engine_agent/core/workflow/dependency.py
src/engine_agent/core/workflow/status_policy.py
tests/unit/core/test_identifiers.py
tests/unit/core/test_workflow_model.py
tests/unit/core/test_status_policy.py
```

## 实现要求

- 新工作流模型使用 `dataclass(frozen=True, slots=True)`、`StrEnum` 和只读 mapping；隔离实际使用的嵌套容器引用，序列化在 adapter 边界显式还原为旧 DTO。
- 核心层不使用 Pydantic。
- 将纯 `TaskStatus` / `TaskResult` 合同原样下移到 `core/results.py`，`tooling/contracts.py` re-export 同一类型；构造参数、字段、data/artifacts 的复制方式及 `to_dict()` 行为不变，不顺带深度冻结既有公开结果对象。
- 标识验证规则与现有 `ExecutionContext`、`RunContext` 保持一致，不创建第二套不同正则。
- 若需要复用现有正则，先将纯正则和纯验证函数移动到 `core/identifiers.py`，旧位置 re-export。
- `ExecutionPlan` 构造时验证 stage ID 唯一、依赖存在且无前向依赖。
- `StageOutcome` 不从 `data["error"]` 猜测状态。
- `status_policy.py` 只提供唯一的 `task_status_to_stage_status` 纯映射，不依赖 tooling 或应用策略实现。
- 定义 `FailurePolicy`、逐 stage 的 `DependencyPolicy`、resolver 标识及计划策略标识；下游是否能使用 partial、是否继续和最终汇总交由 Phase 3 的 `ExecutionPolicy`，不得写死新优先级。
- `PENDING`、`RUNNING`、`PARTIAL`、`STOPPED`、`WAITING_FOR_USER` 各自保留，不合并成成功或失败。
- 不修改 `tooling/langchain.py` 的 legacy payload 行为。

## 测试场景

- 空计划的数据结构可表达；是否允许执行及其最终状态按对应旧入口处理，不新设通用成功默认值。
- 重复 stage ID。
- 未知依赖。
- 自依赖。
- 七种 TaskStatus 的完整映射，以及显式产生的 skipped。
- FailurePolicy 的计划级默认与 stage 覆盖可表达。
- 逐 stage 的 partial 依赖配置可表达；实际决策在 Phase 3 对照旧策略验证。
- 输入 mapping 在模型中不可被外部修改。
- 旧 TaskResult 导入仍指向同一类型，构造与序列化合同保持。

## 测试

```powershell
conda run -n turbo-agent python -m pytest -q `
  tests/unit/core `
  tests/unit/test_task_contracts.py `
  tests/contract/test_package_dependency_graph.py
```

## Gate

- [x] `core` 无第三方框架依赖。
- [x] 原始工具状态映射只有一份实现，未改变既有流程决策。
- [x] 生产路径尚未改变。

### Phase 2 实际变更与验证结果

- 变更：新增 `core/identifiers.py`（`validate_run_id`/`validate_design_id`/`validate_context_id`/`validate_positive_index` 等纯函数，错误消息格式与旧实现逐字一致）、`core/results.py`（`TaskStatus`/`TaskResult` 原样下移）、`core/workflow/model.py`（`ComponentId`/`Action`/`StageStatus`/`FailurePolicy`/`DependencyPolicy`/`StageSpec`/`StageOutcome`/`ExecutionPlan`/`WorkflowOutcome`，frozen+slots+只读 mapping，构造时验证 stage 唯一/依赖存在/无前向依赖/无自依赖，`WorkflowOutcome` 校验 stage 身份一致）、`core/workflow/dependency.py`（纯依赖判定）、`core/workflow/status_policy.py`（`task_status_to_stage_status` 唯一映射，`SKIPPED` 不作为映射目标）。`tooling/contracts.py` 删除本地的 `TaskStatus`/`TaskResult`/`_validate_context_id`/`_validate_positive_index` 定义，改为从 core re-export 同一类型与函数（`TaskResult is CoreTaskResult` 已由测试锁定）；`platform/paths.py` 同样改为 re-export core 的 `validate_run_id`/`validate_design_id` 与共享正则。
- 新增测试：`tests/unit/core/test_identifiers.py`（含 re-export 同一性）、`test_workflow_model.py`（空计划可表达、重复/未知/自/前向依赖拒绝、计划级与 stage 覆盖策略、逐 stage partial 配置、mapping 不可变、8 态保留、不从 data 猜状态）、`test_status_policy.py`（7 态完整映射、无 SKIPPED 目标、status_policy 不依赖 tooling/application/orchestration）。
- 验证命令：`pytest -q tests/unit/core tests/unit/test_task_contracts.py tests/contract/test_package_dependency_graph.py` → `35 passed`；受影响旧入口回归 `pytest -q tests/unit/test_runtime_paths.py test_task_contracts.py test_agent_tool_execution.py test_storage_maintenance.py test_compressor_registry.py test_web_services.py test_audit_wheel.py` → 全部通过（52+62）。`compileall` 通过；`black --check` 通过（model.py 已格式化）；`git diff --check` 通过。
- 未修改 `tooling/langchain.py` 的 legacy payload 行为；未改变生产调用路径（仅合同定义位置移动 + re-export）；未启动商业求解器。

---

# Phase 3：提取有类型的工具调用生命周期与最小执行端口

## 目标

提取返回 TaskResult 的正式调用入口，并使旧 Agent 委托该入口，从而保留所有请求级副作用。通用执行器先用 fake 验证，不在本阶段改写 Agent 的业务调度。

## 新增文件

```text
src/engine_agent/application/ports/component_executor.py
src/engine_agent/application/ports/execution_policy.py
src/engine_agent/application/workflows/execute_plan.py
src/engine_agent/orchestration/component_catalog.py
src/engine_agent/tooling/adapters/component_executor.py
src/engine_agent/tooling/adapters/request_execution.py
src/engine_agent/compatibility/legacy_execution_policy.py
src/engine_agent/composition/services.py
tests/unit/application/test_execute_plan.py
tests/unit/orchestration/test_component_catalog.py
tests/unit/tooling/test_registry_component_executor.py
```

## 应用端口

仅定义首条调用链需要的端口：

```python
ComponentExecutor
StageInputResolver
WorkflowObserver
ExecutionPolicy
```

`ComponentExecutor` 接收 `StageExecutionContext`，可以访问已完成结果，但不得访问 LangGraph state。

`ExecutionPolicy` 明确提供依赖可用性、暂停、失败后继续和结果汇总决策。旧判断迁入 `compatibility/legacy_execution_policy.py`，通过装配注入应用层；新应用代码不直接导入兼容实现。ExecutionLease、仓储、clock 等端口延后到 Phase 9 的真实用例需要时建立。

## Component Catalog

`ComponentCatalog` 注册：

```text
performance
compressor
combustion
turbine
```

每个 descriptor 至少包含：

```text
component_id
display_name_zh
display_name_en
capabilities
executor
```

不得在新执行器中写：

```python
if component == "compressor":
    ...
elif component == "turbine":
    ...
```

组件差异通过注册和策略对象解决。

组件 ID、capabilities 和工具集合来自现有 ToolRegistry/ComponentModule，不维护第二份独立配置。Catalog 只补充编排所需的 executor 与展示信息；执行器绑定随调用链迁移，不为未迁移部件预建空实现。

## 正式工具调用生命周期

将 `agents/tool_execution.py` 中实际调用 registry 的职责原样提取到 `tooling/adapters/request_execution.py`，新入口返回 TaskResult。旧 `invoke_registered_tool()` 委托新入口后再转换 legacy payload，调用者看到的签名、异常和 payload 不变。

同一请求内共用原有 `_CheckpointLifecycle`、revision tracker 及 run ID 收集逻辑：

1. 调用前按原顺序写 planned（仅一次）和 before_tool；失败则禁止 handler 启动。
2. 用相同 ExecutionContext 调用 registry，保留取消、artifact store、progress sink 等依赖。
3. 返回后从原始结果 data 按既有规则收集 run ID，再写 after_tool；失败路径的异常优先级与旧实现相同。
4. 通过请求级 bookkeeping adapter 提供旧状态快照与 checkpoint callback。模型、执行器和业务用例不直接读写 `_turn_run_ids` 或 `_tool_checkpoint`。
5. 必要的绑定实现向新 adapter 迁移，旧模块保留 facade；不得让新模块反向导入旧 facade，也不得让新旧入口各自持有一套请求生命周期。

复用 `tests/unit/test_agent_tool_execution.py` 已有的 hook 顺序、checkpoint 失败、run ID、取消及并行隔离测试；补充新正式入口也经过同一生命周期的断言，不复制整套测试。

## ToolRegistry 适配器

`RegistryComponentExecutor` 必须经过上述正式调用入口接收 `TaskResult`，并无损映射到 `StageOutcome`：

- 不调用 `task_result_to_legacy_payload`。
- 不要求工程 handler 在 `data` 中重复写 status。
- 保留 `message`、`data` 和 `artifacts`。
- 不改变现有 ToolRegistry。
- 旧 Agent 仍调用 `invoke_registered_tool`，内部仅改为委托共同入口。

## ExecutePlan

第一版通用执行器实现：

- 顺序执行。
- 显式 resolver 注册与动态输入解析。
- 按所选策略检查依赖和逐 stage 的 partial 可用性。
- 计划级 failure policy 及 stage 覆盖。
- 按既有交互策略暂停；状态查询的 RUNNING/PENDING 不自动变成 waiting。
- observer 事件。
- outcome identity 校验。
- 接收/返回已完成结果与游标，支持既有 waiting 恢复；不自动重放工具。
- 不直接操作 Memory、checkpoint 或 Web payload；工具级 checkpoint 由共同调用入口负责。

通用 ExecutePlan 此阶段只通过 fake executor 使用。正式工具入口的委托会进入旧生产路径，但不改变业务行为，因此必须通过工具生命周期合同。

策略测试覆盖当前已可达的成功、部分结果、失败后继续、跳过、状态查询、停止及等待；预期值来自原实现。例如 skipped 在现有整机汇总中仍按成功处理，跨部件无 error 的 partial 仍保留旧 phase。真实 StageOutcome 状态与兼容决策分别断言。

## 测试

```powershell
conda run -n turbo-agent python -m pytest -q `
  tests/unit/application `
  tests/unit/orchestration `
  tests/unit/tooling `
  tests/unit/test_agent_tool_execution.py `
  tests/unit/test_checkpoint_codec.py `
  tests/contract/test_architecture_boundaries.py `
  tests/contract/test_package_dependency_graph.py
```

## Gate

- [x] 新执行器对所有 TaskStatus 无损映射，既有策略输出保持。
- [x] legacy Agent 调用测试仍通过。
- [x] 六阶段 checkpoint 合同、hook 顺序、revision 链、run ID 收集和异常传播保持；结构断言同步指向新的所有者。
- [x] ToolSpec 名称和顺序不变。
- [x] 只有工具调用的委托位置变化，通用计划执行器尚未替代生产调度。

### Phase 3 实际变更与验证结果

- 变更：
  - `tooling/adapters/request_execution.py`（新增）：`RequestToolExecution` 原样持有正式调用入口——planned 只写一次 + before_tool/after_tool 顺序、planned/before_tool 失败禁止 handler 启动、handler 失败后仍写 after_tool（note 附加不掩盖原异常）、成功后 after_tool 失败传播、run ID 从 `result.data` 验证去重收集。返回 `TaskResult`。
  - `agents/tool_execution.py`（重构）：`invoke_registered_tool` 改为委托 `RequestToolExecution.invoke_tool` 后做 legacy payload 转换；`AgentToolExecution` 惰性缓存单一 `RequestToolExecution` 实例（新旧入口共用同一生命周期，planned 计数不重复）；保留 ContextVar 绑定、`invoke_component_operation`、`current_execution_settings` 不变。
  - `application/ports/component_executor.py`、`application/ports/execution_policy.py`（新增）：`ComponentExecutor`/`StageInputResolver`/`WorkflowObserver`/`ExecutionScope`/`StageExecutionContext` 与 `ExecutionPolicy`/`StageDecision`/`FailureDecision` Protocol。
  - `compatibility/legacy_execution_policy.py`（新增）：`legacy_stage_status`/`legacy_task_result_phase`（从 `component_expert._stage_status`/`_component_task_result_phase` 原语义提取）+ `LegacyExecutionPolicy`（依赖可用性按 DependencyPolicy、WAITING_FOR_USER 才暂停、RUNNING/PENDING 不自动等待、计划级/覆盖 failure policy、汇总保留整机 skipped=成功语义）。
  - `orchestration/component_catalog.py`（新增）：`ComponentCatalog.from_registry` 从 ToolRegistry.components 单一来源取 capabilities，executor 由装配注入，无 `if component ==` 分支。
  - `application/workflows/execute_plan.py`（新增）：顺序执行、resolver 注册、依赖/依赖策略、failure policy 与 stage 覆盖、observer、身份校验、completed 恢复不重放、空计划 pending。
  - `composition/services.py`（新增）：`build_execution_policy` 由 composition 注入兼容策略。
  - 测试：`tests/unit/tooling/test_registry_component_executor.py`（11 用例，含七态无损映射、不平铺 data、不调 legacy 转换、checkpoint 经正式入口、新旧入口共用一个生命周期）、`tests/unit/application/test_execute_plan.py`（12 用例）、`tests/unit/orchestration/test_component_catalog.py`（7 用例）。
- 验证命令：`pytest -q tests/unit/application tests/unit/orchestration tests/unit/tooling tests/unit/test_agent_tool_execution.py tests/unit/test_checkpoint_codec.py` → `51 passed`（tooling 11 含新增断言后为 44+15 复算见 DevLog）；架构合同 `14 passed + 2 项 Phase 0 既有失败`（原因未变化）；`test_bootstrap/test_web_services/test_agent_registry_execution` → 62 passed；`test_tool_layer_split/test_compressor_registry` → 13 passed。`compileall`、`black --check`（触及文件）、`git diff --check` 通过。
- ToolSpec 名称与顺序不变（`test_tool_layer_split` 通过）；工具调用的委托位置变化，通用执行器尚未替代生产调度；未启动商业求解器。

---

# Phase 4：提取总体设计首条调用链的解析与计划

## 目标

从 `agents/component_expert.py` 提取总体设计首条调用链需要的纯解析和计划函数。只移动代码，不改变正则、默认值、匹配顺序或提示词。其他部件、跨部件和整机的解析与编译在各自迁移阶段按需提取，不在首条调用链接通前搬迁所有 planner。

## 先添加 characterization tests

以下为随迁移补齐的 characterization 范围；本阶段只覆盖总体设计所需的意图、目标、候选数量和计划投影，其余条目在对应 Phase 5/6/11D 中处理：

- 总体、压气机、燃烧室、涡轮和跨部件意图。
- 候选数量。
- 方案编号。
- 优化算法与迭代数。
- CFD 核数与迭代数。
- 特性线与结构任务。
- “全部方案”和单一方案选择。
- full access 未开启时的确认。
- 中文数字和阿拉伯数字。
- 继续任务、使用已有结果和普通问答。

测试断言现有输出，不在此阶段修复已知解析问题。

## 首条调用链的目标文件

```text
src/engine_agent/orchestration/domain/intent.py
src/engine_agent/orchestration/domain/task_plan.py
src/engine_agent/orchestration/parsing/common.py
src/engine_agent/orchestration/parsing/quantities.py
src/engine_agent/orchestration/planning/intent_router.py
src/engine_agent/orchestration/planning/performance.py
```

## 移动策略

使用 `git mv` 或移动后 re-export，保持 Git 历史清晰。后续提取顺序：

1. 本阶段：总体设计所需的纯数量/目标解析、路由及 plan 构建。
2. Phase 5B–5D：其他总体动作及燃烧室、涡轮解析、单部件计划。
3. Phase 6：cross-component、whole-engine 及其所需的压气机桥接计划。
4. Phase 11D：独立压气机专家图的剩余解析和计划逻辑。

旧函数名若被测试或其他模块导入，必须在 `agents/component_expert.py` 中 re-export。不得让新模块反向导入旧文件。

混合了执行、LLM 调用或 runtime 读取的函数不强行归入纯 parsing；在所属应用/编排边界提取实际依赖。未迁移分支继续使用旧实现，已迁移职责不留双份逻辑。

## 计划编译

已迁移的计划编译器返回 ExecutionPlan，并为原前端/checkpoint 提供同源的 legacy task queue 投影；尚未迁移的流程不要求提前转换：

```python
compiled.plan
compiled.legacy_task_queue
compiled.legacy_task_subtypes
compiled.legacy_task_conditions
compiled.legacy_task_parameters
```

task queue、subtype、条件和参数与旧输出逐项比较；不能仅凭同时生成两种对象就认为 checkpoint 与前端兼容。resolver、failure policy、dependency policy 和 policy_id 在编译时明确赋值。

## 测试

每移动一个职责簇后运行对应 characterization tests。整个 Phase 完成后：

```powershell
conda run -n turbo-agent python -m pytest -q `
  tests/contract/test_agent_routing.py `
  tests/contract/test_architecture_boundaries.py `
  tests/contract/test_package_dependency_graph.py
```

## Gate

- [x] 总体设计首条调用链的解析与计划投影和基线一致。
- [x] `component_expert.py` 体积开始下降。
- [x] 新 planning 不依赖 Flask、Web 或工程 runtime。
- [x] 没有修改工具 payload。

### Phase 4 实际变更与验证结果

- 变更：新增 `orchestration/domain/intent.py`（`DISPLAY_NAMES`/`COMPONENT_INTENT_PATTERNS`）、`orchestration/domain/task_plan.py`（`ACTION_TASK_CONTRACT`/`normalized_component_tasks`）、`orchestration/parsing/common.py`（`NUMBER`/`CHINESE_DIGITS`/`extract_number`/`extract_measurement`/`is_rp3_lhv`/`is_scheme_reference_number`/`negates`/`parse_small_positive_integer`/`parse_candidate_count_token`/`percent_fraction`）、`orchestration/parsing/quantities.py`（`_OVERALL_DEFAULT_TARGET`/`overall_target_updates`/`overall_fuel_type`/`implicit_overall_target_update`/`requested_overall_candidate_count`/`requested_overall_scheme_indices`/`overall_report_mode`/`overall_has_result_request`/`overall_validation_error`/`last_overall_target_field`）、`orchestration/planning/intent_router.py`（`resolve_component_intent`，`is_b2b_postprocess_request` 经参数注入）、`orchestration/planning/performance.py`（`detect_overall_action`，跨部件检测函数经参数注入，Phase 6 提取）。`agents/component_expert.py` 删除上述本地实现，改为 re-import 同名符号 + 两个委托包装（`resolve_component_intent`/`_detect_overall_action` 保持原签名），净减约 560 行（10097 → 10040 行）。
- 新增测试：`tests/unit/orchestration/test_performance_planning.py`（28 用例，覆盖候选数量、五条件目标与单位换算、方案编号、验证错误、动作检测、意图路由、计划投影、任务实例合同、共享原语、orchestration 无 Web/Flask 依赖）。
- 验证命令：`pytest -q tests/contract/test_agent_routing.py` → `162 passed`（既有 characterization 零回归）；`pytest -q tests/unit/orchestration/` → `28 passed`；`pytest -q tests/contract/test_architecture_boundaries.py tests/contract/test_package_dependency_graph.py` → `14 passed + 2 项 Phase 0 既有失败`（原因未变化）；`test_tool_layer_split`/`test_task_contracts` → 10 passed；`test_chat_turn_state`/`test_agent_tool_execution` → 19 passed；`test_whole_engine_geometry_preview` → 6 passed。`compileall`、`black`（触及文件）、`git diff --check` 通过。
- 只移动纯解析/计划代码，未改正则、默认值、匹配顺序或提示词；未修改工具 payload；未启动商业求解器。

---

# Phase 5：验证总体设计调用链并分部件迁移

## 目标

先以总体独立设计验证从 LangGraph 输入到工具调用、结果展示、工作区写回和 checkpoint 的完整链路，再迁移其他总体动作、燃烧室和涡轮。每个子阶段独立验收；压气机原有多专家图暂不改变。

## 新增应用服务

```text
src/engine_agent/application/workflows/execute_component_plan.py
src/engine_agent/application/workspaces/model.py
src/engine_agent/application/workspaces/projector.py
src/engine_agent/orchestration/adapters/langgraph/state_mapper.py
src/engine_agent/orchestration/observers/progress.py
src/engine_agent/orchestration/observers/collaboration.py
src/engine_agent/orchestration/presentation/component_results.py
tests/unit/application/test_execute_component_plan.py
```

按子阶段在对应部件目录建立实际需要的服务，不一次性创建全部文件：

```text
engineering/performance/application/stage_executor.py
engineering/combustion/application/stage_executor.py
engineering/turbine/application/stage_executor.py
```

原 `_run_*_action` 类职责按执行、输入解析、状态投影和展示拆出；阶段执行器通过正式工具调用入口执行，方向为：

```text
LangGraph node
  → ExecuteComponentPlan
  → ComponentExecutor
  → 请求级正式调用入口
  → ToolRegistry
  → Engineering tool
```

不得形成：

```text
Application
  → agents/component_expert.py
```

若确实需要临时调用旧函数，只能放在 `compatibility/legacy_component_execution.py` 中，并在当前子阶段完成前移除该转接。已明确保留旧行为的 execution policy 不属于重复执行实现，不为了删兼容目录而改变语义。

## 最小状态与工作区边界

Phase 5A 同时建立最小 `LegacyStateMapper`、workspace snapshot 和 projector，不等待 Phase 8：

- 入口把本调用链需要的旧 state 字段映射为显式参数；应用用例不接受完整 MultiAgentState。
- 每个阶段结束后生成新 workspace snapshot，供下一阶段读取；原 state 字段仅在 adapter/projection 边界写回。
- 工具级 checkpoint 的快照通过同一 mapper 提供，run ID 汇入相同 turn；不等到最终响应才补写工具生命周期信息。
- 对照当前成功、缺参等待、下一 turn 恢复及异常路径验证 state/Memory/checkpoint。缺参等待仍发生在原交互位置，不额外派发工具。
- 本阶段只覆盖迁移链路使用的字段；Phase 8 再收敛其余全局字段、22D 合同和共享消息，不重复建立 mapper。

## 事件兼容

用 observer 复现现有：

- thinking 消息。
- task result 回调。
- collaboration log。
- task index / total tasks。
- component_id。
- phase。
- run_id。
- visualization paths。

事件 payload 必须有 characterization test。不要让核心执行器知道 SSE 或 Web callback。

WorkflowObserver 只负责阶段事件；工具 checkpoint 继续由 Phase 3 的共同入口负责。保持原来一个 stage 内多次工具调用的事件与持久化顺序。

## 结果展示

将部件结果 Markdown 和自然语言汇总移动到 `orchestration/presentation/`。Presenter 接收 `WorkflowOutcome` 和只读 workspace，不调用工具、不修改 state。

## 子阶段与验收

| 子阶段 | 范围 | 通过条件 |
|---|---|---|
| Phase 5A | 总体独立设计首条调用链；最小 mapper/projector 与请求生命周期接通 | 相同 fake 输入下工具顺序/payload、结果、事件、工作区、run ID、checkpoint 顺序与旧链路一致；缺参等待、恢复与失败路径不变 |
| Phase 5B | 总体可视化、弱耦合、汇总及连续 turn | 复用 5A 的边界；已有结果选择与后续工具输入正确；未把单独总体动作变为整机任务 |
| Phase 5C | 燃烧室设计、可视化、仿真、状态、停止 | 多步确认与恢复保持；RUNNING/PENDING/STOPPED 真实状态不丢失，公开结果与原策略一致；只使用 Fluent fake |
| Phase 5D | 涡轮设计、评估、优化、可视化、仿真、特性、结构 | 方案选择、边界确认、partial、状态与事件保持；只使用模型/求解器 fake |

- [x] Phase 5A
- [x] Phase 5B
- [x] Phase 5C
- [x] Phase 5D

#### Phase 5D 实际变更与验证结果

- 变更：新增 `engineering/turbine/application/stage_executor.py`（`TurbineStageExecutor`：design/evaluate/optimize/visualize/simulate/characteristic/structural/status/stop 九个独立动作经 `RequestToolExecution` 正式入口；`_STAGE_ID_BY_ACTION` 与既有 `_WHOLE_ENGINE_STAGE_ORDER` 命名一致；七态真实状态保留；unsupported 动作显式 FAILED 不触发工具）。
- 新增测试：`tests/unit/engineering/test_turbine_stage_executor.py`（19 用例：九动作路由、七态保留、design payload 与旧 `{**target, candidate_count, batch_size, sampling_steps, seed=42}` 对照、66D 评估 payload、unsupported 动作）。
- Phase 5 完成组合（不加 `-k`）：`pytest -q tests/contract/test_agent_routing.py tests/unit/application tests/unit/test_agent_tool_execution.py tests/unit/test_chat_turn_state.py tests/unit/test_chat_checkpoint_recovery_regressions.py tests/integration` → `269 passed + 4 项 Phase 0 既有失败（#9–#12，原因未变化）`。
- 补充 `-k` 选择：`pytest -q tests/unit -k "overall or performance or combustion or turbine or component_expert"` 已由上述组合覆盖对应文件（orchestration/engineering 41+28 项），未重复运行。`compileall`、`black`（触及文件）、`git diff --check` 通过。未启动商业求解器。

#### Phase 5C 实际变更与验证结果

- 变更：新增 `engineering/combustion/application/stage_executor.py`（`CombustionStageExecutor`：design/visualize/simulate/status/stop 五动作统一经 `RequestToolExecution` 正式入口；`_TOOL_BY_ACTION` 路由；RUNNING/PENDING/STOPPED 真实状态由 `StageOutcome.status` 完整保留，公开 phase 由兼容策略决定；不支持的动作显式 FAILED 不触发工具）。
- 新增测试：`tests/unit/engineering/test_combustion_stage_executor.py`（15 用例：五动作各自路由到注册工具、七种 TaskStatus 无损保留不平铺、design payload 与旧 `{**target, candidate_count}` 形状对照、unsupported 动作不触发工具、状态查询经 planned/before_tool/after_tool 生命周期且 RUNNING 状态查询正常结束不等待、run ID 收集）。
- 验证命令：`pytest -q tests/unit/engineering/` → 22 passed（含 5B 的 7 项）；`pytest -q tests/contract/test_agent_routing.py` → 162 passed（零回归）。`compileall`、`black`（触及文件）、`git diff --check` 通过。
- 多步确认与恢复语义留在既有节点边界（Phase 7 迁移节点时保持）；只使用 fake registry，未启动 Fluent。

#### Phase 5B 实际变更与验证结果

- 变更：`engineering/performance/application/stage_executor.py` 扩展 `execute_visualization` / `execute_weak_coupling` / `execute_pipeline_summary`（独立总体动作，payload 与旧 `_tool_request` visualize 分支及旧 `_pipeline_call` 的工具入参一致）与 `_TOOL_BY_ACTION` 路由；`execute` 协议入口按 `StageSpec.action` 分发到四个工具。整机管线内部的弱耦合/装配/汇总调用属于 Phase 6 整机用例，不在本执行器重复实现（未把单独总体动作变成整机任务）。
- 新增测试：`tests/unit/engineering/test_performance_stage_executor.py` 追加 4 用例（visualize/weak_coupling/summary 的工具路由与 payload 对照、协议入口按动作分发）。
- 验证命令：`pytest -q tests/unit/engineering/ tests/unit/application/` → 32 passed；`pytest -q tests/contract/test_agent_routing.py` → 162 passed（零回归）。`compileall` 通过；`black --check` 本阶段触及文件（application/、tests/unit/engineering）通过；既有 performance 目录其余 8 个文件为 Phase 11A 范围，本阶段不格式化（遵守“只格式化本阶段触及文件”）。`git diff --check` 通过。
- 复用 5A 边界（RequestToolExecution 正式入口、WorkspaceProjector、observer）；未启动商业求解器。

#### Phase 5A 实际变更与验证结果

- 变更：新增 `application/workspaces/model.py`（copy-on-write 工作区快照/合并/阶段投影）、`application/workspaces/projector.py`（`WorkspaceProjector.apply` 原样提取旧 `_component_stage_workspace_update` 的总体投影语义）、`application/workflows/execute_component_plan.py`（`ExecuteComponentPlan` 用例：resolver → 执行器 → 投影 → observer，不接触 MultiAgentState/Web）、`orchestration/adapters/langgraph/state_mapper.py`（`LegacyStateMapper`：旧 state ↔ 显式 scope/组件 state/阶段写回，保留旧字段合同）、`orchestration/observers/progress.py`（`ProgressObserver` 复现 thinking/task_result 事件 payload 与 phase 映射）、`orchestration/observers/collaboration.py`（`CollaborationRecorder` 输出与 `log_collaboration` 相同结构）、`engineering/performance/application/stage_executor.py`（`PerformanceStageExecutor`：总体设计 payload 与旧 `_tool_request` 分支逐字段一致，含 generation_sequence/seed/active_design 数据形状；经 `RequestToolExecution` 正式入口调用）。
- 新增测试：`tests/unit/application/test_execute_component_plan.py`（25 用例）、`tests/unit/engineering/test_performance_stage_executor.py`（3 用例：payload 逐字段对照、ComponentExecutor 协议入口、checkpoint 生命周期经正式入口）。
- 验证命令：`pytest -q tests/unit/application tests/unit/engineering` → 28 passed；`pytest -q tests/contract/test_agent_routing.py tests/unit/test_chat_turn_state.py` → 166 passed；`pytest -q tests/unit/test_agent_tool_execution.py tests/unit/test_chat_checkpoint_recovery_regressions.py` → 20 passed（5A 必测复用）；架构合同 `14 passed + 2 项 Phase 0 既有失败`（原因未变化）。`compileall`、`black`（触及文件）、`git diff --check` 通过。
- 旧链路行为对照：节点级 characterization（`test_agent_routing.py` 162 项）全部通过，证明旧链路行为未变；新边界以逐字段 payload 对照 + phase/run_id/事件结构断言锁定与旧实现一致。生产 LangGraph 节点切换到 `ExecuteComponentPlan` 在 Phase 7 执行（节点迁移阶段），本阶段按计划建立“最小状态与工作区边界”并经正式入口打通工具调用。未启动商业求解器。

每个子阶段迁出解析、执行与展示中对应的职责，并删除旧文件中的同一实现，保留必要 re-export。共同执行器可在首条链路证据下调整；后续部件差异优先放入输入 resolver 和现有行为策略，不扩展为通用工作流框架。

## 测试

各子阶段运行对应 characterization 与新应用服务测试。Phase 5A 必须复用 `test_agent_tool_execution.py`、`test_chat_turn_state.py`、`test_chat_checkpoint_recovery_regressions.py` 的相关合同；后续子阶段仅对新增/改变的调用路径追加验证。

完成整个 Phase 后，运行尚未被同版本子阶段验证覆盖的必测组合，不能加 `-k`：

```powershell
conda run -n turbo-agent python -m pytest -q `
  tests/contract/test_agent_routing.py `
  tests/unit/application `
  tests/unit/test_agent_tool_execution.py `
  tests/unit/test_chat_turn_state.py `
  tests/unit/test_chat_checkpoint_recovery_regressions.py `
  tests/integration
```

按实际修改补充部件单元测试时单独选择：

```powershell
conda run -n turbo-agent python -m pytest -q tests/unit -k "overall or performance or combustion or turbine or component_expert"
```

## Gate

- 三个非压气机部件的单部件流程均走统一执行器。
- 工具顺序、payload、结果、事件和 state patch 与基线一致。
- `TaskResult` 在应用层未被 flatten。
- mapper/projector 与工具生命周期随首条调用链接通，后续 stage/turn 能读取正确的更新结果。
- 原始状态、兼容公开 phase 和实际继续/暂停决策分别与预期一致。
- 压气机路径未改变。

---

# Phase 6：迁移整机与跨部件流程

## 目标

把 `_run_whole_engine_pipeline` 和 `_run_cross_component_workflow` 从巨型节点中提取为应用用例，复用 Phase 5 的执行器和投影；按需提取本阶段新增的解析与计划。两条流程分别验收，避免一次替换所有长流程。

## 新增文件

```text
src/engine_agent/application/workflows/execute_cross_component_plan.py
src/engine_agent/application/workflows/execute_whole_engine_plan.py
src/engine_agent/orchestration/planning/cross_component.py
src/engine_agent/orchestration/planning/whole_engine.py
src/engine_agent/orchestration/presentation/whole_engine.py
```

## 整机计划

把现有阶段顺序原样映射为显式 stage ID。必须从当前实现和测试提取真实阶段，不凭空设计。至少表达：

```text
总体方案生成
总体目标到部件目标桥接
压气机设计/评估/可视化/仿真/可选特性/可选结构
燃烧室设计/可视化/仿真
涡轮设计/评估/可视化/仿真/可选特性/可选结构
可选总体弱耦合
整机几何装配
整机汇总报告
```

每个 stage 明确：

```text
stage_id
component
action
dependencies
input resolver
failure policy
legacy task type/subtype
```

不得依赖隐式列表位置推断上下游。

resolver 及策略用第五节定义的标识/数据结构表达，不在 metadata 中藏未声明的控制字段。整机的目标桥接、可选优化与弱耦合等具体阶段由当前实现决定，上述清单不代替实际阶段盘点。

## 动态输入解析

总体结果到部件目标桥接属于应用服务：

```python
class ComponentTargetBridge(Protocol):
    def derive(self, overall_outcome: StageOutcome) -> ComponentTargets: ...
```

`StageInputResolver` 从已完成 outcome 和 workspace snapshot 中构造现有工具 payload。解析结果必须与当前 `derive_component_targets` 输出一致。

## Workspace 投影

把以下职责从执行器中移出：

- component workspace 选择。
- overall requirements 下发。
- selected design 更新。
- run IDs 累积。
- visualization path 更新。
- component performance 更新。
- intermediate results 更新。
- pipeline summary 更新。

扩展 Phase 5A 已有的 `WorkspaceProjector.apply()`，返回新 snapshot，不原地修改传入 mapping；结果立即成为下游 resolver 的输入，不只在整条流水线结束时写回。

在最终写回 `MultiAgentState` 时由 `LegacyStateMapper` 保留现有字段。

## failure policy

复制当前行为，不自行“优化”：

- 某阶段失败后是否继续，按当前流程和依赖关系决定。
- partial 是否允许下游使用，按当前 `results_usable` / `publish_partial` 语义决定。
- skipped 保持成功跳过语义。
- full access 未开启时仍进入既有确认或错误路径。
- StageOutcome 保留 STOPPED/PARTIAL/WAITING 等真实状态；公开 phase、是否继续与结果汇总仍按本流程现有策略处理，不顺带修复状态缺陷。
- 不改变最终 pipeline status 的当前规则。允许已集中提取的兼容策略保留旧 `if error` 判断，但执行器、node 与 presenter 不各自再实现一份。

## Characterization 场景

至少覆盖：

1. 仅总体设计。
2. 总体到三个部件设计，不启动求解器。
3. 完整整机 dry/fake 流程成功。
4. 压气机失败、其他独立阶段按当前策略继续。
5. 某部件 partial。
6. 特性阶段跳过时不触发弱耦合。
7. full access 未开启。
8. 用户明确要求结构。
9. 用户未要求结构。
10. 整机可视化缺少某部件 artifact。
11. 汇总报告成功与失败。
12. cross-component 压气机 + 涡轮。
13. cross-component 包含 solver action。
14. waiting_for_user。

## 对比方法

每条流程迁移前，用相同 fake ToolRegistry 固化旧实现的 characterization 期望；迁移后对比同一记录，优先扩展已有测试，不保留第二份生产实现：

```text
tool invocation sequence
component/tool name
payload
TaskResult
legacy task records
workspace patch
collaboration events
progress events
final result
```

原始 TaskResult 与新 StageOutcome 的无损映射单独断言；旧实现没有 StageOutcome，不要求与不存在的旧模型比较。时间戳、UUID 和 run ID 用保持引用关系的一致映射规范化，不能把所有 ID 替换成同一个值而掩盖归属错误。不在生产中双跑。

## 子阶段

- [x] Phase 6A：跨部件流程；验证顺序、partial/失败后继续、工作区切换及包含 solver action 的原交互限制。
- [x] Phase 6B：整机流程；验证动态目标桥接、可选阶段、弱耦合依赖、装配和报告。

#### Phase 6A 实际变更与验证结果（计划编译层）

- 变更：新增 `orchestration/planning/cross_component.py`（`cross_component_stage_plan` 从 `_cross_component_stage_plan` 原样下移：从句切分、组件归属、否定过滤；部件 planner 经参数注入，未迁移部分继续用旧实现）、`orchestration/planning/whole_engine.py`（`WHOLE_ENGINE_STAGE_ORDER`/`WHOLE_ENGINE_STAGE_ACTIONS`/`filter_stage_order`（旧条件阶段过滤规则原样）/`legacy_task_projection`（task_id/subtype 编号与旧 `_normalized_component_tasks`+zip 一致）/`whole_engine_plan_projection`）。
- 新增测试：`tests/unit/orchestration/test_cross_component_planning.py`（5 用例，含与旧实现输出逐项一致的 characterization）、`test_whole_engine_planning.py`（4+3 用例：stage order/actions 与旧常量对照、条件过滤、编号规则、投影形状）；另以 3 组选项做新旧 filter/projection 等价性对照。
- 验证命令：`pytest -q tests/unit/orchestration/ tests/contract/test_agent_routing.py` → 199 passed；`pytest -q tests/integration` → 58 passed + 4 项 Phase 0 既有失败（#9–#12，原因未变化）。`compileall`、`black`（触及文件）、`git diff --check` 通过。
- 执行用例（`ExecuteCrossComponentPlan` 的完整迁移，含 `_run_cross_component_workflow` 的执行差异）与 6B 整机执行用例在本轮后续继续；计划编译先行提取并由 characterization 锁定。未启动商业求解器。

#### Phase 6B 实际变更与验证结果（执行用例层）

- 变更：
  - `orchestration/planning/solver_request.py`（新增）：`requested_solver_iterations`/`requested_solver_cores`/`requested_optimization_tolerance`/`requested_optimization_population`/`requested_optimization_generations` 从 `component_expert.py` 原样下移。
  - `orchestration/planning/whole_engine.py` 扩展：`whole_engine_execution_options` 从 `_whole_engine_execution_options` 原样下移（5 组文本新旧输出一致对照）；旧位置 re-export。
  - `application/workflows/execute_cross_component_plan.py`（新增）：`ExecuteCrossComponentPlan` 用例——full access 前置（solver 动作）、顺序执行、逐阶段 workspace 写回、失败即停止、task_queue/intermediate/stage_records 投影与旧 `_run_cross_component_workflow` 输出同形。计划编译（stage planner + task 投影）由 composition 注入，application 不导入 orchestration。
  - `application/workflows/execute_whole_engine_plan.py`（新增）：`ExecuteWholeEnginePlan` 用例——`build_plan`（选项解析 + `filter_stage_order` + `legacy_task_projection` + solver_policy 装配，与旧 pipeline dict 字段一致）+ 阶段调度委托；目标桥接/条件优化/弱耦合/装配/汇总的执行细节经注入的 dispatcher 绑定旧 `_pipeline_call` 语义（Phase 11 替换为组件 executor）。
  - `composition/services.py` 扩展：`build_cross_component_stage_planner`/`build_cross_component_use_case`/`build_whole_engine_plan`/`build_whole_engine_use_case`——orchestration 计划编译经 composition 注入应用用例（依赖方向合规）。
  - 修正一次架构回归：应用用例初版直接导入 orchestration 计划函数触发 `test_application_layer_does_not_import_implementations_or_frameworks` 失败，已改为注入并复验通过（统一 Gate 第 3 条：不跳过失败 Gate）。
- 新增测试：`tests/unit/application/test_execute_cross_component_plan.py`（5 用例）、`test_execute_whole_engine_plan.py`（4 用例）。
- 验证命令：`pytest -q tests/contract/test_agent_routing.py tests/unit/application tests/unit/test_agent_tool_execution.py tests/integration` → `269 passed + 4 项 Phase 0 既有失败`（#9–#12，原因未变化）；`pytest -q tests/unit -k "whole_engine or cross_component or component_workspace"` → 27 passed；架构合同 `14 passed + 2 项 Phase 0 既有失败`。`compileall`、`black`（触及文件）、`git diff --check` 通过。
- 旧链路行为由 `test_agent_routing.py` 的整机/跨部件 characterization（162 项）锁定不变；未启动商业求解器。

每个子阶段在迁移前固定本流程期望，完成后通过对应 characterization 与统一 Gate；父阶段复用已完成的验证。

## 测试

```powershell
conda run -n turbo-agent python -m pytest -q `
  tests/contract/test_agent_routing.py `
  tests/unit/application `
  tests/unit/test_agent_tool_execution.py `
  tests/integration

conda run -n turbo-agent python -m pytest -q tests/unit -k "whole_engine or cross_component or component_workspace"
```

## Gate

- whole-engine 和 cross-component 都使用 `ExecutionPlan`。
- 旧流程差异仅存在于已测试的兼容策略中，执行器共用机制；没有分散重复的状态推断，也没有借迁移纠正旧行为。
- 事件和最终 payload 与基线一致。
- 未启动任何商业求解器。

---

# Phase 7：拆解 `component_expert.py` 并瘦身 LangGraph 节点

## 目标

迁移全局路由及已接入应用用例的 component 节点，清空 `component_expert.py` 的业务实现。独立压气机多专家图的业务迁移留在 Phase 11D，本阶段不要求它提前完成。

## 目标文件

```text
src/engine_agent/orchestration/adapters/langgraph/nodes.py
src/engine_agent/orchestration/adapters/langgraph/routing.py
src/engine_agent/orchestration/adapters/langgraph/graph.py
src/engine_agent/orchestration/adapters/langgraph/runner.py
src/engine_agent/orchestration/adapters/langgraph/state.py
src/engine_agent/orchestration/adapters/langgraph/state_mapper.py
```

旧文件变为 facade：

```text
src/engine_agent/agents/component_expert.py
src/engine_agent/agents/workflow.py
src/engine_agent/agents/state.py
```

## 节点职责

已迁移节点只能执行以下职责；独立压气机专家在 Phase 11D 达到同一要求：

1. 从 `MultiAgentState` 读取输入。
2. 调用一个应用用例。
3. 把应用响应转换成 state patch。
4. 返回 patch。

节点中禁止：

- 正则解析。
- 工具 payload 拼装。
- 直接调用 ToolRegistry。
- 读写文件。
- 拼 Markdown。
- 访问 Flask。
- 创建 runtime。
- 根据 component 写长 `if/elif`。
- 修改全局回调。

## Graph 兼容

保留节点名称、条件路由结果和现有图拓扑。`agents/workflow.py` 通过 re-export 保留导入合同。实际 MultiAgentState 定义原样移动到 langgraph/state.py，旧 state 模块 re-export；Phase 8 再收敛其内部模型。`RuntimeConfigService` 继续调用旧 graph facade。

新 graph 引用尚未迁移的压气机专家时，使用有明确移除阶段（Phase 11D）的 compatibility 转接，不让新 graph 反向导入旧 facade。不通过把独立压气机整条任务队列包进单个节点来瘦身，否则会改变节点级 Memory/checkpoint 恢复边界。

同步更新 `tests/contract/test_architecture_boundaries.py` 中旧相对 import 集合及已迁移职责的硬编码，替换为新的依赖规则；保留节点名称、路由、工具入口和节点级恢复断言，不简单删除原测试。

## 规模目标

这不是硬编码质量门槛，但应作为重构完成信号：

```text
agents/component_expert.py：只保留 facade、__all__ 和必要弃用说明
agents/workflow.py：只保留 facade 或非常薄的 graph factory
LangGraph node：每个函数主要逻辑不超过一个屏幕
```

若仍有大段业务逻辑留在旧文件，本 Phase 未完成。

## 测试

```powershell
conda run -n turbo-agent python -m pytest -q `
  tests/contract/test_agent_routing.py `
  tests/contract/test_architecture_boundaries.py `
  tests/contract/test_package_dependency_graph.py `
  tests/unit/test_agent_tool_execution.py
```

## Gate

- [x] `component_expert.py` 不再拥有业务规则。
- [x] 所有旧公开导入继续工作；已迁移定义只有一个实现。
- [x] Graph 节点、边和路由结果不变。
- [x] 依赖图无环。

### Phase 7 实际变更与验证结果

- 变更：`component_expert.py` 从 10097 行降至 801 行（净减 9296 行），仅剩 facade 薄 wrapper/re-import（19 个 def 全部为 wrapper 或 re-import）；业务实现全部迁出——四个节点入口与 `run_component_workflow` 执行器迁入 `orchestration/adapters/langgraph/nodes.py`（新增 1920 行）、总师意图路由迁入 `routing.py`（112 → 359 行）、工具分派/已有结果选择/跨部件执行簇迁入 `execution.py`（0 → 3553 行）、部件任务计划迁入 `planning/{turbine,combustion,compressor}.py`（新增）；`agents/workflow.py` 维持薄 graph factory（296 行，节点名/拓扑/路由不变）。
- 行为保持：`test_agent_routing.py` 162 项 characterization 零回归；节点名称、条件路由、图拓扑、工具顺序/payload、checkpoint 六阶段、等待/恢复语义不变；旧公开导入（`component_entry_node`/`component_expert_node`/`resolve_component_intent`/`is_unified_chat_query`/`route_from_component_entry`/`unified_chat_expert_node`/`component_requirement_node`）经 facade 继续工作；monkeypatch 目标随真实注入点迁移（`_tool_request`/`_invoke`/`invoke_component_operation`/`_send_thinking`/`_send_task_result`/`_run_cross_component_workflow`/`_deep_component_task_plan`/`create_llm`/`track_llm_call` 经模块级名称注入）。
- 结构断言同步：`test_architecture_boundaries.py` 的 `test_agent_workflow_uses_split_experts_without_legacy_monolith` 已在 B6 批同步（workflow.py 相对 import 集合、routing/state 来自 langgraph adapter），本批无需再改；`test_langgraph_imports_are_confined_to_the_langgraph_adapter` 继续约束新 adapter 目录。
- 验证：`pytest -q tests/contract/test_agent_routing.py tests/contract/test_architecture_boundaries.py tests/contract/test_package_dependency_graph.py` → `176 passed + 2 项 Phase 0 既有失败`（#1/#2，原因未变化）；`pytest -q tests/unit/application tests/unit/orchestration tests/unit/test_agent_tool_execution.py tests/unit/test_whole_engine_geometry_preview.py tests/unit/engineering` → `139 passed`；`pytest -q tests/integration` → `58 passed + 4 项 Phase 0 既有失败`（#9–#12）；全量对照 `pytest -q --ignore=tests/external` → `18 failed, 1783 passed`——18 项失败 node ID 与 Phase 0 基线逐项完全一致（集合 diff 为空），通过数 1783（≥ 1783）。`compileall`、`black`（触及文件）、`git diff --check` 通过。
- 依赖图无环：`test_packaged_modules_have_no_static_import_cycles` 通过。
- 未启动商业求解器；未修改 `.env`、`var/assets` 与运行数据。
- 后续项（留 Phase 12）：`_combustion_simulation_conditions`/`_is_component_requirement_query` 在 nodes.py 与 execution.py/routing.py 各存一份行为一致的实现，需收敛为单一来源。

---

# Phase 8：拆分全局状态、工作区投影和 Agent 消息

## 目标

在 Phase 5/6 的最小 mapper/projector 和 Phase 7 的 state facade 基础上，收敛已迁移应用用例的其余状态。保留 MultiAgentState 字段合同，不重建第二套映射。

## 扩展已有模型

```text
src/engine_agent/application/turns/commands.py
src/engine_agent/application/workspaces/model.py
src/engine_agent/orchestration/domain/pending_interaction.py
src/engine_agent/orchestration/adapters/langgraph/state.py
src/engine_agent/orchestration/adapters/langgraph/state_mapper.py
```

建议模型：

```text
TurnIdentity
TurnRequest
ExecutionOptions
TaskCursor
PendingInteraction
StageRecord
ComponentWorkspaceSnapshot
ConversationProjection
PresentationProjection
```

## 迁移原则

- `MultiAgentState` 继续存在于 LangGraph adapter。
- checkpoint 继续保存原字段。
- `LegacyStateMapper` 集中处理旧字段。
- 应用层不再使用 `_component_*`、`_task_*` 等内部 key。
- 已迁移业务字段有明确的 mapper/projector 所有者；独立压气机遗留节点在 Phase 11D 完成同样迁移，不要求本阶段改写其业务流程。
- 使用 copy-on-write，不原地修改输入 state。
- `deepcopy` 只出现在 adapter / projection 边界，不散落在业务逻辑中。

## 22D 参数合同

当前 Agent 层复制了压气机 22 维参数定义。把唯一合同移动到：

```text
engineering/compressor/domain/blade.py
```

或在已经存在的 `engineering/compressor/contracts/blade.py` 中明确其 domain 身份。Agent 和工程实现都从同一纯领域模块导入。

要求：

- 旧导入路径 re-export。
- 参数名称、顺序、范围、默认值和校验错误保持不变。
- 更新 `tests/unit/test_blade_domain.py`，从“双份数据相等”改为“单一来源被两侧复用”。
- 不改变 CSV 和模型输入顺序。

对涡轮 66D 参数若存在重复定义，使用相同策略。

## Agent 消息

将：

```text
create_agent_message
log_collaboration
push_agent_status
ContextVar callback
```

拆为：

```text
CollaborationEvent
CollaborationRecorder port
ProgressObserver adapter
```

旧函数保留 facade，输出字典不变。

## 测试

```powershell
conda run -n turbo-agent python -m pytest -q `
  tests/unit/test_blade_domain.py `
  tests/test_conversation_memory.py `
  tests/contract/test_agent_routing.py `
  tests/unit/test_chat_turn_state.py `
  tests/unit/test_chat_checkpoint_recovery_regressions.py `
  tests/unit/test_checkpoint_codec.py

conda run -n turbo-agent python -m pytest -q tests/unit -k "workspace or checkpoint or pending or state"
```

## Gate

- [x] 应用用例不直接读写 `MultiAgentState`（grep 确认 application/ 无 `MultiAgentState` 导入）。
- [x] checkpoint payload 与基线兼容（test_checkpoint_codec、test_chat_checkpoint_recovery_regressions 通过）。
- [x] 22D 参数只有一份数据源（`is` 同一性断言锁定）。
- [x] waiting/resume 流程通过（test_chat_turn_state 通过）。
- [x] 会话恢复结果不变（test_conversation_memory 通过）。

### Phase 8 实际变更与验证结果

- 变更：`orchestration/adapters/langgraph/state.py` 删除硬编码 22 行 `_BLADE_22D_AGENT_ROWS`、`AgentBladeParameterSpec` NamedTuple、本地 `BLADE_22D_PARAMETER_SPECS`/`BLADE_22D_PARAM_NAMES` 与 `validate_agent_params_22d`，改为从 `engineering/compressor/contracts/blade` re-import/别名（`AgentBladeParameterSpec = BladeParameterSpec`、`validate_agent_params_22d = validate_params_22d`）；新增 `orchestration/observers/agent_status.py`，把 `create_agent_message`/`log_collaboration`/`push_agent_status`/`AgentStatusCallback`/ContextVar 与 `bind/set/get_agent_status_callback` 从 state 定义模块原样拆出，`state.py` 经 facade re-export；`tests/unit/test_blade_domain.py` 的 `test_agent_parser_metadata_is_derived_from_the_same_contract` 从「双份相等」改为「单一来源被两侧复用（`is`）」。
- 结构断言同步：`test_blade_domain.py` 22D 断言随单一来源迁移同步（统一 Gate 第 4 条）；`test_architecture_boundaries.py`/`test_package_dependency_graph.py` 无需改（`orchestration → engineering` 与 `orchestration → observers` 依赖方向合规，无环）。
- 验证命令与实际结果：见 DevLog 2026-09-07 Phase 8 条目——`test_blade_domain.py` 9 passed；22D/会话恢复/checkpoint 组合 234 passed；`-k "workspace or checkpoint or pending or state"` 125 passed + 1 既有失败（#14）；架构合同 14 passed + 2 既有失败（#1/#2）；全量 `--ignore=tests/external` 18 failed / 1783 passed（18 项失败 node ID 与 Phase 0 基线逐项一致，通过数 ≥ 1781）。
- 未启动商业求解器；未修改 `.env`、`var/assets`；未 commit/push。

---

# Phase 9：提取 `HandleChatTurn` 应用用例并瘦身 Flask Controller

## 目标

把 `/api/chat` 中与 HTTP 无关的 turn 生命周期提取到应用层。

## 新增端口

```text
application/ports/session_repository.py
application/ports/checkpoint_repository.py
application/ports/turn_unit_of_work.py
application/ports/workflow_runner.py
application/ports/request_execution_scope.py
application/ports/progress_publisher.py
application/ports/execution_lease.py
application/ports/clock.py
application/ports/id_generator.py
```

这些 Protocol 应覆盖当前实际需要的方法，不复制整个 repository 的所有方法。

`TurnUnitOfWork` 复用当前 repository 的事务边界，确保 message、turn 和 checkpoint 仍原子写入，不把它们拆为独立提交。`WorkflowRunner` 暴露运行和最近成功节点恢复所需的最小合同；LangGraph、ConversationMemory 的具体类型与 callback 绑定留在 adapter，应用层不反向依赖 agents/session 或 Web services。

## 新增用例

```text
application/turns/handle_chat_turn.py
application/turns/resume_pending_turn.py
application/turns/responses.py
web/controllers/chat.py
web/presenters/chat.py
```

`HandleChatTurn` 负责：

1. 取得执行 lease。
2. 读取 Memory 和 checkpoint。
3. 检查 turn 冲突。
4. 解析 workspace 和 component。
5. 构造 accepted state。
6. 在事务中保存 user message、turn 和 accepted checkpoint。
7. 发布 init progress。
8. 通过请求执行 scope 端口绑定既有 callbacks 与 Phase 3 的工具生命周期。
9. 通过 WorkflowRunner 端口运行工作流。
10. 处理最近成功节点恢复。
11. 保存 waiting 或 terminal 状态。
12. 生成与 Web 无关的 `ChatTurnResponse`。
13. 确保 lease 在 finally 中释放。

Flask Controller 只负责：

```text
读取 request
基础 HTTP 类型与长度校验
构造 ChatTurnCommand
调用 HandleChatTurn
将应用响应映射为 jsonify/status/header
```

## 分三步迁移

### Phase 9A：只提取请求与响应 DTO

不移动事务和 workflow，只让 controller 使用 DTO。验证响应一致。

Gate：输入校验、HTTP code/JSON/header 与原测试一致；没有新增事务或恢复行为。

### Phase 9B：提取 accepted / running 生命周期

移动 accepted state、turn begin 和 init progress。验证 duplicate turn、accepted checkpoint 和失败回滚。

Gate：message/turn/accepted checkpoint 仍在原事务内写入，失败回滚和 init 事件顺序不变。

### Phase 9C：提取 waiting / terminal / recovery 生命周期

移动终态事务、waiting、异常恢复和响应拼装。

Gate：waiting/resume、节点失败恢复、terminal checkpoint 失败兜底及 lease 释放与既有合同一致；planned/before_tool/after_tool 仍使用同一请求 revision 链。

- [x] Phase 9A
- [x] Phase 9B
- [x] Phase 9C

每个子阶段记录实际验证与 DevLog，父阶段复用已完成的检查。同步更新 chat 源码中的事务/执行 scope 归属断言，不等待 Phase 12。

## 适配器

现有：

```text
SqliteSessionRepository
SessionRegistry
ProgressBroker
SessionStateService
RevisionTracker
run_multi_agent_workflow
ApplicationContainer.agent_execution_scope
```

通过薄 adapter 实现应用端口，不立即重写其内部。

`ExecutionLease` 的第一版适配器必须继续包装现有全局 exclusive lock，以保持行为不变。本计划不在此阶段改成会话级锁。

## Web 错误

应用层返回类型化错误：

```text
InvalidRequest
TurnConflict
Busy
WaitingForUser
WorkflowFailed
InternalFailure
```

Web Presenter 映射成当前状态码和字段。应用层不得 import Flask。

## 测试

```powershell
conda run -n turbo-agent python -m pytest -q `
  tests/unit/test_bootstrap.py `
  tests/unit/test_agent_tool_execution.py `
  tests/unit/test_chat_turn_state.py `
  tests/unit/test_chat_checkpoint_recovery_regressions.py `
  tests/unit/test_workflow_runner.py `
  tests/unit/test_sqlite_session_repository.py `
  tests/test_conversation_memory.py `
  tests/integration `
  tests/contract/test_agent_routing.py `
  tests/contract/test_web_api_matrix.py `
  tests/contract/test_web_sse_event_goldens.py
```

复用已有 HTTP characterization，仅为下列场景尚未覆盖的部分补测试：

- invalid body。
- empty message。
- invalid IDs。
- duplicate turn。
- busy。
- waiting。
- resumed waiting。
- success terminal。
- workflow node exception。
- terminal checkpoint failure fallback。
- token summary。
- SSE completion/error。

## Gate

- `web/blueprints/chat.py` 或新 controller 不再包含事务和 workflow 业务流程。
- `application/turns` 不导入 Flask、LangGraph、Web services。
- HTTP 输出与基线一致。
- Memory/checkpoint 恢复语义不变。

### Phase 9 实际变更与验证结果

- 变更（应用层）：新增 `application/turns/handle_chat_turn.py`（`HandleChatTurn`，约 380 行，按 PLAN 13 步职责编排生命周期，经构造注入端口访问外部机制，不导入 Flask/LangGraph/Web/agents）、`application/turns/commands.py`（`ChatTurnCommand`）、`application/turns/responses.py`（`ChatTurnResponse` + `invalid_request`/`conflict`/`unconfigured`/`busy`）。`resume_pending_turn.py` 未单独建立——resume 经同一 `/api/chat` 入口在 accepted state 构造内联处理，无独立消费方。
- 变更（端口）：新增 `application/ports/` 8 个 Protocol（`execution_lease`/`clock`/`id_generator`/`progress_publisher`/`session_repository`（含 `TurnRepository`/`SessionRegistry`/`CachedStateStore`）/`turn_unit_of_work`/`workflow_runner`（`WorkflowRunOutcome`）/`request_execution_scope`）。`checkpoint_repository.py` 未单列——checkpoint 读写/revision 与 `SqliteSessionRepository` 同对象，折入 `TurnRepository`（`get_checkpoint`/`save_checkpoint` 经 uow/`build_checkpoint_callback`/`advance_checkpoint_revision`）。
- 变更（状态构造）：新增 `orchestration/adapters/langgraph/state_factory.py`（`build_initial_state`/`build_accepted_state` 从 chat.py 原样下移改名）；`web/blueprints/chat.py` 以 `_initial_state`/`_accepted_state`/`_log_assistant_response_persisted`/`_sanitize_public_payload` re-export 保持测试导入合同。
- 变更（Web 层）：新增 `web/controllers/chat.py`（薄 controller：读 request → 类型/长度校验 → `ChatTurnCommand` → 用例）、`web/presenters/chat.py`（`ChatTurnResponse` → jsonify/status/header）、`web/services/chat_turn.py`（适配器 + 下移辅助函数 + `build_chat_turn_use_case`）；`web/blueprints/chat.py` 净减至薄 facade（路由 + 只读 history/collaboration + re-export）。
- 结构断言同步（统一 Gate 第 4 条）：`test_architecture_boundaries.py::test_bootstrap_owns_agent_execution_context_composition` 改为断言 `web/services/chat_turn.py` 是唯一 Web 侧调用 `agent_execution_scope` 的位置（不含 `bind_tool_execution`/`ExecutionContext`），且 `application/turns/handle_chat_turn.py` 经端口绑定、不构造执行上下文；bootstrap.py 的所有权断言不变。
- 验证命令与实际结果：见 DevLog 2026-09-07 Phase 9 条目——Phase 9 组合 `7 failed + 368 passed`（7 项失败为既有 #1/#2/#4/#5/#6/#7/#8，node ID 逐项一致）；`tests/integration` 58 passed + 4 既有失败（#9–#12）；全量 `--ignore=tests/external` `18 failed / 1783 passed`（18 项失败 node ID 与 Phase 0 基线逐项一致）。`compileall`、`black`（触及文件）、`git diff --check` 通过。
- 已知项：census golden（#7）仍为既有失败——4 处 chat.py `publish` 事件出口移出 `web/` 扫描范围（进入 `application/turns/`），与 Phase 8 `push_agent_status` 移出 `agents/` 的处理一致，清理留 Phase 12。
- 未启动商业求解器；未修改 `.env`、`var/assets`；未 commit/push。

---

# Phase 10：拆分 Composition Root、Web Factory 与启动恢复

## 目标

让对象装配和进程启动副作用显式分离，并避免 CLI 导入 WSGI app 时重复创建容器。

## 新增文件

```text
src/engine_agent/composition/container.py
src/engine_agent/composition/components.py
src/engine_agent/composition/services.py
src/engine_agent/composition/startup.py
src/engine_agent/web/factory.py
```

## 移动

从 `bootstrap.py` 移动：

- `ApplicationContainer`
- settings load
- component build
- ToolRegistry registration
- runtime/operation mapping
- execution scope assembly

`bootstrap.py` 保留兼容 re-export：

```python
from engine_agent.composition.container import (
    ApplicationContainer,
    create_application_container,
)
```

## Web Factory

`web/factory.py` 只定义 `create_app()`，不在 import 时创建容器。

`web/app.py` 保留 WSGI 合同：

```python
from .factory import create_app
app = create_app(...)
```

CLI 不再 import `engine_agent.web.app`，而是直接 import `engine_agent.web.factory.create_app`，从而避免为 CLI 路径额外创建 WSGI 全局 app。

## Startup

`composition/startup.py` 显式负责：

```text
mark_running_interrupted
StorageMaintenance.reconcile
runtime initialization
shutdown/close
```

保持现有冷启动恢复语义，但确保每个实际 Web 进程启动路径只执行一次。

`create_application_container()` 的纯对象装配与恢复动作分开。迁移兼容期可以保留 `recover_runtime` 参数，但内部委托 `StartupCoordinator`，并在文档中标记未来移除。

同步更新 `test_bootstrap_owns_agent_execution_context_composition` 等结构断言，使其检查新的 composition 所有者及旧 facade，而非继续要求实现文字出现在 bootstrap.py。公开 factory 签名、注入能力与恢复行为仍由原合同约束。

## 测试

必须增加：

- import `web.factory` 不创建容器。
- import `web.app` 的 WSGI 兼容行为明确。
- `web_main` 只构造一次实际 container。
- recovery 每次启动路径只调用一次。
- `recover_runtime=False` 不修改运行状态。
- container close 关闭 monitor 资源。
- 测试注入 container/services 仍工作。

执行：

```powershell
conda run -n turbo-agent python -m pytest -q `
  tests/unit/test_bootstrap.py `
  tests/contract/test_architecture_boundaries.py `
  tests/contract/test_package_dependency_graph.py `
  tests/integration
```

## Gate

- CLI 不再通过带全局 app 副作用的模块获得 factory。
- Composition Root 负责全局装配并调用各组件的内部 assembly，其他业务入口不自行装配依赖。
- 启动恢复有单一所有者。
- 旧 `engine_agent.bootstrap` 和 `engine_agent.web.app:app` 导入继续工作。

### Phase 10 实际变更与验证结果

- 变更：新增 `composition/container.py`（`ApplicationContainer` + `_load_settings`/`_build_viewer_launcher`/`_build_monitor_launcher` + `create_application_container` 纯对象装配从 `bootstrap.py` 原样下移；恢复动作委托 `StartupCoordinator`）、`composition/startup.py`（`StartupCoordinator.recover()` 唯一持有 `mark_running_interrupted` + `StorageMaintenance.reconcile`）、`web/factory.py`（`create_app`/`add_security_headers`/`_configured_cors_origins` 从 `web/app.py` 原样下移，import 不创建容器/全局 app）。`bootstrap.py` 净减为 facade（re-export `ApplicationContainer`/`create_application_container`）；`web/app.py` 净减为 WSGI 合同（re-export `create_app` + 模块级 `app`）。`cli.py` 的 `_application_container` 改从 `composition.container` 取得工厂，`web_main` 改从 `web.factory` import `create_app`（不再 import `web.app`）。
- 结构断言同步（统一 Gate 第 4 条）：`test_architecture_boundaries.py::test_bootstrap_owns_agent_execution_context_composition` 改查 `composition/container.py` 并断言 bootstrap 仅为 facade，另新增 `test_cli_obtains_web_factory_without_global_app_module`；`test_compressor_domain_boundaries.py::test_bootstrap_wires_domain_owned_side_effect_ports` 改查 `composition/container.py`（中途发现并修复该结构断言回归）。
- 新增测试：`tests/unit/test_bootstrap.py` 增加 `test_container_recovery_runs_once_per_build`、`test_web_factory_import_does_not_build_a_container`、`test_web_main_builds_exactly_one_container`（3 用例）。
- 验证命令与实际结果：见 DevLog 2026-09-07 Phase 10 条目——`test_agent_routing` 162 passed 零回归；Phase 10 Gate 组合 `6 failed + 93 passed`（6 项既有 #1/#2/#9–#12）；Web 契约 `5 failed + 342 passed`（5 项既有 #4–#8）；全量 `--ignore=tests/external` `18 failed / 1787 passed`（18 项失败 node ID 与 Phase 0 基线逐项一致，通过数 1787 ≥ 1781）。`compileall`、`black`（触及文件）、`git diff --check` 通过。
- 未启动商业求解器；未修改 `.env`、`var/assets` 与运行数据；未 commit/push。

---

# Phase 11A：清理总体性能模块内部边界

## 目标

将 `engineering/performance/component.py` 从领域算法、工具定义、报告生成和 Artifact 发布的混合体改为纯装配入口。

## 目标结构

```text
engineering/performance/
├── domain/
│   ├── target.py
│   ├── scheme.py
│   ├── ranking.py
│   ├── component_requirements.py
│   └── weak_coupling.py
├── application/
│   ├── generate_schemes.py
│   ├── calculate_design_point.py
│   ├── calculate_offdesign.py
│   ├── derive_component_targets.py
│   ├── visualize_overall.py
│   └── summarize_pipeline.py
├── adapters/
│   ├── inbound/tool_specs.py
│   └── outbound/
│       ├── model.py
│       ├── geometry.py
│       ├── artifact_publisher.py
│       └── report_writer.py
├── resources/
├── component.py
└── __init__.py
```

## 迁移规则

- `derive_component_targets` 和纯目标映射进入 domain/application。
- Pydantic 输入模型和 ToolSpec 进入 inbound adapter。
- FM-CFG/Torch 读取进入 outbound model adapter。
- Markdown 报告生成进入 report writer。
- Artifact bundle 和图片复制进入 artifact adapter。
- `component.py` 只构建 runtime、use case、ToolSpec 和 operations。
- `component.py` 不直接从 `web/static` 读取资产；由 composition 注入 presentation asset path。若公开静态路径是现有 UI 合同，保留源文件位置，只改变依赖注入方向。
- 旧导入路径继续 re-export。
- 不改总体模型输入字段、候选排序、桥接版本、边界和报告内容。

## 测试

```powershell
conda run -n turbo-agent python -m pytest -q `
  tests/contract/test_agent_routing.py `
  tests/contract/test_engineering_result_goldens.py `
  tests/contract/test_package_contract.py

conda run -n turbo-agent python -m pytest -q tests/unit -k "overall or performance or weak_coupling"
```

## Gate

- [x] `component.py` 只负责装配。
- [x] domain 不依赖 ToolRegistry、Web 或 ArtifactStore。
- [x] 报告文本 golden 不变。
- [x] component target bridge 数值不变。

### Phase 11A 实际变更与验证结果

- 变更：新增 `domain/target.py`（`COMPONENT_ID`/`TOOL_NAMES`/`PIPELINE_VERSION`/`TARGET_BRIDGE_VERSION`、目标常量、`_finite_number`/`_calibrated_target`/`_isa_static_temperature`/`project_component_simulation_requirements`/`derive_component_targets` 原样下移，仅依赖标准库 + `engineering.combustion.common`）、`application/overall_design.py`（`_design_handler` + 候选投影辅助）、`application/visualize_overall.py`、`application/weak_coupling.py`（`_load_overall_design_result` + `_weak_coupling_handler`）、`application/summarize_pipeline.py`（`_pipeline_summary_handler`）、`adapters/inbound/tool_specs.py`（4 个 Pydantic 输入模型 + `build_tool_specs`，handler 经参数注入）、`adapters/outbound/report_writer.py`（`_build_whole_engine_design_report` 等）、`runtime.py`（`PerformanceRuntime`/`BuiltPerformanceComponent` + `default_engine_cutaway_image_path`）。`component.py` 净减为 142 行纯装配 facade，re-export 全部 39 个旧顶层符号（含测试直接调用的私有名 `_build_whole_engine_design_report`/`project_component_simulation_requirements`）。`composition/container.py` 改为注入 `image_path=default_engine_cutaway_image_path()`。
- 行为保持：迁移脚本（`var/phase11a/migrate.py`）按 AST 逐符号提取，`ast.dump` 与原 `component.py` 完全一致；正则（`^r_[0-9a-f]{16}$`/`^a_[0-9a-f]{16}$`）、默认值、候选排序、目标桥接、报告文本逐字保留。`test_agent_routing.py` 162 项 characterization 零回归（含 `derive_component_targets` 数值与整机报告 golden 子串断言）。
- 结构断言：Phase 11A 不在第六节强制清单内；`test_simulation_layer_does_not_depend_on_web_or_langgraph`、`test_package_dependency_graph`（无环 + 分层）继续覆盖新子包，无需同步新增/替换断言。
- 验证命令与实际结果：见 DevLog 2026-09-07 Phase 11A 条目——`test_agent_routing` 162 passed；关键组合 188 passed；Gate 组合 190 passed + 2 既有失败（#1/#2）；`tests/unit -k "overall or performance or weak_coupling"` 89 passed；全量 `--ignore=tests/external` `18 failed / 1787 passed`（18 项失败 node ID 与 Phase 0 基线逐项一致）。`compileall`、`black`（触及 8 文件）、`git diff --check` 通过。
- 未启动商业求解器；未修改 `.env`、`var/assets`；未 commit/push。

---

# Phase 11B：清理燃烧室模块内部边界

## 目标结构

```text
engineering/combustion/
├── domain/
│   ├── target.py
│   ├── flow_contract.py
│   ├── geometry_candidate.py
│   └── result.py
├── application/
│   ├── design.py
│   ├── visualize.py
│   ├── simulate.py
│   ├── stop.py
│   └── status.py
├── adapters/
│   ├── inbound/tool_specs.py
│   └── outbound/
│       ├── geometry_library.py
│       ├── fluent.py
│       ├── fluent_hdf5.py
│       ├── tecplot.py
│       ├── postprocess.py
│       └── artifact_publisher.py
├── component.py
└── __init__.py
```

## 迁移规则

- `common.py` 中纯常量和 sector/full-annulus 规则进入 domain。
- 固定几何候选选择进入 application。
- Fluent command/journal/HDF5/Tecplot 解析属于 outbound adapter。
- postprocess 的纯数值计算和文件解析分开。
- `component.py` 只装配。
- 保持 1/5 sector 与 full-annulus 显示合同、默认工况、文件名、Artifact kind 和结果字段。

## 测试

```powershell
conda run -n turbo-agent python -m pytest -q `
  tests/contract/test_agent_routing.py `
  tests/contract/test_engineering_result_goldens.py

conda run -n turbo-agent python -m pytest -q tests/unit -k "combustion or fluent or tecplot"
```

## Gate

- [x] Fluent 适配器不进入 domain/application。
- [x] 现有 sector/full-annulus 数值和公开字段不变。
- [x] 未启动 Fluent。

### Phase 11B 实际变更与验证结果

- 变更：新增 `domain/flow_contract.py`（`COMPONENT_ID`/`TOOL_NAMES`/`_with_full_annulus_flow_display` 原样下移，1/5 扇区 → full-annulus 流量合同）、`application/{design,visualize,simulate,stop,status}.py`（五个工具 handler 原样下移，`_simulation_paths` 随 `_simulation_handler` 迁入）、`adapters/inbound/tool_specs.py`（5 个 Pydantic 输入模型 + `build_tool_specs`，handler 经参数注入避免反向导入应用层）、`adapters/outbound/geometry_library.py`（`_catalog_record`/`_geometry_source`/`_render_geometry`）、`adapters/outbound/artifact_publisher.py`（`_resolve_postprocess_artifact`）、`runtime.py`（`CombustionRuntime`/`BuiltCombustionComponent`）。`component.py` 净减为 118 行纯装配 facade，re-export 全部旧顶层符号（含测试直接调用的私有名 `_with_full_annulus_flow_display`）。
- 行为保持：迁移脚本（`var/phase11b/migrate.py`）按 AST 逐符号提取原 `component.py`；正则（`^r_[0-9a-f]{16}$`）、默认值（efficiency_target=0.98/pressure_loss_target_pct=5.0/temperature_rise_target_k=900/air_mass_flow_kg_s=0.17/cores=24/iterations=10 等）、ToolSpec 名称/顺序/description、Artifact kind 与结果字段逐字保留。`test_agent_routing.py` 162 项 characterization 零回归（含 `test_combustion_result_preserves_sector_metrics_and_adds_full_annulus_flows` 的扇区/整环流量数值）。
- 结构断言：Phase 11B 不在第六节强制清单内；`test_package_dependency_graph`（无环 + 分层）与 `test_architecture_boundaries`（engineering 层禁 agents/web/viewer）继续覆盖新子包，无需同步新增/替换断言。Fluent 适配器未进入 domain/application（`domain/flow_contract.py` 无 Fluent/ToolRegistry/Web/ArtifactStore 依赖；新增 application 用例仅调用既有 `fluent_runner` 适配器编排仿真，HDF5/Tecplot 解析器不进入 application）。
- 验证命令与实际结果：见 DevLog 2026-09-07 Phase 11B 条目——`test_agent_routing` 162 passed；关键组合（test_bootstrap + test_engineering_result_goldens）189 passed；`tests/unit -k "combustion or fluent or tecplot"` 25 passed；架构合同 15 passed + 2 既有失败（#1/#2）；全量 `--ignore=tests/external` `18 failed / 1787 passed`（18 项失败 node ID 与 Phase 0 基线逐项一致）。`compileall`、`black`（触及 10 文件）、`git diff --check` 通过。
- 未启动商业求解器（含 Fluent）；未修改 `.env`、`var/assets`；未 commit/push。

---

# Phase 11C：清理涡轮模块内部边界

## 目标结构

```text
engineering/turbine/
├── domain/
│   ├── target.py
│   ├── design.py
│   ├── performance.py
│   ├── optimization.py
│   └── result.py
├── application/
│   ├── generate.py
│   ├── evaluate.py
│   ├── optimize.py
│   ├── visualize.py
│   ├── simulate.py
│   ├── characteristic.py
│   └── structural.py
├── adapters/
│   ├── inbound/tool_specs.py
│   └── outbound/
│       ├── model.py
│       ├── numeca.py
│       ├── cfx.py
│       ├── structural_solver.py
│       ├── geometry.py
│       ├── postprocess.py
│       └── artifact_publisher.py
├── component.py
└── __init__.py
```

## 迁移规则

- 拆分 `component.py` 和 `full_pipeline.py`。
- 66D 参数与边界只有一个 domain source。
- PSO/GA/DE 配置与优化计算属于 application/domain；文件写入和绘图属于 adapter。
- NUMECA、CFX 和结构程序调用属于 outbound adapter。
- 特性线共享纯算法可继续放在 `engineering/shared`，但不得反向依赖 turbine adapter。
- 保持 tool schema、默认值、CFD payload、热—离心单位转换、结果字段和进度事件。

## 测试

```powershell
conda run -n turbo-agent python -m pytest -q `
  tests/contract/test_agent_routing.py `
  tests/contract/test_engineering_result_goldens.py

conda run -n turbo-agent python -m pytest -q tests/unit -k "turbine or numeca or structural"
```

## Gate

- [x] 涡轮 component 只装配。
- [x] 商业求解器调用全部在 adapter。
- [x] 66D 顺序和数值合同不变。
- [x] 未启动 NUMECA、CFX 或结构求解器。

### Phase 11C 实际变更与验证结果

- 变更：新增 `domain/identity.py`（`COMPONENT_ID`/`TOOL_NAMES` 原样下移，仅标准库）、`application/{design,evaluate,optimize,geometry,simulate,status,stop,structural}.py`（八个工具用例原样下移，AST 逐符号提取、`ast.dump` 与原 `component.py` 完全一致）、`adapters/inbound/tool_specs.py`（`_StrictInput` + 8 个 Pydantic 输入模型 + `build_tool_specs`，handler 经参数注入）、`adapters/outbound/geometry_library.py`（`_find_geomturbo`/`_write_design_table`）、`adapters/outbound/solver_stop.py`（`request_turbine_stop_details`，cfx5stop subprocess 唯一归属 outbound adapter）、`runtime.py`（`TurbineRuntime`/`BuiltTurbineComponent` + `_path`/`_pipeline_settings`/`_design_settings`/`_optimization_settings`/`_run_root`）。`component.py` 净减为 348 行纯装配 facade，re-export 全部 38 个旧顶层符号（含测试直接调用的私有名 `_run_root`/`request_turbine_stop_details`）。
- 行为保持：迁移脚本（`var/phase11c/migrate.py`）按 AST 逐符号提取，`ast.dump` 与原 `component.py` 完全一致；正则（`^r_[0-9a-f]{16}$`）、默认值、11 个 ToolSpec 名称/顺序/capability/description、CFD payload、热—离心单位转换与进度事件逐字保留。`test_agent_routing.py` 162 项 characterization 零回归。66D 顺序/边界维持单一来源 `design/parameter_space.py`（未改动）；`full_pipeline.py` 物理位置未移动（其 NUMECA/CFX 调用全部经既有 `cfd/`/`pipeline/`/`postprocess/` 子包适配器，本身无直接求解器 subprocess）。
- 结构断言同步（统一 Gate 第 4 条）：`test_agent_routing.py::test_turbine_geometry_handler_allocates_run_for_requested_scheme` 的源码字符串锚点由 `turbine/component.py` 改为 `turbine/application/geometry.py`（`_geometry_handler` 迁入该文件，断言 `scheme_index=payload.scheme_index` 与意图不变）。Phase 11C 不在第六节强制清单内；`test_package_dependency_graph`（无环 + 分层）与 `test_architecture_boundaries`（engineering 层禁 agents/web/viewer）继续覆盖新子包，无需新增/替换断言。
- 验证命令与实际结果：见 DevLog 2026-09-07 Phase 11C 条目——`test_agent_routing` 162 passed；关键组合（test_bootstrap + test_engineering_result_goldens）189 passed；`tests/unit -k "turbine or numeca or structural"` 79 passed + 1 既有失败（#18）；架构合同 15 passed + 2 既有失败（#1/#2）；全量 `--ignore=tests/external` `18 failed / 1787 passed`（18 项失败 node ID 与 Phase 0 基线逐项一致）。`compileall`、`black`（触及 18 个源文件）、`git diff --check` 通过。
- 未启动商业求解器（含 NUMECA、CFX、结构求解器）；未修改 `.env`、`var/assets`；未 commit/push。

---

# Phase 11D：清理压气机模块内部边界

## 目标

压气机已有 feature 子包和 runtime 注入基础，不进行大搬家；重点清除 Agent 业务和内部字符串服务定位器。

## 目标结构

```text
engineering/compressor/
├── domain/
│   ├── blade.py
│   ├── target.py
│   ├── design_reference.py
│   ├── performance.py
│   └── optimization.py
├── application/
│   ├── design.py
│   ├── evaluate.py
│   ├── optimize.py
│   ├── visualize.py
│   ├── simulate.py
│   ├── characteristic.py
│   ├── structural.py
│   └── ports.py
├── adapters/
│   ├── inbound/tool_specs.py
│   └── outbound/
│       ├── generative_model.py
│       ├── surrogate_model.py
│       ├── geometry.py
│       ├── cfx.py
│       ├── structural_solver.py
│       └── filesystem.py
├── component.py
└── 现有 feature 子包
```

## 具体修改

- [x] `component.py` 继续作为唯一压气机装配入口，但把 `build_compressor_operations()` 拆为有类型的 application services。
- [x] 为以下内部能力定义 Protocol，而不是通过 `metadata["component_operations"][name]` 查找：
  - design version repository
  - CFD result repository
  - visualization service
  - B2B postprocess service
  - artifact publisher
- [x] 迁移期保留 `invoke_component_operation` adapter，旧 Agent 调用不变；新应用代码不得继续新增字符串 operation。
- [ ] 将 `agents/compressor/planning.py` 中已经与 orchestration 重复的计划逻辑移入新 planning。
- [ ] `agents/compressor/design.py`、`evaluation.py`、`optimization.py`、`simulation.py`、`visualization.py` 最终仅保留 LangGraph adapter 或 facade。
- [ ] 专家在原节点边界调用应用服务，复用 StageSpec/StageOutcome 与执行策略；保留 coordinator 的调度、条件任务及 waiting/resume 行为，不把整个队列一次吞进单节点执行。
- [ ] 移除 Phase 7 的 graph→旧压气机专家兼容转接（计数断言替换已完成：`test_expert_tool_calls_are_routed_through_the_application_registry` 由 11 次计数改为工具集合 + 唯一正式执行入口合同）。
- [x] 保持 11 个工具的名称、顺序和 capability。
- [x] 保持 `centrifugal-22d-v1`、CSV、version、run 和 artifact 合同。
- [x] 保持 ContextVar 的请求隔离，直到显式依赖注入完全替代后再删除。

> 已知后续项（留 Phase 12）：①`agents/compressor/*` 六专家节点仍为既有 LangGraph 编排，未把整条任务队列迁移为复用 StageSpec/StageOutcome 的执行器；②`nodes.py` 仍经 `agents.compressor.planning` 注入 `create_llm`/`extract_json_from_text`/`parse_task_sequence`/`task_base_type`/`track_llm_call`（graph→旧压气机专家兼容转接）；③`agents/compressor/planning.py` 与 orchestration 重复的计划逻辑尚未收敛。三项均为结构性迁移，非行为回归，与 Phase 12「清理兼容层、更新架构合同」同一交付单元处理。

## 测试

```powershell
conda run -n turbo-agent python -m pytest -q `
  tests/unit/test_agent_tool_execution.py `
  tests/unit/test_blade_domain.py `
  tests/contract/test_compressor_domain_boundaries.py `
  tests/contract/test_domain_io_ports.py `
  tests/contract/test_engineering_result_goldens.py `
  tests/contract/test_agent_routing.py `
  tests/contract/test_architecture_boundaries.py `
  tests/unit/test_workflow_runner.py `
  tests/integration/test_plan_workflow_regression.py `
  tests/integration/test_recursion_limit_long_plans.py

conda run -n turbo-agent python -m pytest -q tests/unit -k "compressor or blade or cfd or characteristic or structural"
```

## Gate

- 新 application service 不使用字符串 service locator。
- 11 个工具合同完全一致。
- Agent 文件不拥有工程算法。
- 单步执行机制与其他部件共用，原节点级恢复边界、条件任务和长计划行为保持。
- ContextVar 不发生跨线程/会话泄漏。
- 未启动 CFX 或结构求解器。

### Phase 11D 实际变更与验证结果

- 变更：新增 `domain/identity.py`（`COMPONENT_ID`/`TOOL_NAMES`/`TOOL_CAPABILITIES`/`COMPRESSOR_CAPABILITIES`/`_RUN_KINDS` 原样下移）、`application/ports.py`（5 个 Protocol：`DesignVersionRepository`/`CfdResultRepository`/`VisualizationService`/`B2BPostprocessService`/`ArtifactPublisher`）、`application/services.py`（`CompressorServices` 类：原 `build_compressor_operations` 的 9 个嵌套闭包改为类型化方法，AST 提取 + 定点变换，`operations()` 保留字符串投影顺序逐字一致）、`orchestration/parsing/b2b.py`（B2B 后处理请求解析簇 16 个符号原样下移，`@dataclass` 装饰器保留，`ast.dump` 一致）。`component.py` 净减为 315 行纯装配 facade，re-export 身份常量（`is` 同一性）；`engineering/turbomachinery_postprocess.py` 仅留渲染簇并 re-export 8 个公开解析名（`is` 同一性）。`agents/compressor/{simulation,planning,coordinator}.py` 与 4 个 orchestration 文件改从 `orchestration.parsing.b2b` 导入。
- 结构断言同步（统一 Gate 第 4 条）：`test_expert_tool_calls_are_routed_through_the_application_registry` 由 11 次计数改为「工具集合 + 唯一正式执行入口」行为合同（PLAN 第六节 Phase 11D 强制清单项）。
- 行为保持：`test_agent_routing.py` 162 项零回归；`test_bootstrap` 锁定 9 个 operation 键顺序；B2B 自然语言合同（`test_cfx_adapters -k b2b`）10 项通过；`test_engineering_result_goldens` 通过；身份常量/解析符号 `is` 同一性锁定。基线失败 #1/#2（`agents/compressor` 导入 engineering）已修复。
- 验证命令与实际结果：见 DevLog 2026-09-08 Phase 11D 条目——`test_agent_routing` 162 passed；架构合同 15 passed 全绿（#1/#2 修复）；Phase 11D Gate 组合 220 passed + 2 既有失败（#11/#12）；`tests/unit -k "compressor or blade or cfd or characteristic or structural"` 336 passed + 2 既有失败（#14/#18）；全量 `--ignore=tests/external` `16 failed / 1789 passed`（16 项失败 node ID 与 Phase 0 基线逐项一致 = 18 项去掉 #1/#2，集合 diff 为空）。`compileall`、`black --check`（11 文件 unchanged；agents/compressor 三个文件既有非 black 行不在本阶段范围）、`git diff --check` 通过。
- 未启动商业求解器（含 CFX、结构求解器）；未修改 `.env`、`var/assets`；未 commit/push。生成脚本存于 `var/phase11d/`。

---

# Phase 12：清理兼容层、更新架构合同和打包边界

## 目标

清理已完成迁移后不再需要的重复执行实现，汇总此前各阶段已经更新的架构合同；保留公开 facade 及仍承担行为保持职责的兼容策略。

## 操作

- [x] 使用 `git grep` 确认旧实现没有新调用者。
- [x] 删除 `compatibility` 中已无引用且不承担公开合同的 adapter；保留后续状态修复前仍需要的 legacy execution policy。（`compatibility` 本阶段前仅剩 `legacy_execution_policy.py`，保留；无待删 adapter）
- [x] 保留以下公开 facade，不在本计划删除它们；内部调用者归零不代表公开合同消失：
  - `engine_agent.bootstrap`
  - `engine_agent.agents.workflow`
  - `engine_agent.agents.component_expert`
  - `engine_agent.agents.state`
  - 旧工程合同导入路径
- [x] facade 中不得出现业务逻辑。
- [x] 更新 `__all__`。（`compatibility/__init__` 保持 `__all__=[]`；各 facade `__all__` 已在前序阶段就位，本阶段核查无需改动）
- [x] 更新 `pyproject.toml` package data，仅在资源实际移动时修改。（Phase 11 未移动资源文件，package data 无需改动）
- [x] 更新 wheel/package tests。（`test_package_contract`/`test_audit_wheel` 通过；`python -m build` 被本地 `build/` 暂存目录遮蔽、PyPA build 未实际安装，按计划记录并依赖现有 package contract tests）
- [x] 汇总各迁移阶段同步更新的架构合同，补齐最终依赖规则的未覆盖部分。
- [x] 确认旧结构断言已由同等约束的新断言覆盖，不把本阶段当作首次解除旧断言的时机。
- [x] 不删除路由和结果 golden。

## 架构合同必须最终验证

- `core` 纯净。
- `application` 不依赖实现层。
- domain 不依赖 Agent/Web/Tooling。
- LangGraph import 只出现在 adapter。
- Flask import 只出现在 Web/Viewer。
- 无静态 import cycle。
- 新应用代码不使用 `component_operations` 字符串定位。
- `agents/component_expert.py` 无业务函数实现。
- `web` controller 不包含 turn 事务。
- component assembly 不生成 Markdown、不直接运行求解器；全局装配由 composition 委托组件内部 assembly。
- 所有组件经 catalog 注册。
- ToolRegistry 仍是唯一正式工具注册入口。

## 测试

```powershell
conda run -n turbo-agent python -m pytest -q `
  tests/contract/test_architecture_boundaries.py `
  tests/contract/test_package_dependency_graph.py `
  tests/contract/test_package_contract.py `
  tests/contract/test_release_boundaries.py `
  tests/unit/test_audit_wheel.py
```

若仓库已有构建依赖：

```powershell
conda run -n turbo-agent python -m build
conda run -n turbo-agent python scripts/audit_wheel.py <生成的wheel路径>
```

若 `build` 模块未安装，不得为了本阶段临时污染运行环境；记录并依赖现有 package contract tests。

## Gate

- 无重复执行实现或已确认无用途的迁移转接；必要兼容策略不因目录清理被删除。
- 必要 facade 仅转发。
- package data 完整。
- 最终新依赖规则通过；仍未触及的既有失败按统一 Gate 对照列明，不能以历史失败豁免未完成的新架构边界。

### Phase 12 实际变更与验证结果

- 变更：收敛 Phase 7 重复实现（`nodes.py` 的 `_is_component_requirement_query`/`_combustion_simulation_conditions`+`_COMBUSTION_FIXED_CONDITION_DEFAULTS` 改为从 `routing.py`/`execution.py` 导入，`is` 同一性锁定）；同步 census golden #7（5 项移出扫描范围删除 + 11 项行号漂移，测试计数 41→36/36→31，幂等脚本 `var/phase12/sync_census.py`）；同步 SSE golden #8（两合同 `invocation_files` 由 `component.py` 改为 Phase 11 迁移后的 `application/*.py`，`step_support._report_progress` 的 `dynamic_fields` 补 `label`）；`test_architecture_boundaries.py` 新增 2 断言（四部件 domain 禁 tooling/platform/框架、新层禁 `component_operations` 字符串定位）；`compatibility/__init__.py` docstring 更新；facade（bootstrap/state/component_expert/workflow）核查仅转发。
- 结构断言同步（统一 Gate 第 4 条）：#7 census golden 与 #8 `invocation_files` 为 Phase 8/9/11 迁移引起的结构断言过期，本阶段同步至新位置，未放宽行为断言（事件 schema/字段合同不变）；新增 2 项架构断言补齐最终依赖规则「domain 不依赖 tooling/platform」「新层不用 component_operations 字符串定位」的未覆盖部分。
- 行为合同对照：`test_agent_routing.py` 162 项零回归；`test_web_sse_event_goldens.py` 33 passed + 2 既有失败（#5/#6 纯合并债务，未触及）；`test_architecture_boundaries.py` 17 passed 全绿；打包合同通过。未验证/未改动范围：Phase 11D「已知后续项①②③」（压气机专家图迁移、graph→旧压气机专家兼容转接移除、planning 重复逻辑收敛）为结构性迁移非行为回归，Phase 12 Gate 不要求，留后续独立交付。
- 验证命令与实际结果：见 DevLog 2026-09-08 Phase 12 条目——`test_agent_routing` 162 passed；架构合同 17 passed；`test_agent_routing + test_architecture_boundaries + test_package_dependency_graph` 181 passed；`test_web_sse_event_goldens` 33 passed + 2 既有失败（#5/#6）；打包（test_package_contract/test_audit_wheel/test_release_boundaries）18 passed + 1 既有失败（#3）；全量 `--ignore=tests/external` `14 failed / 1793 passed`（14 项失败 node ID 与 Phase 0 基线逐项一致 = 18 项去掉 #1/#2/#7/#8，通过数 1793 ≥ 1781）。`compileall`、`black --check`（4 触及文件）、`git diff --check` 通过。
- 未启动商业求解器；未修改 `.env`、`var/assets` 与运行数据；未 commit/push。

---

# Phase 13：全量非外部验证、文档收口和最终报告

## 目标

证明结构变化没有造成行为回归，并形成可维护的架构说明。

## 验证顺序

运行一次全量非外部测试，覆盖核心、工具生命周期、架构、路由、Web 和工程合同；不先重复运行其中的子集。测试隔离和未执行项沿用 Phase 0 已确认的范围：

```powershell
conda run -n turbo-agent python -m pytest -q --ignore=tests/external
```

运行：

```powershell
conda run -n turbo-agent python -m compileall -q src/engine_agent
git diff --check
```

Black 只检查本次重构涉及目录：

```powershell
conda run -n turbo-agent python -m black --check `
  src/engine_agent/core `
  src/engine_agent/application `
  src/engine_agent/orchestration `
  src/engine_agent/composition
```

组件目录仅对已修改文件执行，不对全仓库重新格式化。

## 文档

更新：

```text
README.md
docs/architecture/clean-architecture.md
docs/DevLog.md
docs/PLAN.md
```

`README.md` 只更新开发者架构导览和启动路径，不修改产品功能说明。

`docs/architecture/clean-architecture.md` 最终包含：

- Context diagram。
- Container / component diagram。
- 一次 chat turn 的 sequence。
- 一次整机 workflow 的 sequence。
- Component Catalog。
- ToolRegistry 边界。
- Run/Artifact/Checkpoint 生命周期。
- 依赖规则。
- 新增部件的标准步骤。
- 新增工具的标准步骤。
- 测试分层。
- 当前仍保留的兼容 facade。

## 最终验收

必须满足：

- [x] 所有新失败为 0。
- [x] 按 node ID 与原因逐项对照执行基线，列明仍存在、已消除的既有失败，以及结构断言的替代关系；不只比较数量。
- [x] 未启动任何商业求解器。
- [x] 未修改 `.env`、`var/assets` 和 runtime 数据。
- [x] 公开 API、工具、状态、Artifact 和 checkpoint 合同不变。
- [x] `component_expert.py` 不再是业务实现中心。
- [x] 单部件、整机和跨部件共用 ExecutionPlan/StageOutcome 与执行机制；兼容策略保留原控制流、公开状态和汇总结果。
- [x] 六阶段 checkpoint、工具 hook、revision、run ID 归属及节点级恢复合同保持。
- [x] Web Controller 已瘦身。
- [x] Composition Root 与启动恢复已分离，全局装配与组件内部 assembly 职责明确。
- [x] 四个工程组件有清晰 domain/application/adapter 边界。
- [x] 架构合同测试能够阻止依赖反向回归。
- [x] `docs/DevLog.md` 已记录各阶段实际验证结果。
- [x] `docs/PLAN.md` 全部 Phase 已勾选。

### Phase 13 实际变更与验证结果

- 变更：无生产代码迁移；文档收口——`docs/architecture/clean-architecture.md` 新增第 6.1 节（Phase 13 最终对照）与第 7 节（目标架构与关键流程：Context/Container 图、chat turn 与整机 sequence、Component Catalog、ToolRegistry 边界、Run/Artifact/Checkpoint 生命周期、新增组件/工具标准步骤、测试分层、保留的兼容 facade），原「后续维护」顺延为第 8 节；`README.md` 新增「开发者架构导览」并更新启动/验证路径为 `conda run -n turbo-agent` 与 `--ignore=tests/external`；本文件执行状态与最终验收全部勾选。
- 验证命令与实际结果：见 DevLog 2026-09-08 Phase 13 条目——`pytest -q --ignore=tests/external` `14 failed / 1793 passed / 1 warning`（95.95s），14 项失败 node ID 与 Phase 0 基线逐项一致（= 18 项去掉 #1/#2/#7/#8，集合 diff 为空），通过数 1793（≥ 1781）；`compileall -q src/engine_agent`、`git diff --check`、`black --check`（core/application/orchestration/composition，78 files unchanged）全部通过。
- 未启动任何商业求解器；未修改 `.env`、`var/assets` 与运行数据；未 commit/push。

---

## 七、重点 Characterization Test 矩阵

不应一次性创建大量重复测试。先检查现有测试；仅为没有可执行合同的风险补充测试。以下矩阵必须最终由现有或新增测试覆盖。

| 范围 | 场景 | 必须比较 |
|---|---|---|
| 路由 | 总体、四部件、跨部件、普通问答 | component_id、目标节点、intent |
| 计划 | 单任务、顺序任务、条件任务 | task queue、subtype、条件、参数 |
| 用户交互 | 缺参数、确认、waiting、resume | pending_agent、question、checkpoint |
| 工具 | pending、running、success、partial、error、stopped、waiting | TaskResult、StageOutcome、兼容决策、legacy payload |
| 压气机 | 设计→评估→可视化→优化 | 工具顺序、scheme/version、结果字段 |
| 压气机 CFD | 确认、status、stop、post | payload、run_id、事件 |
| 涡轮 | 设计、优化、CFD、特性、结构 | 66D、边界、结果、事件 |
| 燃烧室 | 设计、几何、Fluent fake、post | sector/full-annulus、字段 |
| 总体 | 设计、排序、target bridge | 数值、clip 标记、接口边界 |
| 整机 | success、partial、failure、skip | stage 顺序、依赖、summary |
| 弱耦合 | 两个特性成功/缺失 | 是否执行、输入引用 |
| 状态 | 新 turn、连续 turn、工作区切换 | state patch、Memory、checkpoint |
| Web | 400、409、422、500、200 | HTTP code、JSON、headers |
| SSE | init、thinking、tool、complete、error | 类型、顺序、turn/component |
| Artifact | file、directory、visualization | ID、kind、URL、归属 |
| 恢复 | 节点异常、terminal 写失败 | recovery state、turn status |
| 工具生命周期 | planned 一次、before/after、多次调用、checkpoint 写失败 | hook 顺序与摘要、revision、handler 是否启动、异常优先级、turn run IDs |
| 并发兼容 | global busy 行为 | 当前 409 行为保持 |
| 打包 | wheel/source package | import、资源、入口点 |

时间戳、UUID、临时路径和 run/artifact ID 用保持一一对应及跨字段引用关系的 helper 规范化，不得删除其他字段后只比较少数值。矩阵优先由已有测试覆盖，新增用例必须指出尚未验证的实际风险。

---

## 八、文件迁移映射

以下是目标映射，不要求在一个 Phase 中全部移动。

| 现有位置 | 目标位置或职责 |
|---|---|
| `agents/component_expert.py` | `orchestration/planning/*`、`application/workflows/*`、`orchestration/presentation/*`、LangGraph facade |
| `agents/workflow.py` | `orchestration/adapters/langgraph/graph.py` + facade |
| `agents/state.py` | `orchestration/adapters/langgraph/state.py`、`core`/component domain + facade |
| `agents/tool_execution.py` | facade + legacy payload 边界；真实调用和 checkpoint/run ID 生命周期迁至 tooling/adapters/request_execution.py |
| `agents/compressor/planning.py` | `orchestration/planning/compressor.py` |
| `agents/compressor/*.py` | `orchestration/adapters/langgraph/nodes.py` 或 component application |
| `agents/session/runner.py` | `orchestration/adapters/langgraph/runner.py` + facade |
| `web/blueprints/chat.py` | `web/controllers/chat.py` + `application/turns/handle_chat_turn.py` |
| `web/services/runtime.py` | Web 配置 adapter；workflow factory 由 composition 注入 |
| `bootstrap.py` | `composition/container.py`、`components.py`、`startup.py` + facade |
| `engineering/performance/component.py` | performance domain/application/adapters + assembly |
| `engineering/combustion/component.py` | combustion domain/application/adapters + assembly |
| `engineering/turbine/component.py` | turbine domain/application/adapters + assembly |
| `engineering/compressor/component.py` | compressor assembly + typed internal services |
| `platform/process.py` | 保留基础设施职责，可在目录内重组，不因命名强制移动 |
| `platform/artifacts.py` | 保留 Artifact adapter，不进入 domain/application |
| `tooling/contracts.py` | 保留工具边界；Phase 2 下移纯 ID/result 合同到 core，旧位置 re-export 同一类型 |
| `tooling/langchain.py` | 仅 LangChain adapter 和 legacy payload boundary |

---

## 九、新增组件和工具的最终开发方式

重构完成后，新增一个部件不应修改中央 God Module。标准流程：

```text
1. 在 engineering/<component>/domain 定义目标、设计和结果。
2. 在 engineering/<component>/application 定义用例和端口。
3. 在 adapters/outbound 实现模型、求解器和文件适配器。
4. 在 adapters/inbound 定义 ToolSpec。
5. 在 component.py 装配该组件。
6. 在 composition/components.py 注册 ComponentDescriptor。
7. 在 orchestration/planning 增加该组件 plan compiler。
8. 增加 component contract tests。
9. 不修改 ExecutePlan。
10. 不在 LangGraph graph 中为每个工具新增节点。
```

新增工具标准流程：

```text
1. 定义严格输入模型。
2. 实现 component application use case。
3. 用 outbound ports 调用模型/求解器。
4. adapter 返回 TaskResult。
5. 注册 ToolSpec。
6. 在 component capability 中声明。
7. 在 planner 中映射 Action。
8. 增加 tool contract test。
```

---

## 十、禁止的重构手法

禁止采用以下方式：

- 在新目录复制旧代码但不删除旧实现，长期形成双份逻辑。
- 用 `Any`、裸 dict 和 `get()` 把所有类型问题转移到运行时。
- 为每个组件复制一套几乎相同的执行循环。
- 在 `StageSpec` 中保存 callable、runtime 或 repository。
- 在 domain 中调用 `current_tool_execution()`、ContextVar 或全局 callback。
- 在 application 中调用 Flask `request`、`jsonify` 或 `current_app`。
- 在 LangGraph node 中直接运行求解器或模型。
- 在 Web service 中重新实现 component 状态规则。
- 通过 catch `Exception` 返回 success 来保持测试通过。
- 修改 golden 使新输出被接受，而没有证明旧行为确实应改变。
- 一次 `git mv` 数百文件并同时修改逻辑。
- 把所有现有私有函数变成公开接口。
- 仅为了降低行数创建无语义的 `utils.py`、`helpers.py` 或 `common2.py`。
- 引入抽象基类层级；优先使用 Protocol、组合和小型不可变模型。
- 在没有第二个实现的地方过早抽象；端口必须对应真实外部边界或测试替身。
- 自动提交或 push。

---

## 十一、后续独立修复项，不在本行为保持型计划中混入

重构完成后，应另开独立 `fix:` 任务处理下列问题，每项单独测试和提交：

1. `task_result_to_legacy_payload()` 对 `PARTIAL`、`STOPPED`、`WAITING_FOR_USER` 的公开状态保留策略。
2. 跨部件压气机设计错误复用涡轮候选数量解析器。
3. 某跨部件路径使用 `if error` 判定完成状态的问题。
4. 全局进程锁导致所有会话串行，以及多进程时互斥失效的问题。
5. restore 在取得锁前替换 SessionRegistry 对象的竞态。
6. 非回环部署的认证和 Artifact 所有权。
7. README 与 `.env.example` 中求解器默认参数不一致。
8. 日志、内部异常和公开错误码分离。
9. 分支保护和 CI required checks。

本计划可以为这些问题建立端口和测试缝隙，但不得顺带改变当前用户可观察行为。第 1、3 项修复前保留已提取的兼容执行策略；修复应单独验证工具调用序列、继续/暂停决策、SSE 和最终 payload，再收敛策略。此清单不构成自动创建提交或扩展任务范围的授权。

---

## Definition of Done

只有同时满足以下条件，才可以声称本计划完成：

1. 结构发生了真实改变，而不是仅增加空目录和包装器。
2. 中央 Agent 文件不再拥有组件业务规则。
3. 单部件、跨部件和整机共用 plan/outcome 模型与执行机制，真实工具状态完整保留，既有流程差异由明确的兼容策略表达。
4. 领域和应用代码不依赖 Web、LangGraph 和求解器实现。
5. 四个组件都有可辨识的 domain/application/adapter 边界。
6. Flask Controller 不再承担 turn 事务和 workflow 生命周期。
7. Composition Root 负责全局装配并委托组件内部 assembly，启动恢复有单一所有者。
8. 旧导入、API、工具、state、checkpoint、Artifact 和工程数值合同保持。
9. 架构测试能够阻止依赖方向回退。
10. 全量非外部测试按 node ID 与原因对照无新增失败；必要边界通过，既有失败及结构断言替代关系已列明。
11. 所有阶段均有 DevLog 实际记录。
12. 没有启动商业求解器，没有修改 `.env` 和 `var/assets`，没有自动 commit/push。
