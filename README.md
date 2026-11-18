# EngineAgent 航空发动机设计与仿真平台

EngineAgent 把自然语言给出的工况和设计目标转为可追溯的工程任务。你可以从飞行工况生成发动机总体候选方案，选定其中一个，把它的流量、温压和转速交给压气机、燃烧室或涡轮继续设计，也可以直接从已有的部件方案开始评估、优化或仿真。

> 飞行高度 10000 m，马赫数 0.8，使用 RP3 燃料，目标推力 413.11 N，压气机进口实际流量 0.88 kg/s。生成 3 个总体候选，列出各自的推力、流量偏差和耗油率。
>
> 沿用总体方案 1 的部件目标，生成两个离心压气机候选并比较代理预测的效率。这一步只做设计和评估。

## 哪些智能体参与设计

前台的**总师**负责与用户对话。需要计算时，前台提交后台任务，后台总师通过 LangGraph 把任务委派给总体专家或部件负责人。部件负责人组织本领域专家，专家调用工程工具并回报结果。计算期间，主对话可以继续使用。

| 角色 | 工程职责 | 可委派的本领域专家 |
|---|---|---|
| 总师 `chief` | 总体性能设计、总体与部件的工况交接、整机结果汇总，并协调三个部件负责人 | 设计、仿真、可视化 |
| 压气机负责人 `compressor` | 离心压气机 22 维叶片设计、性能预测与优化，组织几何、CFD 和结构计算 | 设计、几何、评估、优化、仿真、可视化 |
| 燃烧室负责人 `combustion` | 从 10 套已有几何中选型，导出 STEP，组织固定设计点的 Fluent 仿真与后处理 | 设计、几何、仿真、可视化 |
| 涡轮负责人 `turbine` | 涡轮 66 维参数设计与优化，组织两排叶片的几何、气动和热－离心结构计算 | 设计、几何、评估、优化、仿真、可视化 |

六类专业在四个领域中共有 **19 个配有工程工具的专家组合**。例如，`compressor.geometry` 可以生成或导入叶片几何，`compressor.visualization` 可以用已有几何绘图。总体设计工具内含设计点评估和排序。燃烧室按候选数量和随机种子从库中抽取几何，记录给定的效率、压损和温升目标；当前没有燃烧室代理评估或优化器。

## 专家可以调用哪些工具

生产 Agent 启动时通过 MCP 发现 **38 个工程工具**，按组件和专业分配给对应专家。总师的委派、向用户追问、提交后台任务由 LangGraph 处理。MCP 的上下文、进度、授权和产物查询另有管理接口。[工程工具归属](src/engine_agent/tooling/engineering_catalog.py) · [智能体目录](src/engine_agent/orchestration/agent_catalog.py)

### 发动机总体 · 4 个

| 专家 | MCP 工具 | 用途 |
|---|---|---|
| 设计 | `overall_design_tool` | 用 FM-CFG 生成总体候选并计算设计点，按推力和压气机进口流量的相对误差之和排序，同分时比较耗油率（SFC）。选中候选可向部件提供目标与边界条件。 |
| 仿真 | `overall_weak_coupling_tool` | 使用总体候选和部件特性进行零维非设计点匹配计算。 |
| 可视化 | `overall_visualization_tool`、`overall_pipeline_summary_tool` | 前者将三个部件已有的几何场景装配为整机预览，后者汇总设计与验证结果，发布 Markdown 报告和 JSON 数据。 |

### 离心压气机 · 15 个

| 专家 | MCP 工具 | 用途 |
|---|---|---|
| 设计 | `blade_design_tool` | 以流量、总压比、等熵效率为目标生成候选。每个方案含叶根和叶顶各 11 个参数。 |
| 几何 | `compressor_geometry_tool`、`geometry_preprocessing_tool`、`compressor_geometry_import_tool` | 分别从 22 维参数生成几何、从设计 CSV 批量生成几何，或导入已有 geomTurbo。 |
| 评估 | `blade_performance_evaluation_tool` | 通过 ViT 代理模型批量预测流量、总压比和等熵效率。 |
| 优化 | `blade_optimization_tool` | 从指定方案出发，用 GA、PSO 等算法优化并保存新版本。 |
| 仿真 | `compressor_preflight_tool`、`cfd_simulation_tool`、`structural_simulation_tool`、`characteristic_line_tool` | 只读检查运行条件，或执行 CFD、结构和特性线任务。 |
| 仿真 | `cfd_status_check_tool`、`structural_status_check_tool`、`cfd_solve_stop_tool` | 查询气动或结构运行状态，按运行编号停止指定 CFD 求解。 |
| 可视化 | `blade_visualization_tool`、`compressor_b2b_tool` | 从已有几何绘制截面、子午面和三维场景，从已有 CFD 结果提取叶间流场（B2B）云图。 |

### 燃烧室 · 7 个

| 专家 | MCP 工具 | 用途 |
|---|---|---|
| 设计 | `combustion_design_tool` | 从几何库选出候选，记录目标和几何编号。 |
| 几何 | `combustion_geometry_tool` | 按库内编号导出已有 STEP 几何。 |
| 仿真 | `combustion_preflight_tool`、`combustion_simulation_tool`、`combustion_status_check_tool`、`combustion_solve_stop_tool` | 检查 Fluent 程序、Case/Data 与 Journal，执行固定设计点仿真、查询或停止运行。求解使用已有扇区网格。 |
| 可视化 | `combustion_visualization_tool` | 将选定的库内几何展示为完整环形燃烧室。 |

### 涡轮 · 12 个

