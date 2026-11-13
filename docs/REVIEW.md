# 最新工作树功能流程复核（第二轮，2026-11-13）

## 修复验收状态

**R2-01～R2-09 已全部修复并通过对应定向验收。** 下文保留修复前的复现场景，代码行号为审查时位置。分组测试明细见 DevLog.md；未进行商业求解器或真实浏览器视觉验收。

## 结论

以 `ebb0e61` 加当前全部未提交修改为基线，沿真实用户入口审查，而非仅检查提交差异。确认 **9 类问题：6 项 P1、3 项 P2**。其中包含上一轮新增代码的跨层缺陷，上一轮定向测试通过不能替代本轮场景验证。

审查使用 turbo-agent、真实 Native/Flask/SQLite 组件、临时已发布产物、替身模型和外部执行边界、Node 行为探针。未调用真实 LLM、未读取真实 .env/var 资产、未启动商业求解器；审查阶段未修改业务代码，后续修复已完成。本轮不重复运行无关全仓测试。复现结果同步记录于 BugLog.md。

## P1：影响启动、设计对象和实际工程计算

### [FIXED] R2-01：后台任务导致冷启动恢复和过期清理失败
- 场景：工程任务排队或执行时退出程序，再次启动；或保留超过7天的失败后台任务后执行存储清理。
- 根因：正式后台提交产生 `task_<hex>` 记录，存储维护却遍历全部 runs 并用只接受 `r_<16hex>` 的工程Run校验器处理。
- 位置：`web/services/background_tasks.py:89`、`composition/startup.py:36-46`、`platform/maintenance.py:213-215,1100,1472`。
- 复现：调用真实 BackgroundTaskService.submit 入库（仅替换入队执行），再调用 StartupCoordinator.recover，得到 `ValueError: run_id must match ^r_[0-9a-f]{16}$: 'task_...'`；任务已变 interrupted，再次启动仍遇到它。将任务置为过期failed后，`prune(apply=False)` 同样失败。
- 建议：文件系统发布恢复与清理只处理具备工程目录合同的运行；agent_task 单独恢复业务状态和图线程。测试必须通过实际submit生成任务，不能用RunManager造一个r_开头的agent_task替代。

### [FIXED] R2-02：结构转速或材料改变后，仍复用旧应力结果
- 场景：同一几何版本已有结构结果，用户要求改为72000rpm、密度9000再计算，未额外指定force_recalculate。
- 根因：结构计划仅按has_plt_files判断复用，转速、密度、弹性模量与泊松比不参与比较。
- 位置：`engineering/compressor/structural/stage.py:119-124,259-276`。
- 复现：运行真实run_full_structural_analysis，仅替换已有结果探测与外部执行边界；新参数下计划仍只有 `["structural_visualization"]`，不执行structural_solve。
- 建议：以发布结果记录的实际载荷和材料配置判断复用；条件变化则重新求解，不覆盖旧发布结果。

### [FIXED] R2-03：选择涡轮方案2，几何工具却使用方案1
- 场景：已有多个已发布候选，用户选择方案2，委派带scheme_index=2，工具按来源继承约定省略方案参数。
- 根因：TurbineGeometryInput.scheme_index默认1被StructuredTool补入；来源绑定优先读取payload，掩盖引用中的方案选择。
- 位置：`engineering/turbine/adapters/inbound/tool_specs.py:61-62`、`engineering/turbine/application/source_inputs.py:59-73`。
- 复现：真实Native图、正式registry、临时双候选产物及替身几何边界；实际几何参数匹配第一名，不匹配所选第二名。使用第二名candidate_id=7时，又因隐式rank=1与ID共同过滤而报无唯一候选。
- 建议：来源可继承的方案序号保持省略语义；只允许用户明确提供的序号覆盖引用，并验证ID与序号的一致性。

### [FIXED] R2-04：候选摘要删除决策信息，无法按用户指标选择非默认方案
- 场景：“生成两个总体方案，比较SFC，并用油耗更低的方案继续设计。”
- 根因：compact_data无条件删除candidates/ranked_candidates；当前没有独立的候选表读取工具。来源解析需先知道候选ID，不能弥补模型从未看到该ID及指标的问题。
- 位置：`orchestration/adapters/langgraph/native_context.py:12-36`。
- 复现：真实Native图中工具返回candidate11(rank1,SFC=.14)和candidate29(rank2,SFC=.12)。chief下一次实际模型输入只有默认候选11，候选29及其指标消失；持久结果仍含两个候选。不是上下文超窗才发生。
- 建议：摘要保留每个候选的ID、排名、关键性能、目标及input_refs，删除大参数向量与网格；大表使用受控读取接口，不能删掉所有可选对象后要求模型按引用选择。

