# 缺陷记录

## 2026-09-08：整机摘要——代理回退误借 CFD 身份

- 用户场景：整机 CFD 没有可用性能，汇总回退到已保存代理结果。原代码仍统一从 CFD 阶段复制 source_kind/solver_executed/eligible_for_acceptance，聊天标题也固定写 CFD。
- 修复：按所选性能的同一结果投影来源，保存 accepted 和独立 demo_performance；历史无来源显示未知，真实 CFD accepted=False 明示未通过验收。
- 通过真实 HTTP/LangGraph、正式工具 schema、checkpoint 和 fake handler 验证两个分支：CFD 0.7 与演示 0.88 并存且验收失败；CFD 性能缺失时采用代理 0.88，来源为 surrogate 且不可用于 CFD 验收。中英文历史来源展示回归通过。

## 2026-09-08：最终验收保留的历史问题

- 本机目录：`Backup` 导致根目录发布布局断言失败；保留用户目录，独立 wheel 审计通过。
- 压气机：CFX 收敛阈值旧断言、现有 pymoo ISRES Windows dtype 冲突，本次未改数值算法或依赖版本。
- Viewer：现有 pyvista extract_surface 默认算法 FutureWarning 被当作异常，本次未修改渲染算法。
- 旧架构验收文档已删除，4 项历史失败的定位保留在此；执行结果见 [DevLog.md](DevLog.md)。这些记录未标记修复或跳过。

| 问题 | 测试 node ID |
|---|---|
| 本机 Backup 目录 | `tests/contract/test_release_boundaries.py::test_checkout_root_contains_no_cache_legacy_or_machine_local_assets` |
| CFX 收敛阈值断言 | `tests/unit/test_cfx_adapters.py::test_main_solve_assesses_convergence_even_when_dashboard_is_disabled` |
| pymoo ISRES dtype | `tests/unit/test_pymoo_optimization.py::test_each_pymoo_algorithm_runs_vectorized_and_keeps_initial_seed[isres]` |
| PyVista 默认算法警告 | `tests/unit/test_viewer_layers.py::test_structural_facade_preserves_parsing_stats_defaults_and_rendering` |

## 2026-09-08：压气机规划与生产执行——入口缺口和测试替身漂移

- 真实快速模式输入“设计压气机1个方案，流量0.88、压比4.68、效率0.75”落入知识问答，零工具调用。纯快速规划补齐明确设计动词后，真实图只调用一次 blade_design_tool，方案与阶段结果写入 terminal checkpoint。
- 四个优化历史失败来自 fake Memory 缺少注册接口；补齐真实注册能力后，原 PSO、七任务计划、写入失败继续和写入后登记失败停止的断言通过。自管版本替身不声明制品恢复扫描能力，避免虚构无限版本。
- 旧参数扫描结果断言遗漏 component_id/workspace_update；测试改用真实模块和工作区断言，保留表格、回调顺序和队列跳过行为。
- 统一用例恢复参数原未穿透跨部件/整机外层接口，已贯通；正式图测试证明阶段身份错误先失败，已完成阶段不重放。

## 2026-09-08：应用执行——签名、滚动状态、checkpoint 与嵌套隔离

- 原 ExecutePlan 只兼容三参 fake，真实执行器两参；新入口统一三参，resolver 结果进入真实 ToolRegistry handler，自定义阶段身份不被硬编码覆盖。
- 原下一阶段 context.completed 不更新、工作区只算不返回；现每阶段更新，真实 HTTP/SQLite 验证第二个 before_tool 看到第一阶段结果，终态保存第二阶段工作区。
- 新 adapter 使用绑定 state 的正式入口；before checkpoint 失败不启动工具，after checkpoint 失败不掩盖原工具异常。
- 原 frozen 模型的嵌套 dict/list 可从外部污染；现递归隔离、显式 JSON thaw，并拒绝 runtime 对象。WAITING 恢复不执行下游，不同参数的 typed 旧 plan 不复用。
- 核心/工具/组件、真实入口和路由等分组验证通过，结果见 DevLog Phase 19；生产迁移留 Phase 21 按路径接入。

## 2026-09-08：长任务与进度——Fluent 无界等待、SSE 顺序和断线恢复

- Fluent 静默及 stdout 结束但进程不退出，现可按主求解/probe 独立 deadline 或取消终止；进程启动/登记与停止协调，阶段间停止不会启动 probe，诊断保留。相关组合 262 passed，生命周期补测 9 passed。
- Event 强制的双发布交错复现 backlog 与 live queue 顺序相反；统一临界区后有序，慢队列显式 resync，终态可恢复。
- 浏览器短暂断线原本永久关闭 SSE；现退避续传并去重，超过 backlog 则只读恢复；HTTP 响应断线不自动重提 chat。真实 JavaScript 替身测试证明整个恢复过程只有一次 POST。
- 相关 Web/SSE 合同复查 119 passed，最后动态字段归属校正后对应 2 项通过。未启动真实求解器或网络/LLM 调用。

## 2026-09-08：工程结果——演示值覆盖 CFD 与参考图来源误标

- 正式涡轮工具入口注入失败 CFD 结果，演示开启后原实现覆盖性能并重新计算 accepted；压气机同样覆盖主性能字段。修复后演示独立展示，真实失败保持失败，产物 JSON 与会话结果一致。
- WP100 参考图原本隐藏地图名称、报告为特性计算结果。现在公开 reference_map、地图名称/既有 SHA、速度定义、solver_executed=False、eligible_for_acceptance=False，并标注图标题、消息及报告。
- 参考数据整理仍可用于明确标注来源的 0D 匹配，不代表当前几何通过 CFD 验收；历史来源缺失为 unknown。
- 相关组合初测 207 passed / 1 项误导性旧断言失败；修正后来源、发布 JSON、恢复和整机入口补测 13 passed。全部使用临时数据/fake pipeline，无真实 CFD 或模型调用。

## 2026-09-08：Web 与会话——拒绝恢复仍替换内存及导入期恢复

- 用户场景：聊天正在执行时恢复同一会话。原代码返回 busy 前已把 SessionRegistry 替换为旧快照；Event 控制的真实 HTTP 并发测试已复现。
- 修复：恢复全流程先取得同一执行锁；默认容器/模块导入不恢复，显式启动必须持有运行目录的进程级 owner。
- 输入场景：language 为数组/对象，保存/删除会话接收非对象 JSON；原实现产生 500 或错误地写入默认会话，现统一 400。
- Viewer 场景：启动器抛出包含内部路径/URL/占位密钥的异常；公开结果使用 viewer_launch_failed 和固定可重试消息，不传播原异常。
- 验证：相关合同共 172 passed（20.25s），包含 Windows 跨进程 owner 互斥及子进程退出释放。所有持久化数据位于临时目录。
