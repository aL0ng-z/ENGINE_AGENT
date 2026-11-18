# EngineAgent 项目架构

本文统一说明系统组成、模块职责、智能体协作、工程能力及数据关系。依据当前 `src/engine_agent/` 实现整理，对应项目版本为 `0.3.0`，更新日期为 2026-11-12；文档与实现冲突时，以代码和 `tests/contract/` 中的可执行合同为准。

开发阶段和验收记录见 [PLAN.md](PLAN.md)，变更历史及验证证据见 [DevLog.md](DevLog.md)。本文只维护当前架构、能力和限制，不另行重复记录验收进度。

- [系统总览](#2-系统总览)
- [角色、专家与执行机制](#6-智能体与执行机制)
- [正式工具、工程能力与限制](#7-工具边界与工程组件)
- [会话、上下文与持久化](#8-会话上下文与持久化)
- [按问题定位源码](#10-按问题定位源码)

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

所有新请求先进入总师 LLM，由角色与专家根据真实工具反馈逐步委派、追问和解释结果。LangGraph 与官方 `create_agent` 承担控制流和工具循环，程序校验许可、参数及工程引用；具体数值计算由工程组件实现。

## 2. 系统总览

下图表示运行时的主要调用与数据交换关系。`composition` 负责装配图中的对象；图中的工程软件属于应用之外的本机进程。

```mermaid
flowchart TB
    Browser[浏览器：对话 / 方案 / 进度 / 结果] -->|HTTP| Web[Flask Web 接口]
    Web --> App[应用用例：对话生命周期]
    App --> Graph[NativeAgentWorkflow：总师 / 部件角色 / 专家]
    Graph <-->|原生 Agent 决策与工具反馈| LLM[官方 ChatDeepSeek]
    Graph --> Tools[请求级工具入口 / ToolRegistry]
    Tools --> Engineering[总体 / 压气机 / 燃烧室 / 涡轮]
    Engineering --> Models[本地生成模型 / 代理模型 / 数值算法]
    Engineering --> Solvers[几何程序 / NUMECA / CFX / Fluent / 结构程序]
    App --> Store[业务会话 / 运行与产物存储]
    Graph --> Checkpoint[SqliteSaver：独立图状态数据库]
    Engineering --> Store
    Graph --> Events[事件回调 / ProgressBroker]
    Engineering --> Events
    Events -->|SSE| Browser
    Store -->|Artifact 引用| Web
    Web --> Viewer[Viewer 与 CFD 监控]
    Viewer -->|场景、云图与监控页面| Browser
```

系统有三条相互配合的通路：

- **控制通路**：用户请求 → 总师 → 部件角色/所属专家 → 许可工具 → 工程组件 → 模型继续决策。
- **数据通路**：目标与设计参数 → 工程计算 → 工作区、运行记录、文件产物 → 后续阶段与结果查询。
- **展示通路**：节点和工程进度 → 事件回调 → SSE → 前端；已保存产物通过 Artifact 和 Viewer 接口访问。

### 2.1 进程和资源组织

运行基础为 Python 3.11，当前机器使用已有的 `turbo-agent` 环境。Flask 承担 HTTP 服务，LangGraph 承担图编排，LangChain 适配 LLM 与工具，PyTorch 承担本地模型推理，NumPy/SciPy/pymoo 等承担数值与优化计算，SQLite 承担元数据存储，PyVista 承担工程场景处理。

Web 主应用持有会话缓存、执行锁、工具注册表和四个组件的 runtime。主窗口通过 `/api/conversation` 交流和提交后台任务，工程运行期间可继续对话。后台工程队列保持串行执行，并与直接工程 API 共用执行锁；原生角色与工具交接按顺序执行，数值工具内部仍可使用已有的工程批处理。

LLM 调用经网络连接到所配置的端点。本地模型按组件需要加载和缓存。NUMECA、CFX、Fluent 等由工程适配器启动为外部进程，状态和输出由 runtime 管理。Viewer 和 CFD 监控通过容器注入的 launcher 按需启动，当前后台服务器实现使用线程；独立 Viewer CLI 也可启动自己的进程。

## 3. 源码组织与职责边界

```text
src/engine_agent/
├── core/             基础标识、结果、来源与工作流模型
├── application/      对话用例、通用计划执行、端口与工作区结果
├── orchestration/    角色/专家许可、原生图、展示及旧规划兼容库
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
| `orchestration` | 由角色与专家 LLM 逐步委派、执行许可工具并组织结果 | `agent_catalog.py`、`adapters/langgraph/native_graph.py`、`presentation/` |
| `engineering` | 实现每个业务组件的计算、工程流程与专用 I/O | 各组件的 `component.py`、`application/`、模型、几何与求解模块 |
| `tooling` | 将稳定工具名、输入 schema、handler 与请求上下文连接起来 | `ToolSpec`、`ToolRegistry`、`RequestToolExecution` |
| `platform` | 提供跨组件共用的本机基础设施 | `Settings`、`RuntimePaths`、`RunManager`、`RuntimeArtifactStore` |
| `composition` | 创建具体对象并注入依赖；连接各层 | `ApplicationContainer`、组件执行器工厂、`StartupCoordinator` |
| `web` / `viewer` | 提供交互和结果访问；把内部数据投影为 HTTP、SSE、图表和场景 | Blueprint、presenter、WebServices、ViewerRuntime |

实际目录有两个容易混淆的地方：

1. `agents/workflow.py` 等旧 Agent 转发模块、`planning/` 和旧图实现保留为兼容库，不是 Web 生产入口；**`agents/session/` 仍是业务会话、SQLite 和历史管理的实际实现**。新图的执行位置单独由官方 checkpointer 管理。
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

`web/services/runtime.py` 仅创建 `NativeAgentWorkflow`，使用 `RuntimePaths.graph_state_db`；配置更换或应用关闭时释放图数据库连接，没有新旧调度隐式回退。

三个命令入口共享项目配置加载逻辑。进程环境变量优先于项目 `.env`，缺省项采用程序默认值。Web CLI 和默认 WSGI 工厂先取得运行目录所有权，再恢复状态。每个运行目录支持一个 Web worker。WSGI 宿主应在退出前调用 `app.extensions["engine_agent.web_services"].close()`，等待在途写入和任务完成后释放所有权。

## 5. 一轮请求怎样执行

主界面使用 `POST /api/conversation`。对话总师回答普通问题，将完整工程目标交给后台任务；成功受理只显示一句确认，结构化 `submitted_tasks` 保留真实任务编号，工程结果完成后独立通知。依赖步骤和跨部件协作保留在同一任务内。`GET /api/tasks` 返回当前会话的任务记录和可重放的 `agent_events`，`POST /api/tasks/<task_id>/reply` 定向恢复该任务的追问或求解确认，`cancel` 取消其后续步骤。协作历史按会话、任务、事件身份维护，切工作区不清空；事件时间缺失的旧记录不伪造精确时间。每项任务有独立执行记录和可展开的答复区域，目前没有为每个专家提供独立的长期聊天窗口。

新建或完整恢复会话时界面默认快速模式，当前打开期间的手动深度选择跨工作区保持。回复中的 `technical_details_requested` 仅表示用户本次主动索取技术信息，并随助手消息保存；默认展示使用方案名称与可读产物链接，内部编号和路径仍保留在工具上下文及原始记录。`message_id`/任务的 `notification_id` 用于避免历史恢复与后台通知重复展示同一条结果。

原有 `POST /api/chat` 和 `POST /api/chat/stream` 保留直接执行行为，连接同一处理入口。HTTP 返回本轮结果，原生图事件与工程进度经现有 SSE 通路发送。以下为直接执行流程：

```mermaid
sequenceDiagram
    participant B as 浏览器
    participant W as Chat Controller / Presenter
    participant A as HandleChatTurn
    participant S as 业务 SQLite
    participant G as NativeAgentWorkflow
    participant C as SqliteSaver
    participant E as ToolRegistry / 工程组件
    B->>W: 消息、session_id、planning_mode、工作区提示
    W->>A: ChatTurnCommand
    A->>S: 保存用户消息、turn 和 accepted 展示快照
    A->>G: 请求级执行作用域与历史
    G->>C: 按 session_id 读取原生线程状态
    alt 原生图存在中断
        G->>G: Command(resume=用户回答)
    else 新请求
        G->>G: 总师接收消息；首次加载已完成历史
    end
    loop 模型根据反馈逐步决策
        G->>G: 总师 / 部件角色 / 专家顺序委派
        G->>E: 许可校验、原始参数与执行上下文
        E-->>G: TaskResult、Run 和 Artifact 事实
        G->>C: 原生子图与工具节点 checkpoint
    end
    G-->>A: 回答、等待提示、业务结果投影
    A->>S: waiting 或 terminal 展示快照
    A-->>W: 应用响应
    W-->>B: HTTP 结果；SSE 进度
```

[`HandleChatTurn`](../src/engine_agent/application/turns/handle_chat_turn.py) 管理执行锁、身份、受理事务及终态。Controller 校验请求格式，presenter 映射响应。`web/services/native_state.py` 构造总师初始状态，并过滤旧待执行队列、旧待确认动作和旧求解授权。

`NativeAgentWorkflow` 使用 `stream_mode=["updates", "custom"]` 与 `subgraphs=True` 消费官方图事件，映射到角色、专家、工具和执行阶段。业务库只保存公开历史与结果，`before_tool/after_tool` 旧回调不再充当新图的恢复引擎。

## 6. 智能体与执行机制

### 6.1 四角色与所属专家

生产图位于 [`native_graph.py`](../src/engine_agent/orchestration/adapters/langgraph/native_graph.py)，许可与提示词共用 [`agent_catalog.py`](../src/engine_agent/orchestration/agent_catalog.py) 的定义。

角色层只有总师、压气机、燃烧室和涡轮。总师统一接收用户请求并承担总体性能职责；工程组件、工作区及历史产物继续使用原有标识。

| 角色 ID | 职责 | 所属工程组件与工作区 |
|---|---|---|
| `chief` | 理解用户目标、协调跨部件依赖、组织回复；总体设计、性能计算、匹配与装配 | `performance` |
| `compressor` | 压气机方案管理、领域判断、专家委派与结果判断 | `compressor` |
| `combustion` | 燃烧室方案管理、领域判断、专家委派与结果判断 | `combustion` |
| `turbine` | 涡轮方案管理、领域判断、专家委派与结果判断 | `turbine` |

用户使用一段共享对话。总师可以直接回答通用解释和能力介绍，部件角色也可以解释已有领域结果，不必每轮调用专家或工具；知识问答不另设第五个角色。`chief` 是智能体身份，不要求将已有数据库、工具或 Artifact 中的 `performance` 重命名。

```mermaid
flowchart TD
    User[用户] --> Chief[总师 chief]
    Chief --> CE[总体所属专家]
    Chief --> C[压气机角色]
    Chief --> B[燃烧室角色]
    Chief --> T[涡轮角色]
    C --> CX[压气机所属专家]
    B --> BX[燃烧室所属专家]
    T --> TX[涡轮所属专家]
    CE --> PT[performance 工具]
    CX --> CT[compressor 工具]
    BX --> BT[combustion 工具]
    TX --> TT[turbine 工具]
```

图中每个“所属专家”代表该角色下的六类职责。各领域分别绑定自己的工具和上下文，共用官方 `create_agent` 执行机制，不复制 24 套工具循环。没有工具的专业保留能力说明，不开放可执行委派，也不以空专家或生成文本冒充工程能力。

### 6.2 六类专家的输入、输出与边界

专家身份采用 `<role>.<specialty>`，例如 `compressor.geometry`。

| 专家类别 | 输入 | 输出 | 职责边界 |
|---|---|---|---|
| 设计 `design` | 性能目标、设计约束 | 候选参数、方案及其身份 | 产生方案；已有参数生成几何不重新解释为设计新方案 |
| 几何 `geometry` | 已有参数、方案引用或明确指定的几何文件 | 几何产物、组件信息和必要检查结果 | 生成或读取几何，保持用户参数原值 |
| 评估 `evaluation` | 参数、方案或已有计算结果 | 性能预测、目标偏差和评价依据 | 调用已有评估或计算工具，不由 LLM 估造指标 |
| 优化 `optimization` | 初始方案、目标和约束 | 优化方案、性能比较与停止原因 | 组织已有优化能力，数值迭代仍由算法实现 |
| 仿真 `simulation` | 几何、工况、边界条件和执行要求 | 网格、物理计算结果及后处理数据 | 承担 CFD、结构、特性线等任务，遵守求解启动权限 |
| 可视化 `visualization` | 已有几何、性能数据或计算结果 | 二维图、曲线、三维场景及产物引用 | 展示已有数据，不修改设计参数、不生成新几何或启动物理求解 |

### 6.3 层级交接、反馈与权限

角色和专家根据当前上下文及实际工具反馈逐步决策。一次循环为：角色提出目标和约束 → 专家选择工具 → 工具返回事实 → 专家判断下一步 → 所属角色处理依赖或整合结果。

| 决策主体 | 可以执行的动作 | 权限边界 |
|---|---|---|
| 总师 | 直接回答、追问、委派自己的专家或三个部件角色、整合结果 | 不绕过部件角色直接调用其专家或工程工具 |
| 部件角色 | 解释本领域结果、委派自己的专家、向总师报告跨部件依赖 | 不直接调用其他部件的专家或工具 |
| 专家 | 调用许可工具、读取结果、继续本专业工作、报告完成或依赖 | 不直接互调专家，不自行跨部件委派 |
| 执行程序 | 校验结构化动作、参数、引用和权限，执行工具并保存状态 | 不用自然语言关键词匹配覆盖模型的语义判断 |

`Handoff` 携带目标、用户约束、输入引用、预期输出及求解许可；原始请求、完整参数、已有工作区和方案/版本/产物引用随层级传递。`authoritative_tool_facts` 由程序原样传递上游结果，避免模型从摘要中重抄目标和边界。完整 22 维显式参数及追问补齐的参数由确定性语法解析读取，执行时比对原值；该解析不判断请求意图，也不静默补造、替换或舍入数值。

`HandoffResult` 区分 `completed`、`needs_input`、`needs_support` 和 `failed`。已有工具结果由 `TaskResult` 表达并随交接保留；未完成事项和依赖交回所属角色，由总师统一向用户追问。参数不足或工具失败时，模型可以修正调用、请求其他专业、追问或结束；模型调用失败则直接报告，不以生成文字代替成功结果，也不退回关键词规划。

总师以 `TurnResult(status, summary, issues)` 给出最终结果，区分 `completed`、`partial` 和 `failed`。判定范围是当前逻辑请求，跨追问保留事实，历史错误不影响新的请求；工程调用全部失败时不能宣称完成。部分完成返回 HTTP 200、`workflow_status=partial`、`error=null` 及未完成事项，业务轮次记录为终态 `partial`；全部失败沿用 HTTP 422，模型服务异常沿用 HTTP 500。成功产物和失败原因均保留，SSE、会话恢复及前端使用相同状态。

每次只执行一个模型工具调用，读取结果后继续决策。供应商返回多个调用时，官方 Agent 中间件返回未执行反馈并要求重新选择；缺少结构化交接报告时仅补报告，不重跑已完成工具。项目不另外实现通用队列或工具循环。

程序校验参数语法、范围、单位与产物引用。“不要仿真”等约束随委派传递，工具执行前逐层检查求解许可。全自动模式以会话开关最近一次保存成功的值为准，聊天接口忽略客户端携带的同名字段。后台任务启动和续接时重新读取会话开关，已经发出的求解确认仍须明确答复。

对方案数量、批量、采样步数、核数、迭代数和种子，原生图按用户原文核对字段、数值和适用部件。明确的数值覆盖运行配置，有歧义时通过原生中断追问。较新的明确答复在同一工程任务内生效。

### 6.4 几何、仿真与展示的交接

- 完整参数生成几何由几何专家负责；用户明确指定已有几何时，按工具合同读取或受管理导入，不重新设计。
- 可视化专家消费明确的既有几何或结果引用；缺少输入时向所属角色报告，由角色安排所需专业或由总师追问。
- 从已有 CFD 结果生成叶高云图使用独立 B2B 后处理入口，保留来源检查；没有结果时报告缺失，不自动补启动求解。
- 压气机和涡轮的正式几何、纯展示入口已分离。旧复合展示辅助函数仍供兼容调用，不授予新图的可视化专家。
- 仿真工具内部可保留网格、求解和数据导出的固定工程管线；角色分层不替换数值算法或求解器内部流程。

### 6.5 模型思考模式与界面

[`platform/chat_models.py`](../src/engine_agent/platform/chat_models.py) 使用官方 `ChatDeepSeek`，由 [`platform/deepseek.py`](../src/engine_agent/platform/deepseek.py) 补齐必要的供应商协议字段。

| `planning_mode` | 原生模型设置 | 决策机制 |
|---|---|---|
| `fast` | `thinking.type=disabled` | LLM 逐步委派和调用工具 |
| `deep` | `thinking.type=enabled` | 同一套角色、专家与工具反馈流程 |

模式作用于当前轮次的所有角色和专家，不改变工具权限或求解授权。`reasoning_content` 等供应商协议字段保存在图消息中，不作为用户聊天正文；未验证的其他供应商不作等价能力承诺。

模型端点不再硬编码限制为 DeepSeek 官方域名。当前生产链通过 `ReasoningChatDeepSeek → ChatDeepSeek → OpenAI Python SDK → Chat Completions HTTP` 接入 `OPENAI_BASE_URL`；思考参数和工具对话仍遵循 DeepSeek 协议。旧兼容调用另有 `ChatOpenAI` 路径，但主流程没有按供应商自动切换适配器，也未接通 Anthropic/Gemini 等原生协议。可选的用户主机白名单独立于协议适配，模板默认留空。

主界面显示四个角色、当前专家和工具状态，区分决策摘要、委派、工具执行、等待及完成/失败。工作区选择提供上下文，不能覆盖用户明确指定的领域；总师的总体结果仍使用 `performance` 工作区。

### 6.6 固定工程管线、兼容库与跨部件数据

`ExecutePlan`、`StageSpec`、`StageOutcome`、旧 `MultiAgentState` 及规则规划模块仍可供兼容调用或已选定的固定工程流程使用。它们不再确定 Web 整轮自然语言请求的动作序列；旧 `graph.py`、`component_entry`、`coordinator` 不在新生产入口上。

工程工具内部的候选排序、代理评估、数值优化、网格与求解步骤继续由原有算法执行。角色分层不把数值算法内部循环转换为 LLM 对话。

总师通过总体设计结果及既有目标桥接数据取得部件目标、站位温压、流量和转速，再经明确方案身份与 Artifact 引用委派部件角色。后续动作由模型读取实际结果后决定；工程边界数值由工具提供，不由 LLM 重新计算。

总体装配工具消费三部件已有场景和图片，结果整理工具归 `chief.visualization`。各组件的可执行入口、内部能力及缺口见下一节。

## 7. 工具边界与工程组件

### 7.1 正式工具与辅助操作

[`ToolRegistry`](../src/engine_agent/tooling/registry.py) 按 `(component_id, tool_name)` 管理工具。每个 `ToolSpec` 包含稳定名称、capability、Pydantic 输入模型和 handler；调用时校验输入、检查取消状态，并要求返回 `TaskResult`。

`agent_catalog.py` 按 `(component, tool_name)` 显式指定所属专家，提示词、委派对象与许可工具来自同一定义，不单凭 capability 标签推断权限。`RequestToolExecution` 继续提供请求级上下文和 run ID 收集；新图使用原生 checkpoint，不重复写旧工具执行位置。`ComponentCatalog` 与阶段执行器留供兼容的固定计划调用。

除了 ToolSpec，容器还注册 **`component_operations`**：总体目标桥接、设计版本读写、已保存后处理结果定位等辅助操作。这些操作同样绑定 `ExecutionContext`，并不自动作为模型工具开放。压气机和涡轮 B2B 已增加独立正式 ToolSpec，复用原有后处理服务。

`tooling/langchain.py` 提供 StructuredTool 和历史结果格式适配；`tooling/mcp.py` 提供向 MCP adapter 注册工具的接口。当前 Web 图主要经显式工具注册入口执行。

清单依据实际工具注册、输入模型和 handler 整理。状态含义如下：

- **正式工具**：已经注册 `ToolSpec`，有输入模型与执行入口。
- **复合工具**：正式入口同时执行多类职责；按实际副作用分配专家，不能直接按原 capability 标签授予权限。
- **内部能力**：已有函数或 component operation，但没有独立正式工具；需要受管理的输入、执行和产物接口后才能交给新专家选择。
- **缺口**：没有对应独立能力入口或算法，需如实告知模型。

| 角色 / 工程组件 | 正式工具数 | 设计 | 几何 | 评估 | 优化 | 仿真 | 可视化 |
|---|---:|---|---|---|---|---|---|
| 总师 / `performance` | 4 | 复合工具 | 内部场景装配 | 内部设计点评估 | 无独立优化工具 | 0D 弱耦合 | 整机装配展示 |
| 压气机 / `compressor` | 15 | 生成并评分 | CSV、参数生成和 geomTurbo 导入 | 独立工具 | 独立工具 | 只读预检；CFD / 结构 / 特性线复合管线 | 已有几何与已有 CFD B2B |
| 燃烧室 / `combustion` | 7 | 库选型与导出、绘图复合 | 独立库 STEP 导出 | 无独立评估工具 | 无独立优化工具 | 只读预检；固定设计点 case/data 上的 Fluent 管线 | 库内 STEP 展示 |
| 涡轮 / `turbine` | 12 | 生成并评分 | 独立参数几何入口 | 独立工具 | 独立工具 | 可复用已有合格几何的 CFD / 结构 / 特性线管线 | 已有几何与已有 CFD B2B |

共 38 个正式工具，包含只读预检、状态、停止与报告工具；全部在 [`agent_catalog.py`](../src/engine_agent/orchestration/agent_catalog.py) 的 `TOOL_OWNERS` 显式映射。各领域清单的职责列对应 `<role>.<specialty>`；`performance` 工具归 `chief`。六类职责完整定义，但没有工具的专业不开放可执行委派，不能宣称已有 24 个能力完整的专家。

`compressor_preflight_tool` 与 `combustion_preflight_tool` 归属相应仿真专家，但不触发求解授权或创建工程 Run。返回 `static_ready`、逐项 `checks`、带来源的 `effective_inputs`，并始终明确 `license_status=unverified`、`solver_started=false`。工具成功表示检查动作执行成功，不表示缺项已解决或软件运行已验证；首次运行待生成的网格、DEF、结果 RES 不作为前置缺项，模板种子文件仍须存在。

### 7.2 总师所属总体性能领域

`engineering/performance/` 使用 FM-CFG 生成总体设计候选，通过设计点热力计算与排序形成可选方案。`domain/target.py` 负责总体到部件的目标桥接，`application/` 组织总体设计、弱耦合、装配与报告。弱耦合计算使用特性数据进行总体匹配，属于总体性能计算路径。

| 当前正式工具 | 真实输入 → 输出 | 专家归属与限制 |
|---|---|---|
| `overall_design_tool` | 飞行高度、马赫数、RP3、目标推力、进口实际流量和采样配置 → 候选、设计点性能、排序、接口边界及文件 | 设计入口，同时调用设计点评估、排序和绘图 |
| `overall_visualization_tool` | 总体 run/方案身份、三部件已有 JSON/图片 Artifact 及来源 → 组合预览和交互整机场景 | 可视化；内部组装已有场景，不生成部件几何、不启动求解 |
| `overall_weak_coupling_tool` | 已成功总体设计点、部件特性、飞行条件、转速和控制步数 → 0D 弱耦合结果、CSV/JSON | 仿真；不等于三维整机 CFD |
| `overall_pipeline_summary_tool` | 调用方提供的目标、状态、性能、产物与策略 → 验收摘要和报告 | `chief.visualization` 负责整理已有结果；工具标签仍为 simulation，不重新计算物理性能 |

内部能力及缺口：

- `calculate_design_points`、`sort_schemes` 已用于候选评估与排序，当前没有独立评估 ToolSpec；不能声称总师已有独立重评任意总体方案的工具。
- `build_whole_engine_scene_from_files` 是已有部件场景装配能力，不应描述为独立整机 CAD 生成算法。总体展示工具使用该能力组织已有场景。
- `derive_component_targets` 是 component operation，用于从总体方案派生部件目标，不是正式 LLM 工具。总师向部件交接目标时应复用其计算依据。
- 没有独立总体优化 ToolSpec，也没有独立总体优化器；现有候选生成、性能计算与排序不能冒充该能力。报告格式支持优化字段也不证明优化器已经实现。

实现入口：[正式工具及输入](../src/engine_agent/engineering/performance/adapters/inbound/tool_specs.py)、[设计与评估复合流程](../src/engine_agent/engineering/performance/application/overall_design.py)、[总体展示](../src/engine_agent/engineering/performance/application/visualize_overall.py)、[弱耦合](../src/engine_agent/engineering/performance/application/weak_coupling.py)、[报告发布](../src/engine_agent/engineering/performance/application/summarize_pipeline.py)、[组件 operations](../src/engine_agent/engineering/performance/component.py)、[未配置独立优化器的响应](../src/engine_agent/orchestration/presentation/action_summary.py)。

### 7.3 压气机领域

`engineering/compressor/` 使用 FM-CFG 生成 22 维离心几何参数，以 ViT 预测流量、压比和效率；优化模块组织 GA、PSO 及 pymoo 等算法。`geometry/`、`cfd/`、`structural/`、`characteristic/` 分别提供专用工程链。`application/services.py` 组装入站适配器，`run_lifecycle.py` 连接工具调用、runtime、前置条件和产物发布。

| 当前正式工具 | 真实输入 → 输出 | 专家归属与限制 |
|---|---|---|
| `blade_design_tool` | 流量、压比、效率及采样配置 → 22 维候选、预测性能、排序与方案文件 | 设计；候选生成内部有代理评估 |
| `geometry_preprocessing_tool` | `design_csv_path` → 各方案完整 geomTurbo 和输出文件 | 几何；正式入口接收 CSV，不能直接传参数字典替代 |
| `compressor_geometry_tool` | 完整 `params_22d` → geomTurbo Artifact 和原始参数 | 几何；复用 22 维生成函数，不调用设计、优化或求解 |
| `compressor_geometry_import_tool` | 明确 `geomturbo_path` → 受管理几何引用与兼容性信息 | 几何；检查项目支持的离心组件，复制发布并保留原文件 |
| `blade_performance_evaluation_tool` | 批量 `params_22d` → 流量、压比、效率预测 | 评估；可直接复用 |
| `blade_optimization_tool` | 初始参数、性能、目标与算法配置 → 优化方案及性能 | 优化；保留已有 GA/DE/PSO/ES/ISRES/LLM 等实现 |
| `compressor_preflight_tool` | 检查类型、设计/几何引用及工况覆盖 → 静态检查项、有效输入与来源 | 仿真专家的只读预检；不检查许可证可用性，不生成几何或网格 |
| `blade_visualization_tool` | `geometry_reference` → 二维截面/子午面图、全周图和场景 JSON | 可视化；只读取已有 geomTurbo，不重新生成几何 |
| `compressor_b2b_tool` | `source_run_id/variable_keys/spans` → 已有 CFD 的 B2B 云图、来源 | 可视化；校验当前会话的已发布结果，仅启动后处理，不启动 CFD 求解 |
| `cfd_simulation_tool` | CSV、方案/版本、工况、目标阶段 → 几何/网格/CFD/后处理及展示结果 | 仿真复合管线；调用可能补做几何并启动求解，不能直接授予可视化专家 |
| `structural_simulation_tool` | CSV、方案/版本、材料、转速与目标阶段 → 几何、结构结果和展示 | 仿真复合管线；不能按显示请求隐式启动结构求解 |
| `characteristic_line_tool` | 方案、转速/背压等配置 → 特性线、性能数据和图 | 仿真；含参考图和绘图分支，必须区分既有结果展示与新计算 |
| `cfd_solve_stop_tool`、`cfd_status_check_tool`、`structural_status_check_tool` | run 或方案身份 → 停止结果、执行状态 | 仿真控制；不是额外专家类别 |

已有内部能力：

- `generate_geometry_from_params` 由 `compressor_geometry_tool` 复用；完整参数经新图从原始输入提取和比对，避免模型重新抄写后静默改变数值。
- `_render_section_meridional`、`_render_assembly` 由纯展示入口 `visualize_existing_geometry` 调用，消费原几何 Artifact 引用。
- `parse_centrifugal_assembly` 已能解析本项目完整离心压气机组件。新几何文件仍需符合其组件和格式要求，不能宣称任意 geomTurbo 都兼容。
- 方案访问 operations 包括 `write_versioned_scheme_csv`、`resolve_design_version_csv`、`read_design_version_params`、`describe_design_version`；结果访问包括 `resolve_published_cfd_source_identity`、`resolve_cfd_performance`。它们尚非独立 ToolSpec。
- `visualize_schemes_versioned`、`visualize_schemes_from_csv` 是复合展示 operations，仍会生成几何。
- `render_b2b_contour` 由独立 `compressor_b2b_tool` 暴露，读取可信且属于当前会话的已发布 `.res`；指定来源不存在时返回错误，不回退到其他运行。

已发布几何的后续访问检查会话与部件归属；没有通用任意文件读写工具。

实现入口：[15 个工具及标签](../src/engine_agent/engineering/compressor/domain/identity.py)、[参数生成与导入](../src/engine_agent/engineering/compressor/geometry/managed_tools.py)、[CSV 几何入口](../src/engine_agent/engineering/compressor/geometry/tool.py)、[纯展示](../src/engine_agent/engineering/compressor/visualization/tool.py)、[B2B 正式工具](../src/engine_agent/engineering/compressor/visualization/postprocess_tool.py)、[几何来源校验](../src/engine_agent/engineering/geometry_references.py)。

### 7.4 燃烧室领域

`engineering/combustion/` 当前按请求数量和 seed 从既有几何库选择候选，导出几何和目标配置，再组织展示或 Fluent 仿真。设计入口实际使用 `choose_geometry_ids()` 和 `export_design()`。`fluent_runner.py` 协调求解与 probe，`adapters/outbound/process.py` 管进程启动与停止，后处理模块读取 Fluent 结果；扇区与整环流量使用专门的换算合同。

| 当前正式工具 | 真实输入 → 输出 | 专家归属与限制 |
|---|---|---|
| `combustion_design_tool` | 效率、压损、温升、流量目标、候选数及 seed → 库内 geometry_id、参数、STEP/x_t 副本、首方案图片/场景 | 库选型＋几何导出＋绘图复合；性能目标写入记录，但不参与当前随机选型 |
| `combustion_geometry_tool` | 已有 geometry_id → 受管理 STEP Artifact | 几何；导出库中已有文件，不生成新参数化几何 |
| `combustion_visualization_tool` | `scheme_01`…`scheme_10` 的 geometry_id → STEP 预览 PNG、场景 JSON 和摘要 | 已有库几何展示；不接受任意 geomTurbo，不启动求解 |
| `combustion_simulation_tool` | geometry_id、方案、空气/燃料流量、温压、燃料参数、迭代与核数 → Fluent 结果、性能 JSON、场图和报告 | 使用配置的固定设计点 case/data；选择不同 geometry_id 不等于已经按该几何重新建网格 |
| `combustion_preflight_tool` | Fluent输入、几何库编号与总体引用 → 固定Case/Data、模板、边界与控制检查 | 只读；周期网格质量和许可证明确为未验证 |
| `combustion_solve_stop_tool`、`combustion_status_check_tool` | run_id → 停止结果、进程及持久化状态 | 仿真控制 |

内部能力及缺口：

- `choose_geometry_ids(count, seed)` 从 10 项库几何中随机无放回选择，不是性能目标驱动的几何生成或优化算法。
- `export_design`、`validate_geometry_record` 用于既有库设计流程；`combustion_geometry_tool` 独立导出已有 STEP。没有任意参数生成新 CAD 的正式工具。
- 仿真后处理能提取性能，但没有独立代理评估或优化工具。
- `resolve_postprocess_artifact` 是 component operation，只查找已有的温度/表面场图、残差和性能历史图并返回 Artifact 引用。它不生成新的后处理结果，缺图时不能假定已经具备“重新生成任意场图”的能力。

实现入口：[7 个工具及输入](../src/engine_agent/engineering/combustion/adapters/inbound/tool_specs.py)、[库选型与导出](../src/engine_agent/engineering/combustion/design.py)、[独立几何导出](../src/engine_agent/engineering/combustion/application/geometry.py)、[设计复合流程](../src/engine_agent/engineering/combustion/application/design.py)、[库内 STEP 展示](../src/engine_agent/engineering/combustion/adapters/outbound/geometry_library.py)、[固定设计点 Fluent 输入](../src/engine_agent/engineering/combustion/fluent_runner.py)、[已有场图查询](../src/engine_agent/engineering/combustion/adapters/outbound/artifact_publisher.py)。

### 7.5 涡轮领域

`engineering/turbine/` 使用 FM-CFG 生成 66 维参数，以 ViT 排序，并提供代理评估与优化。专用模块组织一维设计、参数化叶型、三维几何、网格、CFX、结构和后处理。应用用例通过注入的 `TurbineEngineeringIO` 使用本机后处理和结构 I/O；其原生实现位于 `adapters/outbound/engineering_io.py`。

| 当前正式工具 | 真实输入 → 输出 | 专家归属与限制 |
|---|---|---|
| `turbine_design_tool` | 流量、膨胀比、效率和采样配置 → 66 维候选、预测性能、选中方案及产物 | 设计；内部包含候选性能排序 |
| `turbine_geometry_tool` | `params_66d`、目标、方案序号 → 几何 bundle 和 Artifact 引用 | 几何；保留质量门控，不自动绘图 |
| `turbine_performance_evaluation_tool` | `params_66d` → 代理预测与结果文件 | 评估；独立入口 |
| `turbine_optimization_tool` | 参数、目标、算法与迭代配置 → 优化方案、性能、收敛信息和图 | 优化；独立入口 |
| `turbine_visualization_tool` | 已有 `geometry_reference`、方案序号 → 二维图、三维图和 JSON | 可视化；只消费已有几何，不重新生成 |
| `turbine_b2b_tool` | `source_run_id/variable_keys/spans` → 已有 CFD 的 B2B 云图、来源 | 可视化；限定当前会话已完成结果，不补启动求解 |
| `turbine_simulation_tool`、`turbine_characteristic_line_tool` | 目标、可选参数或已有 `geometry_reference`、工况 → CFD/特性线结果和产物 | 仿真；已有几何分支复用质量通过的几何目录并跳过设计/生成，不能同时重新优化；另有参考图分支 |
| `turbine_structural_simulation_tool` | 已有源 run、转速 → 结构应力和展示结果 | 仿真；已有源 run 输入，可复用该来源验证 |
| `turbine_solve_stop_tool`、`turbine_status_check_tool`、`turbine_structural_status_check_tool` | run_id → 停止/状态 | 仿真控制 |

复用实现与剩余边界：

- `run_geometry_stage`、`render_turbine_diagnostics`、`render_turbine_preview` 分别由几何和展示分支调用。
- 仿真复用已有几何需要 `geometry_stage_manifest.json` 及其质量证据；缺少清单时明确失败，不自动重建几何。
- `read_design_boundary_conditions` 是读取设计边界的 component operation。
- `render_b2b_contour` 已由 `turbine_b2b_tool` 暴露，保留来源检查和 `solver_started=False`。

实现入口：[12 个工具与输入](../src/engine_agent/engineering/turbine/adapters/inbound/tool_specs.py)、[几何与展示分支](../src/engine_agent/engineering/turbine/application/geometry.py)、[仿真入口](../src/engine_agent/engineering/turbine/application/simulate.py)、[已有几何复用](../src/engine_agent/engineering/turbine/full_pipeline.py)、[结构入口](../src/engine_agent/engineering/turbine/application/structural.py)、[B2B 后处理](../src/engine_agent/engineering/turbine/application/postprocess.py)。

共享的 `engineering/component_runtime.py` 处理组件运行建立、失败记录和发布；`turbomachinery_geometry.py`、`turbomachinery_postprocess.py`、`turbomachinery_characteristics.py` 提供叶轮机械的共用能力。

### 7.6 工具产物与下游继承

工具清单和输入输出见 7.2～7.5；正常业务按下表传递已发布事实，LLM 选择对象，程序读取数值和解析来源。内部 `tool_call_id` 区分同一 execution 中的多次生成，正式工具名称及既有参数方式保持兼容。

| 产物阶段 | 下游使用方式 |
|---|---|
| 总体候选 | 每个有效候选携带 `overall_run_id/candidate_id` 引用及 `target_bridge`，并发布候选目标 JSON；部件使用所选候选的目标、站位边界、裁剪与单位换算结果 |
| 压气机设计 | 每方案发布不可变 v1 CSV 与 Artifact；应用入口解析可信设计引用，再向几何/CFD/结构提供本地文件，不把公开 URL 当作文件路径 |
| 压气机优化 | 来源版本不变；可采用的算法输出发布新版本，返回新设计引用、来源版本和选中算法，旧专家不重复写版本 |
| 涡轮设计与优化 | 保留来源 Run、候选/方案号及 66 维参数；几何/评估/后续优化使用选定参数，不能混用 rank 与 candidate_id |
| 几何与展示 | 几何工具发布几何 Artifact；展示工具消费明确几何引用，只生成图片/场景，不补跑设计或求解 |
| 压气机 CFD 与特性线 | 特性线可指定 `source_run_id`，继承来源的正式 CCL/DEF/RES 和实际入口条件；工作副本只改请求的扫描变量及求解控制，不回退 seed 覆盖来源工况 |
| 涡轮 CFD 与结构 | 结构来源必须属于本会话且为已发布的完整、数值有效设计点及同源几何；明确选择设计点 RES，不按目录排序取特性点 |
| B2B 与 Viewer | 仅消费指定已发布结果；B2B 图片标记 `chat_only`，几何图片进入图库，交互目录保留 Viewer 引用 |
| 整机装配与汇总 | 引用真实部件 Run/Artifact 及来源字段；当前弱耦合仍使用打包 maps，燃烧室 CFD 仍为固定设计点网格，不把这些能力描述为新增动态耦合或重新划网 |

### 7.7 数值结果、来源与验收边界

工程结果既有计算值，也有来源和验收语义。`source_kind` 区分 CFD、代理、参考图、演示、降阶模型和未知来源；`solver_executed` 记录求解器是否执行，`eligible_for_acceptance` 表示是否具有验收资格。

`performance` 与 `accepted` 保存真实结果，演示投影使用 `demo_performance`。参考特性图分支与实际特性线求解具有不同来源。整机汇总选择某个阶段的性能时，也一起选择该阶段的来源；历史数据没有来源字段时按未知处理。

工具执行、产物发布、数值有效性、收敛性和设计目标达成分别记录。Run 数据库的 `succeeded` 可能仅表示 bundle 发布成功，状态查询与 Web 必须同时解释 `metadata.domain_status`，不能把已发布的 partial/error/stopped 显示为工程完成。公开状态沿用已有映射，不从回复文本推断成败。

涡轮结构载荷按用户确定的规则，只要求文件完整且数值有效；收敛性和设计目标达成情况保留为来源信息，均不阻止结构分析。任务卡“取消后续步骤”只阻止后续动作；仿真面板停止绑定活动 Run/condition，向当前 CFX 发送正常停止请求并结束后续扫描。停止失败如实报告，不新增默认强杀；保留已完成工况和诊断。

正式工具存在、LLM 语义测试通过或几何链可用，都不能单独证明商业求解验收完成。测试范围与结果统一记录在 [PLAN.md](PLAN.md) 和 [DevLog.md](DevLog.md)。

## 8. 会话、上下文与持久化

### 8.1 身份和数据关系

| 标识 | 生命周期与用途 |
|---|---|
| `session_id` | 一段长期会话，关联历史、工作区、turn、run 和产物 |
| `turn_id` | 一次用户请求，关联应答、进度通道和本轮运行 |
| 后台 `task_id` | `kind=agent_task` 的后台任务及独立图线程；不是工程 `r_*` Run |
| `execution_id` | 当前编排执行身份；一个后台任务可以包含多次工程工具调用 |
| `request_id`、`tool_call_id` | 原生请求与具体工具调用；中断恢复保持稳定，不同调用区分默认设计身份 |
| `stage_id` | 计划内的阶段实例，区分动作及恢复位置 |
| `design_task_id`、`scheme_index`、`design_version` | 精确定位设计任务中的方案与不可变版本 |
| `run_id` | 一次工程运行尝试，可关联父运行和设计版本 |
| `attempt`、`parent_run_id` | 同设计/方案/版本/kind 的尝试序号及前次同类运行；不代替本次物理输入来源 |
| `artifact_id` | 已登记的文件或目录产物，对外形成受控访问地址 |

前台 turn 只表示对话或提交结果，后台任务另有自己的 turn。一个 execution 可以产生多个工程 run，一个 run 可以发布多个 artifact。工作区中的当前方案指向具体设计身份和版本；优化发布新设计版本，重算 CFD/结构仅产生新 run 和递增 attempt。`parent_run_id` 指向前次同类尝试，`source_cfd_run_id` 等来源字段指向本次消费的输入。

### 8.2 内存状态与数据库

[`agents/session/`](../src/engine_agent/agents/session/) 管理实际会话服务：

- `ConversationMemory` 保存对话历史、任务记录、设计版本及当前业务状态。
- `SessionRegistry` 提供容器级会话缓存、活动会话绑定和持久化协调。
- 原生会话以 `component_workspaces[component]` 为工程上下文权威，顶层 `component_id=chief`；顶层工程字段仅保留展示兼容。前台选择的 `workspace_component_id` 不随后台任务完成而切换。
- 顶层 `tool_results` 是本轮事实列表，工作区的 `tool_results` 是按工具名索引的字典；写回只把新增或变化的事实合并到最新工作区，不用旧任务快照覆盖其他任务结果。
- `web/services/native_state.py` 为新请求构建总师状态，只保留公开历史、工作区和已完成结果；旧 `state_factory.py` 不再负责 Web 新图恢复。

业务 SQLite 默认位于 `var/runtime/state/engine_agent.sqlite3`。主要表如下：

| 表 | 保存内容 |
|---|---|
| `sessions` | 会话 memory JSON、会话状态和 revision |
| `turns` | 每轮请求的状态、开始结束时间和错误信息 |
| `checkpoints` | 每个会话的展示快照及 revision；保留旧数据，不保存新图执行位置 |
| `runs` | 工程运行身份、状态、尝试次数、输入/工作/结果路径及设计关联 |
| `artifacts` | 产物身份、运行关联、相对路径和元数据 |
| `run_events` | 工程运行事件记录 |

新请求的业务快照使用 `accepted`、`waiting`、`terminal` 等阶段记录用户可见状态；旧数据中仍可能存在 `planned`、`before_tool`、`after_tool`。关键保存使用事务与 revision 检查，启动恢复协调运行记录和本机产物。

图执行状态单独存放于 `var/runtime/state/agent_graph.sqlite3`，由官方 `SqliteSaver` 管理。直接执行的线程 ID 对应 `session_id`，后台任务的线程 ID 对应 `task_id`；工程上下文仍使用原 `session_id`，保留方案和产物归属。后台任务以 `runs.kind=agent_task` 保存目标、状态和展示结果，完成反馈追加到主会话历史。重启后未完成的执行不会自动重放，待回答任务可通过定向答复恢复。

`interrupt()` 追问和求解确认从图数据库通过 `Command(resume=...)` 恢复，避免与业务库同名表冲突。旧会话首次进入新图时加载历史及已完成结果，忽略旧待执行队列和旧求解授权。取消时先保存已经完成的工具事实、Run 和产物引用，再清理图执行位置；不自动重放工程调用。后台任务的确认不会由无关的主对话自动恢复。

新排队任务首次出队时读取最新已完成工作区；明确指定的方案、版本、Run、Artifact 和参数保持绑定。已经等待批准的任务从原图请求恢复，不因其他任务产生新结果而替换批准对象。恢复会话读取活跃 memory 的快照，不替换缓存实例；有活动请求时删除返回 409，防止旧请求在永久删除后重新写入历史。

仅真实待回答的 interrupt 进入恢复分支；模型异常后收到的新消息会终止旧待执行链，再按最新指令规划，保留历史和已完成工具事实。移入回收站与恢复保留图状态；永久清除会话时，Web 和 CLI 统一清除主线程及所属后台任务线程的所有子图 checkpoint 和中间写入，图清理失败时保留回收站记录和文件。

### 8.3 执行上下文与 LLM 上下文

`ExecutionContext` 为工具提供请求身份、配置、产物访问、进度、取消和组件辅助操作；它服务于程序执行。`StageContextSnapshot` 提供阶段之间的只读业务输入。

新图使用原生消息 reducer 保存模型对话，交接中传递原始请求、业务工作区和方案/产物引用。协议字段保存在图消息中，业务历史仅展示公开回答和事实。旧 `context_builder.py`、`context_projection.py`、`context_compression.py` 仍供兼容调用；数值模型、进程句柄和 runtime 依赖不进入对话文本。

候选的 `target_bridge` 在上下文压缩后保留部件目标、实际求解边界、控制值和来源；原始站位不替代求解边界。压气机优化配置采用严格平铺字段，显式配置优先，缺省流量/压比目标按总体候选引用绑定，无总体来源时保持初始方案基准。涡轮几何将二维截面检查以 `quality_summary` 和独立质量报告引用交接，不依赖完整产物列表展示，也不将二维通过扩展为三维或网格质量通过。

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
    ├── state/agent_graph.sqlite3    官方 SqliteSaver 图消息及恢复位置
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

直接响应与后台任务共用图片投影，统一工具返回的 `views`、`visualization_all_schemes`、`images` 和单图字段，保留组件、Run、Artifact 与 `display_target`。聊天专用 B2B 不进入几何图库；图片按 Artifact 去重。前台回复期间到达的工作区更新先缓存，空闲后补绘，不因任务 revision 已消费而漏掉结果。

主前端位于 `web/templates/` 与 `web/static/`。`static/js/app/` 按对话流、进度、会话、方案、可视化和协作记录分文件组织。页面消费 HTTP 结果、SSE 事件与 artifact 引用，展示文本表格、曲线、几何场景和工程结果入口。

Viewer 的职责分为三部分：`parsing/` 读取流场或结构数据，`analysis/` 提取流场特征，`rendering/` 使用 PyVista 组织网格和标量场；`scene.py` 负责场景导出。`FlowFieldProcessor`、`StructuralStrengthProcessor` 将这些能力组合起来。CFD 监控位于 `web/cfd_monitor*`，负责运行期间的日志、收敛与停止入口；Viewer 主要面向已产生的工程数据。

### 9.3 SSE 与长任务控制

原生图的 `updates/custom` 事件、工程 `context.report()` 和协作记录经 Web 回调适配进入 `ProgressBroker`。事件携带角色、专家、工具和阶段，沿用会话/turn/Run 关联；broker 按会话/turn 维护有限内存 backlog、订阅队列和单调序号，HTTP SSE 端点输出事件 `id` 与 `data`，没有新增第二套事件总线。

前端以游标续传并去重；超出 backlog 时读取进度快照和持久化结果。该通道负责展示恢复，工程执行仍归请求与运行管理。求解器的停止句柄、超时和进程树回收由 runtime/进程适配器负责，Fluent 主求解与 probe 使用分别配置的时限。

停止请求按数据库中 run 的组件及类型分派，前端对每个精确 run ID 发起请求。命令被接受与进程已退出分别表示；无确认超时机制的组件不显示自动强杀承诺。燃烧室性能校验未通过时，诊断图和报告可以保留，但 `results_usable=false`，不能用于有效性能判断。

## 10. 按问题定位源码

| 要理解或修改的内容 | 首先阅读 |
|---|---|
| 应用依赖如何连接 | [`composition/container.py`](../src/engine_agent/composition/container.py) |
| 一轮对话如何受理与保存 | [`application/turns/handle_chat_turn.py`](../src/engine_agent/application/turns/handle_chat_turn.py) |
| 生产智能体图与恢复 | [`orchestration/adapters/langgraph/native_graph.py`](../src/engine_agent/orchestration/adapters/langgraph/native_graph.py) |
| 角色、专家、工具权限 | [`orchestration/agent_catalog.py`](../src/engine_agent/orchestration/agent_catalog.py) |
| 新图业务工作区投影 | [`web/services/native_state.py`](../src/engine_agent/web/services/native_state.py) |
| 兼容固定计划执行 | [`application/workflows/execute_plan.py`](../src/engine_agent/application/workflows/execute_plan.py) |
| 部件执行器如何装配 | [`composition/component_execution.py`](../src/engine_agent/composition/component_execution.py) |
| 正式工具、输入与生命周期 | [`tooling/contracts.py`](../src/engine_agent/tooling/contracts.py)、[`request_execution.py`](../src/engine_agent/tooling/adapters/request_execution.py) |
| 总体与部件接口如何衔接 | [`engineering/performance/domain/target.py`](../src/engine_agent/engineering/performance/domain/target.py) |
| 组件有哪些工程能力 | 四个 `engineering/<component>/component.py` 及其入站工具声明 |
| 会话与设计版本如何保存 | [`agents/session/model.py`](../src/engine_agent/agents/session/model.py)、[`repository.py`](../src/engine_agent/agents/session/repository.py) |
| 工程运行和产物如何组织 | [`platform/run_manager.py`](../src/engine_agent/platform/run_manager.py)、[`artifacts.py`](../src/engine_agent/platform/artifacts.py) |
| 实时进度如何传到页面 | [`web/services/progress.py`](../src/engine_agent/web/services/progress.py)、[`progress.js`](../src/engine_agent/web/static/js/app/progress.js) |
| 工程数据如何显示 | [`viewer/flow.py`](../src/engine_agent/viewer/flow.py)、[`viewer/structural.py`](../src/engine_agent/viewer/structural.py) |
