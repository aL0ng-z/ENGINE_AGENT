# EngineAgent 项目架构

本文依据当前 `src/engine_agent/` 的实现整理，说明系统组成、模块职责、执行流程及数据关系。对应项目版本为 `0.3.0`，代码基点为 `d80c899`，整理日期为 2026-09-08。

## 1. 系统定位与业务组成

EngineAgent 是运行在本机工程环境中的航空发动机设计与分析系统。用户通过自然语言提出设计目标，系统组织总体性能、压气机、燃烧室和涡轮的设计、评估、优化、几何生成及仿真工作，并把结果保存为可继续使用的方案与工程产物。

系统采用**模块化单体**组织代码：Web、应用用例、智能体编排、工程组件和持久化服务共同装配在一个 Python 应用中；模型推理通过本地 Python 库执行，LLM 通过配置的服务接口调用，商业工程软件通过本机进程接口调用。

四个业务组件的标识贯穿工具注册、工作区、任务和结果展示：

| 组件 ID | 业务对象 | 主要输入 | 主要输出与能力 |
|---|---|---|---|
| `performance` | 发动机总体热力与性能 | 高度、马赫数、燃料、目标推力、压气机进口流量等 | 总体候选方案、设计点性能、部件目标与站位边界、弱耦合计算、整机装配和报告 |
| `compressor` | 离心压气机 | 流量、总压比、等熵效率，或已有 22 维几何参数 | 候选叶片、代理评估、优化版本、几何与网格、CFD、结构、特性线及后处理 |
| `combustion` | 燃烧室 | 燃烧效率、压损、温升、空气流量及工况 | 几何库候选、几何展示、Fluent 仿真及结果后处理 |
| `turbine` | 涡轮 | 流量、膨胀比、效率，或已有 66 维参数 | 候选设计、代理评估、优化、几何、CFD、结构、特性图及后处理 |

LLM 参与意图识别、任务规划、参数提取、追问和结果解释；控制流由 LangGraph 路由与应用执行器组织。具体数值计算由工程组件实现，工具名和输入由程序按注册合同确定。

## 2. 系统总览

下图表示运行时的主要调用与数据交换关系。`composition` 负责装配图中的对象；图中的工程软件属于应用之外的本机进程。

```mermaid
flowchart TB
    Browser[浏览器：对话 / 方案 / 进度 / 结果] -->|HTTP| Web[Flask Web 接口]
    Web --> App[应用用例：对话生命周期与计划执行]
    App --> Graph[LangGraph：总师入口 / 协调者 / 专家]
    Graph -->|规划、参数提取、问答| LLM[配置的 LLM 服务]
    Graph --> Plan[ExecutionPlan / 阶段上下文]
    Plan --> Executor[ExecutePlan / ComponentExecutor]
    Executor --> Tools[请求级工具入口 / ToolRegistry]
    Tools --> Engineering[总体 / 压气机 / 燃烧室 / 涡轮]
    Engineering --> Models[本地生成模型 / 代理模型 / 数值算法]
    Engineering --> Solvers[几何程序 / NUMECA / CFX / Fluent / 结构程序]
    App --> Store[会话 / checkpoint / 运行与产物存储]
    Engineering --> Store
    Graph --> Events[事件回调 / ProgressBroker]
    Engineering --> Events
    Events -->|SSE| Browser
    Store -->|Artifact 引用| Web
    Web --> Viewer[Viewer 与 CFD 监控]
    Viewer -->|场景、云图与监控页面| Browser
```

系统有三条相互配合的通路：

- **控制通路**：用户请求 → 意图与计划 → 阶段执行 → 工具 → 工程组件。
- **数据通路**：目标与设计参数 → 工程计算 → 工作区、运行记录、文件产物 → 后续阶段与结果查询。
- **展示通路**：节点和工程进度 → 事件回调 → SSE → 前端；已保存产物通过 Artifact 和 Viewer 接口访问。

### 2.1 进程和资源组织

运行基础为 Python 3.11，当前机器使用已有的 `turbo-agent` 环境。Flask 承担 HTTP 服务，LangGraph 承担图编排，LangChain 适配 LLM 与工具，PyTorch 承担本地模型推理，NumPy/SciPy/pymoo 等承担数值与优化计算，SQLite 承担元数据存储，PyVista 承担工程场景处理。