| 专家 | MCP 工具 | 用途 |
|---|---|---|
| 设计 | `turbine_design_tool` | 按流量、膨胀比和效率目标生成并排序 66 维候选。 |
| 几何 | `turbine_geometry_tool` | 生成两排叶片、轮毂与机匣几何，保存几何质量检查结果。 |
| 评估 | `turbine_performance_evaluation_tool` | 对给定参数预测流量、膨胀比和等熵效率。 |
| 优化 | `turbine_optimization_tool` | 用 PSO、GA、DE 等算法优化现有方案。 |
| 仿真 | `turbine_simulation_tool`、`turbine_characteristic_line_tool`、`turbine_structural_simulation_tool` | 运行设计点 CFD、特性线或热－离心结构计算。CFD 可复用质量检查通过的几何，结构计算可引用已有运行。 |
| 仿真 | `turbine_status_check_tool`、`turbine_structural_status_check_tool`、`turbine_solve_stop_tool` | 查询气动或结构运行状态，停止指定的气动求解。 |
| 可视化 | `turbine_visualization_tool`、`turbine_b2b_tool` | 展示已有叶片几何，或用已有 CFD 结果生成 B2B 云图。 |

## 启动与配置

在 Windows 的仓库根目录使用 Python 3.11。已有 `turbo-agent` 环境时从激活命令开始；新机器先运行 `conda create -n turbo-agent python=3.11 pip`。

```powershell
conda activate turbo-agent
python -m pip install -e ".[visualization]"
if (!(Test-Path .env)) { Copy-Item .env.example .env }
```

1. 在项目根目录的 `.env` 中填写 `OPENAI_API_KEY`、`OPENAI_BASE_URL` 和 `OPENAI_MODEL_NAME`。生产工作流使用 `ChatDeepSeek`，模型端点需支持相应的工具调用和思考协议。[配置示例](.env.example)
2. 另行准备本机模型权重、几何库、可执行程序和模板，分别放在 `var/assets/` 的 `performance/`、`compressor/`、`combustion/` 和 `turbine/` 下。网格与商业求解链使用 NUMECA/AutoGrid 17.1、ANSYS CFX/CFD-Post 和 Fluent 2021 R2，按需要配置相应的程序路径与许可证。
3. 运行 `engine-agent-web`，它会连接已有工程服务，必要时自动启动。默认 Web 端口为 5002，可用 `--port` 修改。[打开 EngineAgent](http://127.0.0.1:5002)

网页“系统配置”可调整候选数量、生成批量、采样步数、求解核数和迭代次数。工程服务在受理调用时保存实际参数。普通模式下，启动求解前会请求确认；只读预检可以先检查程序和输入文件，许可证与数值收敛性需在实际运行中验证。

## 到哪里查看结果

选择已有方案或运行后，可以继续评估、优化、查看场图或打开 Viewer。Web 负责对话与任务编排；工程 MCP 服务负责计算和结果文件。在默认的数据根目录 `var/runtime/` 中：

| 位置 | 保存的内容 |
|---|---|
| `agent/state.sqlite3`、`agent/graph.sqlite3` | 会话、后台编排任务和 LangGraph 恢复位置 |
| `engineering/state.sqlite3` | 工具调用、有效输入、执行状态、结构化结果、Run 记录与产物索引 |
| `engineering/designs/` | 可跨运行引用的版本化设计文件 |
| `engineering/runs/<run_id>/` | 本次计算的输入（`input/`）、中间文件（`work/`）、已发布结果（`result/`）及日志（`logs/`） |
| `control/` | 本机 MCP 访问凭据和工程服务日志 |

**怎样读数值。** 常规设计摘要用约 5 位有效数字并标明单位，例如推力约 **413.11 N**、流量 **0.8628 kg/s**、效率 **87.43%**。很小的偏差或残差适合科学计数法，例如 `1.23e-8`。物理精度取决于输入数据、模型误差及验证结果。两个候选在表中显示相同数值时，可以查阅原始差值，再结合设计容差判断差异是否有意义。方案继承、优化排序和验收使用原始数值；复算可直接引用方案版本或使用导出的机器可读数据。

## 独立使用工程 MCP 服务

外部客户端可以在 Web 关闭时使用工程服务。默认端点为 `http://127.0.0.1:8765/mcp`，使用 Streamable HTTP。端点可通过 `ENGINE_AGENT_MCP_URL` 更换本机回环端口。

```powershell
engine-agent-mcp start
engine-agent-mcp status
engine-agent-mcp stop
```

将示例中的 `<tools>` 替换为本机 `var/runtime/control/credentials.json` 中的 `tools` 值，并存入客户端的私有配置。`host` 凭据供宿主管理使用。

```json
{
  "mcpServers": {
    "engine-agent": {
      "type": "http",
      "url": "http://127.0.0.1:8765/mcp",
      "headers": {"Authorization": "Bearer <tools>"}
    }
  }
}
```

先调用 `context_create` 获取工程上下文，再向领域工具传入 `context_id`、稳定的 `request_id`、工程参数 `arguments` 及所需的方案引用 `input_refs`。长任务返回 `call_id`，可用 `call_get` 读取状态和结果，用 `call_events` 获取新增进度，用 `artifact_list` 列出产物。关闭 Web 后，工程服务继续处理已受理的调用。外部客户端如需答复求解确认，应在协议协商时声明 elicitation 能力。

## 开发与验证

在 `turbo-agent` 环境中安装开发依赖并运行非外部回归。前端行为测试使用 Node.js，工程计算测试使用临时运行目录和受控输入。

```powershell
python -m pip install -e ".[visualization,dev]"
python -m pytest -q --ignore=tests/external
```

[项目架构与工具输入输出](docs/ARCHITECTURE.md) · [开发与验收记录](docs/DevLog.md) · [已记录的问题](docs/BugLog.md)
