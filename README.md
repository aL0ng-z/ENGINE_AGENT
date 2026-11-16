# EngineAgent 航空发动机目标驱动生成式设计平台

EngineAgent 是一个由 LangGraph 编排的航空发动机多部件设计与仿真平台。当前 `WYT-Engine` 分支在同一套 Web/API、会话、工具注册、任务状态、产物管理和仿真监控框架内集成了：

- 发动机总体性能；
- 离心压气机；
- 涡轮；
- 燃烧室。

网页只有一套前端。总师统一接收请求，并委派压气机、燃烧室、涡轮角色或自己的总体专家；四个角色共用六类专家定义与官方 Agent 执行机制。工作区选择提供上下文，仿真监控和结果仍按工程组件筛选。当前生产入口采用原生 Agent 图，开发阶段和验收记录见 [实施计划](docs/PLAN.md)。

## 功能概览

### 发动机总体

总体模块使用五条件局部 FM-CFG 原型执行目标工况方案生成、设计点计算、非设计点计算和结果排序。五项条件输入为飞行高度、马赫数、燃料牌号、目标推力和压气机进口实际流量；燃烧室出口总温由模型随方案生成。默认原型目标为：

| 指标 | 数值 |
|---|---:|
| 高度 | 10000 m |
| 马赫数 | 0.8 |
| 燃料牌号 | RP3（内部映射为 43080 kJ/kg） |
| 推力 | 413.10980797848873 N |
| 压气机进口实际流量 | 0.88 kg/s |

方案首先按照“推力相对误差＋压气机进口实际流量相对误差”由低到高排序；主指标相同时，再以 SFC 作为次级指标。

整机剖面图位于 `src/engine_agent/web/static/images/performance/engine_cutaway.png`。

### 离心压气机

压气机提供 15 个正式工具入口，生产链使用离心压气机：

- 唯一设计契约为 `centrifugal-22d-v1`，叶根和叶顶各 11 个参数；
- 设计、版本、优化和工程任务统一使用 `params_22d`；
- 原生性能指标为流量 `MassOut`、总压比 `PressRatio`、等熵效率 `IsEff2`；
- FM-CFG 负责目标驱动生成，ViT 负责性能预测；
- 几何包含主叶片、分流叶片、径向扩压器、轴向扩压器、轮毂和机匣；
- 完整参数可独立生成几何，明确指定的 geomTurbo 可受管理导入；二维叶型、子午面及三维展示只读取已有几何；
- 已有 CFD 的 B2B 云图使用独立后处理工具，缺少结果时不补启动求解；
- 全周叶片数为 11、11、23、65，交互场景使用基础网格和旋转实例；
- CFD 覆盖叶轮、径向扩压器和轴向扩压器三个计算域；
- 结构链为 `Blade_DTrans.exe → Blade_mesh.exe → Solve_3D20.exe`。

源设计没有蜗壳，因此可视化不会虚构蜗壳几何。

### 涡轮

涡轮模块提供完整 66 维目标驱动设计链：

- 生成式设计、代理模型评估和 PSO/GA/DE 等优化；
- 两排叶片、轮毂和机匣的全周参数化几何；
- 几何生成与展示分离，仿真可复用具有质量清单的明确已有几何，B2B 工具只消费已有 CFD 结果；
- NUMECA AutoGrid 17.1 网格；
- CFX 21.2 设计点求解和 CFD-Post 后处理；
- 热—离心结构计算，转速在写入结构边界前转换为 rad/s；
- 特性线能力保留，但本次真实验收不运行特性线。

默认验收目标为流量 `0.8628 kg/s`、膨胀比 `2.073`、等熵效率 `0.8743`。

### 燃烧室

燃烧室当前使用 10 项已有几何库选型，记录效率、总压损失、温升和空气流量目标。当前选型由候选数量和 seed 控制，目标不参与随机选型；没有参数化生成算法、独立代理评估或优化器。

燃烧室提供：

- 库内方案选择和已有 STEP 几何导出；
- 完整环形燃烧室几何预览；
- Fluent 21.2 固定设计点仿真与后处理；
- 仿真停止和状态查询。

燃烧室不包含结构强度模块。