Web 主应用持有会话缓存、执行锁、工具注册表和四个组件的 runtime。当前 Web 服务使用一把应用实例级执行锁接收工程对话，同一应用内的多阶段任务顺序推进；压气机专家内部可以按配置并发执行多个方案的工程任务。

LLM 调用经网络连接到所配置的端点。本地模型按组件需要加载和缓存。NUMECA、CFX、Fluent 等由工程适配器启动为外部进程，状态和输出由 runtime 管理。Viewer 和 CFD 监控通过容器注入的 launcher 按需启动，当前后台服务器实现使用线程；独立 Viewer CLI 也可启动自己的进程。

## 3. 源码组织与职责边界

```text
src/engine_agent/
├── core/             基础标识、结果、来源与工作流模型
├── application/      对话用例、通用计划执行、端口与工作区结果
├── orchestration/    意图、规划、展示、事件观察及 LangGraph 适配
├── engineering/      四个业务组件和工程计算实现
├── tooling/          工具合同、注册表及调用适配
├── platform/         配置、路径、进程、运行管理、产物与公开数据边界
├── composition/      应用容器、组件装配和启动恢复
├── web/              Flask、HTTP 输入输出、SSE、前端和 CFD 监控
├── viewer/           工程结果解析、流场分析与三维渲染
├── agents/           会话实际实现及旧 Agent 导入兼容入口
├── compatibility/    旧流程决策和旧调用形式的适配
├── cli.py            Web、Viewer、存储维护命令入口
└── bootstrap.py      应用容器的兼容导出
```

| 模块 | 核心职责 | 主要对象或位置 |
|---|---|---|
| `core` | 定义框架无关的数据合同与阶段身份；只依赖标准库 | `TaskResult`、`StageSpec`、`StageOutcome`、`ExecutionPlan`、`source_kind` |
| `application` | 管理一轮对话和一个计划的执行；通过端口使用存储、执行锁、工作流及工具能力 | `HandleChatTurn`、`ExecutePlan`、`application/ports/` |
| `orchestration` | 把用户表达转成任务、选择阶段输入、组织专家与展示结果 | `planning/`、`parsing/`、`presentation/`、`adapters/langgraph/` |
| `engineering` | 实现每个业务组件的计算、工程流程与专用 I/O | 各组件的 `component.py`、`application/`、模型、几何与求解模块 |
| `tooling` | 将稳定工具名、输入 schema、handler 与请求上下文连接起来 | `ToolSpec`、`ToolRegistry`、`RequestToolExecution` |
| `platform` | 提供跨组件共用的本机基础设施 | `Settings`、`RuntimePaths`、`RunManager`、`RuntimeArtifactStore` |
| `composition` | 创建具体对象并注入依赖；连接各层 | `ApplicationContainer`、组件执行器工厂、`StartupCoordinator` |
| `web` / `viewer` | 提供交互和结果访问；把内部数据投影为 HTTP、SSE、图表和场景 | Blueprint、presenter、WebServices、ViewerRuntime |

实际目录有两个容易混淆的地方：

1. `agents/workflow.py`、`agents/component_expert.py` 和旧专家叶模块已转发到 `orchestration/adapters/langgraph/`；但 **`agents/session/` 仍是会话、SQLite 和上下文管理的实际实现**。
2. 顶层 `application/` 管通用应用流程，`engineering/<component>/application/` 管部件工程用例。工程目录还保留 `cfd/`、`geometry/`、`design/`、`pipeline/` 等专用模块，四个组件的内部布局并不完全相同。

依赖边界以核心合同和端口为中心：`core` 不依赖其他项目层，顶层 `application` 不导入 Flask、LangGraph 或具体工程实现；`composition` 可以引用所有层进行装配。LangGraph 的状态和图 API 集中在其适配目录。当前 Web/Viewer 的部分查询和解析服务仍直接复用工程读取函数，因此阅读代码时应区分通用用例入口与这些专用读取路径。

## 4. 应用装配和启动

[`composition/container.py`](../src/engine_agent/composition/container.py) 中的 `create_application_container()` 是主应用的装配根，顺序为：

