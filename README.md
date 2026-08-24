# EngineAgent 0.3

> LLM 多智能体驱动的压气机叶片设计、评估、优化、仿真与可视化系统。

EngineAgent 将自然语言任务编排、本地代理模型和工程求解软件接入同一条工作流。用户可以从 Web 页面提出“生成多个叶片方案，评估后优化，并对最优方案做 CFD 仿真”之类的连续任务；协调者会拆解任务、路由专家、调用领域工具，并把过程与结果保存到可恢复的会话中。

当前版本为 `0.3.0`，只注册 `compressor`（压气机）组件。主要技术栈为 Python 3.11、LangGraph、LangChain、Flask、PyTorch、NumPy/SciPy；工程链可对接 NUMECA/AutoGrid、ANSYS CFX 和本机结构强度程序。

> [!IMPORTANT]
> 本项目面向受控工作站和可信内网中的研究/工程试验。Web 服务没有内置账户、租户隔离或公网部署所需的完整安全边界，默认只监听 `127.0.0.1`。不要直接暴露到公网。

## 阅读导航

- 想立即运行：从[快速开始](#2-快速开始)开始。
- 想理解项目：重点阅读[系统架构](#3-系统架构)和[项目组织结构](#4-项目组织结构)。
- 想修改代码：阅读[一次请求如何执行](#5-一次请求如何执行)、[开发定位指南](#6-开发定位指南)和[测试与验证](#10-测试与验证)。
- 想配置模型或工程软件：阅读[配置系统](#8-配置系统)和[本机资产与运行数据](#9-本机资产与运行数据)。

## 1. 项目概览

### 1.1 系统能做什么

| 能力 | 主要实现 | 主要输出 | 额外运行条件 |
|---|---|---|---|
| 压气机知识问答 | `chat_expert` + LLM | 文本回答 | OpenAI 兼容 LLM API |
| 叶片生成设计 | 扩散模型生成 N 个候选，ViT 独立批量排序 Top-k | 21 维方案、预测性能、CSV | 5 个本地模型/归一化文件 |
| 快速性能评估 | ViT 代理模型 | 流量、等熵效率、总压比 | 本地模型文件 |
| 参数优化 | pymoo GA/DE/PSO/ES/ISRES + 独立 LLM Opt，支持软/硬约束 | 优化方案、可行性、历史与曲线 | 本地模型；LLM 优化还需 API |
| 快速几何可视化 | 参数化几何与 Three.js | PNG、交互式 3D 数据 | Matplotlib；浏览器访问前端依赖 |
| 工程几何与网格 | 本机几何程序、NUMECA/AutoGrid | DAT、geomTurbo、CGNS 等 | 本机 EXE、模板、商业软件与许可 |
| CFD 与结构仿真 | ANSYS CFX、结构强度程序 | 求解结果、监控与可视化入口 | 受控 case、求解器、许可和机器资产 |
| 特性线计算 | 按需调用 CFX 特性线搜索工具 | 特性线、喘振裕度、CSV/TXT 与 PNG | 已完成的可信 CFX 设计点，通常耗时较长 |
| 结果查看 | 独立 Viewer | 流场或结构场景、截图 | `visualization` 可选依赖 |

快速可视化只是参数化几何预览，不等同于 CFD 流场或结构强度验证；代理模型预测也不能替代经过审批的工程求解结果。

### 1.2 代码、资产和外部能力的边界

| 内容 | 仓库是否提供 | 默认位置 |
|---|---|---|
| Python 源码、Web 前端、测试和开发日志 | 是 | `src/`、`tests/`、`docs/DevLog.md` |
| LLM API 凭据 | 否 | 本机 `.env` 或 Web 运行时配置 |
| 模型权重与归一化数组 | 否 | `var/assets/compressor/models/` |
| 几何 EXE、CFX seed、结构求解资产 | 否 | `var/assets/compressor/` 下对应目录 |
| NUMECA、ANSYS CFX 及许可证 | 否 | 由受控工作站提供 |
| 会话、图片、优化与仿真结果 | 运行时生成 | `var/runtime/` |

因此，“Web 页面可以启动”只说明应用服务已经运行，不代表当前机器已经具备模型推理、几何生成或商业求解能力。普通启动和日常测试不会自动执行商业软件。

## 2. 快速开始

### 2.1 准备 Python 环境

项目要求 Python `>=3.11,<3.12`。本仓库开发与测试统一使用历史 conda 环境名 `turbo-agent`；项目与发行包仍名为 EngineAgent 和 `engine-agent`：

```powershell
conda create -n turbo-agent python=3.11 -y
conda activate turbo-agent
python --version
python -m pip install --upgrade pip
```

在仓库根目录安装项目：

```powershell
python -m pip install -e ".[dev,visualization]"
```

- `-e`：可编辑安装，修改 `src/engine_agent/` 后无需重新安装；已经运行的进程仍需重启。
- `dev`：安装 pytest、Black 等开发依赖。
- `visualization`：安装 PyVista、pywebview、scikit-learn 等独立 Viewer 依赖。
- 只运行主 Web 应用时可安装 `python -m pip install -e .`。

依赖只在 [pyproject.toml](pyproject.toml) 中维护；0.3 不使用 `requirements*.txt`。

确认安装和三个 CLI 入口：

```powershell
python -c "import engine_agent; print(engine_agent.__version__)"
engine-agent-web --help
engine-agent-viewer --help
engine-agent-storage --help
```

### 2.2 配置 LLM

首次运行时复制配置模板：

```powershell
Copy-Item .env.example .env
```

编辑 `.env`，至少填写：

```dotenv
OPENAI_API_KEY=your_api_key_here
OPENAI_BASE_URL=https://api.openai.com/v1
OPENAI_MODEL_NAME=your_model_name
```

使用自定义 OpenAI 兼容服务时，还要把它的精确主机名加入 `ENGINE_AGENT_ALLOWED_API_HOSTS`。进程环境变量优先于 `.env`；配置在应用启动时形成快照，修改后需要重启。

> [!CAUTION]
> `.env` 已被 Git 忽略。不要在日志、问题描述、提交或截图中泄露真实密钥。

也可以启动后在页面右侧填写 API Key、Base URL 和模型名。页面配置只在当前进程中生效，不会写回 `.env`。

### 2.3 启动主 Web 应用

```powershell
conda activate turbo-agent
engine-agent-web
```

默认访问地址：<http://127.0.0.1:5002>。

另开终端检查状态：

```powershell
Invoke-RestMethod http://127.0.0.1:5002/api/status
```

`initialized: true` 表示 LLM 工作流已初始化。需要更换监听地址或端口时：

```powershell
engine-agent-web --host 127.0.0.1 --port 5010
```

按 `Ctrl+C` 停止服务。

### 2.4 第一次对话

尚未准备本地模型时，先验证纯 LLM 链路：

```text
请用初学者能理解的方式解释压气机叶片的进口金属角、出口金属角和弦长。
```

准备好模型资产后，可以尝试连续任务：

```text
请生成 3 个目标流量 15 kg/s、等熵效率 0.85、总压比 1.5 的叶片方案，
然后评估全部方案，并可视化效率最高的方案。
```

协调者会把第二个请求拆成 `design → evaluate → visualize`，按队列顺序执行。后续专家复用当前会话中的前序结果；参数或目标不明确时，工作流会暂停并在同一会话中追问。

## 3. 系统架构

### 3.1 对象优先的五层架构

| 层 | 负责什么 | 代码位置 |
|---|---|---|
| 入口与界面 | CLI、HTTP/SSE、独立 Viewer | `cli.py`、`web/`、`viewer/` |
| 组合与编排 | 容器装配、LangGraph、会话和专家路由 | `bootstrap.py`、`agents/` |
| 工具边界 | `ToolSpec`、`ExecutionContext`、注册表和 LangChain adapter | `tooling/` |
| 工程对象 | 压气机合同、算法、模型和完整工程链 | `engineering/compressor/` |
| 共享平台 | 设置、通用路径、进程、制品和控制台 | `platform/` |

`create_application_container()` 是唯一组合根。每个容器独占 `CompressorRuntime`、工具注册表、会话注册表、缓存、停止控制器和依赖闭包；工程代码不再通过模块级 `configure_*()`、回调或全局配置锁切换运行环境。

### 3.2 主调用链与边界

```mermaid
flowchart LR
    U[浏览器 / API] --> W[Web / Viewer]
    W --> A[Agents / LangGraph]
    A --> T[ToolRegistry]
    T --> F[engineering/compressor/*/tool.py]
    F --> S[service 或 stage]
    S --> P[step]
    P --> X[atomic / external adapter]
    X --> B[platform]
    X --> D[(var/assets / var/runtime)]
    C[bootstrap] -. 装配并注入 .-> W
    C -. 注册 ToolSpec .-> T
```

- 11 个工具只以 `ToolSpec` 为源合同，`tooling/langchain.py` 在边界处生成 `StructuredTool`；`tooling/mcp.py` 仅保留无 FastMCP 依赖的未来传输适配接口。
- Agent 使用 `invoke_registered_tool("compressor", tool_name, payload)`；Agent、Web 和 Viewer 不导入压气机功能实现。
- 长工程链遵循 `atomic → step → stage → pipeline`，失败或取消后不继续下游阶段。
- `ExecutionContext` 传递进度、取消、制品和展示 sink；请求并发不共享 callback。
- `turbine`、`combustion`、`performance` 只有 `IMPLEMENTED = False` 骨架，不注册工具或进入当前路由。

## 4. 项目组织结构

`src/` 是可发布生产代码，`tests/` 保存自动化合同；`var/assets/` 只在 Git 中保留目录占位，实际机器资产与 `var/runtime/` 数据均不进入 Git 或 wheel。

### 4.1 仓库根目录

```text
ENGINE_AGENT/
├── src/engine_agent/                 # 唯一生产包，详见 4.2
├── tests/                            # unit / integration / contract / golden / external
├── scripts/                          # 外部检查、历史迁移和 wheel 审计
├── docs/DevLog.md                    # 开发变更日志
├── var/                              # 仅跟踪资产目录占位；内容、运行结果和发布制品均忽略
├── .github/workflows/quality.yml
├── .env.example
├── pyproject.toml
├── AGENTS.md
└── README.md
```

根目录受 `tests/contract/test_release_boundaries.py` 白名单保护。

### 4.2 生产源码：`src/engine_agent/`

```text
src/engine_agent/
├── bootstrap.py                     # ApplicationContainer 与组件装配
├── cli.py                           # 3 个稳定控制台入口
├── agents/
│   ├── shared/                      # chat、error、请求级 callback
│   ├── compressor/                  # coordinator、专家、planning、prompts
│   ├── turbine/                     # 未实现骨架
│   ├── combustion/                  # 未实现骨架
│   ├── performance/                 # 未实现骨架
│   ├── session/                     # 会话模型、注册表、存储与版本记录
│   ├── state.py
│   ├── workflow.py
│   └── tool_execution.py
├── tooling/
│   ├── contracts.py                 # ToolSpec、TaskResult、ExecutionContext
│   ├── registry.py                  # 组件/工具注册表
│   ├── langchain.py                 # 唯一 LangChain 工具适配器
│   └── mcp.py                       # 未来 MCP 传输的无依赖协议接口
├── engineering/
│   ├── shared/                      # 跨对象 EngineeringContext 协议
│   ├── compressor/
│   │   ├── component.py             # runtime 构建与 11 项工具登记
│   │   ├── config.py
│   │   ├── context.py
│   │   ├── paths.py
│   │   ├── pipeline.py
│   │   ├── contracts/               # 21 维参数、版本与仿真规则
│   │   ├── models/
│   │   ├── design/
│   │   ├── evaluation/
│   │   ├── optimization/            # objective / ga / pso / llm / artifacts
│   │   ├── visualization/
│   │   ├── geometry/                # atomic / step / stage / status / tool
│   │   ├── cfd/                     # atomic_* / step_* / stage / tool
│   │   ├── structural/              # atomic / step / stage / tool
│   │   └── characteristic/          # atomic / step / stage / tool
│   ├── turbine/                     # 未实现组件骨架
│   ├── combustion/                  # 未实现组件骨架
│   └── performance/                 # 未实现组件骨架
├── platform/                        # settings、paths、process、artifacts、console
├── web/                             # 主 Flask 应用、SSE 与 CFD 监控适配
└── viewer/                          # 独立 CFD/结构结果查看器
```

旧 `domains/`、`simulation/`、`infrastructure/`、`tools/` 和 `agents/experts/` 导入路径已删除，不提供兼容转发层。

### 4.3 测试目录：`tests/`

```text
tests/
├── unit/                             # 单模块、隔离、无外部软件测试
├── integration/                      # 多个本地组件的组合测试
├── contract/                         # 架构、API、包、路径和兼容边界
├── golden/                           # 受版本控制的 JSON 合同快照
├── external/                         # 需要真实模型或工程环境的显式验收
├── test_*.py                         # 8 个 0.1 基线连续性测试，位置被合同锁定
└── conftest.py                       # pytest 公共 fixture 与收集配置
```

各层的含义：

- `unit/` 验证一个类、函数或小模块；
- `integration/` 验证容器、工具、Web 或 Viewer 的本地组合；
- `contract/` 检查不允许随意漂移的边界，例如导入方向、CLI、HTTP、SSE 和顶层白名单；
- `golden/` 是合同输入，不是运行输出；修改它必须被视为显式接口变更；
- `external/` 默认不运行，只有准备好可信资产、批准输入、许可证据和工程环境后才执行；
- 根下 8 个 `test_*.py` 的 node ID 被 `tests/golden/baseline_249_disposition.json` 锁定，不要移动到子目录。

### 4.4 维护脚本：`scripts/`

| 脚本 | 用途 | 默认是否执行外部软件 |
|---|---|---|
| `validate_external.py` | 只读盘点资产/许可，或在完整授权参数下执行受控验收 | `inspect` 否；`run` 是 |
| `audit_wheel.py` | 检查 wheel 内容、入口和禁入资产 | 否 |
| `smoke_installed_wheel.py` | 在干净环境验证已安装的 Web/Viewer | 否 |
| `migrate_runtime.py` | 0.2 历史迁移与审计工具 | 视子命令而定 |
| `inject_characteristic_data.py` | 校验/注入特性线 CSV，默认 dry-run | 否 |

0.2 历史 payload 与 quarantine 已按计划清理，迁移过程保留在 `DevLog.md` 的历史记录中。后续测试不再按旧 manifest 回放已清理路径。

### 4.5 本机数据目录：`var/`

`var/` 的实际内容不属于源码，也不进入 wheel；Git 只跟踪 `var/assets/` 下四个依赖目录的 `.gitkeep` 占位文件，使 clean clone 保留部署骨架。`var/assets/` 是只读机器资产；`var/runtime/` 采用固定布局，由程序管理：

```text
var/
├── assets/                           # 输入：人工部署、受控、通常不可再分发
│   └── compressor/
│       ├── models/                   # .pth 权重与 .npy 归一化数据
│       ├── geometry/                 # 几何 EXE、Rotor-BH13.TXT 等
│       ├── cfx/                      # geomTurbo/TRB/CFX seed/CCL 模板
│       └── structural/               # 结构 EXE 与 .dat 配置
│
├── runtime/                          # 输出：程序自动生成
│   ├── state/
│   │   └── engine_agent.sqlite3       # 会话、checkpoint、run 与 Artifact 真源
│   ├── designs/
│   │   └── d_<16hex>/scheme_0001/v0001/
│   ├── runs/
│   │   └── r_<16hex>/
│   │       ├── input/
│   │       ├── work/
│   │       ├── result/
│   │       └── logs/
│   ├── cache/
│   │   └── scenes/                   # Viewer 可重建临时场景
│   ├── diagnostics/
│   └── trash/                        # 可恢复的会话及其产物
│
└── releases/                         # wheel 和本地验收报告等发布制品
```

最容易混淆的四个位置：

| 如果文件是…… | 应放到…… | 不应放到…… |
|---|---|---|
| Python 生产代码 | `src/engine_agent/` | 仓库根目录或 `var/` |
| 固定测试合同/小型 fixture | `tests/golden/` 或相邻测试目录 | `var/runtime/` |
| 模型、EXE、商业 seed | `var/assets/` 或配置的受控绝对路径 | `src/`、`tests/`、Git |
| 会话、图片、网格、求解结果 | `var/runtime/` | `src/`、仓库根目录 |

不要修改、删除或提交现有 `var/assets/`。新机器 clone 后，需要从受控备份恢复机器资产，再进行只读盘点。

## 5. 一次请求如何执行

以浏览器调用 `POST /api/chat` 为主线：

1. `engine_agent.cli.web_main()` 创建 `ApplicationContainer`，再调用 Web application factory。
2. `web/app.py::create_app()` 注册 6 个 Blueprint 和应用级 `WebServices`。
3. `web/services/runtime.py::RuntimeConfigService` 校验 LLM 配置并编译 LangGraph。
4. `web/blueprints/chat.py` 校验消息、`session_id` 和语言，绑定会话、进度与工具执行上下文。
5. `agents/compressor/coordinator.py` 与 `agents/compressor/planning.py` 识别意图，生成单任务或顺序任务队列。
6. LangGraph 路由到设计、评估、优化、可视化、仿真或问答专家。
7. 专家通过 `agents/tool_execution.py::invoke_registered_tool()` 按稳定名称调用工具。
8. `ToolRegistry` 选择 `ToolSpec`，用 Pydantic schema 校验输入，并传入 `ExecutionContext`。
9. 相邻 `engineering/compressor/<feature>/tool.py` 进入 service 或 `stage → step → atomic` 工程链；共享技术能力由 `platform/` 提供。
10. 进度由 SSE 独立推送；`SessionUnitOfWork` 把 memory、checkpoint、turn、run 与 Artifact 变更提交到 SQLite，HTTP 请求返回最终状态。

项目中有三类容易混淆的状态：

| 状态 | 生命周期 | 位置 | 用途 |
|---|---|---|---|
| `MultiAgentState` | 一次 LangGraph 调用 | `agents/state.py` | 节点路由、任务队列和中间结果 |
| `ConversationMemory` | 跨请求的进程内聚合对象 | `agents/session/model.py` | 对话、方案、版本、结果与 token 记录 |
| `SessionUnitOfWork` | 一次持久化事务 | `agents/session/repository.py` | memory、checkpoint、turn、run 与 Artifact |
| `ExecutionContext` / `RunContext` | 一次工具执行/工程 attempt | `tooling/contracts.py` | session、turn、execution、run、进度、取消与产物归属 |

当前不依赖 LangGraph 内置 checkpointer，而是保存受控阶段 `accepted / planned / before_tool / after_tool / waiting / terminal`。`waiting` 可恢复专家追问及任务队列；服务重启后不会自动重跑外部求解器，未完成运行先标记为 `interrupted`，只有完成标记、身份和结果哈希全部通过时才恢复为 `recovered`。

### 并发模型

- 单个 Web 应用仍串行保护会修改其会话状态的 `/api/chat` 工作流；忙时相关写请求可能返回 `409 busy`。
- SSE、状态读取和仿真停止接口不与长时 Chat 共用同一等待路径。
- 不同 `ApplicationContainer` 的配置、callback、停止事件和工程路径互不串线；SQLite 提供事务边界，但当前工程调度仍面向单机。
- 相邻、无条件且方案集合一致的 CFD→结构任务采用按方案流水线：没有既定性能目标时沿用状态、`run_id` 与完成校验；存在设计目标时增加工程验收门，要求 CFD 求解收敛、流量与压比绝对误差分别位于当前优化配置的容差内（默认均为 `0.005`），并且效率不低于设计目标。通过的方案立即进入结构队列，无需等待其余方案 CFD；未通过的方案暂停结构任务并询问用户选择“继续强度校核”或“继续优化→重新 CFD 验收”，其他方案继续运行。
- CFD 与结构强度分别使用可配置的进程内并发上限，并按各自实际任务数裁剪；流水线同时运行时，单进程工程任务峰值可达到两项上限之和。单方案直接执行；多转速特性线按线串行，单根线的堵塞端与失速端最多并行两个 CFX 工况。这些上限不提供跨进程或跨机器的全局许可证配额。
- 打包的 `engine-agent-web` 使用单进程多线程模式。不要直接配置多个 WSGI worker；多进程调度仍需额外的租约和任务协调机制，以免把另一进程中的运行误判为重启中断。

## 6. 开发定位指南

### 6.1 一个改动应该放在哪里

| 要改的内容 | 首选位置 | 同步检查 |
|---|---|---|
| 意图识别、任务拆解、专家路由 | `agents/compressor/`、`agents/shared/` | `agents/state.py`、路由合同 |
| 纯叶片算法、参数规则、模型结构 | `engineering/compressor/<feature>/` | 数值测试与 golden |
| 工程文件、外部程序和长链 | 相邻 `atomic.py` / `step.py` / `stage.py` | 超时、短路、停止与外部验收 |
| 暴露给智能体的新能力 | 相邻 `<feature>/tool.py` | `ToolSpec`、registry、工具 schema golden |
| 通用设置、路径、进程与制品 | `platform/` | 路径与安全测试、不得反向依赖工程层 |
| HTTP 路由 | `web/blueprints/` | `web/services/`、API golden |
| Web 状态、SSE、回调 | `web/services/` | 并发和事件合同 |
| 主页面样式或交互 | `web/templates/`、`web/static/` | JavaScript 语法与前端合同 |
| CFD/结构结果解析与渲染 | `viewer/` | 路径 allowlist、容量限制、Viewer 测试 |
| 新环境变量 | `platform/settings.py` | `.env.example`、`bootstrap.py`、设置测试 |

### 6.2 新增压气机工具的完整路径

1. 在 `engineering/compressor/<feature>/` 实现 service，或按需要拆为 `atomic → step → stage`；
2. 在同目录 `tool.py` 定义 Pydantic 输入模型和 `ToolSpec`；
3. 在 `engineering/compressor/component.py` 按稳定顺序纳入组件；
4. 仅在 `tooling/langchain.py` 把注册后的 spec 适配为 LangChain 工具；
5. 让专家通过 `invoke_registered_tool("compressor", ...)` 调用；
6. 添加单元/集成测试，并审查公开合同是否需要更新。

当前 11 个工具属于 0.3 稳定接口；新增、删除或改名都应作为显式合同变更，而不是只刷新快照。

### 6.3 推荐源码阅读路线

1. `pyproject.toml`：Python 版本、依赖、CLI 和测试配置；
2. `src/engine_agent/cli.py`：三个进程从哪里进入；
3. `platform/settings.py` 与 `paths.py`：配置和通用目录如何解析；
4. `bootstrap.py`：依赖如何装配；
5. `web/app.py` 与 `web/blueprints/chat.py`：HTTP 请求边界；
6. `agents/state.py` 与 `workflow.py`：图中传什么、如何路由；
7. `agents/compressor/coordinator.py` 与 `planning.py`：如何理解任务；
8. 先跟一条较短链路：`agents/compressor/evaluation.py → tooling/registry.py → engineering/compressor/evaluation/tool.py → service.py`；
9. 再读 `tool_execution.py → tooling/registry.py → tooling/langchain.py`；
10. 最后进入设计模型、优化、工程仿真、Viewer 和会话版本系统。

阅读细节时以实际代码、相邻测试和 `tests/contract/` 中的可执行合同为准。

## 7. 核心公开合同

### 7.1 11 个稳定工具

| 工具名 | 能力 |
|---|---|
| `blade_design_tool` | 生成叶片设计 |
| `blade_performance_evaluation_tool` | 代理模型性能评估 |
| `blade_visualization_tool` | 参数化几何可视化 |
| `blade_optimization_tool` | GA/PSO/LLM 优化 |
| `geometry_preprocessing_tool` | 工程几何前处理 |
| `cfd_simulation_tool` | CFD 分阶段工作流 |
| `cfd_solve_stop_tool` | 停止 CFD 求解 |
| `cfd_status_check_tool` | 检查 CFD 文件状态 |
| `characteristic_line_tool` | 按需计算特性线、喘振裕度与 PNG 校核图 |
| `structural_simulation_tool` | 结构强度工作流 |
| `structural_status_check_tool` | 检查结构结果状态 |

完整输入 schema 由 `tests/golden/langchain_tools.json` 固定。

### 7.2 21 维叶片参数

唯一正式定义位于 `engineering/compressor/contracts/blade.py`：

```text
root: Angle_in, Angle_out, Chord, THmax_CH, THmaxP, SWA, BOWA
mid : Angle_in, Angle_out, Chord, THmax_CH, THmaxP, SWA, BOWA
tip : Angle_in, Angle_out, Chord, THmax_CH, THmaxP, SWA, BOWA
```

顺序固定为叶根 7 项 → 叶中 7 项 → 叶尖 7 项。外部调用方应引用 `BLADE_PARAMETER_NAMES`、`BLADE_PARAMETER_BOUNDS` 和 `BLADE_PARAMETER_DEFAULTS`，不要手抄顺序或范围。`SWA` 表示掠，`BOWA` 表示弯。

### 7.3 API、CLI、事件与结果

以下内容由 `tests/contract/` 和 `tests/golden/` 保护：

- 三个 CLI 名称与 Python 入口；
- HTTP 路由、状态码和 JSON 字段；
- SSE 事件类型、核心字段与结束语义；
- 工具名称和 Pydantic schema；
- 21 维参数顺序；
- `TaskRequest`、`TaskResult`、`VersionRef` 及工程结果；
- SQLite 会话/checkpoint、Artifact URL 和方案版本键；
- 模型 state-dict 键与数值 golden。

若修改这些稳定面，应同时提交实现、测试和经过审查的 golden 变化。

## 8. 配置系统

`platform/settings.py::Settings` 是不可变配置快照。`create_application_container()` 读取进程环境和项目根目录 `.env`，进程环境优先；相对数据路径按项目根目录解析。`CompressorConfig.from_settings()` 和 `CompressorPaths.from_settings()` 再形成每个组件实例独享的压气机视图。

常用变量：

| 变量 | 默认值/作用 |
|---|---|
| `OPENAI_API_KEY` | LLM 密钥，无默认值 |
| `OPENAI_BASE_URL` | OpenAI 兼容 API 根地址 |
| `OPENAI_MODEL_NAME` | 模型名称 |
| `ENGINE_AGENT_ALLOWED_API_HOSTS` | 允许动态配置的 API 精确主机名 |
| `ENGINE_AGENT_HOST` / `ENGINE_AGENT_PORT` | `127.0.0.1` / `5002` |
| `ENGINE_AGENT_DATA_DIR` | `./var/runtime` |
| `ENGINE_AGENT_ASSET_DIR` | `./var/assets` |
| `ENGINE_AGENT_MODEL_DIR` | `./var/assets/compressor/models` |
| `ENGINE_AGENT_GEOMETRY_ASSET_DIR` | 几何 EXE/模板目录 |
| `ENGINE_AGENT_CFX_SEED_DIR` | CFX seed 与模板目录 |
| `ENGINE_AGENT_STRUCTURAL_ASSET_DIR` | 结构程序与配置目录 |
| `ENGINE_AGENT_CFX_*_EXE` | CFX-Pre/Solve/Post/Stop 可执行文件 |
| `ENGINE_AGENT_NUMECA_EXE` | NUMECA/AutoGrid 可执行文件 |
| `ENGINE_AGENT_COMMAND_TIMEOUT_SECONDS` | 通用外部命令超时，默认 300 秒 |
| `ENGINE_AGENT_CFX_SOLVE_TIMEOUT_SECONDS` | CFX 求解超时，默认 14400 秒；`0` 不限时 |
| `ENGINE_AGENT_CFD_MAX_CONCURRENCY` | 单个 CFD 批次的进程内并发上限，默认 `2`，范围 `1～20` |
| `ENGINE_AGENT_CFX_SOLVE_PARTITIONS` | 单个 CFX 求解任务的 MPI 并行分区数，默认 `20`，范围 `1～256` |
| `ENGINE_AGENT_CFX_MAX_ITERATIONS` | 设计点 CFD 与特性工况的 CFX 最大迭代次数，默认 `300`，范围 `1～1000000` |
| `ENGINE_AGENT_CFX_TURBULENCE_MODEL` | 两类 CFX 求解共用的湍流模型 Option，默认 `SST` |
| `ENGINE_AGENT_CFD_MONITOR_REFRESH_INTERVAL_MS` | CFX Dashboard snapshot 刷新间隔，默认 `2000 ms` |
| `ENGINE_AGENT_CFD_MONITOR_IDLE_TTL_SECONDS` | 同一设计版本全部相关求解结束后的 Dashboard 保留时间，默认 `1800 s` |
| `ENGINE_AGENT_CFD_MONITOR_LOG_TAIL_CHARS` | CFX 监控内部诊断日志缓冲容量，默认 `120000` 字符；不进入公开 snapshot |
| `ENGINE_AGENT_CFX_CONVERGENCE_RMS_LIMIT` | CFX 工程收敛 RMS 阈值，默认 `1e-4` |
| `ENGINE_AGENT_CFX_CONVERGENCE_MAX_LIMIT` | CFX 工程收敛 Max Residual 阈值，默认 `1e-3` |
| `ENGINE_AGENT_CFX_CONVERGENCE_GATE` | 收敛门控，默认 `false`（仅记录与展示） |
| `ENGINE_AGENT_STRUCTURAL_MAX_CONCURRENCY` | 单个结构强度批次的进程内并发上限，默认 `2`，范围 `1～20` |
| `ENGINE_AGENT_VIZ_HOST` / `ENGINE_AGENT_VIZ_PORT` | `127.0.0.1` / `9000` |
| `ENGINE_AGENT_VIZ_DEFAULT_ARTIFACT_ID` | Viewer 启动时默认打开的目录型 Artifact ID |
| `ENGINE_AGENT_VIZ_START_TIMEOUT_SECONDS` | Viewer 冷启动等待期限，默认 15 秒 |

完整变量、容量限制、TTL、CFD 监控和 Viewer 配置见 [.env.example](.env.example)。上述并发值在应用启动时进入不可变配置快照，修改 `.env` 后需要重启服务。不要在领域代码中散落 `os.getenv()`；新增变量应在 `Settings` 中解析和校验，再由组合根传入使用方。

`ENGINE_AGENT_CFX_MAX_ITERATIONS` 与 `ENGINE_AGENT_CFX_TURBULENCE_MODEL` 会进入 CFX 输入的完整物理定义：设计点和兼容前处理在 CFX-Pre 会话中加载只读基础 DEF，在唯一的 `>writeCaseFile` 前写入求解设置并生成运行 DEF，随后由 `cfx5solve` 直接求解该 DEF；特性线则修改并使用保留完整物理模型与监控定义的工况 CCL。两条链路都不会修改 `var/assets` 中的基础 DEF 或 CCL seed，也不会用最小顶层 CCL 覆盖监控定义。绕过 CFX-Pre 的现成 DEF 被视为最终定义，不会在独立求解入口隐式改写；湍流模型必须是当前 CFX 版本支持、且与 seed 物理设置兼容的单行 `Option` 值。修改湍流模型后应先重新计算设计点 CFD，再以该结果作为特性工况初场，避免复用由另一模型生成的旧 `.res`。

## 9. 本机资产与运行数据

### 9.1 模型资产

设计生成和快速评估依赖 5 个文件：

```text
var/assets/compressor/models/
├── best_model_in_testdataset.pth
├── pre_guide_15200.pth
├── prior_parameters_guide_15200.pth
├── parameter_geometry_5200.npy
└── label_5200.npy
```

这些文件不随 Git 或 wheel 分发，仓库也不提供公开下载地址。应只使用来源、许可证和保管链明确的文件；未知 `.pth` 可能在加载时执行恶意代码。使用 `python scripts/validate_external.py inspect` 可输出当前资产的文件信息与哈希，数值兼容性由显式模型 golden 验收确认。

### 9.2 工程资产

```text
var/assets/compressor/
├── geometry/                         # 几何 EXE 与模板
├── cfx/                              # NUMECA/CFX seed、网格与 CCL 模板
└── structural/                       # 结构强度 EXE 与配置
```

必需资产名称由 `scripts/validate_external.py` 中的只读盘点合同维护；路径与环境变量模板见 [.env.example](.env.example)。商业软件及本机资产必须由使用者自行安装、授权和管理，不随 Git 或 wheel 分发。

只读盘点当前机器：

```powershell
conda activate turbo-agent
python scripts/validate_external.py inspect
```

`inspect` 检查路径、必需文件和 Windows 许可健康信息，不启动求解器，也不修改资产。该脚本读取当前进程环境，不自动加载 `.env`；自定义路径应先导出到当前终端。`--no-license-health` 可关闭 Windows 许可观测。

### 9.3 独立 Viewer

Viewer 用于按目录型 Artifact ID 打开已登记的 CFD 或结构结果。它不接受浏览器提交的本机目录或服务器绝对路径：

```powershell
conda activate turbo-agent
engine-agent-viewer --artifact-id a_<16hex> --host 127.0.0.1 --port 9000
```

浏览器访问 <http://127.0.0.1:9000>。也可设置 `ENGINE_AGENT_VIZ_DEFAULT_ARTIFACT_ID`，或从主 Web 页面返回的 `visualization_url` 打开。Viewer 会从 SQLite 解析相对路径并复验 Artifact 类型、范围、大小和 SHA-256；删除 `cache/scenes` 中的临时 scene 不影响原始结果。

### 9.4 持久化、恢复与存储维护

SQLite 是会话和产物元数据的唯一真源；大型工程文件保存在 `designs/` 与 `runs/`，所有下载统一使用 `GET /api/artifacts/<artifact_id>`。设计版本不可覆盖；每次工程尝试使用新的 `run_id`，重试通过 `parent_run_id` 和递增 `attempt` 关联。

会话默认自动保存。前端会话管理仅保留“历史会话”和“回收站”两个页签：移入回收站需要二次确认，并把会话所属运行和 Artifact 一起移到 `trash/`；保留期内可恢复。旧版归档会话继续显示在历史页并可恢复，归档 API 也保留兼容，但前端不再创建新的归档状态。

回收站显示包含已回收文件在内的实际占用空间。可逐项恢复，也可使用“清空回收站”永久清理全部条目；批量清理前必须按界面语言输入 `清空回收站` 或 `EMPTY TRASH`。服务端逐会话隔离清理并复验路径及重解析点，单项失败不会阻断其他条目。手动清空不受保留期限制，默认自动清理策略仍为：

- Viewer scene：15 分钟，最多 64 个；
- 成功运行已验证后的 `work`：24 小时；
- 失败、取消或中断运行：7 天；
- diagnostics：30 天；
- trash：按 SQLite `trashed_at` 保留 7 天；
- 成功结果：不自动删除，只随所属会话进入 trash。

恢复会话时，对话消息、公开的高层任务规划和 Agent 执行动态会按原顺序还原；这些 `agent_update` 展示事件不参与后续 LLM 上下文构建。

存储维护命令不会进入 `var/assets/`；`prune` 默认为 dry-run：

```powershell
engine-agent-storage inspect
engine-agent-storage reconcile
engine-agent-storage prune
engine-agent-storage prune --apply
```

`inspect` 报告数据库表记录、保留类别空间、缺失文件和未登记目录；`reconcile` 只修复可验证的 manifest 状态和带可信完成标记的发布中断，不会启动或终止商业求解器。

## 10. 测试与验证

### 10.1 日常本地套件

在 `turbo-agent` 环境中执行：

```powershell
conda activate turbo-agent
python -m pytest -q --ignore=tests/external
```

该命令与日常 CI 主测试范围一致，不会主动调用商业求解器。测试数量会随实现变化，以退出码和失败摘要为准。

针对性测试示例：

```powershell
# 配置与组合根
python -m pytest -q tests/unit/test_settings.py tests/unit/test_bootstrap.py

# 工具注册与专家调用
python -m pytest -q tests/unit/test_tool_registry.py tests/integration/test_agent_registry_execution.py

# Web 与路由合同
python -m pytest -q tests/contract/test_web_api_matrix.py tests/integration/test_web_packaging.py

# 架构边界
python -m pytest -q tests/contract/test_architecture_boundaries.py tests/contract/test_package_dependency_graph.py
```

### 10.2 外部模型与工程验收

只有已部署可信模型时才运行：

```powershell
python -m pytest -q tests/external/test_model_goldens.py
```

外部测试因缺少资产而 `skipped` 不代表验收通过。真实商业工程链要求批准 case、golden、许可证据、完整命令 spec、超时与输出证据；格式和安全要求见 [tests/external/README.md](tests/external/README.md)。

`validate_external.py run` 会真实启动所选外部链，不能当作普通 smoke 命令。未明确审查求解成本、许可占用和输出目录时，只使用 `inspect`。

### 10.3 构建与审计 wheel

```powershell
python -m pip wheel --no-deps --wheel-dir var/releases .
python scripts/audit_wheel.py "var/releases/*.whl"
```

CI 文件 [.github/workflows/quality.yml](.github/workflows/quality.yml) 在 Windows Python 3.11 上执行 Python/JavaScript 语法检查、非 external 测试、只读外部前置条件盘点、wheel 构建与审计，并在干净 Python 3.11 环境验证已安装的三个 CLI、Web 和 Viewer。

### 10.4 文档修改规则

任何代码修改或重构都必须在 [docs/DevLog.md](docs/DevLog.md) 顶部记录；项目文档和开发日志优先使用中文。提交信息遵循 Conventional Commits，例如 `feat:`、`fix:`、`docs:`、`chore:`。

## 11. HTTP API 入门

主页面本身也调用这些接口：

| 方法与路径 | 用途 | 主要实现 |
|---|---|---|
| `GET /` | 主界面 | `web/blueprints/artifacts.py` |
| `GET /api/status` | LLM 工作流状态 | `web/blueprints/progress.py` |
| `POST /api/config` | 测试并应用运行时 LLM 配置 | `web/blueprints/config.py` |
| `POST /api/chat` | 执行一次对话/工程任务 | `web/blueprints/chat.py` |
| `GET /api/progress/<session_id>` | SSE 进度流 | `web/blueprints/progress.py` |
| `GET /api/sessions` | SQLite 会话列表及状态/续接信息 | `web/blueprints/sessions.py` |
| `POST /api/sessions/<id>/restore` | 恢复会话、waiting checkpoint 与产物索引 | `web/blueprints/sessions.py` |
| `POST /api/sessions/<id>/archive` | 归档会话 | `web/blueprints/sessions.py` |
| `DELETE /api/sessions/<id>?confirm=<id>` | 会话和所属产物移入 trash | `web/blueprints/sessions.py` |
| `POST /api/sessions/<id>/untrash` | 保留期内恢复会话和产物 | `web/blueprints/sessions.py` |
| `DELETE /api/sessions/trashed` | 使用稳定确认令牌批量永久清空回收站 | `web/blueprints/sessions.py` |
| `GET /api/artifacts/<artifact_id>` | 校验后下载文件或返回目录型 Viewer 入口 | `web/blueprints/artifacts.py` |
| `POST /api/simulation/stop` | 异步受理当前仿真的停止请求 | `web/blueprints/simulation.py` |

PowerShell 调用示例：

```powershell
$body = @{
    message = "请解释压气机喘振和堵塞的区别"
    session_id = "readme-demo"
    language = "zh"
} | ConvertTo-Json

Invoke-RestMethod `
    -Uri http://127.0.0.1:5002/api/chat `
    -Method Post `
    -ContentType "application/json" `
    -Body $body
```

`session_id` 必须匹配 `^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$`，`language` 只能为 `zh` 或 `en`。`POST /api/chat/stream` 是兼容入口；实时进度和 token 通过独立 SSE 地址 `/api/progress/<session_id>` 推送。

`POST /api/simulation/stop` 命中活动停止句柄时返回 HTTP `202`、`status="accepted"` 和正数 `matched_stop_handles`；未命中时返回 HTTP `409`、`status="idle"` 和 `matched_stop_handles=0`。`202` 只表示停止请求已受理，不表示 CFX 已经退出。主界面会每 2 秒查询 `/api/sessions/<session_id>/simulation-runs`，仅在对应运行进入 `cancelled`、`failed`、`completed` 或 `interrupted` 后移除运行项；75 秒仍无终态时会提示停止尚未确认并允许重试。

完整路由、JSON 和 SSE 合同以这些文件为准：

- `tests/golden/web_http.json`
- `tests/golden/web_api_matrix.json`
- `tests/golden/web_sse_events.json`
- `tests/contract/test_web_api_matrix.py`

## 12. 工程软件与按需特性线

特性计算只通过独立的 `characteristic_line_tool` 按需执行，不提供独立命令行入口，也不会自动附加到每次设计或 CFD 任务。`mode=line` 表示一根特性线，未显式指定转速时使用设计转速 `[1.0]`；`mode=map` 表示多转速特性图，必须先得到明确的 `speed_fractions`。用户只说“计算整个特性图”，且本轮与会话中都没有有效转速集合时，系统会进入 `waiting_for_user`，不会创建工程 run 或启动商业求解器。

特性计算的结构化参数如下：

| 参数 | 默认值与规则 |
|---|---|
| `mode` | `line`；可选 `line` 或 `map` |
| `speed_fractions` | 单线默认为 `[1.0]`；每项必须是有限正数，去重后保留用户顺序；`map` 不静默补固定转速集合 |
| `design_speed_rpm` | 默认 `22080` rev/min；工具层兼容既有名称 `design_angular_velocity` |
| `initial_back_pressure` | 最终回退值 `6000 Pa`；工具层兼容既有名称 `initial_pressure` |
| `pressure_step` | 默认 `1000 Pa`，必须为正数 |
| `min_choke_pressure` | 默认 `-10000 Pa` |
| `max_stall_pressure` | 默认 `20000 Pa`，并要求 `min < initial < max` |
| `max_iterations` | 每个搜索方向默认最多 `50` 次，必须为正整数 |
| `binary_search_tolerance` | 失速二分精度默认 `100 Pa`，必须为正数 |
| `generate_plots` | 默认 `true` |

参数优先级固定为“本轮明确参数 → 会话 characteristic 配置 → 已发布 CFD 工况参数 → 默认值”。初始背压优先使用所复用 CFD 设计点的出口压力；无法恢复时才使用会话 CFD 配置，最后回退到 `6000 Pa`。空转速列表、非有限或非正转速、反向背压边界以及非正步长/迭代次数都会显式失败，不会静默改成设计转速。

求解启动前会冻结参数快照并生成 `execution_plan`，其中记录计划转速、逐线初始背压、搜索边界、最大工况预算和并行策略。多根转速线按用户顺序串行执行，并将上一根线合适的 `.res` 递推为下一根初场；单根线从名义初始背压开始，必要时向低背压恢复首个收敛种子，再让堵塞端与失速端最多并行搜索两个工况。每个下一背压点都由前一点的收敛和性能结果决定，不预先铺设“转速 × 背压”网格；输入指纹一致的性能文件和 `.res` 可以恢复复用。某根线失败只标记该线，后续仍有合法初场时继续。

复用边界是同一会话、设计任务、方案和版本中成功发布且清单校验有效的 CFD `.def/.res`。特性计算只执行新增工况的 CFX Solve/Post，不重复几何、网格或普通 CFD 可视化；它与普通 CFD 共用 `CfxRunner`、请求绑定的运行时设置、命令日志、取消机制和 RunManager 身份，并使用当前 `Settings.cfx_solve_partitions`。

设计点 CFD 与后续特性工况还共用同一个 CFX Dashboard，聚合键为会话、设计任务、方案和版本。特性点在真正启动 CFX 前按搜索过程动态登记，所以页面会同时显示失速端与堵塞端正在运行的工况，但不会预先枚举背压网格。Dashboard 在最后一个相关求解释放后默认保留 30 分钟；期间启动特性计算会复用原入口，超时后则从可信已发布 `.out` 恢复设计点历史。页面只增量读取新增字节，通过固定颜色复选框筛选任意 Equation，展示 RMS/Max/Rate、当前工况墙钟求解时长和同一最终完整迭代的收敛判据。原始日志尾仅保留在内部有界诊断缓冲中，不进入 Dashboard 或公开 snapshot。

CFX 停止入口只保留在主工作区。系统先调用 `cfx5stop`（命令最多等待 30 秒），并从用户请求开始最多等待 60 秒让求解器原生退出；Windows 上逾期后使用 `taskkill.exe` 强制终止启动器及其完整子进程树。结果会明确区分原生停止、强制停止和无法确认停止，强制停止可能使未完成的 `.res` 不可用。

每个实际求解工况生成 `convergence.csv`、RMS/Max 双图 `convergence.png` 与 `convergence.json`。默认仅观察，不改变求解器正常退出的成功语义；开启 `ENGINE_AGENT_CFX_CONVERGENCE_GATE` 后，`not_converged` 或 `unknown` 会阻止 CFD 自动进入后续工程步骤，并把对应特性工况作为未收敛点处理，同时保留 `.res`、日志与诊断制品。

每根成功转速线输出 CSV/TXT，并在 `generate_plots=true` 时输出 PNG；至少两根转速线成功后才生成合并 CSV/PNG。设为 `false` 时仍保留数值结果及 CSV/TXT，不调用绘图；绘图失败只写入 `plot_warnings`，不会丢弃已经完成的 CFX 结果。结果清单同时记录计划预算、实际点数、缓存命中、失败点、逐线停止原因和来源 CFD run 身份。只有部分转速线成功时会明确标记为部分成功并报告成功/失败线数，不会描述为整张特性图完整成功；取消后保留已完成点和可恢复的中断状态。

全部公开文件均保存在 RunManager 管理的 runtime 中并注册为 Artifact，Web 只展示 `/api/artifacts/...` URL；前端每个方案选择一张代表图，多转速优先合并图。`characteristic_progress` SSE 会依次展示计划转速数、当前转速、实际工况进度，以及最终完整、部分、取消和失败线数，并对未知或为零的总数/预算安全降级，不产生无效百分比。

工程链遵循三个原则：

1. 商业软件路径、输入或许可不完整时显式失败，不伪造“模拟成功”；
2. 外部进程必须有受控工作目录、超时、输出校验和停止路径；
3. 真实验收必须保存当前运行证据，普通 pytest 和 wheel smoke 不能替代受控工程机验收。

## 13. 常见问题

### 安装时报 Python 版本不兼容

项目只支持 Python 3.11，不支持系统 Python 3.10/3.12/3.13。先执行 `conda activate turbo-agent`，再确认 `python --version` 与 `python -m pip --version` 指向同一环境。

### `engine-agent-web` 无法识别

```powershell
conda activate turbo-agent
python -m pip show engine-agent
python -m pip install -e ".[dev,visualization]"
```

### 页面提示“请先配置 API 设置”

检查 `.env` 是否位于项目根目录、三个 `OPENAI_*` 值是否完整、自定义主机是否在 allowlist，以及修改后是否重启。页面的“保存并测试连接”会实际发起一次简短 LLM 调用。

### 设计或评估提示模型不存在

确认 `ENGINE_AGENT_MODEL_DIR` 中有上文列出的 5 个精确文件名，运行 `validate_external.py inspect` 核对文件信息与哈希，并通过显式模型 golden 验证数据版本。不要把权重复制到 `src/`。

### Viewer 拒绝读取目录

这是预期安全边界。Viewer 只接收 SQLite 中状态可用、类型为目录且校验通过的 Artifact ID；先用 `engine-agent-storage inspect` 检查记录和缺失文件，再确认使用的是 `a_<16hex>`，不要改回绝对路径或目录选择器。

### 普通测试为什么没有发现求解器问题

日常套件故意排除 `tests/external/`，不会启动 NUMECA、CFX 或结构程序。先运行 `validate_external.py inspect`，再按 [tests/external/README.md](tests/external/README.md) 进行受控验收。

### 旧教程中的 `Tools/`、`requirements.txt` 和根级数据目录在哪里

这些旧入口已在 0.2 删除：

- Python 包：`src/engine_agent/`
- 依赖：`pyproject.toml`
- 运行数据：`var/runtime/`
- 机器资产：`var/assets/`

不要重新创建导入 shim，也不要向根级 `sessions/`、`outputs/` 或 `geometry_generate/` 写入数据。当前导入与路径合同以 `src/engine_agent/` 和 `tests/contract/` 为准。

### 中文控制台日志乱码

```powershell
$env:PYTHONUTF8 = "1"
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new()
```

README、配置模板和导出的会话 JSON 均应保存为 UTF-8；生产持久化以 SQLite 为准。

## 14. 安全与部署边界

- 默认保持回环地址 `127.0.0.1`；改成 `0.0.0.0` 不会自动增加认证或授权。
- 不提交 `.env`、模型、EXE、商业 seed、会话、运行结果或许可证据。
- 不加载来源未知的 PyTorch 权重，不把代理模型结果描述为真实 CFD/FEA 结论。
- API 主机、CORS origin、Viewer/监控读取根目录都应使用最小 allowlist。
- `var/` 可能包含研究数据、对话和工程结果，备份、分享或清理前必须审查。
- 仓库当前没有 `LICENSE` 文件，不能据此推定源码或资产具有再分发许可。
- 主页面的 Three.js、Markdown 等前端能力依赖固定 CDN 资源；隔离网络中基础 API 可能可用，但 3D/Markdown 会降级。

## 15. 维护文档

| 文档 | 内容 |
|---|---|
| [docs/DevLog.md](docs/DevLog.md) | 置顶排列的开发变更日志 |
| [tests/external/README.md](tests/external/README.md) | 真实模型和商业工程链的验收格式 |

只想使用项目时，读到“快速开始”和“本机资产与运行数据”即可；准备开发时，先沿“推荐源码阅读路线”跟踪一条完整请求，再从最接近需求的领域服务和测试开始。
