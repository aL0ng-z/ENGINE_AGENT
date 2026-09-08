# EngineAgent 架构与后续验收

## 当前基线（2026-09-08）

起始 HEAD：`86e3609b6efc960d603d61d3260d13bb65723819`。Phase 0–13 为历史实施记录，不能据此认定统一执行机制已经用于生产。

Phase 21 后，生产图和专家实现位于 `orchestration/adapters/langgraph/`。旧 `agents.workflow`、`agents.component_expert`、专家叶模块仅转发到同一个模块对象；生产图不从这些兼容入口回读实现。

```mermaid
flowchart TD
    Web[HTTP controller / presenter] --> Turn[HandleChatTurn]
    Turn --> Scope[容器 request scope / WebWorkflowRunner]
    Scope --> Graph[LangGraph 总师入口与专家节点]
    Graph --> Component[单部件计划 adapter]
    Graph --> Compressor[六专家节点 / 任务实例前缀]
    Graph --> Cross[跨部件 ExecutionPlan]
    Graph --> Whole[整机 ExecutionPlan / 延迟输入程序]
    Component --> Cases[ExecuteComponentPlan / ExecuteCrossComponentPlan / ExecuteWholeEnginePlan]
    Cross --> Cases
    Whole --> Cases
    Cases --> Execute[ExecutePlan]
    Compressor --> Execute
    Execute --> Resolver[resolver / 每阶段 context 与 workspace 投影]
    Resolver --> Executor[ComponentExecutor 三参入口]
    Executor --> Request[RequestToolExecution / 绑定请求 state]
    Request --> Registry[ToolRegistry / 正式 Pydantic schema]
    Registry --> Engineering[工程 application / domain / outbound adapter]
    Request --> SQLite[planned / before_tool / after_tool checkpoint]
    Graph --> Events[统一回调通道 / ProgressBroker / SSE]
```

单部件正式工具调用由 composition 装配三个真实 StageExecutor 与 Catalog；原始工具步骤使用 RegistryComponentExecutor。跨部件与整机没有第二个执行循环。整机 adapter 以 generator 逐阶段声明依赖于刚完成结果的 payload，领域用例持有唯一执行循环；原来的条件、顺序和公开状态判断继续使用兼容策略。

压气机任务队列编译为 ExecutionPlan，六专家的节点名、条件改写及 waiting 交互保留；节点只执行当前任务前缀，携带已完成 StageOutcome，校验阶段身份并防止重放。真实工具状态记录在请求及阶段结果中；业务公开 phase 仍保留原策略。纯任务归一化、快速规划、参数与条件规则集中到 `orchestration/planning/compressor_rules.py`。

工具后异常向上抛出，不回退到旧分派重跑。无请求 scope 的显式旧节点调用仅由 compatibility 适配；真实 HTTP 测试禁止使用该入口。最终工作区由 PlanExecutionResult 返回，每阶段即投影，供下一 resolver 和 checkpoint 读取。

## 依赖与所有权

- core 仅依赖标准库；application 经端口调用外部机制。
- composition 装配 registry、catalog、应用用例和请求作用域；启动恢复只允许运行 owner 执行。
- LangGraph adapter 映射兼容状态及节点恢复；规划规则、展示与工程算法分别归 planning、presentation、engineering。
- ToolRegistry 是唯一正式工具注册入口；RequestToolExecution 独占 planned/before_tool/after_tool 生命周期。
- 工程 subprocess 与文件 I/O 属于 outbound adapter；component.py 仅装配。
- 历史导入 facade 保留转发，不能成为第二份业务实现。

## 评审去重与验收映射

| 新评审 | 原评审 | 实施阶段 | 核心验收 |
|---|---|---|---|
| F01/F02/F09/F15 | H3、L12 | 15 | busy 无副作用、无导入恢复、单 owner、输入/公开异常边界 |
| F03/F04 | 结果来源补查 | 16 | 参考/演示不改变真实验收 |
| F06/F07/F08 | M9 | 17 | 进程有界、SSE 有序续传、不重复工具 |
| F05 | 环境风险 | 18 | 以 turbo-agent 已有包为准；版本风险未消除 |
| F10–F13 | H1、M1–M4、相关 L 项 | 19 | 真实执行入口、context/workspace、checkpoint、不可变模型 |
| F14 | H2、M6/M7、G1/G2/G8 | 20–21 | 当前入口行为对照与逐路径接线 |
| 组件边界补查 | M5/M8/M10/M11、其余 L 项 | 20 | 应用结果、工程 I/O、依赖与公开 facade |