1. 取得 `Settings`，由 `RuntimePaths` 计算数据路径。
2. 对需要执行启动恢复的实例，取得运行目录的 `RuntimeOwner` 文件锁。
3. 创建 SQLite repository、`RunManager`；按启动参数执行恢复。
4. 创建 `SessionRegistry`，并为四个组件构造各自的 runtime、工具和辅助 operations。
5. 将四个 `ComponentModule` 注册到同一个 `ToolRegistry`。
6. 创建 `RuntimeArtifactStore`，返回 `ApplicationContainer`。

容器主要持有三组依赖：配置与路径；会话、运行、产物等共用服务；四个组件的 runtime、工具及辅助操作。runtime 保存组件私有的模型缓存、进程状态和注入的工程适配器。

[`web/factory.py`](../src/engine_agent/web/factory.py) 把容器交给 `WebServices`，注册聊天、配置、会话、仿真、产物和进度 Blueprint。WebServices 提供 HTTP 层需要的状态服务、回调绑定、进度 broker、配置和产物访问服务。

启动入口由 `cli.py` 提供：`engine-agent-web`、`engine-agent-viewer`、`engine-agent-storage`。Web CLI 显式管理容器启动和关闭；`web/app.py` 保留惰性的 WSGI 兼容入口。启动所有权锁约束运行目录的恢复操作，对话执行锁约束应用实例内的任务接收，两者职责不同。

## 5. 一轮请求怎样执行

`POST /api/chat` 和 `POST /api/chat/stream` 当前连接同一个处理入口。HTTP 响应负责返回本轮结果，实时 token 和工程进度主要由独立的 SSE 通路发送。

```mermaid
sequenceDiagram
    participant B as 浏览器
    participant W as Chat Controller / Presenter
    participant A as HandleChatTurn
    participant S as 会话与 SQLite
    participant G as LangGraph Runner
    participant P as 计划执行与请求级工具入口
    participant E as 工程组件
    B->>W: 提交消息、session_id、turn_id、组件视图
    W->>A: ChatTurnCommand
    A->>A: 取得执行锁，确定请求身份
    A->>S: 读取会话和最新 checkpoint
    A->>S: 事务保存用户消息、turn 和 accepted
    A->>G: 绑定 session、工具、回调和 checkpoint 上下文
    loop 当前计划的阶段
        G->>P: 阶段声明及上下文
        P->>S: planned（本请求首次工具前）、before_tool
        P->>E: 校验后的工具输入与 ExecutionContext
        E-->>P: TaskResult 与产物引用
        P->>S: after_tool
        P-->>G: 阶段结果及更新后的工作区
        G->>S: 保存节点输出对应的会话状态
    end
    A->>S: 事务保存 waiting 或 terminal
    A-->>W: 类型化应用响应
    W-->>B: HTTP 状态与公开 JSON
    A->>A: 释放执行锁
```

[`HandleChatTurn`](../src/engine_agent/application/turns/handle_chat_turn.py) 管理本轮的执行锁、身份、受理事务、作用域、终态与异常收尾。Controller 做请求格式校验，presenter 将应用响应分类映射为 HTTP 状态。

生产 runner 消费 LangGraph 的 `stream(stream_mode="values")`，从完整节点输出同步会话状态。阶段工具的 `after_tool` 写入发生在工具返回时，阶段工作区随后由计划或节点适配器投影；下一次工具 checkpoint 和节点/终态持久化使用更新后的状态。

请求作用域通过 ContextVar 绑定会话 registry、正式工具执行器、事件回调和运行配置。传入后台工程线程的任务需要继承该上下文，才能继续使用同一组请求身份与回调。

## 6. 智能体与计划执行

### 6.1 LangGraph 的实际主路由