压气机 CFD/结构与燃烧室 Fluent 提供只读环境预检：检查程序、模板、方案引用及有效边界，不创建工程 Run 或启动外部程序。结果区分静态缺项与未验证项；即使静态条件齐备，许可证和实际运行仍未验证。查询已有任务状态不能替代环境预检。

## 统一运行约束

- Python：3.11.13；
- CFX、CFD-Post、Fluent：ANSYS 2021 R2（21.2）；
- NUMECA/AutoGrid：17.1；
- CFD 并行核数：30；
- 单设计点最多迭代：100 轮；
- 特性线不在当前真实验收范围内；
- 运行时不得读取迁移源目录，也不得导入 `compressor_sim` 或其他源项目包。

大型模型和商业程序配套资产保存在 `var/assets/`，由 Git 忽略：

```text
var/assets/
├── compressor/   # FM、ViT、离心几何、CFX、结构资产
├── turbine/      # 66 维模型、几何、网格、CFX、结构资产
├── combustion/   # 10 套几何、固定 Fluent 设计点和后处理模板
└── performance/  # 总体性能模型与数据
```

## 配置

本机配置写在项目根目录 `.env` 中；`.env` 不提交 Git。关键项示例见 `.env.example`：

当前原生四角色工作流使用 DeepSeek 协议适配器，允许通过 `OPENAI_BASE_URL` 指定兼容端点，不限定官方域名。`OPENAI_*` 是沿用的配置字段名；实际接入使用 OpenAI-compatible Chat Completions，思考开关、`reasoning_content` 回传和工具选择仍按 DeepSeek 协议处理，尚不能据此宣称支持所有供应商的原生 API。需填写目标服务对应的密钥和模型名；如自行配置了 `ENGINE_AGENT_ALLOWED_API_HOSTS`，该白名单仍生效，留空表示不按主机名限制。

```dotenv
OPENAI_BASE_URL=https://api.deepseek.com/v1
OPENAI_MODEL_NAME=deepseek-v4-pro

ENGINE_AGENT_ASSET_DIR=./var/assets
ENGINE_AGENT_CFX_PRE_EXE=C:/Program Files/ANSYS Inc/v212/CFX/bin/cfx5pre.exe
ENGINE_AGENT_CFX_SOLVE_EXE=C:/Program Files/ANSYS Inc/v212/CFX/bin/cfx5solve.exe
ENGINE_AGENT_CFX_POST_EXE=C:/Program Files/ANSYS Inc/v212/CFX/bin/cfx5post.exe
ENGINE_AGENT_FLUENT_EXE=C:/Program Files/ANSYS Inc/v212/fluent/ntbin/win64/fluent.exe
ENGINE_AGENT_NUMECA_EXE=D:/NUMECA_SOFTWARE/fine171/bin64/iggx86_64.exe
ENGINE_AGENT_CFX_SOLVE_PARTITIONS=30
ENGINE_AGENT_CFX_MIN_ITERATIONS=100
ENGINE_AGENT_CFX_MAX_ITERATIONS=100
```

网页右上角“系统配置”默认折叠。总体、压气机、涡轮的生成配置统一为“默认方案数、生成批量、采样步数”，缺省值分别为 **1、50、100**；配置界面不再显示随机种子、总体排序保留数量或“压气机 CFD 模型”。三类生成式设计在未指定种子时每次自动随机，用户在任务中明确指定种子时仍可复现。CFX 通用核数/迭代次数以及 Fluent 核数/迭代次数/求解超时仍可编辑；压气机湍流模型保留底层环境配置。点击“保存并生效”后写入项目 `.env`，用于后续任务；有工程任务运行或排队时需稍后保存。原生 Agent 仅在用户明确指定本部件参数时覆盖当前默认值，不能从总体候选数量、旧运行设置中自动沿用。设计目标与入口总压、总温、出口静压、转速等边界条件仍随具体方案和任务管理。现有 LLM 连接配置及高级只读状态保持不变；外部进程环境变量仍遵循启动时优先于 `.env` 的既有规则。

三栏首次按 3:2:1 分配，拖动分隔线后会记住本浏览器的比例。窗口放大或全屏时保持比例，窄窗先保护最小宽度，放大后恢复；手机宽度使用纵向布局。可在“系统配置”底部恢复 3:2:1。

## 开发者架构导览