反证：M7 对总体执行器固定 seed=42 的描述不成立；当前总体 resolver 使用 `20260829 + generation_sequence`，首轮 seed 为 20260830。原报告保留；生成数量、batch/sampling 默认值与 sequence 已经正式入口核对。

## 生产迁移与验证位置

| 路径 | 正式接线与主要对照 |
|---|---|
| 总体设计 | `test_unified_plan_production.py`：真实 HTTP、真实图、正式 schema、fake handler；数量、seed、活动候选、run ID 与 terminal checkpoint |
| 燃烧室、涡轮 | 同文件验证设计→评估/展示的 schema、顺序和工作区；`test_agent_routing.py` 保留仿真/status/stop/postprocess、边界确认、候选数和调用次数的原合同 |
| 压气机专家 | 同文件验证真实图、正式工具、阶段身份和完成结果不重放；`test_plan_workflow_regression.py` 验证七任务实例、两种仿真及工具顺序；`test_optimization_partial_workflow.py` 验证写入前后失败的区别 |
| 跨部件 | 真实图的燃烧室设计/展示→涡轮设计/评估；应用测试检查后一阶段读取本轮前一工作区，失败停止 |
| 整机 | 真实图的 14 个正式工具步骤、全请求 checkpoint、四工作区及 run ID；原路由合同继续锁定目标桥接、条件优化、特性线/弱耦合及汇总 |
| SSE/恢复 | 36 处出口按原字段内容迁移；`test_progress_recovery.py` 和真实 JS 的 Node 测试验证序号、游标、快照恢复、断线不重提聊天 |

## 启动和关闭

容器默认不恢复运行。CLI 显式创建带恢复的容器，并在 `finally` 关闭；WSGI 保留惰性兼容 app。需要恢复的 owner 在访问数据库前取得运行目录的 OS 文件锁，进程退出释放；PID 文件不是所有权依据。恢复会话使用与聊天同一 lease，busy 拒绝发生在载入和替换 memory 之前。

## 测试与环境

运行环境固定为 turbo-agent / Python 3.11.15，不安装或升级 package。非外部 pytest 在收集前隔离默认容器，真实 .env/var 访问、网络连接及商业程序启动被阻断；新应用测试使用 isolated_container（临时 Settings、真实 SQLite 和 registry）。Python/Node/Git 本地合同进程与进程树清理可运行。

原记录 14 failed / 1793 passed 为历史记录；以下使用本轮隔离后的实测基线。本轮涉及的失败必须解决，其余按用户选择逐项保留。

## Phase 14 实测失败基线

校正：Phase 17B 发现下表 6 项 Node 调用曾被测试隔离的 POSIX 引号解析器拦截。改为仅解析 Windows 可执行文件首项后，将原始 HEAD 的 JavaScript 复制到临时目录，重放这 6 个既有测试函数均通过。因此这 6 项不计为产品失败；有效合并基线为 **1791 passed、14 failed、3 项外部资产排除**。原始执行输出保留，后续按节点与原因对照。

首次完整执行为 50 failed / 1758 passed（87.05s）。修正隔离代码对 Windows 子进程 executable=None 的处理、给涡轮配置测试注入临时 env_file 后，仅复查原失败集合：20 failed / 27 passed / 3 deselected（24.09s）。两次覆盖合并为 1785 passed、20 failed、3 项明确排除，不是第二次完整执行的输出。