```mermaid
flowchart TD
    Entry[component_entry：识别组件与请求类型] -->|压气机工程任务| Coord[coordinator]
    Entry -->|总体、燃烧室、涡轮或组合流程| Component[component_expert]
    Entry -->|统一问答 / 结果解释| Chat[unified_chat_expert]
    Coord --> Design[design_expert]
    Coord --> Eval[evaluation_expert]
    Coord --> Opt[optimization_expert]
    Coord --> Viz[visualization_expert]
    Coord --> Sim[simulation_expert]
    Coord --> ExpertChat[chat_expert]
    Design --> Route{专家返回路由}
    Eval --> Route
    Opt --> Route
    Viz --> Route
    Sim --> Route
    ExpertChat --> Route
    Route -->|继续多任务| Coord
    Route -->|追问或完成| End[结束本轮]
    Route -->|错误| Error[error_handler]
    Coord -->|等待或完成| End
    Coord -->|错误| Error
    Component --> End
    Chat --> End
    Error --> End
```

图由 [`graph.py`](../src/engine_agent/orchestration/adapters/langgraph/graph.py) 装配，路由由同目录 `routing.py` 决定。压气机专家完成后通过协调者交接下一个任务；总体、燃烧室和涡轮在 `component_expert` 内部按动作序列执行，并复用设计、评估、仿真等角色标签进行展示。

| 压气机节点 | 主要职责 |
|---|---|
| `coordinator` | 规划任务实例、判断条件、分派专家、处理确认与继续执行 |
| `design_expert` | 提取设计目标，生成方案，处理参数扫描 |
| `evaluation_expert` | 选择方案/版本或收集参数，进行代理性能评估 |
| `optimization_expert` | 组织优化算法、约束和版本写入，选择后续采用的方案 |
| `visualization_expert` | 选择参数与版本，组织几何图和场景生成 |
| `simulation_expert` | 组织 CFD、结构、特性线及后处理，处理工程确认和停止 |
| `chat_expert` | 基于会话解释结果、回答问题，处理受控参数或配置修改 |

`planning/` 与 `parsing/` 处理动作、数量、单位、方案选择、条件和任务归一化。`presentation/` 组织文字、表格及工作区展示投影。部分参数准备、确认和流程分派仍位于 LangGraph 适配实现中；其实际入口是 `nodes.py`、`execution.py` 及专家模块。

### 6.2 两种任务表示

LangGraph 使用 `MultiAgentState` 表示节点之间的可恢复状态：`task_queue`、`current_task_index`、任务子句、待确认动作、方案选择与结果等。重复动作使用独立实例 ID，例如 `simulate` 与 `simulate_2`，以区分 CFD、结构或不同工况。

应用执行使用另一组框架无关的对象：

| 对象 | 表达的内容 |
|---|---|
| `StageSpec` | 阶段 ID、部件、动作、依赖、参数、resolver 标识和元数据 |
| `ExecutionPlan` | 有序阶段及失败处理策略 |
| `ExecutionScopeSnapshot` | 请求身份、规划选项和只读工作区快照 |
| `StageContextSnapshot` | 当前阶段可见的工作区和已完成阶段结果 |
| `StageOutcome` | 阶段身份、真实状态、数据与产物引用 |
| `PlanExecutionResult` | `WorkflowOutcome` 和执行后的最终工作区 |

[`ExecutePlan`](../src/engine_agent/application/workflows/execute_plan.py) 逐阶段检查依赖、解析输入并调用统一端口：

```python
execute(stage, context, resolved_payload) -> StageOutcome
```

每个阶段完成后立即投影工作区，再构造下一阶段 context。已保存的阶段结果在恢复时校验身份；完成阶段直接复用，waiting 结果保持暂停。应用用例返回最终工作区，由编排适配器写回框架状态。

### 6.3 各类流程怎样接入执行器

| 流程 | 当前实现方式 |
|---|---|
| 总体、燃烧室、涡轮的工具动作 | `plan_execution.py` 绑定请求 state；composition 装配对应 StageExecutor/resolver，经 `ExecuteComponentPlan` 调用工具 |
| 压气机专家 | `compressor/execution.py` 将任务队列编译为计划；每次专家节点执行当前任务前缀，保存 `_compressor_stage_outcomes` |
| 跨部件任务 | 将用户指定的部件动作序列编译为 `ExecutionPlan`，由 `ExecuteCrossComponentPlan` 共用执行机制 |
| 整机流程 | `WholeEngineProgram` 随上游结果产生下一阶段输入；`ExecuteWholeEnginePlan` 驱动计划，通过 `RegistryComponentExecutor` 调用正式工具 |