### [FIXED] R2-05：湍流模型设置对压气机设计点CFD不生效
- 场景：把cfx_turbulence_model改为k epsilon后重新求解，甚至明确force_recalculate=True。
- 根因：设计点网格与求解调用render_centrifugal_ccl时未传湍流设置，renderer也没有该参数，保持种子模板值；特性线却实际应用该设置。
- 位置：`engineering/compressor/cfd/step_mesh.py:135-143`、`engineering/compressor/cfd/step_solve.py:275-287`、`engineering/compressor/cfd/centrifugal.py:88`。
- 复现：临时已发布CFD、正式受管工具、请求级Settings及dry-run，工具返回SUCCESS；请求k epsilon，实际生成CCL仍为 `Turbulence Model = SST`。
- 建议：设计点和特性线使用相同配置应用边界，将实际湍流模型写入结果配置并纳入复用判断。

### [FIXED] R2-06：未配置LLM时回复等待任务，会使任务变失败且失去正常恢复入口
- 场景：重启后API尚未重新配置，但已有waiting任务；用户直接在后台面板发送答复。
- 根因：reply先把任务改queued，再捕获workflow=None入队；执行失败后状态变failed，后续reply只接受waiting。
- 位置：`web/services/background_tasks.py:118-130,166-170,245`。
- 复现：Flask回复接口返回HTTP200；异步执行后任务变failed，错误为NoneType没有run_turn。之后配置API再答复，因不再waiting而被拒绝，原图仍可能有恢复位置。
- 建议：状态变更、答复历史追加及入队之前原子检查workflow可用性；未配置保持原任务状态和中断位置。

## P2：交互与状态一致性

### [FIXED] R2-07：A后台计算时，切换到空闲历史会话B被409阻断
- 场景：A提交后台工程后，用户打开无活动任务的历史会话B。
- 根因：restore获取全局execution_lock失败时，只在目标会话自身有活动后台任务才继续。
- 位置：`web/blueprints/sessions.py:706-716`。
- 复现：工作线程持有execution_lock、数据库保存B，Flask POST B/restore返回409；前端此时允许切换会话。
- 建议：普通恢复读取用目标会话的快照/会话级协调，不依赖另一个会话的工程执行锁。

### [FIXED] R2-08：终态产物查询失败后不再重试，focus刷新也无法恢复
- 场景：任务列表返回completed，但紧随的simulation-runs请求临时503。
- 根因：卡片revision先被提交，needsRefresh已false；失败只写日志，不安排重试。下次focus时任务未变，changed仍false，又跳过产物查询。
- 位置：`web/static/js/app/background_tasks.js:149,183,192-209,217`；真实fetch函数在`visualization.js:2021`对非2xx抛错。
- Node行为复现：第一次失败后 `runQueries=1,timers=0`；再次focus刷新仍为 `runQueries=1,timers=0`。
- 建议：独立保留“产物刷新未完成”状态，有界重试；成功后才确认产物刷新完成，正常终态仍停止周期轮询。

### [FIXED] R2-09：熔断失败被投影为成功，历史成功又会污染本轮partial判定
- 场景一：前台模型连续三次纯文本，结构化追问耗尽。
- 位置：`orchestration/adapters/langgraph/native_graph.py:363`、`web/services/background_tasks.py:380,389-410`。
- 复现：正文说明模型未能报告结果，但HTTP为type=response、error=null、workflow_status=completed，数据库turn为succeeded，SSE为all_complete。converse丢弃了TurnResult的status/issues。
- 场景二：同一原生thread前一轮工具成功，后一轮没有执行工具便熔断；返回partial而本轮tool_results为空。
- 位置：`orchestration/adapters/langgraph/native_graph.py:139-140`，fallback扫描全部历史事实，没有按request_id过滤。
- 建议：前台保留并贯通结构化状态；partial判定只统计本次请求内的成功事实。

## 优先顺序与验证边界

建议先处理R2-01启动阻断、R2-02/03错误工程结果，再修R2-04/05/06决策、配置与恢复，最后处理交互与状态投影。上述均为当前源码可达问题；固定燃烧室工况、训练范围截断和已明确保留的工程策略没有重新认定为bug。已按此顺序完成修复与定向验收。

---

# EngineAgent Code Review 复核与修复范围

- 原审查基线：`ebb0e61`，EngineAgent 0.3.0。
- 复核日期：2026-11-13。核查当前源码、锁定依赖的实际行为及隔离测试。
- 用户确认：保留固定工况、训练范围截断和现有工程策略；先修程序缺陷并明确标注工况差异。
- 本文替换原报告中过度推断和不适用的描述；批准范围内的程序修复已完成，分组测试结果见 DevLog.md，复现及修复记录见 BugLog.md。
- 未读取真实 .env 或运行资产，未启动商业求解器。外部工程行为通过替身验证。

## 核实的问题