| 测试 node ID | 实测原因/后续归属 |
|---|---|
| `tests/contract/test_release_boundaries.py::test_checkout_root_contains_no_cache_legacy_or_machine_local_assets` | 本机额外目录/文件与发布布局合同不符 |
| `tests/contract/test_web_api_matrix.py::test_public_web_route_scenario_golden[session_restore_busy]` | busy 恢复先返回 404；Phase 15 已修复 |
| `tests/contract/test_web_sse_event_goldens.py::test_golden_common_optional_fields_match_progress_adapter_source` | SSE 可选字段合同过期；Phase 17 |
| `tests/contract/test_web_sse_event_goldens.py::test_engineering_producer_payloads_are_statically_locked_to_event_goldens` | 工程 producer 的字段 golden 过期；Phase 17 |
| `tests/integration/test_optimization_partial_workflow.py::test_version_commit_failure_recovery_obeys_write_boundary[write-failure-continues]` | 优化 fake 缺少当前 Memory 合同；Phase 21 |
| `tests/integration/test_optimization_partial_workflow.py::test_version_commit_failure_recovery_obeys_write_boundary[post-write-record-failure-stops]` | 同上，写入后失败分支；Phase 21 |
| `tests/integration/test_plan_workflow_regression.py::test_unconditional_pso_reaches_optimization_tool_once_above_design_baseline` | 优化链测试替身未到正式工具入口；Phase 21 |
| `tests/integration/test_plan_workflow_regression.py::test_full_seven_instance_plan_dispatches_both_simulations_independently` | 七任务计划的优化测试替身失败；Phase 21 |
| `tests/test_parameter_sweep.py::test_direct_sweep_preserves_english_table_callbacks_and_contiguous_skip` | 参数扫描结果与旧快照不同；涉及该链时解决 |
| `tests/unit/test_cfd_delivery_workflow.py::test_frontend_cfd_delivery_contract_uses_turns_and_real_terminal_states` | 前端 CFD 完成判断的源码断言过期；Phase 17 |
| `tests/unit/test_cfx_adapters.py::test_main_solve_assesses_convergence_even_when_dashboard_is_disabled` | 收敛阈值与旧断言不一致；独立数值合同问题 |
| `tests/unit/test_frontend_plan_behaviors.py::test_characteristic_completion_advances_session_display_clock_once_per_event` | 隔离误判，原 HEAD 重放通过，不计产品失败 |
| `tests/unit/test_frontend_plan_behaviors.py::test_turbine_targets_render_the_same_cfd_progress_route_as_compressor` | 同上 |
| `tests/unit/test_frontend_plan_behaviors.py::test_agent_updates_are_grouped_per_turn_inside_chat_and_restore_safely` | 同上 |
| `tests/unit/test_frontend_plan_behaviors.py::test_stale_sse_events_cannot_update_the_next_session` | 同上 |
| `tests/unit/test_frontend_plan_behaviors.py::test_cfd_performance_charts_reuse_attached_nodes_and_reset_only_on_structure_change` | 同上 |
| `tests/unit/test_pymoo_optimization.py::test_each_pymoo_algorithm_runs_vectorized_and_keeps_initial_seed[isres]` | 现有 pymoo Windows Cython long/long long dtype 不兼容；环境固定，不升级包 |
| `tests/unit/test_simulation_stop_frontend_assets.py::test_stop_request_uses_persistent_run_without_force_and_shows_runtime_window` | 隔离误判，原 HEAD 重放通过，不计产品失败 |
| `tests/unit/test_simulation_stop_frontend_assets.py::test_refresh_restores_stopping_and_terminal_outcome_fields` | 抽取函数缺少 artifactUrlFromPayload 依赖；Phase 17 |
| `tests/unit/test_viewer_layers.py::test_structural_facade_preserves_parsing_stats_defaults_and_rendering` | 现有 pyvista extract_surface 的默认算法 FutureWarning 被当作异常 |

以下三项标记 external_assets，因直接读取真实 WP100 几何与模板排除；其余 fake 工程合同正常执行：

- `tests/unit/test_cfx_adapters.py::test_main_mesh_pre_builds_private_three_domain_case_in_dry_run`
- `tests/unit/test_cfx_adapters.py::test_main_mesh_pre_clamps_minimum_to_per_run_iteration_override`
- `tests/unit/test_cfx_adapters.py::test_mesh_pre_stops_on_numeca_zero_exit_intersection`

## 已安装依赖与打包（Phase 18）

Python 3.11.15；Pillow 12.3.0、setuptools 82.0.1 已与 pyproject 对齐；langchain-core 0.3.75、torch 2.5.1+cu124 保持用户指定的现有版本。pip check 通过。F05 的公告版本风险按环境固定约束保留，不以现有功能测试通过替代安全修补声明。

打包使用当前环境、无网络和无 build isolation。现有 build/ 含历史旧模块，直接构建会误带入 wheel；采用系统临时目录中的当前源副本构建并运行 scripts/audit_wheel.py。Phase 18 构建含 518 个条目；Phase 22 最终 wheel 含 **558 个条目**，审计通过。没有安装 wheel，也没有删除用户构建目录。

最终产物：`%TEMP%/engine-agent-final-wheel-21kapxt1/wheel/engine_agent-0.3.0-py3-none-any.whl`。构建命令为 `python -m pip wheel --no-deps --no-build-isolation --no-index --wheel-dir <临时目录> <临时源副本>`；该副本仅包含当前 `src/`、`pyproject.toml`、`README.md`。