单部件流程可能同时包含外层动作序列与内层工具阶段，两层都复用 `ExecutePlan`。压气机当前采用专家回调执行器；它并没有与另外三个组件同形的独立 `CompressorStageExecutor` 类。

### 6.4 跨部件和整机的数据连接

跨部件任务按用户指定顺序完成动作，例如“燃烧室设计与展示 → 涡轮设计与评估”。整机流程则由总体结果驱动部件边界：

```text
总体目标
  → 总体候选生成、热力计算与排序
  → 选定总体方案
  → derive_component_targets：部件性能目标、站位温压、流量与转速
  → 压气机设计 / 评估 / 可选优化 / 几何 / CFD
  → 燃烧室候选 / 几何 / Fluent
  → 涡轮设计 / 评估 / 可选优化 / 几何 / CFD
  → 按请求加入结构、特性图或总体弱耦合
  → 整机几何装配与结果汇总
```

总体和部件共享的是结构化目标与接口数据，以及精确的设计版本和产物引用。可选阶段由请求和执行选项决定；下游输入在上游结果可用后生成。结果通过各部件工作区及 `whole_engine_pipeline` 汇集，供继续计算或只读查询使用。

## 7. 工具边界与工程组件

### 7.1 正式工具与辅助操作

[`ToolRegistry`](../src/engine_agent/tooling/registry.py) 按 `(component_id, tool_name)` 管理工具。每个 `ToolSpec` 包含稳定名称、capability、Pydantic 输入模型和 handler；调用时校验输入、检查取消状态，并要求返回 `TaskResult`。

`ComponentCatalog` 从 registry 的组件声明取得 capability，并由 composition 绑定阶段执行器。`RequestToolExecution` 在一个请求中共用工具 checkpoint 生命周期和 run ID 收集；绑定适配器将可变请求 state 留在调用边界。

除了 ToolSpec，容器还注册 **`component_operations`**：总体目标桥接、设计版本读写、已保存后处理结果定位、涡轮 B2B 云图等辅助操作。这些操作同样绑定 `ExecutionContext`，但不各自作为正式工具注册，也不自动获得一套独立的工具 checkpoint。

`tooling/langchain.py` 提供 StructuredTool 和历史结果格式适配；`tooling/mcp.py` 提供向 MCP adapter 注册工具的接口。当前 Web 图主要经显式工具注册入口执行。

### 7.2 四个工程组件内部

**总体性能**：`engineering/performance/` 使用 FM-CFG 生成总体设计候选，通过设计点热力计算与排序形成可选方案。`domain/target.py` 负责总体到部件的目标桥接，`application/` 组织总体设计、弱耦合、装配与报告。弱耦合计算使用特性数据进行总体匹配，属于总体性能计算路径。

**压气机**：`engineering/compressor/` 使用 FM-CFG 生成 22 维离心几何参数，以 ViT 预测流量、压比和效率；优化模块组织 GA、PSO 及 pymoo 等算法。`geometry/`、`cfd/`、`structural/`、`characteristic/` 分别提供专用工程链。`application/services.py` 组装入站适配器，`run_lifecycle.py` 连接工具调用、runtime、前置条件和产物发布。

**燃烧室**：`engineering/combustion/` 当前按请求数量和 seed 从既有几何库选择候选，导出几何和目标配置，再组织展示或 Fluent 仿真。设计入口实际使用 `choose_geometry_ids()` 和 `export_design()`。`fluent_runner.py` 协调求解与 probe，`adapters/outbound/process.py` 管进程启动与停止，后处理模块读取 Fluent 结果；扇区与整环流量使用专门的换算合同。

**涡轮**：`engineering/turbine/` 使用 FM-CFG 生成 66 维参数，以 ViT 排序，并提供代理评估与优化。专用模块组织一维设计、参数化叶型、三维几何、网格、CFX、结构和后处理。应用用例通过注入的 `TurbineEngineeringIO` 使用本机后处理和结构 I/O；其原生实现位于 `adapters/outbound/engineering_io.py`。

共享的 `engineering/component_runtime.py` 处理组件运行建立、失败记录和发布；`turbomachinery_geometry.py`、`turbomachinery_postprocess.py`、`turbomachinery_characteristics.py` 提供叶轮机械的共用能力。