| 原编号 | 核实结论与修复边界 |
| --- | --- |
| P0-01 | 前台和嵌套专家实际使用 recursion_limit=9999，结构化报告追问缺少上限。限制两次追问，所有 Agent 显式使用 128 步上限。图步数不能直接换算为固定模型调用次数。 |
| P0-02 | 原生入口缺少模型输入预算；仅裁剪模型投影，保持权威工具事实、引用和恢复状态完整。“必然崩溃”“平方级增长”未获证明。 |
| P1-01 | 当前 StructuredTool 会补入设计 Schema 默认值，屏蔽 Settings；两个并发字段没有生产消费者。设计配置仅适用于压气机，不要求涡轮或总体继承；旧 Settings 引用不等于全部热更新失效。 |
| P1-02 | 原始22D向量会覆写优化后参数。显式来源或新产出存在时禁止注入原始向量。 |
| P1-03 | 初始引用覆盖显式委派引用，需调整优先级。自定义类型注册用于明确序列化合同，当前默认反序列化并非必然失败。 |
| P1-04 | 配置切换与排队任务存在连接关闭竞态；退出回调未注销。SQLite 默认已有5000ms忙等待，前台 converse 本身不调用 checkpointer。 |
| P1-05 | registry冷加载持有全局锁，手动保存缺少memory锁。当前没有 /api/sessions/load 生产调用链，不能认定 load 换锁已导致生产丢写。 |
| P1-06 | 终态历史任务仍触发周期列表查询及产物校验；单会话查询遍历全库。保留 synchronous=FULL 和读取/激活时的完整性验证。 |
| P1-07 | 三端需要受信Host及写请求来源检查，保留明确配置的监听地址。 |
| P1-08 | 通用进程超时/取消仅终止父进程，输出回收可能阻塞。复用进程树清理并限制回收等待；父进程已退出不能证明子树已清理。 |
| P1-09 | 结构转速继承断层需修复。总体流量目标未按各站位分别取值属于已记录工程策略限制；固定燃烧室工况、训练域截断、独立默认热值不在本轮改变。 |
| P1-10 | 效率被当作双侧等式目标，较高效率反被惩罚。改为单侧下限约束，并保留提高效率的目标方向。 |
| P1-11 | 默认可视化路径可能复用旧工况；指定solve并非必然跳过。默认背压转Pa后因取整不同无法命中源结果，但整数Pa可以命中。100–250kPa是可覆盖的默认值。 |
| P1-12 | 燃烧室忽略外部资产目录且拒绝仓库外数据目录。效率上限120%需收紧；not_evaluated是未评估状态，不应虚构收敛结论。 |
| P1-13 | 首次ViT缓存未命中会清掉生成模型，后续命中不会重复清空；涡轮存在重复加载。修复缓存范围及请求内复用、隔离随机状态；本轮保留受信权重格式。 |
| P1-14 | 旧架构为技术债；“64%完全不可达”未独立复现，不据此批量删代码、测试或依赖。 |
| P2-01 | 构造阶段不应恢复运行；取消令牌硬索引和终态竞态需修复。正常StartupCoordinator已有running恢复。 |
| P2-02 | 有任意历史后台任务即忽略checkpoint过宽；这不是删除checkpoint。统一有效中断和resumable口径。 |
| P2-03 | 写维护命令需要RuntimeOwner；发布失败应记录失败/可恢复中断并处理半发布锁。reconcile本身就是写操作，不存在其 --apply 开关。 |
| P2-04 | escapeHtml未转义属性引号；HTML/SVG产物需下载或隔离，避免同源脚本执行。 |
| P2-05 | 沙箱iframe无法直接读取canvas；改用校验source的postMessage。历史label、共享runtime及解析复用需修复。 |
| P2-06 | 名称函数覆盖和未配置仍显示已就绪成立。当前主界面使用/api/conversation，后台任务按钮不单独构成回归；窄屏负比例未复现。 |
| P2-07 | CFX路径裸拼接、语义错误检测和Fluent工作目录需修复。特性线已经使用-batch，原报告该描述不成立。 |
| P2-08 | 当前没有所述rel_err零马赫数除零或builtins.print替换函数，实际为stdout重定向。LLM向量单位猜测和非有限值缺陷成立；更新重复.env键本身不是bug。 |
| P2-09 | 旧阶段执行器映射问题未证实影响原生入口，不在本轮扩展旧架构。 |
| P2-10 | 补原生包装层、默认复用和外部目录场景。现有CFD测试需要把Settings注入请求metadata，不能仅改runtime后删除失败断言。 |

## 验收方法

使用 turbo-agent Python 3.11；隔离SQLite、临时目录、替身模型/工程适配器及Python测试子进程。按修改路径运行有针对性的现有测试和回归，失败后查根因，避免重复无效检查。未执行商业求解器验收，未创建commit或push。