## Phase 22 最终验收与未解决事项

一次完整非外部执行：`python -X utf8 -u -B -m pytest -q --ignore=tests/external -o faulthandler_timeout=45 --tb=short` → **1862 passed / 11 failed / 3 deselected / 1 warning（108.42s）**。输出位于 `%TEMP%/engine-agent-phase22-full-pytest.txt`。其中 7 项为本轮路径、SSE 帧、前端恢复文案和 canonical JSON 断言未同步，已保留语义并修正，定向复测通过。

收口时追加真实整机来源回归：CFD 性能缺失后回退代理结果，不能沿用 CFD 的来源/验收资格；真实 CFD 未通过时保留原值及 accepted=False，demo_performance 独立保存；历史来源未知时不显示 CFD 标签。相关组合首轮 201 passed / 4 failed（新导入遗漏），修复后 7 项整机相关测试通过。最后一次受影响组合（真实入口、路由、SSE、observer、规划、七任务、优化故障与扫描）为 **257 passed / 1 warning（18.83s）**，无新增失败；未再重复完整测试集。

以下 4 个历史失败的 node ID 与原因均未改变，按本轮 Gate 约定保留，不标记为通过、不通过跳过断言掩盖：

| 组件 | node ID | 保留原因与后续动作 |
|---|---|---|
| 本机目录 | `tests/contract/test_release_boundaries.py::test_checkout_root_contains_no_cache_legacy_or_machine_local_assets` | 根目录额外 `Backup` 不在发布目录白名单；这是用户目录，不删除或修改。后续由用户整理本机目录，wheel 已独立验证。 |
| 压气机收敛 | `tests/unit/test_cfx_adapters.py::test_main_solve_assesses_convergence_even_when_dashboard_is_disabled` | 当前数值阈值判定 converged，旧断言要求 not_converged；本次未改收敛算法，后续核定物理验收合同。 |
| 优化数值库 | `tests/unit/test_pymoo_optimization.py::test_each_pymoo_algorithm_runs_vectorized_and_keeps_initial_seed[isres]` | 已安装 pymoo 的 Windows Cython stochastic_ranking 存在 long/long long dtype 冲突；保留环境，不升级包或改数值算法。 |
| Viewer 渲染 | `tests/unit/test_viewer_layers.py::test_structural_facade_preserves_parsing_stats_defaults_and_rendering` | 已安装 pyvista 的 extract_surface 默认算法 FutureWarning 被当作异常；本次只修 Viewer 启动边界，后续显式核定渲染算法。 |

外部验证未执行：真实 LLM、模型权重、NUMECA/AutoGrid、CFX、Fluent、结构求解器、真实工程 Viewer 链。三项 external_assets 的 node ID 见上文。现有 trustcall 导入旧 LangGraph Send 路径产生弃用警告；未修改第三方 package。

F05 版本风险仍保留：`langchain-core 0.3.75` 与 `torch 2.5.1+cu124`，对应原评审引用的 [LangChain 公告](https://github.com/langchain-ai/langchain/security/advisories/GHSA-c67j-w6g6-q2cm) 与 [PyTorch 公告](https://github.com/pytorch/pytorch/security/advisories/GHSA-63cw-57p8-fm3p)。现有环境功能通过不等于安全风险消除；没有放宽反序列化策略。

本轮代码验证和文档收口完成，外部工程验收及上述历史问题待执行；不宣称全量测试零失败。公开状态策略、并行会话、多用户认证、缓存优化仍按用户划定范围留作独立任务。

## 新增部件或工具

1. 在工程组件定义输入 schema、应用 handler 和所需 outbound 端口；component 仅绑定这些依赖并注册 ToolSpec。
2. 用正式 ToolRegistry 声明 capability，composition 从 registry 形成 Catalog，并绑定同一三参执行协议。
3. 规划层产生 StageSpec/resolver，LangGraph adapter 绑定请求 state；不得另建 checkpoint 生命周期或工具失败后的重跑分支。
4. 使用临时 Settings/SQLite 和 fake 工程 handler，经真实入口验证输入、调用次数、阶段工作区、事件、恢复；需要真实工程资产时单列外部验收。

RunManager 负责运行身份与终态，RuntimeArtifactStore 发布产物并提供公开 artifact ID；RequestToolExecution 收集本轮 run ID、写工具 checkpoint，HandleChatTurn 写 accepted/waiting/terminal。展示层只使用公开产物引用和有来源的结果。