### 7.3 数值结果与来源

工程结果既有计算值，也有来源和验收语义。`source_kind` 区分 CFD、代理、参考图、演示、降阶模型和未知来源；`solver_executed` 记录求解器是否执行，`eligible_for_acceptance` 表示是否具有验收资格。

`performance` 与 `accepted` 保存真实结果，演示投影使用 `demo_performance`。参考特性图分支与实际特性线求解具有不同来源。整机汇总选择某个阶段的性能时，也一起选择该阶段的来源；历史数据没有来源字段时按未知处理。

这里有三种独立语义：工具或流程是否执行完成、结果是否可继续使用、设计是否通过工程验收。前端任务 phase 由兼容策略映射，不能单凭“完成”字样推断物理验收结果。

## 8. 会话、上下文与持久化

### 8.1 身份和数据关系

| 标识 | 生命周期与用途 |
|---|---|
| `session_id` | 一段长期会话，关联历史、工作区、turn、run 和产物 |
| `turn_id` | 一次用户请求，关联应答、进度通道和本轮运行 |
| `execution_id` | 当前编排执行身份，随请求进入工具上下文 |
| `stage_id` | 计划内的阶段实例，区分动作及恢复位置 |
| `design_task_id`、`scheme_index`、`design_version` | 精确定位设计任务中的方案与不可变版本 |
| `run_id` | 一次工程运行尝试，可关联父运行和设计版本 |
| `artifact_id` | 已登记的文件或目录产物，对外形成受控访问地址 |

一个 turn 可以产生多个阶段和多个 run；一个 run 可以发布多个 artifact。工作区中的当前方案指向具体设计身份和版本，后续评估、优化与仿真据此取得输入。

### 8.2 内存状态与数据库

[`agents/session/`](../src/engine_agent/agents/session/) 管理实际会话服务：

- `ConversationMemory` 保存对话历史、任务记录、设计版本及当前业务状态。
- `SessionRegistry` 提供容器级会话缓存、活动会话绑定和持久化协调。
- `component_workspaces` 按四个组件保存独立业务快照；`component_state` 是当前活动组件的状态。
- `state_factory.py` 为新请求构建框架状态；waiting 续答保留对应任务位置与待确认数据。

SQLite 文件默认位于 `var/runtime/state/engine_agent.sqlite3`。主要表如下：

| 表 | 保存内容 |
|---|---|
| `sessions` | 会话 memory JSON、会话状态和 revision |
| `turns` | 每轮请求的状态、开始结束时间和错误信息 |
| `checkpoints` | 每个会话的最新阶段、revision 和工作流 state JSON |
| `runs` | 工程运行身份、状态、尝试次数、输入/工作/结果路径及设计关联 |
| `artifacts` | 产物身份、运行关联、相对路径和元数据 |
| `run_events` | 工程运行事件记录 |

checkpoint 阶段为 `accepted`、`planned`、`before_tool`、`after_tool`、`waiting`、`terminal`。`checkpoints` 以 session 为主键，保存最新快照；运行事件由另一张表记录。关键保存使用事务与 revision 检查，启动恢复协调数据库记录和本机产物状态。

### 8.3 执行上下文与 LLM 上下文

`ExecutionContext` 为工具提供请求身份、配置、产物访问、进度、取消和组件辅助操作；它服务于程序执行。`StageContextSnapshot` 提供阶段之间的只读业务输入。

LLM 上下文则由 `context_builder.py`、`context_projection.py`、`context_compression.py` 从会话历史、活动设计和任务结果构造，区分 planner、chat、rewrite 和 domain expert 用途。压缩服务在组装请求时处理上下文容量。数值模型、进程句柄和 runtime 依赖不属于这份对话文本。

## 9. 工程文件、结果展示与进度

### 9.1 文件布局和产物发布

```text
var/
├── assets/                         本机模型权重、几何库、程序与求解模板
│   ├── performance/
│   ├── compressor/
│   ├── combustion/
│   └── turbine/
└── runtime/                        应用运行数据
    ├── state/engine_agent.sqlite3   会话与工程元数据
    ├── designs/                    受管理的设计数据
    ├── runs/<run_id>/               工程运行目录
    │   ├── input/
    │   ├── work/
    │   ├── result/
    │   └── logs/
    ├── cache/scenes/                临时 Viewer 场景
    ├── diagnostics/                诊断输出
    ├── trash/                      回收数据
    └── components/                 部件专用的工作文件布局
```