系统以模块化单体组织：`composition` 装配应用依赖，`application` 管理对话和计划执行，`orchestration` 组织智能体、规划与展示，`engineering` 实现总体、压气机、燃烧室和涡轮的工程能力，`tooling`/`platform` 连接工具、配置、进程和存储。

- 应用装配入口：`composition/container.py`；Flask 工厂：`web/factory.py`。
- 生产工作流：`orchestration/adapters/langgraph/native_graph.py`；角色、专家与 38 个工具的许可映射：`orchestration/agent_catalog.py`。
- 模型使用官方 `ChatDeepSeek`；`planning_mode=fast/deep` 分别关闭/开启原生思考，均由 LLM 决策。图恢复由独立的 `state/agent_graph.sqlite3` 与官方 `SqliteSaver` 管理。
- 会话、SQLite 和多轮上下文的实际实现：`agents/session/`。
- 系统图、模块职责、执行流程、四角色与六类专家、完整工具清单及能力限制统一见 [项目架构](docs/ARCHITECTURE.md)。旧规则规划与计划执行模块保留为兼容库，不再决定 Web 新请求的生产路由。

## 启动网页

新机器首次使用时，先安装 Miniconda，并在 PowerShell 中创建 Python 3.11 环境、安装项目：

```powershell
conda create -n turbo-agent python=3.11 pip
conda activate turbo-agent
cd <仓库根目录>
python -m pip install -e ".[visualization]"
```

这是源码开发安装，会安装声明的依赖并注册 `engine-agent-web` 命令，不需要手工制作 wheel。需要运行测试时，安装 `python -m pip install -e ".[visualization,dev]"`。Python 源码修改后重启服务即可；依赖或命令入口配置变更后重新执行安装命令。

首次配置时，将 `.env.example` 复制为 `.env`，填写 API 配置，并按新机器实际位置调整资产和工程软件路径；已有 `.env` 时保留原文件。`var/assets/` 不随 Git 克隆，需要另行准备模型、几何库、程序和模板；完整 CFD/结构功能还需要相应工程软件、运行库及许可证。新会话的 `var/runtime/` 由程序自动创建。

日常启动只需：

```powershell
conda activate turbo-agent
cd <仓库根目录>
engine-agent-web
```

默认访问 `http://127.0.0.1:5002`；监听地址和端口可在 `.env` 配置，也可用命令行覆盖：

```powershell
engine-agent-web --host 127.0.0.1 --port 5002
```

终端中按 `Ctrl+C` 开始关闭：停止接受新请求，取消排队任务，并通过已有停止机制结束运行任务；后台与在途请求收尾后才释放运行目录锁并退出。尚未返回的模型请求可能需要继续等待；等待用户回答的任务会保留，重启后可继续。缺少 API 配置时仍可打开网页，但需配置后才能对话；启动网页不会自动执行模型设计或商业求解。同一运行目录只能有一个主服务，监听端口需要可用。以上说明依据当前安装配置，尚未完成全新机器的完整安装及工程链验收。

## 开发验证

完整前端行为验证还需要安装 Node.js，并确保 `node` 在 `PATH` 中（可用 `node --version` 检查）。未安装时，相关用例会明确跳过；这种结果不代表前端行为已通过验证。

非外部测试在收集前隔离默认 Settings、SQLite 和运行目录，并拒绝访问真实 `.env`、`var`、网络或商业程序。依赖本机资产的测试通过 `external_assets` 单独排除；商业求解器验收另行遵守授权边界。使用 `turbo-agent` 环境及 `pyproject.toml` 锁定的 LangChain/LangGraph 1.x、DeepSeek 与 SQLite 集成依赖：

```powershell
$env:PYTHONPATH = "$PWD\src"
conda run -n turbo-agent python -m pytest -q --ignore=tests/external
conda run -n turbo-agent python -m pytest -q tests/integration/test_native_geometry_tools.py
conda run -n turbo-agent python -m pytest -q tests/contract/test_architecture_boundaries.py
```

变更和真实验收记录见 `docs/DevLog.md`。

实施与验证结果见 [开发日志](docs/DevLog.md)，遗留缺陷见 [BugLog](docs/BugLog.md)。CLI 显式取得运行目录 owner 后恢复，退出时关闭；WSGI 兼容入口惰性初始化，同一运行目录只能有一个恢复 owner。