上图是默认逻辑布局；实际数据根目录由 `Settings` 决定，组件专用路径还由各自的路径对象管理。`var/assets` 与 `var/runtime` 均为本机数据区域，源码包中的小型合同、示例和参考数据位于各组件的 `contracts/`、`resources/`。

`RunManager` 建立运行尝试、管理状态转换，并发布结果目录和 manifest。`RuntimeArtifactStore` 解析和登记产物，Web 以 `/api/artifacts/<artifact_id>` 提供受控访问。这样，后续任务和前端使用运行/产物身份连接数据，避免把任意本机路径当作公共 API。

### 9.2 前端和 Viewer

主前端位于 `web/templates/` 与 `web/static/`。`static/js/app/` 按对话流、进度、会话、方案、可视化和协作记录分文件组织。页面消费 HTTP 结果、SSE 事件与 artifact 引用，展示文本表格、曲线、几何场景和工程结果入口。

Viewer 的职责分为三部分：`parsing/` 读取流场或结构数据，`analysis/` 提取流场特征，`rendering/` 使用 PyVista 组织网格和标量场；`scene.py` 负责场景导出。`FlowFieldProcessor`、`StructuralStrengthProcessor` 将这些能力组合起来。CFD 监控位于 `web/cfd_monitor*`，负责运行期间的日志、收敛与停止入口；Viewer 主要面向已产生的工程数据。

### 9.3 SSE 与长任务控制

节点回调、工程 `context.report()` 和协作记录经 Web 回调适配进入 `ProgressBroker`。broker 按会话/turn 维护有限内存 backlog、订阅队列和单调序号，HTTP SSE 端点输出事件 `id` 与 `data`。

前端以游标续传并去重；超出 backlog 时读取进度快照和持久化结果。该通道负责展示恢复，工程执行仍归请求与运行管理。求解器的停止句柄、超时和进程树回收由 runtime/进程适配器负责，Fluent 主求解与 probe 使用分别配置的时限。

## 10. 按问题定位源码

| 要理解或修改的内容 | 首先阅读 |
|---|---|
| 应用依赖如何连接 | [`composition/container.py`](../src/engine_agent/composition/container.py) |
| 一轮对话如何受理与保存 | [`application/turns/handle_chat_turn.py`](../src/engine_agent/application/turns/handle_chat_turn.py) |
| 智能体节点与路由 | [`orchestration/adapters/langgraph/graph.py`](../src/engine_agent/orchestration/adapters/langgraph/graph.py) |
| 阶段执行与工作区传递 | [`application/workflows/execute_plan.py`](../src/engine_agent/application/workflows/execute_plan.py) |
| 部件执行器如何装配 | [`composition/component_execution.py`](../src/engine_agent/composition/component_execution.py) |
| 正式工具、输入与生命周期 | [`tooling/contracts.py`](../src/engine_agent/tooling/contracts.py)、[`request_execution.py`](../src/engine_agent/tooling/adapters/request_execution.py) |
| 总体与部件接口如何衔接 | [`engineering/performance/domain/target.py`](../src/engine_agent/engineering/performance/domain/target.py) |
| 组件有哪些工程能力 | 四个 `engineering/<component>/component.py` 及其入站工具声明 |
| 会话与设计版本如何保存 | [`agents/session/model.py`](../src/engine_agent/agents/session/model.py)、[`repository.py`](../src/engine_agent/agents/session/repository.py) |
| 工程运行和产物如何组织 | [`platform/run_manager.py`](../src/engine_agent/platform/run_manager.py)、[`artifacts.py`](../src/engine_agent/platform/artifacts.py) |
| 实时进度如何传到页面 | [`web/services/progress.py`](../src/engine_agent/web/services/progress.py)、[`progress.js`](../src/engine_agent/web/static/js/app/progress.js) |
| 工程数据如何显示 | [`viewer/flow.py`](../src/engine_agent/viewer/flow.py)、[`viewer/structural.py`](../src/engine_agent/viewer/structural.py) |
