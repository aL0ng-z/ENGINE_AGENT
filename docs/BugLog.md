## 2026-11-16：多部件设计——模型自行填入数量覆盖配置默认值

- **压气机 / 涡轮 / 燃烧室（已修复，21:05按用户要求重启生效）**：最新会话 `session_a3bb22e877884beda9e0c93f8015f9a3` 的17:39请求“很好，根据总体设计结果，完成压气机、涡轮、燃烧室的设计吧”未指定部件数量；原生checkpoint显示三个设计专家分别传入 `top_k=5`、`candidate_count=5`、`candidate_count=5`。当前服务配置压气机1个、涡轮10个，燃烧室工具默认1个。
- **原因**：后台扩写任务带有上一轮“总体共5个候选”的事实；工程工具只区分参数是否显式传入，不能区分用户要求与模型补参。模型补参因此绕过了配置默认值。
- **修复**：原生模型覆盖运行参数需携带用户原文来源；缺少来源或引用仅存在于扩写任务/工具事实时移除覆盖，由工具读取当前配置。总体方案只继承设计指标及工况，旧运行控制默认值不自动传入；直接工具调用仍支持显式覆盖。
- **场景验证**：受控模型复现原话及三个5，覆盖省略参数、模型补参、引用扩写任务、分别指定3/四/2个、部分覆盖批量/采样/种子0、CFX/Fluent继承工况但使用当前控制默认值、追问后指定数量。真实LLM未重跑，原会话结果保留。
- **结果**：新增11项场景回归通过；配置及原生图/后台恢复定向检查通过，最终显式覆盖与包依赖/架构补验21 passed。首轮新增断言与一项既有显式覆盖测试的用户输入已修正，详见DevLog；未进行全仓或商业求解器验收。

## 2026-11-16：测试基础设施——修复既有替身和过时断言

- **工程测试（已修复）**：结构发布替身补可选转速，性能投影复用完整Settings；保留真实发布/失败恢复/结果落位和原始CFD数据不被演示值覆盖的检查。涡轮按配置继承与显式覆盖、效率单侧下限和最大化验证；批处理保留绑定上下文传播，CFD失败保留诊断且禁止下游执行。
- **编排测试（已修复）**：非法追问分类显式进入deep模式；模型异常/取消/切任务测试增加模型调用断言，避免在fast模式下未触达目标路径却通过。
- **Web测试（已修复）**：恢复接口验证运行中及冷启动的只读性、持久checkpoint和轮次不变；前端真实JS验证切工作区保留SSE/消息、切会话清理、视图失效重建；路由验证配置入口归属及GET/PATCH，工具/SSE快照按已确认说明与timestamp合同同步。
- **数值测试（按用户要求移除）**：删除GA/PSO固定seed搜索轨迹断言和对应golden数据，保留参数转换、归一化及奖励数学测试；不修改算法代码。
- **剩余本地环境项**：根目录已有output/playwright，顶层output不符合仓库白名单，保留该失败；6项符号链接保护场景因Windows账户缺创建权限跳过，仍待具备权限的环境验证。
- **最终完整验收**：2149 passed、1 failed、6 skipped、3 deselected、1 warning（192.90秒）。完整日志tmp/test-contract-refresh-20261116/full-pytest.txt；此前一次尝试因JSON换行格式失败中止，修正后canonical检查通过再执行本次完整全仓。未改业务代码、放宽目录规则或添加skip/xfail；未运行真实LLM/商业求解器，未commit/push。

## 2026-11-16：三项新增审查缺陷完成修复与验收

- **Web / CR3-01（FIXED）**：完全访问模式只在保存成功后更新，保存期间禁止重复切换与发送并保留草稿；旧会话、旧代次响应不能覆盖当前模式或解除新请求的忙碌状态。真实JS覆盖409、网络失败、成功发送及恢复/切会话并发，保存API合同通过。
- **Web / CR3-02（FIXED）**：断线快照恢复终态后复用后台任务刷新；真实JS验证首次空列表到运行卡、等待确认/回复和完成结果，无重复工程POST、并行查询或多余计时器，旧会话及404不刷新。
- **燃烧室 / CR3-03（FIXED）**：预检与仿真采用相同的请求默认值优先级，Journal及有效参数报告保持一致；显式4/20、显式旧默认24/10及单字段覆盖均保留。预检不写文件、不建Run、不启动进程。
- 最终一次非外部全仓：**2128 passed、22 failed、6 skipped、3 deselected**。新增9个回归全部通过；22项失败与原基线逐项一致，按批准范围保留。详细日志和证据见REVIEW置顶验收表；下方OPEN保留为修复前历史。
- 未调用真实LLM/模型/商业求解器，未修改真实配置、运行数据或机器资产，未重启服务或commit/push。

## 2026-11-16：Web——最新代码审查新增权限回滚与断线恢复缺陷（OPEN，修复前）

- **CR3-20261116-01 / P1**：同会话完全访问模式由 false 快速切 true 再切 false，两次保存均409时，最新失败回滚到未经保存的乐观true。真实JS验证下一条 `/api/conversation` 携带 `full_access_mode=true`，在委派允许求解时可跳过逐次确认；未启动求解器。
- **CR3-20261116-02 / P2**：首次后台工程请求响应断网，快照恢复主对话终态后不启动任务轮询。真实JS得到 `postCount=1, taskPolls=0, remainingTimers=0, sendDisabled=false`；任务卡、等待确认及结果需窗口focus、再次聊天或刷新才出现。后端任务和数据没有丢失。
- 基线 `977514a`；用户明确只要审查报告与证据，本轮未修改业务代码或测试。完整触发、行号、建议与复现命令见 `docs/REVIEW.md` 置顶章节。

## 2026-11-16：燃烧室——预检有效参数与运行配置不一致（OPEN，修复前）

- **CR3-20261116-03 / P2**：系统8核/60次、不显式传控制值时，预检内部Journal校验采用60次，却返回 `effective_inputs=24核/10次`；实际仿真解析采用8/60。真实工具配临时资产复现 `static_ready=true`，未创建Run或启动程序。
- 本轮非外部全仓结果 **2119 passed、22 failed、6 skipped、3 deselected**；22项均为既有失败。新发现合计3项（1 P1、2 P2），不与下方已修复10项重复；所有新增项仍OPEN。

## 2026-11-16：两轮审查十项问题已修复并通过隔离验收

- **Web（FIXED）**：CR2-01完全访问模式跨会话回滚、CR2-03旧任务覆盖当前工作区、CR-01历史去重丢失、CR-02仿真轮次过滤、CR-04停止终态重连均已修复，真实JS/Flask与后台服务回归通过。任务API新增顶层权威工作区；历史图库和通知保持独立。
- **关闭生命周期（FIXED）**：CR2-02统一准入关闭、任务取消与按Run停止；后台、模型租约、会话保存/回收站等写请求结束后才关闭资源并释放owner。Event验证重启互斥、异常保留锁、waiting保留及重复关闭；未启动求解器。
- **总体/燃烧室与涡轮（FIXED）**：CR2-04候选controls与fixed CFD控制值一致，旧候选只读纠错且显式输入优先；CR-05 hard不可行返回失败并阻断工程流水线，保留诊断且soft行为不变。
- **发布与存储（FIXED）**：CR-03真实wheel安装可读涡轮资源；CR2-05目录/子文件按路径去重，purge以实际删除树统计回收量，前端区分产物大小、预计值和实际回收。
- **验证边界**：全仓首次2118 passed、23 failed、6 skipped、3 deselected；其中22项与原基线相同，新增1项旧atexit断言和退出时人工活动标记清理已修正，相关9项定向补验全通过且无退出异常。其余22项按用户选择未扩入修复。详见REVIEW置顶验收表；下方OPEN条目保留为修复前历史。
- 未进行真实模型/LLM/商业软件验收，未重启实际服务、修改机器资产或提交/推送Git。

## 2026-11-16：Web与后台任务——第二轮审查新增缺陷（OPEN）

- **CR2-20261116-01 / P1**：`core.js:328-331` 的完全访问模式保存失败回滚没有绑定请求会话；旧会话关闭模式请求延迟失败，会把刚新建会话的模式从false改为true。真实JS捕获下一次新会话 `/api/conversation` 携带 `full_access_mode=true`，可跳过后续获准求解的确认；未启动求解器。
- **CR2-20261116-02 / P1**：`cli.py:81-82` 在HTTP服务停止后释放runtime owner，后台线程尚未结束。真实任务服务/SQLite配Event工作流复现：CLI返回时仍running；第二容器成功取锁并标interrupted；旧线程释放后将任务又写为succeeded。运行目录所有权不能早于后台写入者结束而释放。
- **CR2-20261116-03 / P2**：`background_tasks.js:202-206,258` 按任务创建顺序恢复工作区。A先等待、B随后完成、A最后恢复完成，后端正确为A最新，但刷新后实际JS重放成B旧结果；主要影响总体/涡轮等缓存预览，后端数据未丢失。

## 2026-11-16：总体与燃烧室——新配置被候选旧控制值覆盖（OPEN）

- **CR2-20261116-04 / P2**：`overall_design.py:238-241` 只将Fluent新默认值写入combustion_fixed_cfd，没有同步已生成的component_simulation_controls。正式Native继承后者作为显式输入，覆盖系统默认。真实候选发布与绑定复现：系统8核/60次，fixed_cfd为8/60，controls及实际bound inputs却是24/10；未执行Fluent。

## 2026-11-16：存储——目录与子文件造成容量重复统计（OPEN）

- **CR2-20261116-05 / P2**：`agents/session/repository.py:371-377` 与 `platform/maintenance.py:133-142` 直接累加全部Artifact大小，将bundle和其中的文件重复计数，purge沿用错误总量作为回收字节数。
- 临时真实RunManager发布1MiB结果，整个Run含标记实际1,049,224字节，但会话/inspect/回收均报2,097,152字节。仅清理自建临时数据，未触及实际会话。
- 第二轮最终新增 **5项（2 P1、3 P2）**，与第一轮不重复；本轮仅定向复现和记录，业务代码未修复，完整证据见 `docs/REVIEW.md`。

## 2026-11-16：Web——代码审查确认快照恢复缺陷（OPEN）

- **CR-20261116-01 / P2**：`sessions.js:142-149` 清空聊天DOM后未清 `displayedMessageIds`，断线快照重新插入相同ID会被跳过；真实JS连续恢复两条历史，界面消息数 **2→0**，数据库历史仍在。完整会话恢复的外围重置掩盖了问题，快照直调可触发。
- **CR-20261116-02 / P2**：`web/blueprints/progress.py:95-98` 按 `turn_id` 过滤仿真投影，但投影没有此字段，快照运行列表恒为空。临时真实SQLite/Flask复现 **原投影1项→快照0项**；前端恢复空列表会清除运行卡和监控/停止入口，未启动求解器。
- **CR-20261116-04 / P2（限定入口）**：`progress.js:531` 快照终态列表遗漏后端 `stopped`，`/api/chat` 已取消且请求中断时仍重连并保持输入禁用；真实JS得到 `reconnections=1, closes=0, sendDisabled=true`。不泛化为默认后台任务卡片的必现问题。
- 状态：本次仅审查记录，均未修复；完整根因、建议及覆盖见 `docs/REVIEW.md` 本轮章节。

## 2026-11-16：发布——wheel漏打包涡轮资源（OPEN）

- **CR-20261116-03 / P2**：`pyproject.toml:69-73` 未声明涡轮包内resources。干净临时源码构建wheel后，涡轮资源0项、总体map资源4项；常规安装后默认 `pipeline.wp100.v1.json` 不存在，几何/流水线加载资源失败。源码editable安装不受此遗漏影响。
- 未修改依赖或发布制品；构建在系统临时目录完成，不读取/改动机器资产。

## 2026-11-16：涡轮——硬约束优化API误报成功（OPEN，限定Python入口）

- **CR-20261116-05 / P2**：`optimization/stage.py:357-363` 在hard模式没有可行解时回退违约最小种群成员，仍返回 `success=True`。真实GA（4个体、1代）配固定预测器：目标流量0.88/膨胀比2.1，预测2.0/4.0，返回 `feasible=False` 仍成功；直接Python流水线缺少相应阻断。
- 正式Web/Native工具没有开放constraint_mode且默认soft，不能将该问题描述成默认聊天流程缺陷。未进行真实模型推理或后续求解。
- 本轮全仓非外部基线：**2090 passed / 22 failed / 6 skipped / 3 deselected**；失败按旧断言、替身缺字段、golden差异及本地目录因素分类记录于REVIEW，不等同22项产品bug。

## 2026-11-16：Web——总体图表、会话协作历史及默认交互六项改进

- **总体图表（FIXED）**：实时投影将静态发动机图排在Pareto之前，而恢复接口过滤静态图，造成刷新前后默认结果不同；Pareto还误标为优化收敛图。现统一过滤规则、名称和设计分类。已有真实会话无需重算即可选中2550像素宽的Pareto图。
- **协作历史（FIXED）**：切工作区仅在活跃任务期间保留状态，任务结束后会清空；轮询只读末条事件、按角色与相同文本去重还会遗漏阶段。现保存/重放任务事件并按事件身份去重，协作历史与工作区重置分离。真实会话 `session_c4766cdcfe12488eab32a9dec33befa6` 的94条历史在切区、刷新后均保留。
- **几何图标（FIXED）**：模板中的G是静态占位字符，已与其他节点统一。
- **默认模式（FIXED）**：新旧会话打开/恢复默认fast，忽略过去保存的deep显示偏好；本次手动deep切区保持。运行中的任务及历史记录不迁移。
- **技术信息（IMPLEMENTED）**：默认助手显示不堆砌任务/运行/文件编号、运行目录和候选ID列；保留可读文件链接，用户主动索取时通过逐消息technical_details_requested提供允许公开的信息。后端和前端分别验证标记持久化与显示选择，浏览器助手可见文本未检出原始task/run/artifact标识；尚未对真实供应商新增技术查询。
- **两段反馈（IMPLEMENTED）**：前一条是任务受理，后一条是工程结果，本来不是同一答案重复。现受理只用一句确认，提交记录由结构化字段返回；工程结束再交付一次结果，消息ID用于刷新/通知去重。用真实HTTP/SQLite和受控模型验收提交、取消、等待恢复及结果保留，没有为验收重新执行工程任务。
- **边界**：上述改动只涉及投影、事件历史、默认交互与回复显示，未修改数值算法、模型权重或商业软件设置。旧回复的完整文本和工程来源仍保留在原记录中。

## 2026-11-16：总体派生设计与Web——模型追加约束、协作长文及回答排版

- **来源与实际执行**：会话 `session_dc16453f0f1c483c902fe04c01ee29ae` 的用户只给出总体输入目标流量0.88 kg/s；“跨部件一致性约束，必须沿用该流量”首先出现在对话总师生成的任务目标中，并非总体计算代码的固定规则。压气机成功Run `r_44ea38ee020c4b45` 的工具调用采用候选41的精确指标（流量0.8809467696558547、效率0.741472601890564、压比4.658295631408691），因此现场可确认文案与实际目标不一致，不能断言该Run实际采用了0.88。
- **继承规则修复**：此前setdefault允许模型再次传入的原始总体目标覆盖候选计算值。现在绑定总体候选的三部件设计使用来源指标，保留方案数等非继承参数；明确另设目标的独立设计不绑定候选。提示词同步区分总体输入目标、候选计算结果，禁止模型自行追加硬约束。原有优化/仿真显式覆盖不在本次修改范围。
- **协作显示修复**：原先将result事件完整message与所有issues直接写进窄侧栏；现按角色/phase显示简短状态，部分完成提示在主对话或任务卡片查看详情，旧事件摘要也限制长度。
- **对话排版修复**：缺少输出结构要求，旧回答混用【标题】、字面量换行和长段落；现要求新回答使用Markdown分节、列表、对比表，并改进文字间距与宽度。旧回答只在显示时整理明确格式标记，工程数值、代码与用户原文保持不变。
- **验证**：14个唯一相关用例通过；浏览器恢复同一真实会话，主对话已出现方案1/方案2/差异说明等标题，右侧只显示简短阶段和部分完成提示。未重算既有方案，未启动求解器，未改写旧会话历史；未做新增真实LLM请求，后续模型对格式提示的遵从性不作已验证承诺。

## 2026-11-16：压气机与Web——已生成方案未显示、普通聊天后协作状态消失

- **状态**：展示与发布链路已修复，50个唯一相关用例通过，真实既有会话浏览器复验通过；供应商侧长响应的具体原因仍未确认，未调整模型超时或重试策略。
- **关联现场**：下节的会话与任务。设计Run于10:23:39成功，整项任务于10:34:01自行结束为partial；两个方案均因流量偏差标记为不可行，部分要求的性能指标不在工具输出中。这不是设计计算持续运行十分钟，也不能把整个任务改报为completed。
- **根因1——阶段结果发布**：后台服务原先只在 `workflow.run_turn()` 返回后合入工作区。模型总结等待期间，已有文件和图工具事实虽已落盘，任务API中的工作区仍为空。现按子工具更新实时投影、合并并持久化结果，终态保留增量工作区。
- **根因2——预览加载与恢复**：任务轮询原先不触发SolutionPreview加载；恢复接口仅依据旧design_params判断has_design，未识别原生designs，造成已加载的预览被恢复流程重置后无法恢复。现补上后台预览刷新、原生设计识别，并将恢复后的后台刷新移至页面恢复末尾。
- **根因3——协作补绘**：主窗口普通聊天会resetAgentStatus，但后台按已消费事件序号去重，导致相同事件不能恢复显示；前台忙碌时消费了任务终态revision也会漏掉协作终态。现分别跟踪协作显示状态，重置后补绘且不重复记时间线；进度内存丢失时使用任务已存协作日志。
- **验证场景**：受控原生模型在工具返回后暂停，任务仍running时通过任务API与恢复API看见方案，同时继续普通聊天；释放模型后分别验证completed、failed和stopped都保留方案；清空进度缓存后仍返回协作阶段。真实JS验证阶段结果刷新既有方案表、聊天清空后同序号补绘、回复期间到达的终态、草稿保留及跨会话隔离；既有原生图/生命周期与恢复接口回归通过。
- **现场验收**：确认无活动任务后重启本地Web服务；浏览器加载同一已有会话，压气机预览显示“2个基础方案/2个版本”，右侧协作区及后台卡片显示“部分完成”及缺失指标/流量约束原因。未重做设计或启动求解器；本次无几何建模工具调用，图形区没有三维模型不属于刷新失败。

## 2026-11-16：压气机——设计工具成功后后台任务停留在模型节点

- **状态**：现场只读排查，未修改业务代码，未取消/重启任务，未重放设计或启动求解器；模型请求内部等待原因尚未确认。
- **用户场景**：先生成5个总体方案，再发送“根据当前总体方案派生的压气机设计目标和进出口条件，生成2个离心压气机方案并展示预测性能”；后台运行期间询问气动设计步骤，前台正常回复，但任务长期显示压气机设计。
- **现场标识**：服务PID `46156`，端口 `5002`；会话 `session_dc16453f0f1c483c902fe04c01ee29ae`；任务 `task_ccb81e54a5534e5a`，turn `turn_6f18578409494b1c`。以下时间均为北京时间。
- **执行证据**：10:23:28任务开始；10:23:37首次设计因模型传入非法 `design_task_id=comp_r_4d72f00f05b2cd12_c41` 失败（Run `r_d41a4eb047cdb68e`）；模型去掉该参数后重试，10:23:39设计Run `r_44ea38ee020c4b45` 成功，两方案CSV及result.json已落盘。首次参数错误已在本任务中自行恢复，不是持续停顿的直接证据。
- **停顿位置**：10:28:15再次查询任务仍为running，进度序号仍为17，最后事件为 `compressor.design / tool_end / blade_design_tool / success`；进度快照无终态。最新图checkpoint时间为10:23:39.404，包含成功ToolMessage及 `branch:to:model`，尚无后续模型回复。说明设计计算已结束，停顿位于后续模型处理阶段；未取得线程栈或供应商请求日志，不能断言死锁、具体网络故障或是否正在重试。
- **相关实现**：`platform/chat_models.py` 未显式传请求超时，当前环境SDK默认读取超时600秒，模型工厂默认max_retries=2；`native_graph.py` 在工具结束时发送tool_end事件，当前界面仍沿用该专家标签。该配置可以解释长时间无新进度，但不能单独证明本次等待的具体原因。
- **已有结果**：方案1预测效率0.748412、流量0.835093 kg/s、压比4.670716；方案2预测效率0.747881、流量0.838903 kg/s、压比4.671810。工具采用总体候选41的目标流量0.880947 kg/s，流量相对误差分别为5.205%和4.773%，两者均 `feasible=false`；工具执行成功不等于方案满足约束。原始用户目标为0.88 kg/s，候选流量与原始约束的取值差异另需在后续处理时明确。
- **验证范围**：只读状态/任务/进度API、业务SQLite记录、图checkpoint及设计产物；前台在10:23:59完成普通问答、后台尚无结果通知，与运行记录一致。未进行新一轮真实LLM调用或无关测试。

## 2026-11-16：三项遗留失败已修复并通过隔离验收

本节更新11月15日“未扩入修复范围的基线问题”的当前状态，原始失败记录保留用于追溯。

| 问题 | 修复结果 | 状态 |
|---|---|---|
| 会话恢复等待整轮对话锁 | 新增按会话隔离的生命周期锁；恢复使用原memory快照，对话锁继续约束并发对话及活跃会话修改；归档/回收站操作按固定锁序非阻塞取得写权限 | FIXED，5项并发场景与相关接口合同通过 |
| 燃烧室probe旧相对路径断言 | 按实际PreparedCase输出目录断言绝对Case/Data与报告路径，覆盖项目内/外和空格路径；保留显焓、Fluent21.2与零迭代断言 | FIXED，业务实现未变 |
| Web golden规范格式失败 | 两文件CRLF转LF，并将已有issues键调整到canonical顺序；所有JSON值与数组顺序不变 | FIXED，全部golden的规范UTF-8 JSON检查通过 |

- 精确验证恢复不会等到模型结束：受控工作流先停在Event等待点，恢复请求在释放该Event之前返回200，原会话实例不变，已收到用户消息可见、尚未产生的助手回复不可见；随后删除/归档返回409，对话完成后删除恢复正常。
- 恢复读取期间，归档/移入回收站返回409且不修改会话；另一个会话仍可恢复。回收站恢复和永久清理受同一生命周期锁保护，批量清理返回207并仅跳过冲突会话；锁释放后相关操作正常。不存在/已删除会话的404/409合同保持不变。
- 格式问题比先前判断多一层：CRLF修正后，严格检查继续发现web_api_matrix与web_event_producer_census各有一处issues键未按字母顺序放置。因此实际修复包含无语义变化的对象键排序，而不只是换行；没有修改测试来忽略格式错误。
- 41个唯一相关用例最终通过：会话并发5项、路径/规范格式/后台任务/原生恢复11项、会话API矩阵25项。已通过且未受后续变化影响的用例未重复执行，未运行无关全仓测试。
- 项目服务保持关闭，未做真实LLM、浏览器或CFX/Fluent/结构软件复验。上一轮BRT修复的真实软件验收状态不因此改变；未提交或推送Git。

## 2026-11-15：浏览器联调问题修复实施与隔离验收

本节为 BRT-01～08 的最新状态；下方联调记录保留修复前现象、状态和证据。此次没有恢复真实调试，服务保持关闭。

| 编号 | 实施结果 | 验收状态 |
|---|---|---|
| BRT-01 | 压气机/涡轮仅调整GTM导入命令路径引用；保留网格与DEF生成事实、明确失败阶段，错误时不进入Solver | 代码修复、隔离回归通过；真实CFX-Pre导入/DEF写出仍待验收 |
| BRT-02 | 优化配置严格类型化，拒绝未知嵌套字段；正式原生调用链按总体候选补齐流量/压比目标，显式覆盖优先 | FIXED（隔离回归）；验证10粒子×5代及生效目标精确值 |
| BRT-03 | 候选、best_design和顶层统一保留canonical边界；交接说明区分静压/总压，沿用引用绑定 | FIXED（事实传递与受控图回归）；真实LLM语义复验待进行 |
| BRT-04 | 增加两个只读预检工具，状态查询明确不等于预检；区分静态条件和许可证/实际运行未验证 | FIXED（正式工具及Native调用回归）；无工程Run、目录或外部程序副作用 |
| BRT-05 | 几何生成、展示和失败门控均返回profile_2d质量摘要与独立报告引用 | FIXED（隔离回归）；不扩大检查范围 |
| BRT-06 | POSIX路径匹配排除斜杠后空白，保留工程分隔符，同时保留含空格真实路径脱敏 | FIXED（文本与现有公开出口回归） |
| BRT-07 | 80字短标题、两行显示、完整目标详情；待确认操作移到长正文前 | FIXED（Node行为回归）；真实浏览器视觉复验待进行 |
| BRT-08 | 同会话切部件同时识别后台排队/执行/等待/取消中状态并保留进度；切会话仍清空旧数据 | FIXED（真实JS组合回归） |

- 非设计点遗漏：已补总体仿真专家与工具能力描述、needs_support交接及最终issues要求；受控原生图验证9000 m、Ma 0.7、58000 rpm准确传入。未声称真实模型语义已验收。
- 预检接线额外发现燃烧室默认方案序号1覆盖显式来源方案2，已让原生工具省略继承字段，由来源填入；正式Native→引用绑定→两个预检工具的回归通过。
- 验证分组：工程/优化97 passed、3项外部资产排除；原生事实与几何51个唯一用例通过；前端/公开文本18 passed，既有前端恢复17 passed；预检新增8项、capabilities/registry12项通过；schema/tool_layer/bootstrap组合25项通过。架构/依赖/Native Web/生命周期组合35项通过、1项已有恢复锁问题失败。批次不累计为全仓测试总数。
- 尚未执行：真实LLM、浏览器视觉及CFX-Pre商业软件复验；未启动NUMECA、CFX Solver、Fluent或结构求解。旧测试产物保持原样，未重新计算失败任务。

### 本轮检查暴露、未扩入修复范围的基线问题

- `test_golden_files_are_canonical_utf8_json`：未修改的 `tests/golden/web_api_matrix.json` 工作树含CRLF，导致全golden格式断言失败；本次修改的 `langchain_tools.json` 已为LF且工具schema单项通过。未为无关格式改动重写其他golden。
- `test_combustion_performance_probe_uses_surface_sensible_enthalpy`：HEAD的 `_relative_journal_path` 已返回绝对路径，HEAD测试仍断言 `./runs/case_01`；相关实现/测试均未在本轮修改。
- `test_running_conversation_restore_and_delete_are_coordinated`：恢复接口等待前台对话持有的同一 `conversation_lock`，测试中的对话等待10秒超时后才释放；恢复返回时会话已不忙，删除返回200而非预期409。锁代码来自既有 `2a76ee6`，本轮前端修复未改此后端锁；纯HEAD临时源码快照单例同样失败（14.93秒），确认不是本轮回归。保留为单独的会话并发问题，不通过改超时或放松断言掩盖。

## 2026-11-15：真实浏览器整机—三部件联调，8类问题及停止状态

### 范围、证据与最终状态

- 基线：`main` / `2a76ee6` / EngineAgent 0.3.0。使用真实浏览器打开本机 `127.0.0.1:5002`，从聊天框提交用户整段联调指令，调用真实已配置模型、设计/优化算法和几何程序；不是替身模型或仅调用 API 的测试。
- 会话：`session_dd832ba47b304928b6b2d2c118d6b00c`；后台任务：`task_67d9a657891a4967`。设计点为 10000 m、Ma 0.8、RP3、413 N、0.88 kg/s；非设计点要求 9000 m、Ma 0.7、58000 rpm；两部件 PSO 要求 10 粒子×5 代。
- 浏览器自动操作覆盖任务提交、部件工作区切换、任务卡展开、压气机三维显示与旋转、燃烧室三维显示和缩放尝试。首次停在压气机 CFD 原生确认；后续重新观察页面时已出现两次“确认”、两次 CFD 前处理失败及取消记录。这些后续确认不记为本轮浏览器自动点击结果，失败事实由页面、数据库和磁盘日志共同核实。
- 最新后台状态为 `stopped`；压气机两次 CFD Run 为 `r_cef10756cf084afa`、`r_2af6664abd5db17f`，均 `failed`，尚未进入流场求解；没有涡轮 CFD Run。用户随后明确要求停止调试并关闭服务，已停止本轮 Web 进程，确认 5002 端口无监听、关联进程已退出。未继续重试、改代码或启动求解。
- 原始截图与取证快照保存在忽略目录 `var/diagnostics/browser-20261115/`：`01-task-layout.jpg`、`02-compressor-3d.jpg`、`03-compressor-rotated.jpg`、`05-combustor-initial-3d.jpg`、`06-latest-cancelled.jpg`；文字页面记录见同目录 `.txt`。`trace-210516.json` 保留取消前原生图调用，`runs-latest.json` 为取消后业务 Run 快照；取消后图 checkpoint 已清理，不能用新的空 trace 推断之前没有调用。

| 用户要求 | 本轮实际结果与边界 |
|---|---|
| 总体前5方案及第一名边界 | 已生成；Run `r_9a98f3a60e929650`，选 candidate 41，推力约 411.456 N、进口流量约 0.880947 kg/s；边界口头报告存在下述静压/总压错误 |
| 9000 m / Ma 0.7 / 58000 rpm 非设计点 | 未执行；设计专家报告本专业无能力，进入后续部件前未委派总体仿真专家补算；任务取消前未见对应工具调用 |
| 压气机5候选、PSO、定型建模 | 已执行 10 粒子×5 代，生成 v2 几何、二维图与全周三维交互；但优化约束目标没有正确继承总体目标，不能记为按要求优化通过 |
| 涡轮5候选、PSO、定型建模 | 已执行 10 粒子×5 代，几何与预览产物已生成；已有二维几何质量门控通过，但模型报告无法判断；涡轮三维交互画面未完成独立视觉验收 |
| 燃烧室目录、第一候选CAD与预览 | 已生成10项随机候选目录，第一候选实际为 `scheme_09`；CAD与预览均使用该几何。页面能打开三维；“目录第一项”与“固定库 scheme_01”必须区分 |
| CFD/结构/Fluent环境预检 | 没有真正完成软件、模板与许可证就绪检查，现有状态查询被解释成环境预检 |
| 压气机、涡轮设计点CFD | 压气机两次在CFX-Pre导入网格时失败；涡轮尚未提交；没有可用于性能结论的真实CFD结果 |

### 压气机工程工具

**BRT-01 [P1][CONFIRMED]：CGNS实际存在，CFX-Pre仍报文件不存在，智能体误归因于未生成网格。**

- 复现：沿本次定型方案 `design_version=2` 提交设计点 CFD，并在第一次失败后 `force_recalculate` 再次提交；两次出现相同导入错误。
- 事实：两次各自产物目录中 `centrifugal_scheme1_v2.cgns` 均实际存在，大小均为 **55,291,904 bytes**，路径长度 204；第一份生成于 21:50:12，早于 21:50:20 的 CFX-Pre 报错。不能把这个错误记成“NUMECA 没有生成 CGNS”。
- 定位：`src/engine_agent/engineering/compressor/cfd/centrifugal.py:74` 生成 `>gtmImport filename="...cgns"`；两次 `solve/cfxpre_engine_error.log` 中报出的实际文件名显示为 `""E:/...cgns""`。直接阻塞点是 **CFX-Pre 导入适配**；引号被当成文件名内容是高度可疑的根因。用户已要求停止，未做去引号后的真实软件复验，因此不把该推断写成已修复验证结论。
- 错误诊断：模型在交接中断言“NUMECA网格生成未产出CGNS”，并建议排查网格模板；日志所指路径实际有文件。工具也以笼统“网格前处理失败”包装多个外部阶段，增加误判机会。
- 验证缺口：`tests/unit/test_review_engineering_fixes.py:test_cfx_scripts_quote_paths_with_spaces` 和 `tests/unit/test_cfx_adapters.py` 断言输出字符串带引号，没有证明真实 CFX-Pre 接受该命令语法。未因此重复运行这些测试。
- 证据：上述两个 Run 的 `work/publication/engineering/cfd_results/.../scheme1_v2/{mesh,solve}`，最新浏览器截图及同目录归档错误日志。状态：未修复；不归因于 CFD 数值不收敛。

**BRT-02 [P1][CONFIRMED]：总体目标在压气机优化工具边界被静默忽略。**

- 实际调用传入 `optimization_config={target_performance:{IsEff2,MassOut,PressRatio}}`。`optimization/tool.py:32` 接受任意字典，`optimization/service.py:115` 起的解析器只读取 `MassOut_value`、`PressRatio_value` 等平铺键，未知嵌套键未报错。
- 总体要求流量 `0.8809467696558547`、压比 `4.658291816711426`；实际返回优化配置却采用初始实测流量 `0.8436425924301147`、压比 `4.67312479019165`。PSO规模正确，但优化的是另一组约束基准。
- 优化结果流量约 `0.8424556 kg/s`，距总体目标约 -4.37%，内部 `feasible=true` 仅针对错误继承后的基准，不代表满足总体目标。一次小规模优化没有达到目标本身不能证明“22维设计域内不可达”，模型该推断同样缺乏依据。
- 归因：**智能体构造参数与工具输入合同不一致，工具又静默接受**，是跨层合同问题；默认保持初始基准的工程策略本身不作为新BUG。
- 证据：`compressor-optimization-tool-result.json`、`trace-210516.json`；设计 Run `r_a390e537a45d413d`，优化 Run `r_e2208e390b507d2a`。状态：未修复。

### 总体交接与预检决策

**BRT-03 [P1][CONFIRMED]：涡轮出口总压被当成出口静压反复交接。**

- candidate 41 原始 `component_simulation_boundaries.turbine` 的出口静压为 `73091.70324840682 Pa`；总师设计专家却报告 `81182.191 Pa` 为出口静压，该数值实际是出口总压，后续涡轮设计、几何等交接继续复制。
- 归因：**智能体从结构化工程事实转述为自然语言时混淆物理量，层级交接放大错误**。本轮涡轮 CFD 未提交，尚不能说实际求解采用了错误边界；工程层按 `input_refs` 取值的保护需与口头错误区分。
- 证据：总体 Run/candidate 原始数据与 `trace-210516.json` 中多层 Handoff；页面 `04-progress.txt`。状态：未修复。

**BRT-04 [P2][CONFIRMED]：查询已有运行结果被解释成环境预检。**

- 压气机仿真专家仅调用 `cfd_status_check_tool`、`structural_status_check_tool`；看到 `available=false/artifacts=[]` 就宣称网格、DEF、RES缺失，设计点CFD不具备启动条件。RES是求解输出，正常首次计算可由正式流水线生成网格/DEF，不能据“尚无历史结果”判定环境不齐。
- 燃烧室仅调用 `combustion_status_check_tool` 得到“未找到任务”，随后却报告“Fluent预检通过”。没有实际核验EXE、模板、许可证、固定网格/周期边界，部分表述把固定网格说成提交时生成。
- 当前正式工具没有完整独立只读环境预检接口；缺少能力不是检查已执行的证据。归因：**工具能力缺口与智能体过度推断共同造成**。
- 本次确实启动过NUMECA和CFX-Pre，只能证明这些阶段曾运行，不能反推所有CFD/结构/Fluent条件已齐备。状态：未修复；不将尚未核实的许可证问题列为已确认故障。

### 涡轮几何结果传递

**BRT-05 [P2][CONFIRMED]：已有几何质量通过结果未进入模型可见摘要。**

- 几何 Run `r_c120d3936b534bf9` 的 `quality_2d.json` 为 `passed`，6个截面共42项检查全部通过；质量产物为 `a_45b5318e88b64fd6`，stage manifest 为 `a_1c3309e6ce7c48f8`。
- `engineering/turbine/application/geometry.py:84` 附近执行质量门控后才发布成功，但返回 `TaskResult.data` 没有质量摘要；质量JSON只列作产物。`native_context.py:56` 又把超过8项的普通列表压成条数，模型无法从54项产物清单看到质量文件，最终称“无质量检查工具/无法判断”。
- 归因：**工程结果输出合同和模型上下文压缩丢掉了用于回答问题的事实**。模型拒绝编造检查数值本身正确；问题在于已计算事实没有交付给它。
- 通过的是现有二维截面几何门控，不扩大为三维水密性、壁厚、间隙或CFD网格质量均通过。证据：`turbine-quality-summary.json`。状态：未修复。

### Web展示与后台状态

**BRT-06 [P2][CONFIRMED]：路径脱敏误删工程参数与报告正文。**

- 浏览器实际出现 `10000 m [server-path-redacted]`、候选误差和边界描述被截断。
- `platform/public_payload.py:28` 的POSIX路径正则把空格后的斜杠当作路径开头，并匹配后续空格与正文。纯函数隔离复现：`10000 m / 0.8 / RP3 / 413 N / 0.88 kg/s` → `10000 m [server-path-redacted]`；`two_target_relative_error_sum / SFC` 同样被截断。
- 归因：确定性的文本处理错误，不是LLM忘记参数。状态：未修复。

**BRT-07 [P3][CONFIRMED]：折叠任务卡展示全文，挤占聊天与操作区域。**

- `web/static/js/app/background_tasks.js:185` 将完整 `task.goal` 写入summary，`web/static/css/main.css:2481` 起限制容器32vh但没有summary摘要/行数限制，长目标折叠后仍占满任务区。
- 证据：`01-task-layout.jpg`、`02-compressor-3d.jpg`；展开后的操作和确认区域需要额外滚动才能访问。归因：前端布局。状态：未修复。

**BRT-08 [P2][CONFIRMED]：后台执行期间切部件清空协作进度。**

- 操作：任务执行中从总体切换到压气机/涡轮/燃烧室；右侧当前任务和时间线变成“等待任务开始”，新后台事件到达后才重画。
- `web/static/js/app/core.js:1212` 仅按前台 `isProcessing` 决定保留进度；后台执行时该值为false，`sessions.js:105–114` 清空状态；`background_tasks.js:188/191` 又按事件sequence去重，原事件不会立即补绘。
- 归因：前后台生命周期与视图恢复衔接错误。状态：未修复。

### 未完成项、歧义及不作为新BUG的限制

- 非设计点计算：当前确实遗漏，`overall_weak_coupling_tool` 属总师仿真专家而非设计专家。设计专家报告自身无能力后应交给正确专业；本轮未按用户顺序在部件设计前完成。任务最终被取消，不能声称整链已完成。
- 燃烧室“1号”：目录随机第一候选是 `scheme_09`，实际CAD与预览引用一致；在未澄清“目录第一项”或“固定库1号”之前，不记成已确认选错模型。随机顺序也不能描述成基于工程性能的综合优劣排名。
- 总体流量统一用于部件目标、固定燃烧室工况和代理训练域截断是既有明确保留的工程策略，本轮不重新计为新BUG；仍应如实说明其物理限制。
- 运行中方案面板持续显示0方案，已有图像可通过后续轮询出现；工作区主要在图返回时写回，缺少运行中增量同步。停止后仍观察到压气机面板0方案，但未继续定位取消快照/恢复问题，不归入上述8项已定位问题。
- 燃烧室初次三维视角过近、涡轮预览未及时出现在当前图库，均保留截图/过程观察；未完成独立复现和根因确认，不扩大为新的确定性缺陷。
- 本轮只新增测试记录、保留忽略目录中的证据；未修改业务代码、模型权重、EXE或模板，未创建commit/push。停止要求之后仅执行关闭服务与既有证据的只读分析，没有继续商业软件测试。

## 2026-11-13：第二轮实际功能流程9类缺陷复现与修复

审查基线为ebb0e61加当时未提交修改；以下保留修复前场景。R2-01～R2-09已按用户批准方案修复并验收，状态均为FIXED。完整审查证据见REVIEW.md，实施及分组测试结果见DevLog.md。

### 平台与后台生命周期
- R2-01 [P1][FIXED]：正式submit生成task_标识，StartupCoordinator恢复后进入按r_格式校验的文件系统对账，ValueError阻断冷启动；过期failed任务也令prune dry-run失败。已用真实submit/SQLite/启动协调器在临时目录复现。
- R2-06 [P1][FIXED]：workflow未配置时回复waiting任务，接口200后异步变failed，错误NoneType.run_turn；配置恢复后因状态不再waiting而不能继续。Flask场景已复现。

### 工程部件与方案决策
- R2-02 [P1][FIXED]：结构结果已有plt时，改72000rpm/密度9000仍只计划structural_visualization，不重新计算应力。真实stage调度及替身边界复现。
- R2-03 [P1][FIXED]：涡轮方案2的来源引用被StructuredTool的默认scheme_index=1覆盖，真实Native/registry链路捕获参数来自方案1；第二名candidate_id还可触发无唯一匹配错误。
- R2-04 [P1][FIXED]：模型摘要无条件删除候选列表，candidate29的低SFC指标与ID不可见，无法按用户要求比较并选非默认候选；完整候选仍留在持久结果中。
- R2-05 [P1][FIXED]：设置k epsilon并强制重算的压气机设计点CFD，正式工具dry-run生成CCL仍是SST；特性线应用配置的行为与设计点不一致。

### Web与状态投影
- R2-07 [P2][FIXED]：A工程持锁期间恢复空闲历史B会话返回409，实际前台允许切换但无法完成。
- R2-08 [P2][FIXED]：终态simulation-runs临时503后停止重试；focus再刷新也跳过产物查询。Node复现两次检查均runQueries=1,timers=0。
- R2-09 [P2][FIXED]：原生结构化报告熔断failed的前台回复被写为succeeded/SSE all_complete；同thread历史成功还会令本轮零工具结果的熔断被标partial。两种场景均已隔离复现。

所有验证使用turbo-agent、临时数据与受控替身/Node，不读取真实.env或var资产，不调用真实LLM与商业求解器。没有把固定工况/训练域策略重新报为程序缺陷，没有用无关全仓测试替代上述场景。

## 2026-11-13：REVIEW 原生图、工程工具与运行生命周期复核

### 编排与配置
- 普通文本不触发结构化结果时，前台和嵌套专家连续六次回复后仍继续调用；记录到的递归上限均为9999。使用替身模型人工终止探测，没有真实LLM开销。
- StructuredTool省略设计参数后实际传入 top_k=1、batch_size=200、timesteps=200，屏蔽请求级默认值。
- “对显式22D初值优化，再生成优化后几何”的替身模型场景中，几何阶段收到初始向量和旧版本引用，确认两个独立覆盖缺陷。
- 配置切换期间旧workflow连接可能被排队任务继续使用；SQLite实际已有5000ms忙等待，不属于缺少忙等待。

### 工程部件
- 涡轮目标效率85%、相同流量和膨胀比时，效率90%的目标值为0.0034602076，比85%的0更差，且硬约束判为不可行。
- 压气机默认可视化路径有旧流场时不执行solve；旧工况和本次新背压未比较。源背压182495.6367675 Pa与搜索值182496 Pa精确比较失败；整数源压力可以命中。
- 燃烧室输出目录位于仓库外时，validate_case_outputs抛ValidationError；组件构造未使用Settings.asset_dir。
- ViT首次缓存未命中清空FM模型，随后命中不再清空。原报告“每次加载”不成立。
- 现有CFD复用测试失败的根因是测试只改runtime.config，而请求metadata中的Settings仍为dry_run=True；需修正注入位置并保留求解适配器调用断言。

### 平台、Web与Viewer
- 完成任务仍持续触发simulation-runs查询及产物完整性检查；单会话历史查询全量解码其他会话。
- 通用run/wait超时仅终止父进程；取消与输出回收需覆盖继承管道的子进程。
- 半发布缺少completion marker时遗留publication lock；单文件发布复制异常留下running记录。CLI写维护未获取RuntimeOwner。
- 后台任务构造修改queued/stopping状态；取消running任务缺少内存token时硬索引失败；取消与终态提交有竞态。
- 属性转义漏引号、Viewer沙箱canvas直接读取失败、历史label丢失、名称函数覆盖及错误就绪提示均有源码证据。

### 修复后验证
- 上述确认的问题已按批准范围修复；具体实现和分组测试结果见同日 DevLog.md。平台、原生图、工程部件、Web/Viewer定向回归均已通过，未进行全仓重复测试或商业求解器验收。
- 集成检查额外发现并修正特性线默认None字段屏蔽及提前注入默认转速的问题：显式Run与自动方案版本来源均保留源CCL的55000rpm。
- 截图使用vtk下一帧捕获接口，避免不保留WebGL缓冲区导致的空白PNG；终态轮询中途切换会话会立即重刷新会话。真实浏览器视觉效果未在本轮验收。

### 不作为本轮程序缺陷处理
- 当前不存在报告所称rel_err零马赫数除零、builtins.print替换或/api/sessions/load生产调用链；特性线已经使用-batch。
- 固定燃烧室工况、训练域截断、独立默认热值按用户确认保留，需明确与物理站位的差异。
- 未复现“64%完全不可达”统计；不批量退役旧架构。未读取真实.env/运行资产，未启动商业求解器。

# 缺陷记录

## 2026-11-12：修复验收——TST-01～05 测试可靠性问题已修复

- **修复结果**：以下 5 项测试问题已修复，原始位置与复现证据保留为审查时记录。业务源码没有改动。
- **前端与环境**：异步脚本必须在全部断言执行完毕后输出专用完成标记，Python 同时检查退出码和完成标记；正常控制台日志不会影响判定。永不完成的 Promise 故障注入已验证会被拒绝。新增公共 Node fixture，缺少 Node 时明确跳过，README 已说明前置依赖。
- **领域与架构**：I/O 合同改查当前压气机领域目录并拒绝空扫描；架构检查共用完整导入名称解析，5 种绝对/相对/子模块导入形式都能拦截 `core -> web` 违规依赖。
- **SSE**：使用文件、函数、调用类型与同类调用顺序区分出口，行号只参与排序和诊断；排版变更可通过，字段变化或减少出口仍失败。原 golden、39 个出口及字段约束保持不变。
- **验证**：相关 78 个唯一用例最终通过（首轮 75 通过、3 失败；修正测试细节后针对受影响的 8 项补跑全部通过，其中 5 项重叠，不累计为 83 项）；另模拟 Node 缺失，4 项明确跳过。历史清单检查已收集全部非外部用例。没有重新运行无业务代码变更的全量测试，也没有调用真实模型或商业软件。

## 2026-11-12：测试代码 Review——可靠性与维护成本

- **范围**：审查当前工作区中的 `tests/`，保留已有未提交修改。对 162 个测试文件做结构与 AST 筛查，重点阅读公共隔离、架构/接口合同、前端执行、模型协议、原生图和工程生命周期测试；不是逐条人工证明全部断言正确。
- **整体判断**：分层和大量行为测试有实际价值，包含真实 Flask、SQLite、NativeAgentWorkflow、SDK 协议和 JavaScript 执行。确认 5 项测试自身的问题（4 项 P2、1 项 P3），详见 TST-01～05；普通回归全绿仍可能遗漏这些问题。
- **实际运行**：使用 `turbo-agent` Python 3.11 执行 `python -B -m pytest -q --ignore=tests/external --tb=short --durations=12`，结果为 **1937 passed、6 skipped、3 deselected、1 warning，145.71 秒**。6 项跳过均为 Windows 符号链接权限不足，3 项为本机资产用例排除，警告来自第三方 `trustcall` 的 LangGraph 弃用导入。
- **定向证据**：在系统临时目录执行 5 组质量探针，通过临时源码树、内存中的源码读取替身和 JS 故障注入，检查既有测试是否漏报/误报；没有修改业务源码或测试文件。脚本为 `%TEMP%/engine-agent-test-review-jy5uvqqs/review_probes.py`，结果为同目录 `results.json`。可用当前环境的 Python 执行该脚本并传入仓库绝对路径重现。
- **建议顺序**：优先修复 TST-01～03 的漏报，再处理 TST-04 的误报和 TST-05 的环境依赖。前端源码字符串断言宜按真实需求逐步替换为已有 Node 行为测试方式；涉及架构路径和静态资源声明的合理静态合同继续保留。
- **耗时观察**：历史 249 用例去向测试嵌套启动完整 pytest 收集，单项耗时 11.16 秒；SSE 动态调用点扫描耗时 6.40 秒。属于后续维护机会，本次没有为此增加缓存或测试框架。
- **边界**：本次只新增审查记录，不修改业务/测试代码；未读取真实 `.env`、操作 `var/assets`，未调用在线模型或商业求解器，未创建 Git commit。真实模型精度、商业求解器结果和完整浏览器视觉效果不属于本次验证结论。

## 2026-11-12：测试/前端——TST-01 异步断言尚未执行也能返回通过

- **严重度**：P2；**状态**：FIXED（2026-11-12）。
- **位置**：`tests/unit/test_background_tasks_frontend.py:55`、`:113-122`。
- **场景**：后台轮询的异步调用一直不结束，测试应报告挂起或失败。
- **根因**：Node 脚本通过异步 IIFE 执行断言，Python 端只检查进程退出码。未完成的 Promise 本身不会维持 Node 事件循环；当测试替身没有真实定时器/网络句柄时，Node 可以在 `await` 后的断言执行前以 0 退出，`subprocess.run(timeout=20)` 也无法发现这种提前退出。
- **复现**：在既有 JS harness 加载真实脚本后，将 `context.pollBackgroundTasks` 注入为返回永不 resolve 的 Promise。调用实际 Python 测试函数，得到 `exit_code=0`、`pending_call_entered=true`、`assertions_finished=false`、`actual_python_test=passed`。
- **建议**：全部异步断言结束后输出专用完成标记，Python 同时检查退出码和标记；继续保留进程超时。对其他只判断退出码的异步 JS harness 同步检查完成条件，优先复用已有执行方式。

## 2026-11-12：测试/领域合同——TST-02 已删除目录导致 I/O 合同恒通过

- **严重度**：P2；**状态**：FIXED（2026-11-12）。
- **位置**：`tests/contract/test_domain_io_ports.py:7`、`:81-106`。
- **场景**：开发者修改当前领域计算代码后，期望该合同发现不允许的文件系统 I/O。
- **根因**：扫描目标仍是已不存在的 `src/engine_agent/domains/`。`rglob("*.py")` 返回空集合，`violations` 永远为空，测试不再检查任何实际模块。
- **复现**：当前工作区 `target_exists=false`、`scanned_python_files=0`，直接执行既有测试仍为 `passed`；完整回归也将其计为通过。
- **建议**：按当前架构选定仍要求通过端口使用 I/O 的具体模块，迁移扫描目标并断言扫描集合非空；若旧约束已经取消，则明确移除失效测试。不要直接把扫描范围扩大到整个 `engineering/`，该层本来包含合法的工程 I/O。

## 2026-11-12：测试/架构合同——TST-03 相对导入绕过层间依赖检查

- **严重度**：P2；**状态**：FIXED（2026-11-12）。
- **位置**：`tests/contract/test_package_dependency_graph.py:150-159`；同类问题见 `tests/contract/test_architecture_boundaries.py:18`、`:258-288`。
- **场景**：同一条禁止的 `core -> web` 依赖改写为 Python 相对导入。
- **根因**：层级检查直接使用 `ImportFrom.module`，只有以 `engine_agent.` 开头的字符串才进入内部依赖判断；另一个纯净性检查主动忽略 `node.level > 0`。文件内已经存在用于循环依赖检查的相对导入解析器，但层级检查没有使用它。
- **复现**：临时包的 `core/probe.py` 写为 `from engine_agent.web import probe` 时，层级检查和 core 纯净性检查均失败；改为语义相同的 `from ..web import probe` 后，两项均通过。无循环的反向依赖同时通过循环检查，不能由该测试补救。
- **建议**：根据当前模块包路径和 `node.level` 解析完整模块名，再使用同一套层级规则；覆盖绝对导入、相对导入以及 `from .. import web` 的等价表达。复用现有解析逻辑，保留对外部框架依赖的检查。

## 2026-11-12：测试/SSE 合同——TST-04 无语义变化的空行导致合同失败

- **严重度**：P2；**状态**：FIXED（2026-11-12）。
- **位置**：`tests/contract/test_web_sse_event_goldens.py:983-987`、`:1029-1044`；基准为 `tests/golden/web_event_producer_census.json`。
- **场景**：给事件生产者源码增加空行或注释，没有修改事件名称、字段或调用关系。
- **根因**：`_site_key` 将绝对源码行号作为调用点身份的一部分，与 golden 精确匹配，排版变化就会令所有后续调用点成为新增/缺失。
- **复现**：原合同通过；仅在内存读取替身中给 `orchestration/adapters/langgraph/compressor/coordinator.py` 前加一个空行，原合同立即失败。前后均为 39 个出口，剔除行号后全部调用点和字段信息相同。没有改动该源码文件。
- **建议**：行号仅用于失败定位，不作为语义相等的条件；按文件、限定函数名、调用类型及必要的同类调用序号识别调用点，继续检查事件字段和出口覆盖。

## 2026-11-12：测试/环境依赖——TST-05 缺少 Node.js 时部分用例抛出无关 TypeError

- **严重度**：P3；**状态**：FIXED（2026-11-12）。
- **位置**：`tests/unit/test_partial_workflow_frontend.py:30-40`、`tests/unit/test_progress_recovery_frontend.py:126-136`；同类环境约定不一致见 `tests/unit/test_background_tasks_frontend.py:115-121`。
- **场景**：按 README 安装 Python 的 `[visualization,dev]` 依赖，在没有 Node.js 的机器上运行普通回归。
- **根因**：前两处将 `shutil.which("node")` 的返回值直接放进 argv；缺少 Node 时该值是 `None`，与其他前端测试已有的 `pytest.skip`/`skipif` 策略不一致，README 也未说明测试需要 Node。
- **复现**：让正常的程序发现函数返回 `None`，直接执行两个现有测试，均得到 `TypeError: expected str, bytes or os.PathLike object, not NoneType`，尚未运行任何业务断言。
- **建议**：明确 Node 是完整前端验证的前置依赖并补充文档；统一缺失依赖的处理，采用清楚的前置条件失败，或按项目选定的可选测试策略明确跳过，避免由底层 subprocess 类型错误代替诊断。

## 2026-11-12：修复验收——RV-01～12 与工具产物继承已收口

- **修复结果**：下方 12 项 RV 缺陷及历史 ISRES 硬约束问题均已修复。原始源码行号和复现证据对应审查基线 `8e81d2e`，保留用于追溯；当前状态更新为 FIXED。
- **工具链补齐**：同 execution 的多次调用有稳定独立身份；正式设计输出可交给几何/CFD/结构；优化发布新版本；总体候选可确定性派生目标并从已发布产物读取旧候选；涡轮 66 维参数支持来源免抄并记录实际源 Run/候选。显式参数保持优先，来源补全后仍通过正式严格校验。
- **并发与展示**：当前工作区不被历史优化结果或其他任务覆盖；排队无显式对象时读取最新完成数据，等待确认的对象保持固定；恢复不替换活跃 memory，活动会话删除返回 409；取消保留已完成事实。后台图片与工作区补绘、B2B 聊天显示、发布状态与工程状态投影均有回归覆盖。
- **用户确定的工程规则**：涡轮结构只要求来源文件完整、数值有效，不要求收敛或达到设计目标；仿真面板停止当前特性点并终止扫描，任务卡取消后续不自动终止当前求解器。停止失败不新增默认强杀，用户可重新请求正常停止。
- **最终完整验收**：`turbo-agent` 执行 `python -m pytest -q --ignore=tests/external --tb=short`，**2010 passed、0 failed、9 skipped、3 deselected、1 warning，148.37 秒**。9 项跳过为 Windows 符号链接权限，3 项为资产测试排除，1 项为第三方 trustcall 的 LangGraph 弃用提醒。日志 `%TEMP%/engine_agent_fixes_final_20261112.log`。
- **过程记录**：首轮完整检查 `2003 passed、5 failed`；5 项为旧恢复入口异常注入、组件 operation 清单和 SSE 合同同步，已保持原断言目的修正。SSE 保持 39 个出口、33 个生产者合同、6 个豁免，只同步行号及实际 `status` 字段。新增来源记录后再次完整验收得到上述零失败结果。
- **边界**：未调用真实 LLM、模型权重或商业求解器，未读真实 `.env`，未改 `var/assets`，未创建 commit/push；真实工程数值和商业软件仍需独立授权验收。用户保存的 `docs/PLAN.md` 保持原样，架构与开发记录已同步。

## 2026-11-12：全面深度 Review——基线、覆盖与结论

- **代码基线**：`8e81d2e`（EngineAgent `0.3.0`），开始审查时工作区干净。审查当前实现而非仅最后一个提交；参考 README、ARCHITECTURE、PLAN、近期 DevLog，以及可执行合同。旧 CR-01～11 的 FIXED 记录保留，不将其原始描述重复算作新发现。
- **方法**：四路并行审查原生智能体与应用流程、Web/前端/会话生命周期、压气机工程链、涡轮/燃烧室/总体性能。重点补充最新后台化改动引入的连续使用和并发场景；对确认问题使用真实本地 HTTP/SQLite/图或原生适配器，替换模型与工程边界验证。
- **审查时结果**：确认 **12 项新缺陷（5 项 P1、7 项 P2）**，另确认 1 项历史 ISRES 缺陷。下列 RV 项均为审查基线上的可达问题；该阶段只审查和记录，后续修复与最终验收见顶部记录。
- **验证边界**：使用 `turbo-agent` Python 3.11；未读取真实 `.env`、未访问或修改 `var/assets`，未调用真实 LLM 或商业求解器。模型精度、真实网格/CFD/结构数值、商业软件进程和浏览器视觉效果不属于本轮实测结论。前端补充验证执行真实 JS，DOM 与网络使用替身。
- **证据文件**：针对性复现脚本存于系统临时目录，具体名称见各条；这些脚本不是仓库中的永久回归测试。历史问题和本轮新增问题按以下部件分别记录。

## 2026-11-12：智能体与会话——RV-01 后台结果写回破坏工作区，后续任务直接失败

- **严重度**：P1；**状态**：FIXED (2026-11-12)。
- **用户场景**：完成一项后台工程任务，再在压气机工作区提交另一项工程任务；也可先完成涡轮任务再切回压气机。
- **位置**：`src/engine_agent/web/services/background_tasks.py:242-248`；关联 `agents/session/workspace.py:74-76`、`web/services/native_state.py:111`、`orchestration/adapters/langgraph/native_graph.py:507`。
- **根因与影响**：后台把全局 `tool_results` 列表及最后一个部件的 `component_state` 回写顶层，但没有同步顶层部件语义。会话仍默认 `component_id=compressor`；下一轮收集工作区时，顶层状态覆盖了 compressor 工作区，原本按工具名索引的字典被列表替换。原生图执行 `.items()` 时崩溃；涡轮结果还会被标为压气机上下文。
- **证据**：真实 Flask、SQLite、NativeAgentWorkflow 与脚本模型连续两次请求，任务状态为 `completed` 后 `failed`，错误为 `'list' object has no attribute 'items'`。另验证下一轮 compressor 上下文包含 `TURBINE_DESIGN` 与 `turbine.geomTurbo`。脚本：`%TEMP%/engine_review_workspace_20261112.py`。
- **建议**：统一 native 会话顶层状态与部件快照的写回语义，保留各工作区的工具结果字典及真实归属；单独在 `.items()` 前做容错无法消除串部件问题。

## 2026-11-12：Web 与会话——RV-02 前台对话绕过生命周期互斥，刷新丢回复、永久删除后历史复活

- **严重度**：P1；**状态**：FIXED (2026-11-12)。
- **用户场景**：前台模型回复尚未结束时刷新/恢复会话，或者在另一个页面将该会话移入回收站并永久清空。
- **位置**：`src/engine_agent/web/services/background_tasks.py:269-279`、`:329-333`；关联 `web/blueprints/sessions.py:699-715`、`:606`、`:889`。
- **根因与影响**：新前台对话只持有自身的 conversation lock，而恢复、删除仍只检查原 execution lock。没有后台任务的会话在恢复时会通过 `registry.load()` 替换正在使用的 memory；旧请求完成后保存旧对象，下一轮又保存新对象，覆盖已完成的回复。永久清空期间，旧请求仍持有完整历史，返回后 `save_memory()` 会重新创建已删除会话。
- **证据**：真实并发 HTTP/SQLite 复现：restore 返回 200、`memory_replaced=True`；第一轮回复在持久库中先存在，第二轮结束后消失。另一次 delete/purge 均返回 200，结束前会话确已不存在；释放前台请求后，状态重新变为 `active`，原用户输入和 `FIRST_ANSWER_PRIVATE` 均重新落库。脚本：`%TEMP%/engine_review_web_20261112.py`。
- **建议**：将前台请求纳入会话恢复/删除的生命周期协调；恢复保留活跃对象，永久删除后禁止旧请求重新持久化。保留前台对话与后台工程并行这一产品要求。

## 2026-11-12：后台任务——RV-03 排队任务使用过期快照，无法承接前一任务结果

- **严重度**：P2；**状态**：FIXED (2026-11-12)。
- **用户场景**：A 正在生成方案时提交 B“评估刚生成的方案”；希望 A 完成后 B 使用新方案继续执行。
- **位置**：`src/engine_agent/web/services/background_tasks.py:76-93`、`:158`、`:198`；关联 `orchestration/adapters/langgraph/native_graph.py:429-435`。
- **根因与影响**：任务在提交时冻结整个工程状态，出队时直接执行该快照，没有合并前序任务完成的数据。各任务有独立图且初始 `history=[]`，不能从其他任务图中补齐新方案；可能追问、使用旧方案或执行失败。
- **证据**：真实图中 A 完成后 memory 已含 `NEW_A/v2`，B 的 compressor 模型输入仍为 `active_design_ref=null`、`authoritative_tool_facts=[]`。脚本：`%TEMP%/engine_review_orchestration_20261112.py`。
- **建议**：新排队任务开始时更新已完成工程上下文，保留原任务的精确参数与约束；已等待批准的任务恢复应维持原批准对象，不能一并换成最新参数。

## 2026-11-12：后台任务——RV-04 取消后续步骤会丢失已经完成的工程事实

- **严重度**：P2；**状态**：FIXED (2026-11-12)。
- **用户场景**：一个任务的第一步已经完成，第二步执行期间点击“取消后续步骤”。
- **位置**：`src/engine_agent/orchestration/adapters/langgraph/native_graph.py:698-700`；`web/services/background_tasks.py:218-219`。
- **根因与影响**：取消分支先删除整条图 checkpoint，再向外抛出取消异常；后台捕获后使用空 `result={}`。前面已完成的工具事实没有投影回会话，导致产物仍在磁盘/运行记录中，主会话却缺失结果上下文。
- **证据**：真实 HTTP/native 图中第一工具完成并写入临时 `completed.csv`，第二工具收到取消；最终 `status=stopped`、文件仍存在，但 `result.component_workspaces={}`、`memory.component_workspaces={}`、图 checkpoint 已不存在。脚本：`%TEMP%/engine_review_cancel_20261112.py`。
- **建议**：取消时先保存已完成的工具事实与产物引用，再清除可继续执行的位置；任务状态仍可为 stopped。

## 2026-11-12：前端——RV-05 工程任务在主对话期间完成后，工作区不再自动重绘

- **严重度**：P2；**状态**：FIXED (2026-11-12)。
- **用户场景**：后台任务完成时，用户正在主窗口询问其他问题；前台回复结束后查看工程方案或图片。
- **位置**：`src/engine_agent/web/static/js/app/background_tasks.js:88`、`:130-142`。
- **根因与影响**：处理中跳过工作区渲染，但轮询已经消费该任务的 `updated_at`。主对话结束后后续轮询不再调用 `applyBackgroundTaskResult()`，也没有补绘入口，因此新方案/图库仍显示旧内容，直到用户切换或刷新。
- **证据**：Node 执行真实脚本，完成结果在 `isProcessing=true` 时到达；切换为 false 再轮询，渲染调用计数仍为 0。脚本：`%TEMP%/engine_review_frontend_20261112.js`。
- **建议**：缓存需要重绘的工作区，在前台结束或后续空闲轮询时补绘，不重复通知或重置输入草稿。

## 2026-11-12：前端与后处理——RV-06 后台 B2B 云图结果没有进入聊天图片展示

- **严重度**：P2；**状态**：FIXED (2026-11-12)。
- **用户场景**：通过默认主对话入口要求对已有涡轮 CFD 结果生成二维叶高云图。
- **位置**：`src/engine_agent/web/static/js/app/background_tasks.js:74-88`；关联 `engineering/turbine/application/postprocess.py:128-160`。
- **根因与影响**：后处理工具发出任务 turn 的 `visualization_image/display_target=chat_only` 事件，并返回 `images/visualization_path`。主窗口订阅的是前台 turn；任务面板只取最新进度文本和 `_visualization_all_schemes`，既不消费这些图片事件，也不读取 `images/visualization_path` 或调用聊天图片渲染。任务成功但云图不会按设计自动显示。
- **证据**：核对真实后处理输出合同；把同结构结果交给真实前端脚本，聊天图片与图库图片调用数均为 0。脚本：`%TEMP%/engine_review_frontend_20261112.js`。本条未运行 CFD-Post，也不声称验证了图片数值。
- **建议**：任务结果按实际图片合同和 `display_target` 投影，恢复聊天专用图片显示并去重；不要将聊天专用云图一律塞入几何图库。

## 2026-11-12：压气机设计——RV-12 可选设计 ID 的默认值冲突，正常生成无法发布

- **严重度**：P1；**状态**：FIXED (2026-11-12)。
- **用户场景**：要求生成压气机方案，模型按正式 schema 填写性能目标，省略可选内部字段 `design_task_id`。
- **位置**：`src/engine_agent/engineering/compressor/design/tool.py:59-61`；关联同部件 `run_lifecycle.py:1477-1480`、`:762-763`，以及 `orchestration/adapters/langgraph/native_graph.py:360-361`。
- **根因与影响**：受管 Run 先以 `context.execution_id` 作为默认设计 ID；实际设计工具却通过 `design_task_id_for_execution()` 派生另一个 ID。数值生成及 CSV 写入后，生命周期发现结果 ID 与受管 Run 不匹配，拒绝发布。原生图直接调用正式工具，没有旧执行器显式补齐 ID 的步骤。
- **证据**：真实容器、registry、SQLite、Run 生命周期、设计服务与 CSV writer，仅替换模型生成/预测计算，正式调用得到 `ValueError: design result task_id does not match the managed run identity`，Run 为 `failed`，发布 Artifact 数量为 0。脚本：`%TEMP%/review_compressor_design_identity_20261112.py`。
- **建议**：在分配 Run 前统一确定设计 ID，让工具和持久化使用同一身份；验证 schema 声明可选的内部字段省略后仍可完成正常业务。

## 2026-11-12：压气机特性线——RV-07 非默认入口工况未传入特性点，曲线与设计点不一致

- **严重度**：P1；**状态**：FIXED (2026-11-12)。
- **用户场景**：修改入口总压/总温完成设计点 CFD，再计算同一方案的特性线。
- **位置**：`src/engine_agent/engineering/compressor/characteristic/service.py:1322-1325`；`characteristic/adapter_windows.py:210-240`。
- **根因与影响**：特性线优先选择资产 seed CCL，适配器只覆盖背压、转速、迭代及湍流设置，没有继承设计点私有 CCL 的入口条件，也没有应用有效入口配置。设计点与特性点可能在不同入口条件下计算，却形成同一条性能曲线。
- **证据**：隔离 Settings 设为 0.8 atm/320 K，设计点渲染得到 0.8/320；真实特性线适配器交给替身 CfxRunner 的 CCL 却保持 seed 的 0.4 atm/251 K。在启动边界前记录并停止，没有启动 CFX。脚本：`%TEMP%/review_compressor_characteristic_20261112.py`。
- **建议**：从来源运行的已发布私有 CCL 继承有效入口工况，或通过统一工况渲染明确传递；每个特性点仅修改本次扫描的变量。

## 2026-11-12：涡轮结构——RV-08 使用特性线结果代替设计点载荷计算结构强度

- **严重度**：P1；**状态**：FIXED (2026-11-12)。
- **用户场景**：一个涡轮 CFD 运行同时拥有设计点和特性线结果，随后执行热—离心结构计算。
- **位置**：`src/engine_agent/engineering/turbine/adapters/outbound/engineering_io.py:69`、`:81`。
- **根因与影响**：结构适配器对 `cfd/**/*.res` 排序后直接取第一项；`characteristic` 目录排序早于 `solve/design_point`。传入结构程序的温度/压力载荷来自特性点，结果仍可能成功发布，违背“读取设计点流场载荷”的合同。
- **证据**：在临时运行目录同时建立两类结果，原生适配器传入结构入口的 `--res` 为 `cfd/characteristic/cases/speed-100-pressure-m5000/char_001.res`。只替换结构程序入口，没有运行求解器。
- **建议**：复用同文件已有 `resolve_cfd_result()` 的设计点优先与歧义拒绝逻辑，避免依赖目录排序。

## 2026-11-12：涡轮结构——RV-09 正式结构工具未验证来源运行的会话和有效性

- **严重度**：P2；**状态**：FIXED (2026-11-12)。
- **用户场景**：在会话 B 对会话 A 的 run ID 请求结构分析。
- **位置**：`src/engine_agent/engineering/turbine/application/structural.py:29-39`、`:94`。
- **根因与影响**：处理器读取 source record 后，未检查当前会话、涡轮 CFD 类型或可用状态，直接进入工程边界并在当前会话发布派生结果。正式输入接受 `run_id`，工具已向 native simulation 专家暴露，没有显式跨会话复用授权参数。
- **证据**：真实容器/SQLite/ToolRegistry 中，foreign 会话传 owner 的 running run，得到 `success`，工程替身被调用，派生 run 属于 foreign。对照同模块 B2B 入口已执行 session/kind/status 校验。
- **建议**：在分配新结构 run 前验证来源归属、类型和可用状态；与现有 B2B 入口使用一致的来源规则。

## 2026-11-12：涡轮结构——RV-10 同一 CFD 来源无法再次执行结构分析

- **严重度**：P2；**状态**：FIXED (2026-11-12)。
- **用户场景**：首次结构分析完成后修改转速，再对同一来源分析；或者失败后重新执行。
- **位置**：`src/engine_agent/engineering/turbine/application/structural.py:33-39`；关联 `agents/session/repository.py:145-146` 的唯一约束。
- **根因与影响**：每次沿用来源的设计任务、方案和版本，并使用默认 attempt=1，第二次命中相同 session/design/kind/attempt 唯一键，尚未进入求解就失败。
- **证据**：正式工具第一次 60000 rpm 成功，第二次 65000 rpm 抛出 `ValueError: 同一设计版本、kind 与 attempt 已存在 run`；工程边界调用次数没有增加。
- **建议**：区分新的分析执行与失败重试，分配合法的新运行身份/attempt，保留两次参数和来源记录。

## 2026-11-12：涡轮特性线——RV-11 停止入口扫描错误目录，未向活动工况发送停止命令

- **严重度**：P2；**状态**：FIXED (2026-11-12)。
- **用户场景**：涡轮正在计算特性线时点击停止仿真。
- **位置**：`src/engine_agent/engineering/turbine/adapters/outbound/solver_stop.py:40`；实际目录见 `engineering/turbine/full_pipeline.py:952-955`、`:1062`。
- **根因与影响**：停止仅扫描 `cfd/solve/**/*.dir`，特性点实际位于 `cfd/characteristic/cases/<condition_id>/*.dir`。活动求解不会收到停止命令；如果存在旧设计点目录，还可能只对旧句柄发出命令。
- **证据**：正式 characteristic run 使用真实工作目录结构，正式停止工具返回 `partial`、`matched_stop_handles=0`，停止边界调用次数为 0。
- **建议**：按运行类型及活动工况定位停止对象，避免把历史设计点句柄当作当前工况。
- **RV-08～11 共同复现脚本**：`%TEMP%/engine_agent_review_other_components_20261112.py`。所有工程入口/停止命令均为替身；上述证据不表示真实商业进程已经启动或停止。

## 2026-11-12：压气机优化——历史 ISRES 硬约束缺陷已修复

- **严重度**：P2；**状态**：FIXED (2026-11-12)，历史问题，本轮不算新增。
- **位置**：`src/engine_agent/engineering/compressor/optimization/pymoo_runner.py:55-66`。
- **用户场景与证据**：在当前 Windows 指定 ISRES 和 hard 约束时，实际 pymoo Cython stochastic ranking 抛出 `Buffer dtype mismatch, expected 'long' but got 'long long'`。正式工具 schema 接受 isres，handler 可到达该分支；全量测试中对应参数用例再次失败。
- **范围**：缺陷只精确确认到硬约束排序路径，不能说所有 ISRES 均不可用；默认 soft 路径绕开该约束分支。
- **建议**：修复当前 Windows/依赖组合中该原生函数的 dtype 兼容问题，并保留真实排序验证。

## 2026-11-12：验证基线——8 个失败的归类及未确认项

- **执行命令**：`C:\Users\DTRC-ZXL\miniconda3\envs\turbo-agent\python.exe -m pytest -q --ignore=tests/external`。
- **结果**：**1940 passed、8 failed、9 skipped、3 deselected、1 warning，139.88 秒**。仅执行一次全量；后续仅对未覆盖风险做针对性复现。
- **最新变更的三项基线同步问题**：`test_0_2_goldens.py::test_golden_files_are_canonical_utf8_json`（web_api_matrix.json 键顺序不规范）、`test_web_route_and_method_golden`（web_http.json 漏掉四个新路由）、`test_web_services.py::test_factory_registers_six_real_blueprints_and_injected_extensions`（仍断言 26，实际 30）。这三项需同步接口合同，不等同于三个运行时产品缺陷。
- **五项既有失败**：前端旧 performance 节点断言、燃烧室旧推荐语断言、CFX 收敛预期差异、ISRES 硬约束 dtype、Viewer extract_surface FutureWarning。前两项属于旧断言；ISRES 见上；CFX 收敛判断需要明确配置阈值与预期，尚未由本轮证明产品算法错误；Viewer 是严格警告策略触发，不能据此声称生产渲染必然失败。
- **跳过与排除**：9 个跳过与当前 Windows 符号链接权限相关，3 个资产测试由项目规则排除；`external` 套件未运行。
- **有意排除的候选**：单次 native 压气机设计“没有内存登记所以方案表必空”的推断被现有 artifact 重建逻辑反证；统一文档中的核数/轮数与部分代码不同，未仅凭 README 判错；执行完成与工程验收通过是不同字段，未把两者差异直接算 bug。总体性能、燃烧室相关已审查路径未取得新的确认缺陷，这不代表其数值及商业链路已全面验收。


## 2026-11-11：修复验收｜CR-01～11 已完成，保留 5 项既有测试失败

- **修复状态**：本轮 11 项缺陷均已修复并通过对应隔离回归；下方保留原始触发、定位与复现证据，各条状态更新为 FIXED。实现与分组测试见 DevLog 本日记录。
- **用户确定的行为**：模型异常后的消息作为新指令，保留已完成事实并结束旧待执行链；部分完成以独立 partial 状态贯通 HTTP、SQLite、SSE 和前端。范围为 11 项与相关测试，不清理所有历史失败。
- **全量对照**：`turbo-agent` 执行一次 `python -m pytest -q --ignore=tests/external --tb=short`，原始结果为 **1929 passed、10 failed、9 skipped、3 deselected、1 warning，135.25 秒**，日志 `%TEMP%/engine_agent_fixes_pytest_20261111.log`。
- **全量后的针对性收口**：其中 5 项本次相关失败已修复并分别定向通过：golden JSON 改为规范 UTF-8/LF；partial 前端签名断言更新；CFD 监控验证当前 Run 私有 DEF；缺失 DEF 在复制前明确报错并释放句柄；性能投影测试补齐最小迭代配置，保留原数值和来源断言。未重复运行全量；收口后的有效剩余失败集合与原基线中的以下 5 项一致，无已知新增失败。
- **剩余历史失败（不在本轮修复范围）**：
  - `tests/test_frontend_assets.py::test_sidebar_config_is_collapsed_while_agent_hierarchy_and_logs_remain_visible`：仍断言旧 `node-component-performance` 节点。
  - `tests/test_frontend_assets.py::test_combustion_workspace_renders_candidate_table_and_multi_geometry_gallery_contract`：仍断言旧燃烧室推荐语。
  - `tests/unit/test_cfx_adapters.py::test_main_solve_assesses_convergence_even_when_dashboard_is_disabled`：实际 `converged` 与预期 `not_converged` 的既有阈值分歧。
  - `tests/unit/test_pymoo_optimization.py::test_each_pymoo_algorithm_runs_vectorized_and_keeps_initial_seed[isres]`：Windows 编译扩展 `long/long long` dtype 不匹配。
  - `tests/unit/test_viewer_layers.py::test_structural_facade_preserves_parsing_stats_defaults_and_rendering`：PyVista `extract_surface` algorithm 的 FutureWarning。
- **覆盖与限制**：新增验证包含连续追问/确认/重开、失败后新指令、正式严格工具输入、partial 全链路、图删除失败保留、五类 run 停止、异会话停止拒绝、无害父子进程超时及三次受管 CFD Run 复用。9 项跳过均为符号链接权限；3 项资产相关排除。未运行真实 LLM、商业求解器或模型数值精度验收，未修改本机资产、提交或推送。

## 2026-11-11：全面 Code Review｜范围、结果与验证边界

- **审查基线**：`3d296e4`，EngineAgent `0.3.0`；审查开始时工作区无改动。本次审查当前实现，不限于最近一次 diff。
- **范围**：四路并行阅读生产原生图、应用层、工具注册、会话与数据库、Web/API/前端、压气机设计/优化/工程链、总体/涡轮/燃烧室、Viewer、进程与产物管理。沿生产调用链核查，未把仅存在于兼容规划器的问题直接判为新 Web 缺陷。
- **确认结果**：下列 **11 项新增缺陷（6 项 P1、5 项 P2）**；每项包含用户触发场景、代码位置和复现证据。P1 应优先修复；P2 为随后处理的明确功能/状态/隔离问题。本次未修改业务代码。
- **测试基线**：在 `turbo-agent` Python 3.11 执行一次 `python -m pytest -q --ignore=tests/external --tb=short`，结果 **21 failed、1875 passed、9 skipped、3 deselected、1 warning，127.81 秒**。完整日志：`%TEMP%/engine_agent_review_pytest_20261111.log`。
- **失败归因**：15 项仍向新 Web runner 注入旧 `Workflow`/`CompiledStateGraph`，在缺少 `run_turn` 处失败，没有验证到原来的业务断言；2 项前端静态断言仍针对旧节点/提示语；1 项原生图多次确认失败对应 CR-01；其余 3 项为既有 ISRES dtype、CFX 收敛阈值断言和 Viewer FutureWarning。测试基线目前不能作为完整的生产回归门禁，需迁移测试接线并保留原业务场景，不能简单删除失败测试。
- **历史问题复核**：Windows ISRES 仍出现 `Buffer dtype mismatch, expected 'long' but got 'long long'`（`pymoo_runner.py:62`）；CFX 测试仍实际得到 `converged` 而断言 `not_converged`，需核对预期阈值；Viewer 仍因未显式指定 `extract_surface` 的 algorithm 触发 FutureWarning。历史涡轮流量桥接问题只找到兼容执行链引用，本次未证明原生生产链仍受影响，不计入新增清单。
- **验证边界**：未启动商业求解器，未调用真实 LLM/网络，未读取真实 `.env` 或模型资产；数据库、工程替身和进程树实验均使用系统临时目录。9 项跳过来自本机符号链接权限，3 项为资产相关排除。数值模型精度、真实软件许可证及整条真实仿真链不在本次已验证范围。
- **历史结论更正**：下方本日“原生思考、层级交接及恢复问题已修复”中关于逐次求解确认已通过的结论，被 CR-01 在当前基线的复现推翻；不据此否定其他已验证的修复。

## 2026-11-11：编排｜CR-01 第二次追问或求解确认触发状态冲突

- **严重度**：P1；**状态**：FIXED（2026-11-11，连续追问、两次求解确认及重开回归通过）。
- **触发与影响**：总师先追问流量，用户回答后再追问压比，用户第二次回答时失败；逐次批准两个仿真也受影响，第一个任务可能已经执行，后续无法继续。
- **位置**：`src/engine_agent/orchestration/adapters/langgraph/native_graph.py:440-441`，关联 `GraphState.request` 的 LastValue 通道定义。
- **根因**：外层 chief 节点尚未完成时，每次恢复均通过 `Command(resume=..., update={"request": request})` 更新同一个未定义 reducer 的通道；同一外层 step 的第二次恢复产生重复写入。
- **证据**：纯脚本模型连续两次 `ask_user` 得到 `turn1 waiting=True`、`turn2 waiting=True`、`turn3 InvalidUpdateError: At key 'request': Can receive only one value per step`。现有 `tests/unit/test_native_graph.py::test_multiple_solver_calls_confirm_without_duplicate_execution` 在全量与隔离运行均失败，排除测试串扰。
- **建议**：调整恢复时的状态更新方式，使同一节点多次中断可恢复；保留已完成工具结果，避免通过重跑整个节点重复执行工程动作。

## 2026-11-11：编排｜CR-02 模型异常后的新请求被丢弃，实际续跑旧任务

- **严重度**：P1；**状态**：FIXED（2026-11-11，新指令接收及已完成事实保留回归通过）。
- **触发与影响**：第一轮要求生成压气机时模型服务异常，下一轮用户改为只解释涡轮知识；系统记录新请求，却把旧任务再次交给模型。新的任务限制或禁止执行指令可能失效。
- **位置**：`src/engine_agent/orchestration/adapters/langgraph/native_graph.py:427-430`、`:441`。
- **根因**：仅用 `snapshot.next` 判断是否需要 `Command(resume)`；它也包含异常退出后未完成的节点。无真正 interrupt 时，新消息既未加入 messages，也无人消费 resume 值。
- **证据**：第一轮输入 `OLD: generate a compressor` 并注入 `provider unavailable`；第二轮输入 `NEW: explain turbine physics only`。模型看到的用户消息仍只有 OLD，而返回状态 `user_input` 已是 NEW。
- **建议**：区分等待用户的 interrupt 与失败节点；异常后的新消息必须进入真实模型上下文，重试旧任务也必须遵守新一轮输入。

## 2026-11-11：编排｜CR-03 工程工具全部失败仍被持久化为成功

- **严重度**：P2；**状态**：FIXED（2026-11-11，成功/部分完成/失败及 HTTP、持久化、SSE、恢复一致性回归通过）。
- **触发与影响**：唯一工程工具失败，专家和部件交接均返回 failed，总师文本也说明失败；API、会话状态和完成事件却显示任务成功，前端与自动化调用方无法依赖结构化结果判断任务成败。
- **位置**：`src/engine_agent/orchestration/adapters/langgraph/native_graph.py:469-480`（尤其 `:475`）；`src/engine_agent/application/turns/handle_chat_turn.py:353-362`。
- **根因**：图输出固定设置 `error_message=None`，未把最终工程失败投影到应用状态；应用层仅据该字段决定 `failed/succeeded`。
- **证据**：经真实 Flask `/api/chat`，唯一几何工具抛 `ValueError("missing geometry")`，两层 HandoffResult 均 failed；返回 `workflow_status=completed`、`error=null`，SQLite `turn.status=succeeded`，但 checkpoint 中工具事实 `status=error`。HTTP 200 本身不是本条问题，错误在完成状态。
- **建议**：根据本轮最终工程结果投影工作流成败，并保留具体失败事实；不要直接汇总全部历史错误，否则会污染后续成功轮次。

## 2026-11-11：编排与前端｜CR-04 总师看不到用户选定的部件工作区

- **严重度**：P2；**状态**：FIXED（2026-11-11，总师工作区上下文及显式部件指令优先规则回归通过）。
- **触发与影响**：用户切换到涡轮或燃烧室工作区后输入“按默认参数生成设计”，总师无法获得所选部件，只能猜测或再次询问，工作区选择无法提供 README 承诺的上下文。
- **位置**：`src/engine_agent/orchestration/adapters/langgraph/native_graph.py:398-400`。
- **根因**：`workspace_component_id` 虽进入 request，chief 调用仅传 `messages`，system prompt 也没有注入当前工作区。
- **证据**：两个新会话分别设置 `workspace_component_id=turbine/combustion`，输入相同请求；记录到的 chief 全部模型消息逐字相同：`turbine_vs_combustion_model_inputs_identical=True`。
- **建议**：为总师提供当前工作区及必要的当前设计引用；部件选择作为上下文，不应覆盖用户明确指定的其他部件。

## 2026-11-11：会话与存储｜CR-05 永久删除未清理原生图，旧对话仍进入新请求

- **严重度**：P1；**状态**：FIXED（2026-11-11，全部 namespace/writes 清除、回收站恢复、失败保留与 CLI 清理回归通过）。
- **触发与影响**：删除会话并清空回收站后，界面和业务库显示已删除，但独立图数据库保留原始对话；复用同一 session ID 时，旧消息重新发送给模型。永久删除语义失效，也留下不可由会话列表管理的图数据。
- **位置**：`src/engine_agent/web/blueprints/sessions.py:638-650`；底层 `src/engine_agent/agents/session/repository.py:1591-1597`。
- **根因**：清空回收站只删除业务库、文件和内存缓存，没有删除 `agent_graph.sqlite3` 中对应的 thread；新请求按同一 session ID 读取旧图状态。
- **证据**：真实 Flask 调用 `/api/chat` → `DELETE /api/sessions/<id>` → `DELETE /api/sessions/trashed` 均返回 200。随后 `session_exists_after_purge=False`、`graph_exists_after_purge=True`；相同 ID 的新聊天模型输入仍包含旧 `PRIVATE-DESIGN-123` 及旧 AI 回答。
- **建议**：把独立图 thread 纳入永久删除生命周期及其失败处理；回收站的可恢复删除应保留恢复所需信息，永久清除则不能继续残留该上下文。

## 2026-11-11：Web 与工程控制｜CR-06 网页停止接口拒绝涡轮和燃烧室运行

- **严重度**：P2；**状态**：FIXED（2026-11-11，五类 run 分派、跨部件精确停止、nullable timeout 和确认状态回归通过）。
- **触发与影响**：用户在仿真卡片点击提前结束涡轮 CFD、涡轮特性线或燃烧室 Fluent；前端发送正式 run ID，但 API 报无活动任务，停止逻辑没有被调用。
- **位置**：`src/engine_agent/web/blueprints/simulation.py:114-128`，关联 `:54-56`；前端 `src/engine_agent/web/static/js/app/visualization.js:2162-2171`。
- **根因**：路由只接受 `kind in {"cfd", "characteristic"}`，拒绝已注册的 `turbine_simulation`、`turbine_characteristic`、`combustion_simulation`；后续调用也固定为 compressor 的停止工具。仅放宽 kind 检查仍不足以完成部件分派。
- **证据**：临时真实 SQLite/RunManager 创建同一活动会话下四类 running run，注入记录调用的停止替身：`cfd -> 202/handler_called=True`；上述三类均为 `409/handler_called=False`，未启动求解器。
- **建议**：按 run 的组件和类型分派对应停止服务，同时保留会话归属、精确 run 和 scheme 校验。

## 2026-11-11：压气机与进程｜CR-07 CFD 超时只杀 launcher，子进程继续运行

- **严重度**：P1；**状态**：FIXED（2026-11-11，无害父子进程树、CFD 与特性线超时路径回归通过）。
- **触发与影响**：CFD 超过配置时限，系统返回超时并认为命令已终止，但 launcher 启动的计算子进程仍可能占用 CPU、许可证并继续写结果；后续任务可能与残留求解器同时运行。
- **位置**：`src/engine_agent/platform/process.py:295-309`；生产调用 `src/engine_agent/engineering/compressor/cfd/step_solve.py:663-668`。
- **根因**：超时分支走 `RunningCommand.wait()`，仅对父 Popen 调用 terminate/kill，没有使用已有的进程树终止能力；正常用户停止走另一条清理路径，不能覆盖超时。
- **证据**：用无害 Python launcher 启动 Python child，设置 `timeout=0.5`。返回 `timed_out=True`、`terminated=True`、`launcher_running=False` 后，child 仍继续运行并写出 marker。该实验只证明平台进程树行为及 CFD 的调用路径，未启动真实 CFX。
- **建议**：工程命令超时必须复用包含子进程树确认的终止流程，并在确认清理后再报告终态。

## 2026-11-11：压气机 CFD｜CR-08 强制重算未应用新的出口压力与迭代次数

- **严重度**：P1；**状态**：FIXED（2026-11-11，三次受管 Run 的私有 DEF/CCL、实际参数与源文件不变回归通过）。
- **触发与影响**：已有 CFD 结果后，用户改变出口压力和迭代上限并要求强制重算。新 run 和返回 config 显示新参数，实际求解仍消费旧 CCL，产生与用户要求工况不符的结果。
- **位置**：`src/engine_agent/engineering/compressor/cfd/stage.py:162-164`；参数仅在 `:227-235` 的 mesh/pre 步骤生效。
- **根因**：有 def/res 时 `force_recalculate=True` 从 solve 开始，跳过更新边界与求解设置的 mesh/pre；solve 不接收新的 `outlet_pressure/max_iterations`。
- **证据**：临时 Settings + SQLite + RunManager 发布旧 CFD，调用正式 runtime-bound `cfd_simulation_tool`，参数 `force_recalculate=True, outlet_pressure=3, max_iterations=200, target_task=solve`，仅以记录器替代工程 steps。确认生成了不同的新 run，但 solver 收到旧 CCL `pressure=1.8, iterations=100`，返回 config 却为 `3/200`。
- **建议**：复用网格时仍需根据本次输入更新求解边界和迭代设置；执行配置与返回的实际配置必须一致。

## 2026-11-11：压气机 CFD｜CR-09 再次求解可能选中模板 _base.def

- **严重度**：P1；**状态**：FIXED（2026-11-11，正式引用、模板排除、旧 token、歧义拒绝与会话隔离回归通过）。
- **触发与影响**：正常 CFD solve 目录同时含 `<case>.def` 和 `<case>_base.def`，后续复用已有结果重算时选择到模板定义，可能因缺少匹配 CCL 失败，或按错误的网格/配置求解。
- **位置**：`src/engine_agent/engineering/compressor/cfd/stage.py:110-114`；模板与最终定义同时生成于 `src/engine_agent/engineering/compressor/cfd/step_mesh.py:125-132`。
- **根因**：遍历目录时让最后一个 `.def` 覆盖 `def_path`，没有识别模板和正式求解定义；正确性依赖目录枚举顺序。
- **证据**：按正常输出集合创建并发布旧 CFD，本机目录枚举为 `case.ccl, case.def, case.res, case_base.def`。经真实受管新 run 的强制求解路径，记录到实际使用 `case_base.def`，配对 CCL 为 `None`。不是仅对状态 helper 的推断。
- **建议**：从明确的求解产物引用解析正式 def/CCL 对，至少排除模板定义；不要以枚举顺序决定求解输入。

## 2026-11-11：燃烧室｜CR-10 性能已判无效仍返回成功和结果可用

- **严重度**：P2；**状态**：FIXED（2026-11-11，核心文件齐全仍拒绝无效性能、保留诊断产物回归通过）。
- **触发与影响**：后处理检测到质量不平衡超过 1%、报告值缺失或效率越界，已经写出 `performance_status=invalid`，正式仿真工具仍返回 SUCCESS 和“结果可用”，误导后续性能判断。
- **位置**：`src/engine_agent/engineering/combustion/fluent_runner.py:695-702`；上层 `src/engine_agent/engineering/combustion/application/simulate.py:133`、`:156-158`。
- **根因**：最终成功条件只检查求解、探针和后处理是否完成，未纳入后处理明确给出的性能有效性；上层直接根据 `result.succeeded` 报告成功。
- **证据**：成功进程/探针替身配合实际后处理返回契约 `performance_status=invalid, invalid_reasons=[mass_imbalance_exceeds_1pct]`，输出同时为 `succeeded=True`、`execution_status=succeeded`、`performance_status=invalid`。未实际运行 Fluent。
- **建议**：保留诊断和可视化产物，但无效性能应明确标为 partial/error 或独立不可用状态，避免将执行完成等同于性能结果可用。

## 2026-11-11：燃烧室｜CR-11 停止工具忽略会话归属

- **严重度**：P2；**状态**：FIXED（2026-11-11，同会话停止及异会话/异组件/缺失 repository 无副作用回归通过）。
- **触发与影响**：另一会话引用已有燃烧室 run ID，经正式停止工具可设置该 run 的停止信号；存在真实进程时，底层还会终止其进程树。会话间混用 run ID 会误停别的任务。
- **位置**：`src/engine_agent/engineering/combustion/application/stop.py:19-20`。
- **根因**：处理函数直接 `del context`，只凭用户提供的 run ID 访问应用共享的 CombustionRuntime；只校验 ID 格式，没有查询 run 的会话归属和组件类型。
- **证据**：在临时容器注册目标 run 的 FluentProcessScope，从 `session_id=other-session` 经正式 `container.invoke_registered_tool()` 调用，得到 `status=stopped, matched=True, foreign_token_set=True`。实验只设置停止 Event，没有终止真实工程进程。直接工具入口也可达，独立于 CR-06 的网页路由缺陷。
- **建议**：停止前核验 run 存在、属于 `context.session_id` 且为燃烧室仿真；不匹配时不得修改取消 token 或进程。

## 2026-11-11：Code Review｜隔离复现材料与修复顺序

- 编排 CR-01～04：`%TEMP%/engine_agent_review_orchestration_20261111.py`；各场景已分别执行，汇总脚本由已执行片段整理，未为重复增加信心再跑一遍。
- 会话 CR-05：`%TEMP%/engine_agent_review_lifecycle_20261111.py`。
- 停止 API CR-06：`%TEMP%/engine_agent_review_stop_20261111.py`。
- 压气机 CR-07～09：`%TEMP%/engine_agent_review_compressor_20261111.py`；CR-08 的记录器在启动求解前主动返回 error，只验证实际传入的旧 CCL 与返回的新 config，不声称完成真实数值求解。
- 燃烧室 CR-10～11：`%TEMP%/engine_agent_review_20261111_components/proof_components.py`。
- 复现统一使用 `C:/Users/DTRC-ZXL/miniconda3/envs/turbo-agent/python.exe`，设置 `PYTHONPATH=src`；临时路径不是发布依赖。压气机复现细节见 CR-07～09，均为替身或无害 Python 进程。
- **建议顺序**：先修复多次恢复/失败后新输入（CR-01、02），再处理超时进程清理、DEF 选择和实际 CFD 工况（CR-07～09），同步补齐永久删除（CR-05）；随后处理其余 P2，并迁移仍使用旧接口的回归测试。每项只补能捕获该根因的必要验证。

## 2026-11-11：编排与模型｜原生思考、层级交接及恢复问题已修复

- **已修复**：快速模式和深度模式均经过真实模型；移除 Web 规则预分类及模型失败规则回退。总师专家仅处理 performance，部件请求先委派对应角色。
- **已修复**：官方 DeepSeek 集成出站丢弃 `reasoning_content`、深度模式拒绝强制 `tool_choice`；在接入层修正并通过 7 项 HTTP 协议合同。
- **已修复**：模型单次返回多个调用时，使用官方 middleware 要求逐个选择；避免 `max_concurrency=1` 对嵌套流式图造成死锁。结构化交接遗漏时补报告，不重跑已完成工具。SQLite 关闭/重开后追问、逐次求解确认与取消已验证。
- **证据**：图合同 10 项分批通过；真实 DeepSeek 八类场景经修复后全部通过，见 `var/migration/native_semantics_20261111_passed.json`。跨部件的原始工具事实和用户追问补齐的完整参数均原值保留。

## 2026-11-11：压气机与展示｜完整参数、二维 span 与产物恢复已修复

- **已修复**：完整参数请求直接生成几何，展示消费既有几何；“二维”和参数中的 `span` 不再经旧正则误判为 CFD 后处理。已有结果 B2B 工具无隐式补求解路径。
- **已修复**：跨 Run 展示结果带原始本地 `geomturbo_path` 导致产物发布失败，改为保留受管理几何 Artifact 引用。
- **已修复**：页面刷新恢复图片但丢协作时间线，恢复接口和前端已补回原生阶段日志及完成状态。
- **真实验证**：浏览器完整参数请求只产生一次几何 Run 和一次展示 Run，二维/子午面、全周图和 3D 交互可用；重启后端并刷新后恢复。截图见 `var/native-ui-3d.png`、`var/native-ui-restored.png`。未启动商业求解器。

## 2026-11-11：涡轮与燃烧室｜展示边界和能力表述已修复

- 涡轮展示只接受已有几何；已有结果 B2B 不补启动求解；明确指定不存在的 CFD 来源不再回退其他结果。几何目录复用必须具备通过的质量清单。
- 燃烧室设计入口如实声明库选型，库 STEP 导出与展示分别提供；不再对外声称已有参数化生成、代理评估或优化算法。
- 新工程集成 7 项及相关既有合同通过；商业 CFD/结构/Fluent 实际求解未验收。此前 BugLog 的其他历史问题不因本次改造自动标为修复。

> 按部件分组记录。最新条目置顶；同一次测试的条目按「部件 → 严重度」排序。
> 2026-09-08 之前的 9 条历史记录已按要求清空，如需回溯见 Git 历史。

## 2026-09-08：全面测试（8 路并行探测 + 独立复核）

- **测试方式**：8 路并行探测（意图路由规划 / Web API / 会话持久化 / Run-Artifact 产物 / 工程数值边界 / 前端 JS 模板 / 既有测试基线 / 可视化视觉审查），每条发现再由独立复核员自己重跑复现、尝试证伪。
- **结果**：原始发现 41 条 → 去重 35 条 → 复核后保留 35 条；其中 0 条被证伪，33 条 CONFIRMED，2 条 PARTIAL（已收窄表述）。
- **环境**：`PYTHONPATH=src` + conda 环境 `turbo-agent`（Python 3.11）；未启动任何商业求解器，未改动仓库源码，临时脚本仅写系统临时目录。
- **复核约定**：CONFIRMED = 复核员独立复现一致；PARTIAL = 缺陷真实但原描述有偏差，条目内已注明收窄后的结论。

## 2026-09-08：路由｜/api/chat 不校验会话状态，可向回收站/已归档会话继续写入，数据最终被清除

- **严重度**：P2　**复核**：CONFIRMED
- **现象**：对已移入回收站（trashed）或已归档（archived）的会话继续发消息，turn 正常执行并写入 memory/turn/checkpoint，但 save_memory 会保留原 status（trashed/archived），该会话不出现在默认会话列表；清空回收站后这些新写入的对话与记录被级联删除。
- **根因**：src/engine_agent/web/controllers/chat.py:29-83 未在构建 ChatTurnCommand 前检查会话 status；src/engine_agent/agents/session/repository.py:939-953 的 UPDATE 用 `status or row["status"]` 无条件保留既有状态；restore 路由（web/blueprints/sessions.py:705）只拒绝 trashed，archive 后可继续写。
- **涉及位置**：src/engine_agent/web/controllers/chat.py:29-83; src/engine_agent/agents/session/repository.py:939-953
- **影响**：多标签页或 API 客户端对已回收/已归档会话继续提问时，助手有正常回复，但对话在会话列表中不可见，且清空回收站后连同新内容被永久删除——静默数据丢失。
- **证据**：

```text
代码：web/controllers/chat.py 与 application/turns/handle_chat_turn.py 全程无 get_session_status/get_session_metadata 校验（全仓仅 sessions.py:702 restore 与 monitor_activation.py:100 校验）；repository.py:942-948 UPDATE `status = ?` 传入 `status or row["status"]`，status=None 时保留 trashed。
实测（t16_trashed_write.py）:
  trash: True status: trashed
  status after write: trashed
  turn persisted: True
  checkpoint stage: terminal
  default list (active) contains session: False
  conversation_count now: 2
  purge: True -> data gone: True True
```

- **复现**：

C:/Users/DTRC-ZXL/miniconda3/envs/turbo-agent/python.exe C:/Users/DTRC-ZXL/AppData/Local/Temp/engine_agent_audit/t16_trashed_write.py（先 trash_session，再模拟一轮 chat 的 save_memory+begin_turn+save_checkpoint，最后 purge）。


## 2026-09-08：路由｜/api/chat 对 falsy 非字符串 planning_mode 静默降级为 deep

- **严重度**：P3　**复核**：CONFIRMED
- **现象**：planning_mode 传 0、false、[]、{}、"" 等 falsy 非字符串时，接口返回 200 且把会话 planning_mode 置为 "deep"，而不是按“非法 planning_mode”返回 400；只有非空非法字符串（如 "turbo"）才会 400。
- **根因**：src/engine_agent/orchestration/adapters/langgraph/state.py:24 `normalized = str(value or DEFAULT_PLANNING_MODE)` 把任何 falsy 值折叠成默认 "deep"；src/engine_agent/web/controllers/chat.py:47 只排除 None，于是 falsy 非字符串绕过了类型校验。
- **涉及位置**：src/engine_agent/orchestration/adapters/langgraph/state.py:24
- **影响**：客户端类型写错不会被发现，任务被静默按 deep 模式执行，结果与预期策略不符且无任何告警。
- **证据**：

```text
实测：
planning_mode=0     -> 200 planning_mode='deep'
planning_mode=False -> 200 planning_mode='deep'
planning_mode=[]    -> 200 planning_mode='deep'
planning_mode={}    -> 200 planning_mode='deep'
planning_mode=''    -> 200 planning_mode='deep'
planning_mode='turbo' -> 400 {"error":"planning_mode must be deep or fast"}
```

- **复现**：

python -c "import sys; sys.path.insert(0,r'C:/Users/DTRC-ZXL/AppData/Local/Temp/engine_agent_audit'); from harness import build_app; app,_,_,_=build_app(); c=app.test_client(); r=c.post('/api/chat', json={'message':'hi','session_id':'pm','planning_mode':0}); print(r.status_code, r.get_json()['planning_mode'])"


## 2026-09-08：路由｜静态路由 /api/sessions/trashed 遮蔽 DELETE /api/sessions/<session_id>，名为 trashed 的会话无法删除

- **严重度**：P3　**复核**：CONFIRMED
- **现象**：创建 session_id 恰为 "trashed" 的会话后，DELETE /api/sessions/trashed 命中的是“清空回收站”接口（要求 confirm=purge_all_trashed_sessions），返回 400 confirmation_required，会话仍留在列表中且无法通过公开接口删除。
- **根因**：src/engine_agent/web/blueprints/sessions.py:602 注册了静态 DELETE 规则 /api/sessions/trashed，与 sessions.py:862 的 /api/sessions/<session_id> DELETE 规则在方法与路径前缀上冲突，Flask 优先匹配静态规则，导致该 session_id 永远命中清空回收站而非删除会话。
- **涉及位置**：src/engine_agent/web/blueprints/sessions.py:602,862
- **影响**：客户端可自行指定 session_id（如 /api/sessions/save、/api/chat 的 session_id 字段），一旦取到 "trashed" 该会话即无法删除，长期占用磁盘且无法从 UI/API 清理。
- **证据**：

```text
实测：
POST /api/sessions/save {"session_id":"trashed"} -> 200
GET  /api/sessions -> sessions=["trashed"]
DELETE /api/sessions/trashed {"confirm":"trashed"} -> 400 {"confirm":"purge_all_trashed_sessions","message":"请输入确认短语后再永久清空回收站","status":"confirmation_required"}
GET  /api/sessions -> sessions=["trashed", ...]（仍存在）
```

- **复现**：

python -c "import sys; sys.path.insert(0,r'C:/Users/DTRC-ZXL/AppData/Local/Temp/engine_agent_audit'); from harness import build_app; app,_,_,_=build_app(); c=app.test_client(); c.post('/api/sessions/save', json={'session_id':'trashed'}); r=c.delete('/api/sessions/trashed', json={'confirm':'trashed'}); print(r.status_code, r.get_data(as_text=True))"


## 2026-09-08：Web｜/api/progress 的 after 参数非法时返回原始 Python 异常文本

- **严重度**：P3　**复核**：CONFIRMED
- **现象**：SSE 进度接口的 after 传入非整数值时返回 400，但 error 字段是 "invalid literal for int() with base 10: 'abc'" 这类原始 Python 异常，与其它接口的中文/脱敏错误文案不一致。
- **根因**：src/engine_agent/web/blueprints/progress.py:25 `after = int(raw_after)` 抛出的 ValueError 与第 27 行主动 raise 的 ValueError 被同一个 except 捕获后统一 `sanitize_public_text(str(exc))` 返回，未对 int 解析失败给出契约化文案。
- **涉及位置**：src/engine_agent/web/blueprints/progress.py:24-28
- **影响**：客户端拿到不可本地化、暴露实现细节的错误文案；断线恢复时若 after 被写坏，无法从提示判断是参数格式问题。
- **证据**：

```text
实测：
GET /api/progress/golden?after=abc   -> 400 {"error":"invalid literal for int() with base 10: 'abc'"}
GET /api/progress/golden?after=1.5   -> 400 {"error":"invalid literal for int() with base 10: '1.5'"}
GET /api/progress/golden?after=      -> 400 {"error":"invalid literal for int() with base 10: ''"}
对照 after=-1 -> 400 {"error":"after 必须是非负事件序号"}（同一分支，文案正常）。
```

- **复现**：

python -c "import sys; sys.path.insert(0,r'C:/Users/DTRC-ZXL/AppData/Local/Temp/engine_agent_audit'); from harness import build_app; app,_,_,_=build_app(); r=app.test_client().get('/api/progress/golden?after=abc'); print(r.status_code, r.get_data(as_text=True))"


## 2026-09-08：Web｜无全局请求体大小上限，任意大 JSON 与超长 label 被接受并持久化

- **严重度**：P3　**复核**：CONFIRMED
- **现象**：服务端未设置 MAX_CONTENT_LENGTH，任意大的 JSON 请求体会被完整解析；/api/visualization/add 的 label 无长度校验，实测 500KB label 被写入会话存储（会话文件膨胀到 501,648 字节），5MB 无关字段请求体也被 /api/sessions/save 接受返回 200。
- **根因**：src/engine_agent/web/factory.py 的 create_app 未设置 application.config['MAX_CONTENT_LENGTH']（Flask 默认无限制）；src/engine_agent/web/blueprints/artifacts.py:267 `label=data.get("label")` 未做长度/类型校验，随后 session_registry.save 将其持久化。相对地，chat 控制器对 message 有 max_user_message_chars 限制，其余接口没有。
- **涉及位置**：src/engine_agent/web/factory.py（create_app）；src/engine_agent/web/blueprints/artifacts.py:267
- **影响**：单个请求即可占用大量内存并放大会话文件，拖慢/阻塞会话恢复与列表加载；异常或恶意客户端可低成本撑爆运行时目录。
- **证据**：

```text
实测：
POST /api/sessions/save  {"session_id":"big","junk":"x"*5MB} -> 200
POST /api/visualization/add  {..., "label":"L"*5MB} -> 200
持久化校验：label 500000 字符请求后 container.session_repository.load('lab2') 序列化长度 = 501648 字节，且 label 内容存在（'L'*100 in 序列化结果 = True）
```

- **复现**：

python -c "import sys; sys.path.insert(0,r'C:/Users/DTRC-ZXL/AppData/Local/Temp/engine_agent_audit'); from harness import build_app; app,container,_,_=build_app(); c=app.test_client(); print(c.post('/api/sessions/save', json={'session_id':'big','junk':'x'*(5*1024*1024)}).status_code)"


## 2026-09-08：会话｜DELETE /api/sessions/trashed 收到非对象 JSON 时返回 500 并泄露内部异常文本

- **严重度**：P2　**复核**：CONFIRMED
- **现象**：用 JSON 数组/字符串/数字作为请求体调用“清空回收站”接口时，服务端返回 HTTP 500 而不是 400，响应体里直接带出 Python 内部异常文本（如 "'list' object has no attribute 'get'"）。
- **根因**：src/engine_agent/web/blueprints/sessions.py:608 用 `data = request.get_json(silent=True) or {}` 兜底，但缺少 `isinstance(data, dict)` 校验；当 body 是 truthy 的非对象 JSON 时 data 保持 list/str/int，第 609 行 `data.get("confirm")` 抛 AttributeError，被第 668 行的 `except Exception` 兜底成 500。对比同文件 remove_session 的 sessions.py:865-869 有正确校验。
- **涉及位置**：src/engine_agent/web/blueprints/sessions.py:608
- **影响**：调用方把“请求体类型错误”误判为服务端故障；错误信息暴露内部实现细节且无法本地化；重试/告警逻辑会被 500 误导。
- **证据**：

```text
实测（Flask test client，隔离临时 runtime，脚本 C:/Users/DTRC-ZXL/AppData/Local/Temp/engine_agent_audit/final_evidence.py）：
DELETE /api/sessions/trashed  body=[1,2]  -> 500 application/json  {"message":"'list' object has no attribute 'get'","status":"error"}
DELETE /api/sessions/trashed  body="x"    -> 500 {"message":"'str' object has no attribute 'get'","status":"error"}
DELETE /api/sessions/trashed  body=123    -> 500 {"message":"'int' object has no attribute 'get'","status":"error"}
对比同一蓝图的 DELETE /api/sessions/<session_id> 收到数组体时正确返回 400 {"message":"请求体必须是 JSON 对象","status":"error"}。
```

- **复现**：

```text
python -c "import sys; sys.path.insert(0,r'C:/Users/DTRC-ZXL/AppData/Local/Temp/engine_agent_audit'); from harness import build_app; app,_,_,_=build_app(); r=app.test_client().delete('/api/sessions/trashed', json=[1,2]); print(r.status_code, r.get_data(as_text=True))"
实际输出：500 {"message":"'list' object has no attribute 'get'","status":"error"}
```


## 2026-09-08：会话｜sessions.created_at 在表内混用本地 naive 与 UTC，跨字段排序/会话年龄会算错

- **严重度**：P2　**复核**：CONFIRMED
- **现象**：同一张 sessions 表里 created_at 有两种语义：Web 正常流程（先 save_memory）写入的是本地时间（无时区），而由 begin_turn/save_run/save_artifact 首次建库（_ensure_session）写入的是 UTC（+00:00）。其它表（turns/runs/artifacts/checkpoints）全部是 UTC。按 created_at 排序会与真实创建顺序相反；把 created_at 当 UTC 算会话年龄会差 8 小时（东八区）。列表接口返回的 session_start_time（本地 naive）与 save_time（UTC）对同一时刻也相差 8 小时。
- **根因**：src/engine_agent/agents/session/repository.py:913 `created_at = str(document.get("session_start_time") or now)`，其中 session_start_time 来自 src/engine_agent/agents/session/model.py:105 `self.session_start_time = datetime.now()`（本地 naive），经 model.py:1339 `.isoformat()` 无时区输出；而 repository.py:184 `_utc_now()`、:867 `_ensure_session` 的 `now = _utc_now()` 使用 UTC。两条建会话路径（save_memory vs _ensure_session）写入同一列的不同语义。
- **涉及位置**：src/engine_agent/agents/session/repository.py:184,867,913; src/engine_agent/agents/session/model.py:105,1339
- **影响**：任何按 created_at 排序/比较会话、或按 session_start_time 与 save_time 计算会话年龄/活跃时长的客户端（含后续 UI 与运维脚本）会得到错序或偏差 8 小时的结果；同一表内数据不可比较。
- **证据**：

```text
实测（临时 runtime，t2_time.py / t10_mixed.py / t11_order.py）：
同一时刻创建两个会话，输出:
  {'session_id': 's_cli', 'created_at': '2026-09-08T15:30:51.182583+00:00'}
  {'session_id': 's_web', 'created_at': '2026-09-08T23:30:51.171578'}
ORDER BY created_at 与真实顺序相反（s_old 先建、s_new 后建 50ms）:
  ORDER BY created_at ASC -> s_new 2026-09-08T15:31:00.805166+00:00 ; s_old 2026-09-08T23:31:00.744507
  ORDER BY updated_at ASC -> s_old 2026-09-08T15:31:00.746151+00:00 ; s_new 2026-09-08T15:31:00.805166+00:00
同一条 API 记录内跨字段（repo.list()）:
  s_cli session_start_time= 2026-09-08T23:30:51.182583  save_time= 2026-09-08T15:30:51.182583+00:00
生产库旁证（只读拷贝 var/runtime/state/engine_agent.sqlite3）:
  sessions.created_at : 2026-09-08T23:06:43.542697
  turns.created_at    : 2026-09-08T15:07:25.244008+00:00
  checkpoints.updated : 2026-09-08T15:11:30.444487+00:00
  sessions.updated_at : 2026-09-08T15:11:30.440488+00:00
（sessions.created_at 与同库其它时间字段相差整整 8 小时）
```

- **复现**：

C:/Users/DTRC-ZXL/miniconda3/envs/turbo-agent/python.exe C:/Users/DTRC-ZXL/AppData/Local/Temp/engine_agent_audit/t10_mixed.py（混合两条建会话路径）与 t11_order.py（ORDER BY created_at 反转）；生产库旁证用 sqlite3 只读查询 sessions/turns/checkpoints。


## 2026-09-08：会话｜task_count/design_count 只统计 compressor 流程，总体设计与涡轮/燃烧室恒为 0

- **严重度**：P2　**复核**：CONFIRMED
- **现象**：所有 task_executions/design_tasks 写入入口（record_design_task、record_evaluation_task、record_optimization_task、record_visualization_task、record_simulation_task、record_characteristic_task、register_design_task）只被 orchestration/adapters/langgraph/compressor/* 调用。总体设计（performance_design）以及 turbine/combustion 流程不写这些记录，导致 sessions.task_count/design_count 恒为 0，会话列表不显示“设计: N”，恢复接口返回的 task_count/design_count 也为 0。
- **根因**：src/engine_agent/agents/session/repository.py:892-899 save_memory 仅按 memory.conversation_history/task_executions/design_tasks 计算计数，而 record_* 系列（src/engine_agent/agents/session/model.py:252-426、versioning.py:804,894）只在 compressor 节点被调用（见上调用点），总体/涡轮/燃烧室流程无对应写入。
- **涉及位置**：src/engine_agent/agents/session/repository.py:892-899; src/engine_agent/agents/session/model.py:252-426; src/engine_agent/agents/session/versioning.py:804,894
- **影响**：用户跑完整总体设计或涡轮/燃烧室任务后，会话历史仍显示无设计记录（design_count=0），无法从会话列表判断已完成的工程量，统计与真实执行不一致。
- **证据**：

```text
生产库旁证：turns.intent='design' 的轮次成功执行 runs.kind='performance_design' status='succeeded'，但
  db task_count: 0 design_count: 0 conversation_count: 32
  memory task_executions len: 0
  memory design_tasks: []
代码调用点（grep）:
  record_design_task -> compressor/design.py:1223, compressor/design_state.py:91
  record_evaluation_task -> compressor/evaluation.py:64
  record_optimization_task -> compressor/optimization.py:2094
  record_visualization_task -> compressor/visualization.py:441,654
  record_simulation_task -> compressor/simulation.py:3347
  record_characteristic_task -> compressor/simulation.py:3326
  register_design_task -> compressor/optimization.py:1212
实测（t7_counters.py）:
  A compressor record_design_task -> task_count=1 design_count=1
  B overall design (no record_*) -> task_count=0 design_count=0 conv=2
  C eval+opt+viz -> task_count=3 design_count=0
```

- **复现**：

C:/Users/DTRC-ZXL/miniconda3/envs/turbo-agent/python.exe C:/Users/DTRC-ZXL/AppData/Local/Temp/engine_agent_audit/t7_counters.py；并只读查询生产库 sessions(task_count,design_count) 与 memory_json 的 task_executions/design_tasks。


## 2026-09-08：会话｜conversation_count 把不直接展示的 agent_update 系统事件计入，列表消息数远超真实对话

- **严重度**：P3　**复核**：CONFIRMED
- **现象**：会话列表显示的“条消息”数 = len(conversation_history)，其中包含大量 role=system、event_type=agent_update 的内部进度事件；真实用户/助手对话数远小于该值，与恢复出的聊天内容不一致。
- **根因**：src/engine_agent/agents/session/repository.py:892-899 counts 用 `len(history)` 统计整个 conversation_history（含 add_agent_update 写入的 system 事件，model.py:226-247）；UI 把该值当作用户可见消息数展示。
- **涉及位置**：src/engine_agent/agents/session/repository.py:892-899; src/engine_agent/agents/session/model.py:226-247; src/engine_agent/web/static/js/app/sessions.js:544
- **影响**：会话历史列表的消息数与用户实际看到的对话轮次严重不符（5 轮对话显示 32 条消息），误导用户判断会话规模/活跃度。
- **证据**：

```text
生产库旁证:
  total: 32
  roles: Counter({'system': 22, 'user': 5, 'assistant': 5})
  event_types: Counter({'agent_update': 22})
前端显示 src/engine_agent/web/static/js/app/sessions.js:544 `${Number(s.conversation_count) || 0} 条消息`；而 restoreConversationMessages（sessions.js:149-169）只恢复 5 条 user + 5 条 assistant，外加每轮合并为 1 条的 agent_update。
```

- **复现**：

C:/Users/DTRC-ZXL/miniconda3/envs/turbo-agent/python.exe C:/Users/DTRC-ZXL/AppData/Local/Temp/engine_agent_audit/t22_roles.py（统计生产会话 conversation_history 的 role/event_type）。


## 2026-09-08：产物｜目录 artifact 与其子文件、逻辑目录重叠注册，storage inspect 的 retention_bytes 虚高约 2.77 倍

- **严重度**：P2　**复核**：CONFIRMED
- **现象**：对真实用户 run r_fe30ad2c18961e03 执行 engine-agent storage inspect，报告 successful_result 占用 9331662 字节；而该 run 的 result/overall_design 实际磁盘占用只有 3372383 字节（同一批字节被计入 2~3 个 artifact 行）。
- **根因**：publish_from_work 用 destination.rglob('*') 扫描 key 后缀文件并逐个 describe_artifact，去重集合 recorded_files 只包含 explicit_files，不排除已包含在结果目录 artifact 或 logical_directories 内的文件；而目录 artifact 的 size_bytes 本身是其子文件递归和。结果同一字节在顶层目录行、logical 目录行、单文件行中重复出现。inspect 的 retention_bytes 把 artifacts 表所有行的 size_bytes 直接相加，于是把重叠计入重复累加。
- **涉及位置**：src/engine_agent/platform/run_manager.py:983-1050（先 describe 结果目录、logical_directories，再 rglob 逐个登记 key 文件）；src/engine_agent/platform/maintenance.py:124-149（inspect 直接对每行 size_bytes 求和）
- **影响**：运维用 storage inspect 判断磁盘占用/保留策略时会得到约 2.8 倍的虚高值，误导清理与容量决策；artifacts 表与 completion 清单存在大量冗余行。
- **证据**：

```text
对 var/runtime 只读副本执行 storage inspect：
  retention_bytes {"successful_result": 9331662}
  declared {"successful_result": 9331662}
磁盘实测：
  $ find var/runtime/runs/r_fe30ad2c18961e03/result -type f -printf '%s\n' | awk '{s+=$1} END{print s}'
  3372383
DB 聚合（只读副本）：
  select sum(size_bytes) from artifacts where run_id='r_fe30ad2c18961e03' -> 9331662
  kind=performance_design（目录）1 行 size=3372383
  kind=overall_design_details（目录）1 行 size=2586896
  kind=performance_design_file 200 行 size 合计=2586896
  5 个 explicit 文件合计=785487
即 2586896（design_details 目录）+ 2586896（200 个候选 json 各自单列）+ 3372383（顶层目录）+ 785487（5 个显式文件）= 9331662。
```

- **复现**：

```text
1) 复制 DB 到临时目录：cp var/runtime/state/engine_agent.sqlite3 /c/Users/DTRC-ZXL/AppData/Local/Temp/engine_agent_audit/db_copy.sqlite3；
2) python -c "import sqlite3;c=sqlite3.connect('.../db_copy.sqlite3');print(c.execute(\"select sum(size_bytes) from artifacts where run_id='r_fe30ad2c18961e03'\").fetchone())" -> (9331662,)
3) 统计磁盘：find var/runtime/runs/r_fe30ad2c18961e03/result -type f -printf '%s\n' | awk '{s+=$1} END{print s}' -> 3372383
4) 对 runtime 副本运行：ENGINE_AGENT_DATA_DIR=<副本> PYTHONPATH=src python -c "from engine_agent.cli import storage_main; storage_main(['inspect'])" 观察 retention_bytes。
同样问题在 recover-visualizations 的恢复 run 上复现：reconcile_test.py 中恢复 run 有 4 条 artifact（父目录 3 + 逻辑目录 cfd 3 + a_flow.csv 1 + plot.plt 1，sum=8），实际磁盘仅 3 字节。
```


## 2026-09-08：产物｜结果已原子移动到 result/ 但写 .completion.json 前失败，run 卡死且结果成为无法恢复的孤儿

- **严重度**：P2　**复核**：CONFIRMED
- **现象**：发布流程在 os.replace 把结果目录从 work/ 移到 result/ 之后、写 .completion.json 之前抛出异常或断电时：run 停留在 running（生产链路里随后被置为 failed），result/ 中已有完整结果目录，但 artifacts 表 0 行、无 .completion.json，.publishing.lock 残留；reconcile 无法恢复该 run，7 天后 prune 按失败 run 把整个 run 目录（含这份结果）整体删除。
- **根因**：publish_from_work 的顺序是「先原子移动结果目录 → 再计算/登记 artifacts → 再写 completion marker → 再提交 DB」。在移动完成、marker 落盘之前没有补偿或回滚；finally 分支只在 moved 且未 committed 时保留 .publishing.lock（本意应是留给恢复使用），但 reconcile 的 _recover_published_run 以 .completion.json 为唯一入口，marker 不存在就直接返回 None，也没有任何代码消费该锁或依据 result/ 内容重建清单。
- **涉及位置**：src/engine_agent/platform/run_manager.py:974-1078（先 _replace_publication_source 再 _write_completion_marker）；src/engine_agent/platform/run_manager.py:1112-1116（moved && !committed 时保留锁）；src/engine_agent/platform/maintenance.py:1087-1089（无 marker 直接 return None）、1341-1344（只有成功恢复才 clear_publication_lock）
- **影响**：已经完整计算并落盘的结果会在 7 天后被静默删除，用户只看到失败/中断的 run 且无法取回结果；锁文件长期残留；inspect 也报不出异常（run 目录已注册，无 artifact 行可报 missing）。
- **证据**：

```text
复现脚本输出（C:/Users/DTRC-ZXL/AppData/Local/Temp/engine_agent_audit/publish_exception_test.py）：
  publish raised: OSError simulated transient failure while hashing the result bundle
  run status: running
  work source still exists: False
  result content: ['overall_design']
  completion marker exists: False
  publication lock exists: True
  artifact rows: 0
  retry: RunStateError only unsuccessful terminal runs may be retried: 'running'
  reconcile: {"operation":"reconcile","marked_missing":[],"registered_artifacts":[],"recovered_runs":[],"changed":0}
  status after reconcile: interrupted
  lock after reconcile: True
另外对崩溃场景 crash_window_test.py 同样得到：reconcile 后 run 仍 interrupted、0 artifact、lock 仍在；把 run 置为 8 天前后 prune dry-run 出现 {'category':'terminal_run','path':'runs/r_7b2cf73439d4d537',...}，apply 后 bundle 被删除（bundle exists after prune: False）。
```

- **复现**：

在隔离 runtime 中：1) rm.start(...) 建 run；2) 在 work/bundle 写一个文件；3) 用 monkeypatch 让 RunManager.describe_artifact 在第一次调用时抛 OSError（或直接手动把 bundle 放进 result/ 并调用 rm._acquire_publication_lock(run_id) 模拟断电）；4) 调 rm.publish_from_work(...)；5) 观察 run 状态 / .completion.json / .publishing.lock / artifacts 行数；6) repo.mark_running_interrupted() 后 maint.reconcile() 再观察；7) 把 finished_at 与 mtime 回拨 8 天后 maint.prune(apply=True)。脚本见 C:/Users/DTRC-ZXL/AppData/Local/Temp/engine_agent_audit/publish_exception_test.py 与 crash_window_test.py。


## 2026-09-08：产物｜reconcile 忽略 .completion.json 的 include_key_files=false，会补登记发布时刻意未登记的文件

- **严重度**：P3　**复核**：CONFIRMED
- **现象**：completion marker 明确写 include_key_files=false、include_all_files=false 时，reconcile 仍会把结果目录内 key 后缀文件补登记为独立 artifact，与发布时的清单不一致。
- **根因**：reconcile 的 _recover_published_run 校验并接受 include_key_files 字段（marker 必填且必须是 bool），但在重放 key 文件时完全没有读取它，只读 include_all_files；发布路径则用 (include_key_files or include_all_files) 作为开关。
- **涉及位置**：src/engine_agent/platform/maintenance.py:1270-1284（恢复循环只判断 marker['include_all_files'] or suffix in _KEY_RESULT_SUFFIXES）；对照 src/engine_agent/platform/run_manager.py:1029-1035（发布时同时受 include_key_files 与 include_all_files 控制）
- **影响**：恢复后的 manifest 与发布时 manifest 不一致，flag 语义失效。当前生产调用方对目录型结果均传 include_key_files=true（component_runtime.publish_component_run、maintenance 的 recover-visualizations），因此目前属于契约级不一致而非已触发的线上故障。
- **证据**：

```text
marker_flag_test.py 输出：
  marker include_key_files = False
  reconcile registered_artifacts: ['a_0abd73693d8b43b8', 'a_27a81a9201a64ce2']
  artifact kinds after reconcile: [('performance_design','bundle'), ('performance_design_file','a.csv')]
  EXPECTED if flag honored: only the directory artifact (bundle)
```

- **复现**：

合成一个 marker：结果目录含 a.csv（key 后缀）与 notes.txt，marker.include_key_files=false、include_all_files=false、logical_directories/explicit_files 为空；写 marker 后调用 StorageMaintenance.reconcile()，再查 list_artifacts(run_id) 会多出 kind=performance_design_file 的 a.csv 行。脚本见 C:/Users/DTRC-ZXL/AppData/Local/Temp/engine_agent_audit/marker_flag_test.py。


## 2026-09-08：前端｜英文推荐语跨层不一致：总体/燃烧室英文提示被判 chat，压气机英文评估多出 design

- **严重度**：P2　**复核**：CONFIRMED
- **现象**：core.js 的英文推荐语与中文行为不一致：总体 visualize 英文 → chat；燃烧室 design/evaluate 英文 → chat；压气机 evaluate 英文 → ['evaluate','design'] 多出一次设计。
- **根因**：performance.py:66-70 英文只认 visual/3d，不认 show/layout；combustion.py:64-72 explicit_design 仅中文模式；compressor_rules.py:1544 TASK_KEYWORDS[design] 含裸“design”、1078 补丁正则含 \b(?:design|generate|create)\b，把英文名词 design 当动作。
- **涉及位置**：src/engine_agent/orchestration/planning/performance.py, combustion.py, compressor_rules.py
- **影响**：英文界面下同一按钮行为与中文不一致，用户得不到预期任务或得到多余任务。
- **证据**：

```text
PYTHONPATH=src python -c "from engine_agent.orchestration.planning.performance import detect_overall_action as d; from engine_agent.orchestration.planning.combustion import combustion_task_plan as c; from engine_agent.orchestration.planning.compressor_rules import parse_fast_task_sequence as p; from engine_agent.orchestration.parsing.field_images import combustion_field_image_request as f; print(d('Show the overall aircraft-engine layout in the workspace', {})); print(c(\"Use the current overall scheme's combustor targets and interfaces to generate three combustor schemes and show all complete geometries\", {}, combustion_field_image_request=f)); print(p('Evaluate the current centrifugal-compressor design')['tasks'])"
实际输出：
chat
['chat']
['evaluate', 'design']
```

- **复现**：

见上；期望分别 visualize / ['design','visualize'] / ['evaluate']。


## 2026-09-08：前端｜英文界面装配控件标题与仿真暂停按钮被 JS 硬编码中文覆盖

- **严重度**：P2　**复核**：CONFIRMED
- **现象**：英文模式下 assemblyControlsTitle 显示"离心压气机部件"；仿真开始后暂停按钮被 JS 覆盖为"提前结束"/"正在提前结束方案N..."，模板上的 data-i18n 失效；整机四联面板的"压气机/燃烧室/涡轮/三部件整机装配/放大/整机视角/收起/完整整机/半剖视图/轴向侧视"完全没有 i18n。
- **根因**：这些文案在 JS 里直接硬编码中文，或在模板中缺少 data-i18n；languageChanged 只更新 data-i18n 元素，无法恢复被 innerHTML 覆盖的按钮。
- **涉及位置**：src/engine_agent/web/static/js/app/core.js:1196-1197；src/engine_agent/web/static/js/app/visualization.js:1392-1411,1588,2140；src/engine_agent/web/templates/index_multi_agent.html:279-309
- **影响**：英文界面出现成片中文控件（装配面板、仿真控制），与其余已翻译 UI 不一致。
- **证据**：

```text
node dom_probe.js：
--- updateComponentWorkspace (English mode) ---
workspaceTitle = "Overall Engine Workspace"
assemblyControlsTitle = "离心压气机部件"

代码证据：
core.js:1197  assemblyTitle.textContent = activeComponentId === 'turbine' ? '涡轮部件' : '离心压气机部件';
visualization.js:1588 pauseBtn.innerHTML = '<span>⏹️</span><span>提前结束</span>';
visualization.js:1404 pauseBtn.innerHTML = `<span>⏹️</span><span>提前结束 (${stoppableEntries.length}个任务)</span>`;
index_multi_agent.html:279-309 面板标签与按钮无 data-i18n。
```

- **复现**：

切到 English 后触发一次 3D 装配视图（看 assemblyControlsTitle）或启动一次 CFD 仿真（看暂停按钮）。或运行 node dom_probe.js。


## 2026-09-08：前端｜hintTexts 的 evaluate/visualize 条目与后端能力不一致，且唯一入口 setHintText 无任何调用

- **严重度**：P3　**复核**：CONFIRMED
- **现象**：hintTexts 中 performance.evaluate（"按照当前目标生成并评估总体设计点"）实际规划为 design；performance.visualize 英文版规划为 chat；combustion.evaluate 中文版规划为 simulate，均与条目名不符。但这些键只能经 setHintText() 触达，而 setHintText 在当前源码中没有调用点，属于不可达死代码。
- **根因**：提示语表与后端规则长期未同步，且 UI 已改为只保留 design 入口（setEngineDesignHint 只用 .design），evaluate/visualize 条目成为孤儿。
- **涉及位置**：src/engine_agent/web/static/js/app/core.js:393-501
- **影响**：当前不直接影响用户，但一旦复用这些提示语会触发错误动作（如把设计变成评估）；建议同步后端规则或删除死条目。
- **证据**：

```text
PYTHONPATH=src ...python.exe hints_probe.py 输出（hints_out.txt）：
[BAD] comp=performance kind=evaluate lang=zh -> routed=performance plan=['design']
[BAD] comp=performance kind=visualize lang=en -> routed=performance plan=['chat']
[BAD] comp=combustion kind=evaluate lang=zh -> routed=combustion plan=['simulate']

调用点检查：
grep -rn "setHintText" src/  ->  仅 src/engine_agent/web/static/js/app/core.js:485 定义，无任何调用。
```

- **复现**：

运行 PYTHONPATH=src C:/Users/DTRC-ZXL/miniconda3/envs/turbo-agent/python.exe C:/Users/DTRC-ZXL/AppData/Local/Temp/engine_agent_audit/hints_probe.py


## 2026-09-08：总体｜总师跨部件多部件计划静默丢弃燃烧室（或把燃烧室设计降级为 report）

- **严重度**：P1　**复核**：CONFIRMED
- **现象**：总体工作区输入“设计压气机和燃烧室 / 依次设计压气机、燃烧室和涡轮”被判为 multi_component，但生成的 stage_plan 里燃烧室完全缺失；“设计压气机、燃烧室、涡轮并评估”中燃烧室设计被降级为 report（只读）。
- **根因**：src/engine_agent/orchestration/planning/cross_component.py:60-64 的 raw_clauses 只在“然后/接着/最后/；/;”处切分，不切“、/和/，”，导致整句被同时喂给三个部件规划器；对同一整句 combustion_task_plan（combustion.py:64-72）无法匹配“设计压气机…燃烧室”，退化为 ['chat']，而 cross_component.py:16-28 的 _ALLOWED_ACTIONS 不含 chat，于是在 96-104 被静默过滤。
- **涉及位置**：src/engine_agent/orchestration/planning/cross_component.py, src/engine_agent/orchestration/planning/combustion.py
- **影响**：用户明确点名的燃烧室设计被跳过，且无任何提示；多部件流程产出不完整。
- **证据**：

```text
PYTHONPATH=src python -c "from engine_agent.orchestration.planning.intent_router import detect_overall_action as d; from engine_agent.orchestration.planning.cross_component import cross_component_stage_plan as c; from engine_agent.orchestration.planning.compressor import compressor_cross_component_plan as cp; from engine_agent.orchestration.planning.combustion import combustion_task_plan as cb; from engine_agent.orchestration.planning.turbine import turbine_task_plan as tb; from engine_agent.orchestration.parsing.field_images import combustion_field_image_request as fi; f=lambda t:[(s['component_id'],s['action']) for s in c(t, compressor_plan=lambda x: cp(x, parse_task_sequence=lambda a,b,cc: __import__('engine_agent.orchestration.planning.compressor_rules',fromlist=['parse_fast_task_sequence']).parse_fast_task_sequence(a), task_base_type=lambda a:a.split('_')[0]), combustion_plan=lambda a,cs=None: cb(a, cs or {}, combustion_field_image_request=fi), turbine_plan=tb)]; [print(repr(t), d(t,{}), f(t)) for t in ['设计压气机和燃烧室','依次设计压气机、燃烧室和涡轮','设计压气机、燃烧室、涡轮并评估']]"
实际输出：
'设计压气机和燃烧室' multi_component [('compressor', 'design')]
'依次设计压气机、燃烧室和涡轮' multi_component [('compressor', 'design'), ('turbine', 'design')]
'设计压气机、燃烧室、涡轮并评估' multi_component [('compressor', 'design'), ('compressor', 'evaluate'), ('combustion', 'report'), ('turbine', 'design'), ('turbine', 'evaluate')]
```

- **复现**：

见上；期望每个被点名部件都出现 design，且燃烧室动作与请求一致。


## 2026-09-08：总体｜英文界面"Overall Design"推荐语被路由到压气机智能体

- **严重度**：P1　**复核**：CONFIRMED
- **现象**：英文界面点击总体设计入口后，消息"Generate five overall schemes at 10000 m, Mach 0.8, fuel RP3, target thrust 413.109808 N and compressor inlet actual flow 0.88 kg/s"被 resolve_component_intent 判为 compressor，工作区切到压气机并执行压气机设计，而不是总体设计。
- **根因**：src/engine_agent/orchestration/planning/intent_router.py:88-116 中，命中单一显式部件后会在 matched["performance"] 之前直接返回该部件；英文提示含 "compressor inlet actual flow" 使 explicit_components={compressor}。中文提示因含"设计总体方案"先命中 explicit_overall_operation 返回 performance，而英文缺少等价的 overall 操作正则（intent.py:22-28 只匹配 overall engine/whole-engine/target thrust，"overall schemes" 不匹配）。
- **涉及位置**：src/engine_agent/web/static/js/app/core.js:397；src/engine_agent/orchestration/planning/intent_router.py:88-116；src/engine_agent/orchestration/domain/intent.py:22-28
- **影响**：英文用户无法从欢迎页进入总体设计，被带到压气机工作区，整机设计流程起点走错。
- **证据**：

```text
PYTHONPATH=src ...python.exe focus_probe.py：
performance/design/en
  resolve_component_intent -> compressor
  fast plan -> ['design']
  needs_deep_reasoning(fast_plan=['design']) -> False
对照中文提示（同一脚本）：performance/design/zh 的 resolve_component_intent -> performance。
```

- **复现**：

把语言切到 English，点击欢迎卡片 "Overall Design"（onclick=setEngineDesignHint('performance')），或运行 focus_probe.py 查看 performance/design/en 一行。


## 2026-09-08：总体｜涡轮质量流量目标误用压气机进口流量，偏 +1.45%，超过 0.5% CFD 验收容差

- **严重度**：P2　**复核**：CONFIRMED
- **现象**：derive_component_targets 把 turbine.mass_flow_kg_s 直接设为压气机进口实际流量（raw_flow），忽略了压气机放气（约 3.2%）与燃油加入（约 1.5%）。同一桥接输出里已经算出了正确的涡轮进口站流量（component_interfaces.turbine.inlet.mass_flow_kg_s = 燃烧室出口流量），却未被使用。
- **根因**：src/engine_agent/engineering/performance/domain/target.py:270-275 用 raw_flow（第 216-220 行，来源为压气机进口实际流量）作为 turbine.mass_flow_kg_s；同一函数第 331-338 行已经拿到 component_interfaces['turbine']['inlet'] 的站流量却未使用。
- **涉及位置**：src/engine_agent/engineering/performance/domain/target.py
- **影响**：涡轮 CFD 设计点即使物理上与 0D 循环完全一致，也会因目标流量偏高 1.45% 而超出 0.5% 验收带被判 rejected，导致涡轮验收结论错误。
- **证据**：

```text
同一候选（run1 candidate_0001）实测：
derive_component_targets -> turbine = {'mass_flow_kg_s': 0.8646568630430678, 'expansion_ratio': 2.0852112374398195, 'isentropic_efficiency': 0.8806}
0D 结果 port_and_bleed.port_ex_burner.mfr = 0.852317（= 涡轮进口，= port_ex_turbine.mfr）
相对偏差 = (0.864657-0.852317)/0.852317 = 1.448%
涡轮 CFD 验收容差：turbine/cfd/target.py:12 DEFAULT_MASS_FLOW_RELATIVE_TOLERANCE=0.005；turbine/config.py:77 target_mass_flow_tolerance=0.005。full_pipeline.py:628-638 用 target['mass_flow'] 对该容差做判定。
```

- **复现**：

cd E:/Work/Postdoc/Test/03_LLM/ENGINE_AGENT && PYTHONPATH=src C:/Users/DTRC-ZXL/miniconda3/envs/turbo-agent/python.exe -c "import json,csv; from engine_agent.engineering.performance.domain.target import derive_component_targets; from engine_agent.engineering.performance.application.overall_design import _component_interfaces; from engine_agent.engineering.performance.model_adapter import CONDITION_NAMES,DESIGN_NAMES,PERFORMANCE_NAMES; r='C:/Users/DTRC-ZXL/AppData/Local/Temp/engine_agent_audit/run1'; row=list(csv.DictReader(open(r+'/design_summary.csv',encoding='utf-8-sig')))[0]; det=json.load(open(r+'/design_details/candidate_0001.json',encoding='utf-8'))['result']; best={'candidate_id':1,'design_params':{n:float(row[n]) for n in DESIGN_NAMES},'performance':{n:float(row[n]) for n in PERFORMANCE_NAMES if row.get(n)},'target':{n:float(row[n]) for n in CONDITION_NAMES},'compressor_inlet_actual_mass_flow_kg_s':float(row['calculated_Compressor_mfr_in']),'component_interfaces':_component_interfaces(det)}; o=derive_component_targets(best); print(o['turbine']['mass_flow_kg_s'], o['component_interfaces']['turbine']['inlet']['mass_flow_kg_s'])"


## 2026-09-08：总体｜calculate_design_points 对目标流量为 0 的候选未保护除法，单条候选异常中断整批设计点计算

- **严重度**：P3　**复核**：CONFIRMED
- **现象**：压气机进口流量相对误差的除法在候选级 try/except 之外执行；当 generated_schemes.csv 中 Compressor_mfr_in=0 时抛 ZeroDivisionError，整个批次（而非仅该候选）失败。同一函数对推力误差用了 max(abs(target[3]),100) 防除零，流量这一路却没有等价保护。
- **根因**：src/engine_agent/engineering/performance/calculate_design_points.py:110-115（候选级隔离范围之外的除法）
- **涉及位置**：src/engine_agent/engineering/performance/calculate_design_points.py
- **影响**：手工编辑或替换生成模型产出的候选表时，单条非法流量会令整批设计点计算直接抛异常，已成功的候选结果也无法产出；与该函数声明的候选级隔离语义不一致。
- **证据**：

```text
构造 Compressor_mfr_in=0 的 generated_schemes.csv 后运行：
RAISED: ZeroDivisionError float division by zero
代码：calculate_design_points.py:110-115 位于第 89-101 行 try/except 之外；对比第 108-109 行推力误差用 max(abs(target[3]),100.0) 保护。
```

- **复现**：

在临时目录复制 run1/generated_schemes.csv 并把 Compressor_mfr_in 列改为 0，然后执行：PYTHONPATH=src C:/Users/DTRC-ZXL/miniconda3/envs/turbo-agent/python.exe -c "from engine_agent.engineering.performance.calculate_design_points import calculate_design_points; calculate_design_points(r'C:/Users/DTRC-ZXL/AppData/Local/Temp/engine_agent_audit/run_zero')"


## 2026-09-08：总体｜engine_cutaway.png 是从 Web 静态资源逐字节复制的固定示意图，并非按当前设计生成

- **严重度**：P3　**复核**：CONFIRMED
- **现象**：每次总体设计都会把打包的演示插图 src/engine_agent/web/static/images/performance/engine_cutaway.png 用 shutil.copy2 原样拷进本次 run 的结果目录，并作为 artifact kind=overall_engine_image 发布。它与源文件 MD5、字节数、mtime（精确到微秒）完全一致，而同一目录下真正生成的 pareto_front.png 携带本次 run 的时间戳；即该「整机剖面图」与本次设计参数无关。
- **根因**：总体设计把演示用静态插图当作固定 artifact 复制发布，未标注其为示意资源；结果目录里与真实生成图混放，文件名与 kind（overall_engine_image）都未体现「静态示意」。缓解因素：代码注释明确其为 presentation asset，且 web/blueprints/sessions.py:219-222 在 component_id=='performance' 时会过滤掉 kind=='overall_engine_image'，因此 Web 图库默认不展示它。
- **涉及位置**：src/engine_agent/engineering/performance/application/overall_design.py:226、:236、:240；src/engine_agent/engineering/performance/application/summarize_pipeline.py:56、:64、:69；src/engine_agent/engineering/performance/runtime.py:29-38
- **影响**：直接查看 run 结果目录或导出产物的人，会把这张固定示意图误当成「本次设计生成」的整机剖面图，从而对几何/尺寸产生错误认知；README 虽写明其静态路径，但结果目录内无任何提示。
- **证据**：

```text
复现命令：
$ md5sum var/runtime/runs/r_fe30ad2c18961e03/result/overall_design/engine_cutaway.png src/engine_agent/web/static/images/performance/engine_cutaway.png
输出：
  f539d59e3b981c778a0deea6bf9fd9ba *var/.../engine_cutaway.png
  f539d59e3b981c778a0deea6bf9fd9ba *src/engine_agent/web/static/images/performance/engine_cutaway.png
$ stat -c '%n | mtime=%y | size=%s' ...
输出：
  .../result/overall_design/engine_cutaway.png | mtime=2026-09-05 23:41:15.694272800 +0800 | size=141217
  .../result/overall_design/pareto_front.png  | mtime=2026-09-08 23:08:23.340064300 +0800 | size=366651
  src/engine_agent/web/static/images/performance/engine_cutaway.png | mtime=2026-09-05 23:41:15.694272800 +0800 | size=141217
代码证据：src/engine_agent/engineering/performance/application/overall_design.py:226 shutil.copy2(runtime.image_path, run.bundle_dir / 'engine_cutaway.png')；runtime.py:29-38 default_engine_cutaway_image_path() docstring 自述「打包资源中的发动机剖面示意图（presentation asset）」。copy2 保留源 mtime，故结果图时间戳与静态资源完全相同。
```

- **复现**：

md5sum 比对 var/runtime/runs/r_fe30ad2c18961e03/result/overall_design/engine_cutaway.png 与 src/engine_agent/web/static/images/performance/engine_cutaway.png；再用 stat 比较两者与 pareto_front.png 的 mtime。


## 2026-09-08：压气机｜core.js 压气机 design 推荐语被规划为 visualize+evaluate，缺少 design

- **严重度**：P1　**复核**：CONFIRMED
- **现象**：点击压气机工作区“设计”推荐语（core.js hintTexts.compressor.design.zh），规划结果为 ['visualize','evaluate']，不会生成压气机方案；简化句“生成2个离心压气机方案”甚至得到 ['chat']。
- **根因**：compressor_rules.py:1532-1545 TASK_KEYWORDS[design] 无“生成N个…方案”模式；“展示”命中 visualize(1560-1573)、“预测性能”命中 evaluate(1548-1559)，按位置排序后排在 design 之前。1074-1080 的 _NON_SIMULATION_ACTION_PATTERNS[design] 要求“生成\d+个(压气机|叶片)?(设计)?(方案|候选)”，“离心”插在“个”与“压气机”之间使正则失配，故补不上 design。
- **涉及位置**：src/engine_agent/orchestration/planning/compressor_rules.py
- **影响**：前端主推的压气机设计入口点击后不设计、只做可视化和评估，核心设计功能不可达。
- **证据**：

```text
PYTHONPATH=src python -c "from engine_agent.orchestration.planning.compressor_rules import parse_fast_task_sequence as p; print(p('根据当前总体方案派生的压气机设计目标和进出口条件，生成2个离心压气机方案并展示预测性能')['tasks']); print(p('生成2个离心压气机方案')['tasks'])"
实际输出：
['visualize', 'evaluate']
['chat']
```

- **复现**：

PYTHONPATH=src C:/Users/DTRC-ZXL/miniconda3/envs/turbo-agent/python.exe -c "from engine_agent.orchestration.planning.compressor_rules import parse_fast_task_sequence as p; print(p('根据当前总体方案派生的压气机设计目标和进出口条件，生成2个离心压气机方案并展示预测性能')['tasks'])"  # 期望含 design，实际 ['visualize','evaluate']


## 2026-09-08：压气机｜core.js 压气机 visualize 推荐语额外触发结构强度仿真

- **严重度**：P1　**复核**：CONFIRMED
- **现象**：点击压气机“可视化”推荐语，规划为 ['visualize','simulate']，subtype=structural；任何含“几何结构”的可视化请求都会附带一次结构强度校核。
- **根因**：compressor_rules.py:919-931 _SIMULATION_SUBTYPE_PATTERNS['structural'] = r'结构(?:强度|分析|校核)?|应力|变形|...' 会把“几何结构”的“结构”当作结构强度请求；1010-1070 _enforce_simulation_directives 据 requested 追加 simulate/structural。
- **涉及位置**：src/engine_agent/orchestration/planning/compressor_rules.py
- **影响**：只想看图却启动了结构强度校核，产生非预期的工程计算与等待。
- **证据**：

```text
PYTHONPATH=src python -c "from engine_agent.orchestration.planning.compressor_rules import parse_fast_task_sequence as p; r=p('可视化展示完整离心压气机几何结构'); print(r['tasks'], r['task_subtypes']); r=p('展示压气机几何结构'); print(r['tasks'], r['task_subtypes'])"
实际输出：
['visualize', 'simulate'] {'simulate': 'structural'}
['visualize', 'simulate'] {'simulate': 'structural'}
```

- **复现**：

PYTHONPATH=src C:/Users/DTRC-ZXL/miniconda3/envs/turbo-agent/python.exe -c "from engine_agent.orchestration.planning.compressor_rules import parse_fast_task_sequence as p; r=p('可视化展示完整离心压气机几何结构'); print(r['tasks'], r['task_subtypes'])"  # 期望 ['visualize']，实际 ['visualize','simulate']


## 2026-09-08：压气机｜压气机 ISRES 优化在 Windows 上因 pymoo 编译扩展整型 dtype 不匹配必然崩溃

- **严重度**：P1　**复核**：PARTIAL
- **现象**：选择 ISRES 算法运行压气机优化时抛出 ValueError: Buffer dtype mismatch, expected 'long' but got 'long long'，优化在初始化阶段即中断；PYMOO_ALGORITHMS 中公开的 5 个算法之一完全不可用。
- **根因**：pymoo_runner.py:61 传 `dtype=np.intp`（win64 下为 int64），而本机 pymoo wheel 的 `stochastic_ranking.cp311-win_amd64.pyd` 期望 C `long`（Windows 为 int32）。第 29-36 行 _CCompatibleStochasticRankingSurvival 的注释假设与 wheel 实际 ABI 相反，导致该“修复适配器”反而引入不匹配。探针验证改 int32 即通过。
- **涉及位置**：src/engine_agent/engineering/compressor/optimization/pymoo_runner.py
- **影响**：用户在 Windows 上选择 ISRES 优化方案时直接报错，无法完成优化。
- **证据**：

复现命令：PYTHONPATH=src C:/Users/DTRC-ZXL/miniconda3/envs/turbo-agent/python.exe -m pytest -q -p no:cacheprovider "tests/unit/test_pymoo_optimization.py::test_each_pymoo_algorithm_runs_vectorized_and_keeps_initial_seed[isres]"；输出：`src\engine_agent\engineering\compressor\optimization\pymoo_runner.py:62: in _do` → `ValueError: Buffer dtype mismatch, expected 'long' but got 'long long'` / `pymoo/functions/compiled/stochastic_ranking.pyx:10: ValueError`。附加探针（对 pymoo 编译函数直接传不同 dtype）：`int64 FAIL ValueError Buffer dtype mismatch, expected 'long' but got 'long long'`；`int32 OK [0 1] int32`。

- **复现**：

运行上述 node ID；或调用 run_pymoo('isres', ...) 走 ISRES 分支（src/engine_agent/engineering/compressor/optimization/pymoo_runner.py:217-218）。

- **复核修正**：原描述不准确之处：(a) "选择 ISRES 算法运行压气机优化时抛出 ValueError...优化在初始化阶段即中断"未限定条件——实测仅在 constraint_mode="hard" 时中断，默认 soft 模式 ISRES 正常完成（evaluations=7）。(b) "必然崩溃""PYMOO_ALGORITHMS 中公开的 5 个算法之一完全不可用"过度断言，应改为"ISRES 在硬约束模式下不可用"。(c) 报告未指出所引测试用的是 hard 约束策略，读者会误以为无条件崩溃。除此之外的缺陷文本、文件/行号、根因分析和 int32 修复方向均经独立复现证实。

## 2026-09-08：压气机｜压气机“名动/启动/进行”式设计请求被判为 chat，工程任务被丢弃

- **严重度**：P1　**复核**：PARTIAL
- **现象**：用户输入“开始压气机设计 / 启动压气机设计 / 继续压气机设计 / 压气机设计 / 进行压气机设计 / 执行压气机设计”，规划器返回 ['chat']，不会生成叶片方案，只得到闲聊回复；其中“启动/继续/名词式”在总师入口 is_unified_chat_query 就返回 True，连规划器都进不去。
- **根因**：src/engine_agent/orchestration/planning/compressor_rules.py:1456-1493 的 action_patterns 与 1532-1546 的 TASK_KEYWORDS[design] 只覆盖“设计压气机/帮我设计/设计一个”等动宾式，缺少“开始|启动|继续|进行|执行 + 压气机 + 设计”和“压气机设计”名词式；src/engine_agent/orchestration/planning/intent_router.py:177-185 的 is_explicit_component_execution_request 同样只列了“开始”，未列“启动/继续”，导致 routing.py:221 is_unified_chat_query 直接判为 chat。
- **涉及位置**：src/engine_agent/orchestration/planning/compressor_rules.py, src/engine_agent/orchestration/planning/intent_router.py
- **影响**：最常见的“开始压气机设计”类说法完全不触发设计，用户点击/输入后只得到聊天，无法进入工程流程。
- **证据**：

```text
PYTHONIOENCODING=utf-8 PYTHONPATH=src C:/Users/DTRC-ZXL/miniconda3/envs/turbo-agent/python.exe -c "from engine_agent.orchestration.planning.compressor_rules import parse_fast_task_sequence as p; [print(repr(t), p(t)['tasks']) for t in ['开始压气机设计','启动压气机设计','继续压气机设计','压气机设计','进行压气机设计','执行压气机设计']]"
实际输出：
'开始压气机设计' ['chat']
'启动压气机设计' ['chat']
'继续压气机设计' ['chat']
'压气机设计' ['chat']
'进行压气机设计' ['chat']
'执行压气机设计' ['chat']
另：is_unified_chat_query({'user_input':'启动压气机设计','component_id':'compressor'}) -> True（入口即判为统一闲聊）。
```

- **复现**：

PYTHONPATH=src C:/Users/DTRC-ZXL/miniconda3/envs/turbo-agent/python.exe -c "from engine_agent.orchestration.planning.compressor_rules import parse_fast_task_sequence as p; print(p('开始压气机设计')['tasks'])"  # 期望 ['design']，实际 ['chat']

- **复核修正**：1) 根因中“intent_router.py:177-185 的 is_explicit_component_execution_request 只列了‘开始’”不准确：该设计分支正则实际为“(?:请|帮我|为我|给我|我要|我想|开始|进行|执行|按照|根据).{0,24}设计”，实测 开始/进行/执行 三者均返回 True；缺失的是 启动/继续 与名词式。 2) 现象描述“规划器返回 ['chat']，不会生成叶片方案”只对 fast 规划模式或 LLM 解析失败回退成立；DEFAULT_PLANNING_MODE='deep'，默认模式下 '开始压气机设计'/'进行压气机设计'/'执行压气机设计' 的入口路由是 compressor/coordinator（可进入 LLM 规划器），报告未区分模式，也未在复现命令中覆盖默认路径。 3) 模式无关、确定成立的部分仅为：'启动压气机设计'/'继续压气机设计'/'压气机设计' 在入口 is_unified_chat_query 即判为 chat，永远进不了规划器。建议标题/严重度按此收窄，或明确标注“fast 模式下六个全部、deep 模式下三个”。

## 2026-09-08：压气机｜整机流水线压气机 CFD 进口总温/总压不随总体方案传递，非默认工况下 CFD 运行点错误

- **严重度**：P1　**复核**：CONFIRMED
- **现象**：总体桥接已算出压气机进口总温/总压（随高度、马赫变化），但整机流水线调用压气机 CFD 时只传 outlet_pressure，进口边界始终取全局设置默认值 0.39382363 atm / 251.78288707 K（即 10000 m、Ma=0.8 的参考设计点）。用户把整机工况改成 8000 m/Ma=0.9 或 12000 m/Ma=0.64 时，压气机 CFD 仍在旧进口条件下运行，进出口压力比与目标严重不符，MassOut/PressRatio 验收必然失败。
- **根因**：src/engine_agent/orchestration/adapters/langgraph/execution.py:2660-2691（仅传 outlet_pressure）；src/engine_agent/engineering/compressor/cfd/service.py:11-26（cfd_simulation_tool 无进口边界入参）；src/engine_agent/engineering/compressor/cfd/step_mesh.py:140-141（进口取全局 settings）
- **涉及位置**：src/engine_agent/orchestration/adapters/langgraph/execution.py; src/engine_agent/engineering/compressor/cfd/service.py; src/engine_agent/engineering/compressor/cfd/step_mesh.py; src/engine_agent/platform/settings.py
- **影响**：只要整机目标不是默认 10000 m/Ma=0.8，压气机 CFD 就在错误的进口总温/总压下求解，得到的流量、压比与总体目标不自洽，CFD 验收被误判为不通过，整机链结论失真。
- **证据**：

```text
0D 设计点实算（同一套 22D 设计参数）：
[10000,0.8,43080,413.1,0.88] -> comp inlet tt=251.7829 pt=39895.29 Pa (0.3938 atm)
[8000,0.9,43080,413.1,0.88]  -> comp inlet tt=274.4822 pt=59607.95 Pa (0.5883 atm), exit ps=247408.07 Pa (2.4417 atm)
[12000,0.64,43080,413.1,0.88]-> comp inlet tt=234.4453 pt=25208.10 Pa (0.2488 atm), exit ps=104587.09 Pa (1.0322 atm)
全局设置默认（src/engine_agent/platform/settings.py:406-419）：ENGINE_AGENT_CFX_INLET_TOTAL_PRESSURE_ATM=0.39382363，ENGINE_AGENT_CFX_INLET_TOTAL_TEMPERATURE_K=251.78288707
代码路径：execution.py:2676-2680 只把 compressor_boundaries["outlet_static_pressure_pa"]/101325 传为 outlet_pressure；cfd_simulation_tool（compressor/cfd/service.py:11-26）根本没有 inlet 参数；step_mesh.py:140-141 固定用 settings.cfx_inlet_total_pressure_atm / cfx_inlet_total_temperature_k。而 target.py:142-155 明确产出 component_simulation_boundaries.compressor.inlet_total_pressure_pa / inlet_total_temperature_k，来源标注为 overall_thermodynamic_design_point，却无人消费。
```

- **复现**：

cd E:/Work/Postdoc/Test/03_LLM/ENGINE_AGENT && PYTHONPATH=src C:/Users/DTRC-ZXL/miniconda3/envs/turbo-agent/python.exe -c "from engine_agent.engineering.performance.model_adapter import run_design_point,DESIGN_NAMES; import csv; r='C:/Users/DTRC-ZXL/AppData/Local/Temp/engine_agent_audit/run1'; row=list(csv.DictReader(open(r+'/design_summary.csv',encoding='utf-8-sig')))[0]; d=[float(row[n]) for n in DESIGN_NAMES]; res,_,_=run_design_point([8000,0.9,43080,413.1,0.88],d); p=res['port_and_bleed']['port_ex_intake']; print(p['tt'],p['pt'])"


## 2026-09-08：压气机｜CFX 收敛门控运行时默认阈值与合同测试断言不一致，未收敛算例被判为 converged

- **严重度**：P2　**复核**：CONFIRMED
- **现象**：在开启收敛门控（ENGINE_AGENT_CFX_CONVERGENCE_GATE=true）时，残差 RMS=1e-2、Max=1e-1 的算例返回 convergence_assessment.status=converged，且 convergence_gate_blocked 未置位；测试期望 not_converged。
- **根因**：运行时阈值取自 settings 默认 ENGINE_AGENT_CFX_CONVERGENCE_RMS_LIMIT=1.0e-2、ENGINE_AGENT_CFX_CONVERGENCE_MAX_LIMIT=1.0（src/engine_agent/platform/settings.py:455-468），经 src/engine_agent/engineering/compressor/cfd/step_solve.py:354-361 传入；而 assess_convergence_records 自带默认是 1e-4/1e-3（src/engine_agent/engineering/compressor/cfd/convergence.py:740-741），且比较用严格 `>`（convergence.py:805-810），RMS 恰等于 1e-2 不触发 not_converged。测试未覆写阈值，按旧默认断言。
- **涉及位置**：src/engine_agent/platform/settings.py:455-468 / src/engine_agent/engineering/compressor/cfd/convergence.py:740-810
- **影响**：默认配置下收敛判据偏松，边界残差算例被报告为已收敛、门控不阻断；对应合同测试长期红。
- **证据**：

复现命令：PYTHONPATH=src C:/Users/DTRC-ZXL/miniconda3/envs/turbo-agent/python.exe -m pytest -q -p no:cacheprovider "tests/unit/test_cfx_adapters.py::test_main_solve_assesses_convergence_even_when_dashboard_is_disabled"；输出：`E AssertionError: assert 'converged' == 'not_converged'`（tests/unit/test_cfx_adapters.py:1364），调用内 stdout `[CFD] 解析收敛日志失败（可能是启动日志缺失）: ValueError`。

- **复现**：

运行上述 node ID。


## 2026-09-08：压气机｜“生成N个压气机方案”多出 chat 任务（chat 与 design 并列）

- **严重度**：P2　**复核**：CONFIRMED
- **现象**：“生成2个/3个压气机方案”“压气机重新设计”返回 ['design','chat']，会在设计之后额外分派一次闲聊任务。
- **根因**：compressor_rules.py:1745-1753 无命中时兜底为 ['chat']；1089-1179 _enforce_non_simulation_directives 在 needs_design(1117-1119) 时把 design 插到最前，但 1138-1150 遍历 existing_tasks 时不会剔除已被更强意图覆盖的 chat。
- **涉及位置**：src/engine_agent/orchestration/planning/compressor_rules.py
- **影响**：多出无意义的闲聊阶段，规划公告与执行序列被污染。
- **证据**：

```text
PYTHONPATH=src python -c "from engine_agent.orchestration.planning.compressor_rules import parse_fast_task_sequence as p; [print(repr(t), p(t)['tasks']) for t in ['生成2个压气机方案','生成3个压气机方案','压气机重新设计']]"
实际输出：
'生成2个压气机方案' ['design', 'chat']
'生成3个压气机方案' ['design', 'chat']
'压气机重新设计' ['design', 'chat']
```

- **复现**：

PYTHONPATH=src C:/Users/DTRC-ZXL/miniconda3/envs/turbo-agent/python.exe -c "from engine_agent.orchestration.planning.compressor_rules import parse_fast_task_sequence as p; print(p('生成2个压气机方案')['tasks'])"  # 期望 ['design']，实际 ['design','chat']


## 2026-09-08：涡轮｜core.js 涡轮 evaluate 推荐语实际先执行 design

- **严重度**：P1　**复核**：CONFIRMED
- **现象**：涡轮“性能评估”推荐语被 turbine_task_plan 判为 ['design','evaluate']，run_component_workflow 取 task_plan[0] 执行 design，即点“性能评估”实际先重新生成涡轮方案。
- **根因**：src/engine_agent/orchestration/planning/turbine.py:58 add('design', r'设计|生成|design|generate', ...) 把名词“设计/design”当动作；nodes.py:891-907 在 deep 模式下仅当 fast_plan==['chat'] 或含条件词时才调 LLM（component_requests.py:29-42），此处 fast_plan 非 chat，故 deep/fast 两模式都直接采用该确定性计划，action=task_plan[0]='design'。
- **涉及位置**：src/engine_agent/orchestration/planning/turbine.py, src/engine_agent/orchestration/adapters/langgraph/nodes.py
- **影响**：只想评估当前方案却重新做设计，浪费算力且结果语义错误；英文版虽先 evaluate 但仍多出一个 design 阶段。
- **证据**：

```text
PYTHONPATH=src python -c "from engine_agent.orchestration.planning.turbine import turbine_task_plan as t; print(t('对当前涡轮66维设计进行性能评估')); print(t('Evaluate the current 66-dimensional turbine design')); from engine_agent.orchestration.planning.component_requests import _component_plan_needs_deep_reasoning as n; print('deep_llm_called=', n('对当前涡轮66维设计进行性能评估', ['design','evaluate']))"
实际输出：
['design', 'evaluate']
['evaluate', 'design']
deep_llm_called= False
```

- **复现**：

PYTHONPATH=src C:/Users/DTRC-ZXL/miniconda3/envs/turbo-agent/python.exe -c "from engine_agent.orchestration.planning.turbine import turbine_task_plan as t; print(t('对当前涡轮66维设计进行性能评估'))"  # 期望 ['evaluate']，实际 ['design','evaluate']


## 2026-09-08：燃烧室｜燃烧室“名动式”设计请求在 fast 模式被判为 chat

- **严重度**：P2　**复核**：CONFIRMED
- **现象**：“开始燃烧室设计 / 燃烧室设计”返回 ['chat']；fast 模式下直接不设计（deep 模式因 fast_plan==['chat'] 才会回退 LLM，无法保证修复）。
- **根因**：src/engine_agent/orchestration/planning/combustion.py:64-72 explicit_design 只认“(生成|创建|设计)+可数词+燃烧室”或“…方案/候选”结尾，名词在动词前（“燃烧室设计”）不匹配。
- **涉及位置**：src/engine_agent/orchestration/planning/combustion.py
- **影响**：燃烧室设计的中文常用语序不被识别，fast 模式直接聊天回复。
- **证据**：

```text
PYTHONPATH=src python -c "from engine_agent.orchestration.planning.combustion import combustion_task_plan as c; from engine_agent.orchestration.parsing.field_images import combustion_field_image_request as f; [print(repr(t), c(t, {}, combustion_field_image_request=f)) for t in ['开始燃烧室设计','燃烧室设计']]"
实际输出：
'开始燃烧室设计' ['chat']
'燃烧室设计' ['chat']
```

- **复现**：

PYTHONPATH=src C:/Users/DTRC-ZXL/miniconda3/envs/turbo-agent/python.exe -c "from engine_agent.orchestration.planning.combustion import combustion_task_plan as c; from engine_agent.orchestration.parsing.field_images import combustion_field_image_request as f; print(c('开始燃烧室设计', {}, combustion_field_image_request=f))"  # 期望 ['design']，实际 ['chat']


## 2026-09-08：燃烧室｜英文界面"Combustor Design"推荐语被规划为 chat，不触发任何工程动作

- **严重度**：P2　**复核**：CONFIRMED
- **现象**：英文界面点击燃烧室设计入口，快速规划返回 ['chat']，用户得到闲聊/知识回答而非生成燃烧室方案。默认深度模式因 fallback 为 chat 会改走 LLM 规划，但在快速模式下必然失败。
- **根因**：src/engine_agent/orchestration/planning/combustion.py:64-72 的 explicit_design 正则只匹配中文（"生成/创建/设计...方案"、"生成...燃烧室"），英文 "generate three combustor schemes" 不匹配；report/visualize/simulate 也不匹配，:103-108 落到 ["chat"]。
- **涉及位置**：src/engine_agent/web/static/js/app/core.js:425；src/engine_agent/orchestration/planning/combustion.py:64-72,103-108
- **影响**：英文用户点"燃烧室设计"没有任何设计产出（快速模式），功能不可用。
- **证据**：

```text
PYTHONPATH=src ...python.exe focus_probe.py：
combustion/design/en
  resolve_component_intent -> combustion
  fast plan -> ['chat']
对照中文：combustion/design/zh -> ['design', 'visualize']。
```

- **复现**：

语言切到 English，规划模式切到"快速模式"，点击欢迎卡片 "Combustor Design"，或运行 focus_probe.py 查看 combustion/design/en 一行。


## 2026-09-08：视觉｜pareto_front.png 图例中的 "Pareto front" 无可见元素：帕累托前沿退化为单点，标题仍写 trade-off

- **严重度**：P2　**复核**：CONFIRMED
- **现象**：本次 run 的 pareto_front.png 图例列出红色实线「Pareto front」，但图中没有任何红色折线；该批次 200 个有效点里只有 1 个非支配点，绘制单点折线不产生可见线段，仅在最左下的星标外画了一个红圈。同时标题写着 thrust / compressor-flow「trade-off」，而实际不存在任何权衡（一个点同时是两目标最小）。
- **根因**：绘图逻辑本身对单点非支配集无退化处理：argsort 后 axis.plot 只有 1 个数据点，Matplotlib 不会画出线段，但图例仍注册该条目；而「trade-off」的标题是硬编码，未根据非支配集大小调整。数据侧成因是代理模型给出一个在两目标上同时最小的候选，帕累托前沿退化为单点。
- **涉及位置**：src/engine_agent/engineering/performance/sort_schemes.py:78-89（axis.plot 单点画折线）、sort_schemes.py:103（标题 Design-point thrust / compressor-flow target trade-off）、sort_schemes.py:35-44（pareto_optimal_flags）
- **影响**：用户从图例判断「有帕累托前沿」，但图上找不到对应曲线，会误以为绘图失败或漏画；标题声称存在推力—流量权衡，而实际该批设计不存在权衡，可能误导设计决策。
- **证据**：

```text
复现命令：
$ python -c "import csv,numpy as np; rows=[r for r in csv.DictReader(open('var/runtime/runs/r_fe30ad2c18961e03/result/overall_design/ranked_schemes.csv',encoding='utf-8-sig')) if r['ranking_score']]; pts=np.array([[float(r['thrust_error_relative']),float(r['compressor_mfr_in_error_relative'])] for r in rows]); nd=[i for i,p0 in enumerate(pts) if not np.any(np.all(pts<=p0,axis=1)&np.any(pts<p0,axis=1)&(np.arange(len(pts))!=i))]; print('valid',len(pts),'non-dominated',len(nd),nd)"
输出：
  valid 200 non-dominated 1 [0]
CSV 中 is_pareto_optimal=='true' 的行数为 1（仅 rank 1，x=0.00372%、y=0.00108%，两目标均为全局最小，支配其余 199 点）。
图像证据：裁剪 var/runtime/runs/r_fe30ad2c18961e03/result/overall_design/pareto_front.png 左下区域（保存为 C:/Users/DTRC-ZXL/AppData/Local/Temp/engine_agent_audit/crop_ll.png）可见：图例有红色线样例，图内只有最左星标外的一圈红环，无红色折线。
```

- **复现**：

打开 var/runtime/runs/r_fe30ad2c18961e03/result/overall_design/pareto_front.png，对照图例找红色 Pareto 折线；再用上面的 python 一行命令统计 non-dominated 点数=1。


## 2026-09-08：视觉｜Viewer 结构强度渲染未显式传 extract_surface 的 algorithm 参数，触发 PyVista FutureWarning

- **严重度**：P3　**复核**：CONFIRMED
- **现象**：结构强度渲染路径每次调用都发出 PyVistaFutureWarning；在测试把该警告升级为异常时渲染直接失败。
- **根因**：src/engine_agent/viewer/rendering/structural.py:25 `surface_transform=lambda mesh: mesh.extract_surface()` 未显式传 `algorithm=`，pyvista 对默认值变更发 FutureWarning。
- **涉及位置**：src/engine_agent/viewer/rendering/structural.py:25
- **影响**：当前仅日志告警噪声与测试失败；pyvista 未来变更默认算法后渲染结果可能改变。
- **证据**：

复现命令：PYTHONPATH=src C:/Users/DTRC-ZXL/miniconda3/envs/turbo-agent/python.exe -m pytest -q -p no:cacheprovider "tests/unit/test_viewer_layers.py::test_structural_facade_preserves_parsing_stats_defaults_and_rendering"；输出：`E pyvista.core.errors.PyVistaFutureWarning: The default value of algorithm for the filter UnstructuredGrid.extract_surface will change in the future...`，栈 `src\engine_agent\viewer\rendering\structural.py:25: in <lambda>` → `src\engine_agent\viewer\rendering\scene.py:150: in add_scalar_meshes`。

- **复现**：

运行上述 node ID（测试内 warnings.simplefilter('error', pv.PyVistaFutureWarning)）。


## 2026-09-08：视觉｜pareto_front.png 色标 "Composite ranking score" 亮度语义与数据相反：最亮黄点是最差方案

- **严重度**：P3　**复核**：CONFIRMED
- **现象**：色标标注为「Composite ranking score」（通常约定分数越高越好），但实际编码的是两个相对误差之和（越小越好）。viridis 色标下最亮黄点对应最大值，即最差方案（rank 200），最优点 rank 1 反而是最暗的深紫色，视觉显著性完全颠倒，且色标未标注「lower is better」。
- **根因**：色标名称沿用了 CSV 的 ranking_score 字段名，但该字段语义是两目标相对误差之和（惩罚项，越小越好）；同时用 viridis 顺序色标，使最大值最显眼，未反转色标或标注方向。
- **涉及位置**：src/engine_agent/engineering/performance/sort_schemes.py:77（figure.colorbar(..., label='Composite ranking score')）、sort_schemes.py:180（scores = error_array + flow_error_array）
- **影响**：仅凭图形挑选方案时，用户容易被最醒目的黄色点吸引而选中误差最大、排序最差的设计；需要回查 CSV 才能发现方向相反。
- **证据**：

```text
复现命令：
$ python -c "import csv; rows=list(csv.DictReader(open('var/runtime/runs/r_fe30ad2c18961e03/result/overall_design/ranked_schemes.csv',encoding='utf-8-sig'))); mx=max(rows,key=lambda r: float(r['ranking_score'])); print({k:mx[k] for k in ('candidate_id','ranking_score','thrust_error_relative','compressor_mfr_in_error_relative','rank')})"
输出：
  {'candidate_id': '115', 'ranking_score': '0.13211365012516507', 'thrust_error_relative': '0.07891462884835712', 'compressor_mfr_in_error_relative': '0.05319902127680795', 'rank': '200'}
该值对应图中右上角最亮的黄点（x≈7.89%、y≈5.32%），而 rank 1（score 0.00479）在图中为深紫色点。裁剪右上角（crop_tr.png）确认该黄点位于色标最大值端。
```

- **复现**：

打开 pareto_front.png 看右侧色标「Composite ranking score」；对照 ranked_schemes.csv 中 ranking_score 最大行（candidate_id=115，rank=200）即图中最亮黄点。


## 2026-09-08：测试｜black --check 在 src 上失败，162/527 个文件不符合已配置的 black 26.5.1 格式

- **严重度**：P3　**复核**：CONFIRMED
- **现象**：执行 black --check src 退出码 1，列出 162 个文件 would reformat；格式基线不通过。
- **根因**：src 未按仓库自身固定的 black 版本/行宽格式化；仓库无 .github/workflows、无 pre-commit，格式检查未被 CI 强制，长期漂移。
- **涉及位置**：pyproject.toml:74-76（dev 依赖 black==26.5.1）
- **影响**：静态格式基线不绿；纯格式差异，无运行时影响。
- **证据**：

复现命令：C:/Users/DTRC-ZXL/miniconda3/envs/turbo-agent/python.exe -m black --check src；输出末尾 `162 files would be reformatted, 365 files would be left unchanged.`，`BLACK_EXIT=1`；版本 `python -m black, 26.5.1`；仓库已配置 `[tool.black] line-length = 100, target-version = ["py311"]`（pyproject.toml:74-76）。样例差异：src/engine_agent/engineering/compressor/paths.py 中被 black 合并为恰好 100 列的一行。

- **复现**：

在仓库根执行上述 black 命令（black==26.5.1 已在 dev 依赖中固定）。


## 2026-09-08：测试｜仓库根目录存在未跟踪的本地 Backup 目录，导致发布边界合同测试失败

- **严重度**：P3　**复核**：CONFIRMED
- **现象**：发布边界合同测试断言根目录只含允许目录，实际多出 'Backup'，测试失败。
- **根因**：本机遗留空目录 Backup/（.gitignore:2 忽略、未跟踪），而合同测试按发布布局对根目录做严格白名单断言。非源码缺陷，属本机环境残留。
- **涉及位置**：E:/Work/Postdoc/Test/03_LLM/ENGINE_AGENT/Backup（tests/contract/test_release_boundaries.py:136）
- **影响**：本机 contract 基线无法全绿；不影响 wheel 产物（BugLog 记录独立 wheel 审计通过）。
- **证据**：

复现命令：PYTHONPATH=src C:/Users/DTRC-ZXL/miniconda3/envs/turbo-agent/python.exe -m pytest -q -p no:cacheprovider "tests/contract/test_release_boundaries.py::test_checkout_root_contains_no_cache_legacy_or_machine_local_assets"；输出：`E AssertionError: assert {'.claude', '...scripts', ...} <= {'.claude', '... 'build', ...}` / `Extra items in the left set: 'Backup'`（tests/contract/test_release_boundaries.py:136）。佐证：`git check-ignore -v Backup` → `.gitignore:2:Backup/ Backup`；`git ls-files Backup` 为 0（未纳入版本控制，为空目录）。

- **复现**：

在仓库根执行 `ls -la Backup` 确认存在，再运行上述 node ID。


## 2026-09-08：覆盖缺口与后续测试建议

以下为覆盖缺口审查结果。所有探测均在临时目录 `C:/Users/DTRC-ZXL/AppData/Local/Temp/engine_agent_audit` 下执行，未改动仓库源文件，未启动任何商业求解器。

约定：`PY=C:/Users/DTRC-ZXL/miniconda3/envs/turbo-agent/python.exe`，`T=C:/Users/DTRC-ZXL/AppData/Local/Temp/engine_agent_audit`。

---

## 一、重要且可实测、但完全未覆盖的方向（含最小探测命令）

**1. 打包 / wheel 发布边界（最优先，且已实测发现缺陷）**
- 为何重要：`pyproject.toml` 有发布边界清单，`scripts/audit_wheel.py` 是发布闸门，但审计从未真正构建并审计过 wheel；`tests/unit/test_audit_wheel.py` 只用 `zipfile.writestr` 造合成 wheel。
- 探测命令：
  ```
  cd E:/Work/Postdoc/Test/03_LLM/ENGINE_AGENT
  $PY -m pip wheel . --no-deps --no-build-isolation -w $T/wheel2
  $PY scripts/audit_wheel.py $T/wheel2/engine_agent-0.3.0-py3-none-any.whl; echo exit=$?
  ```
- 实测输出（exit=1）：
  `wheel audit failed: forbidden wheel entries: engine_agent/engineering/compressor/models/diffusion_unet.py, .../prior_unet.py, .../vit.py`
- 根因已定位：仓库根被 gitignore 的陈旧 `build/lib/` 残留了这三个已从 `src` 删除的模块，setuptools 增量复用 `build/lib` 把它们打进 wheel。干净源码副本可过闸：
  ```
  cp pyproject.toml README.md $T/cleansrc/ && cp -r src $T/cleansrc/src
  (cd $T/cleansrc && $PY -m pip wheel . --no-deps --no-build-isolation -w $T/wheel3)
  $PY scripts/audit_wheel.py $T/wheel3/*.whl   # audited ...: 558 entries, exit=0
  ls build/lib/engine_agent/engineering/compressor/models/   # 残留 diffusion_unet.py/prior_unet.py/vit.py
  ```
- 附带陷阱：从仓库根执行 `$PY -m build` 会命中本地 `build/` 目录（`build.__file__=None, path=[...\ENGINE_AGENT\build]`），报 `No module named build.__main__`；且环境未安装 PyPA `build`（`pip show build` 不存在）。

**2. CLI 入口端到端（真实 runtime，而非替身）**
- 为何重要：`tests/unit/test_storage_cli.py` 把 `_storage_maintenance` 换成 `_FakeMaintenance`，真实 `storage_main → create_application_container → SqliteSessionRepository → StorageMaintenance` 全链路未被审计。
- 探测命令（全部返回 `ok:true`）：
  ```
  ENGINE_AGENT_DATA_DIR=$T/rt ENGINE_AGENT_ASSET_DIR=$T/assets $PY -c "from engine_agent.cli import storage_main; storage_main(['inspect'])"
  ... storage_main(['reconcile']) / ['prune'] / ['recover-visualizations','--session-id','nosuch','--run-id','r_0000000000000000']
  $PY -c "from engine_agent.cli import web_main; web_main(['--port','70000'])"   # 期望 exit=2
  ```
- 实测：inspect/reconcile/prune 均 `ok:true`；非法端口 exit=2；`recover-visualizations` 对未知 id 返回 `{"ok":false,"error":{"type":"StorageSafetyError",...}}`。结论：CLI 真实路径无新缺陷，但属于未审计方向。

**3. 依赖与版本兼容**
- 为何重要：pyproject 精确锁死 25 个包，但没有测试校验实际环境。
- 探测命令：用 `importlib.metadata.version` 对比 pyproject 的 `dependencies`，逐项打印 `OK/DRIFT`。
- 实测：24/25 完全一致；唯一 `DRIFT` 是 `torch pinned=2.5.1 installed=2.5.1+cu124`（本地 CUDA 构建，属正常 local version）。`pywebview` 未安装（optional visualization 依赖），`pyvista/scikit-learn/gmsh/CoolProp/pymoo/torch` 均已装。

**4. Viewer 三维链路（HTTP + pyvista 渲染）**
- 为何重要：审计的“可视化视觉审查”只看了产出 PNG，未走 Viewer 服务的请求链路。
- 探测命令：
  ```
  $PY -c "from engine_agent.viewer.app import create_app; c=create_app({'TESTING':True}).test_client(); print(c.get('/healthz').status_code, c.get('/api/session_history').status_code, c.post('/render', json={}).status_code, c.post('/screenshot', json={}).status_code)"
  ```
- 实测：`/healthz`→200、`/api/session_history`→200、`/readyz`（空体）→400、`/render`/`/screenshot`（无数据集）→410，均为结构化 JSON，无异常泄漏。`tests/integration/test_viewer_packaging.py` 存在但用 FakeProcessor mock 掉 `export_html`，真实 pyvista 无头渲染仍未被审计。

**5. 并发 / 压力**
- 为何重要：`web_main` 用 `threaded=True`，SQLite 是共享写点。
- 探测命令与实测：
  - 5 线程同会话 `POST /api/chat`：结果 `1×200 + 4×409`（错误体为中文“系统正在执行另一个任务”），未损坏状态。
  - `SqliteSessionRepository` 8 线程 × 50 次 `save/load`：`errors=0`，WAL + `busy_timeout` 生效。
- 结论：未发现并发缺陷，但该方向从未被审计；进度订阅上限 `ENGINE_AGENT_MAX_PROGRESS_SUBSCRIBERS`、SSE 多订阅者压力未测。

**6. 异常注入（HTTP 边界系统性 fuzz）**
- 探测命令：遍历 `app.url_map`（排除 `/api/chat*` 与带路径参数的规则），对每个路由发送 `{not json` 原始体、list/str/null JSON、20 万字符 label，收集 `>=500` 与堆栈/路径泄漏。
- 实测：仅复现已确认缺陷 #9（`DELETE /api/sessions/trashed` 非对象 JSON → 500），其余路由无新增 5xx、无 `Traceback`/绝对路径泄漏。`/api/chat` 工作流抛错时路径被 `[server-path-redacted]` 正确脱敏。

**7. 日志与诊断 / 可观测性**
- 为何重要：审计未涉及运行时诊断。
- 探测命令与实测：
  ```
  grep -rn -E "FileHandler|RotatingFileHandler|basicConfig|dictConfig" src/engine_agent --include=*.py   # 无任何输出
  grep -rn "\bprint(" src/engine_agent --include=*.py | wc -l    # 741
  grep -rn "traceback.print_exc" src/engine_agent | wc -l        # 22
  ```
  `var/runtime`（临时 runtime）下无任何 `*.log`；`diagnostics_dir` 仅被 `platform/maintenance.py` 引用。结论：无持久日志、无日志级别/轮转配置，异常只 `print` 到 stdout/stderr。

**8. i18n 英文路径（Viewer 与 CFD Monitor 完全零翻译）**
- 探测命令与实测：
  ```
  grep -o -P '[\x{4e00}-\x{9fff}]+' src/engine_agent/viewer/templates/index.html | wc -l      # 143
  grep -o -P '[\x{4e00}-\x{9fff}]+' src/engine_agent/web/templates/cfd_monitor.html | wc -l   # 32
  grep -c data-i18n src/engine_agent/viewer/templates/index.html src/engine_agent/web/templates/cfd_monitor.html  # 0 / 0
  ```
- 主界面 `i18n.js` 的 132 个 key 用 node 校验 zh/en 全部齐备（无缺失），所以 i18n 的缺口不在翻译表，而在 Viewer/cfd_monitor 两个界面根本没有 i18n 机制。

**9. 恢复 / 重放与存储维护边界**
- 探测命令：`storage_main(['recover-visualizations', ...])`（未知 session/run）、`['prune']`（dry-run）。
- 实测：recover 对未知 run 返回结构化 `StorageSafetyError`；prune dry-run 返回 `candidate_count=0`。`reconcile`/`prune --apply` 的真实删除/重登记路径、以及 #18/#20 涉及的 `.completion.json` 边界，仍未被审计。

**10. 外部资产 / 可执行文件就绪预检**
- 探测命令（只读）：
  ```
  $PY scripts/validate_external.py inspect --project-root .
  ```
- 实测 `ready` 字段：`geometry=false, numeca=false, cfx_pre=false, cfx_solve=false, cfx_post=false, cfx_stop=false, models=true, cfx_seed=true, structural=true`（反映本机配置，未启动求解器）。EngineAgent 自身没有类似 `doctor` 的预检 CLI，审计也未覆盖“资产/EXE 就绪性”这一失败前置条件。

**11. 安装环境污染 / 入口点漂移**
- 探测命令与实测：
  ```
  ls .../envs/turbo-agent/Scripts/ | grep -i engine   # engine-agent-web/viewer/storage + 多余的 engine-sim.exe
  cat .../site-packages/__editable__.engine_sim-0.1.0.pth  # → E:\Work\Postdoc\Test\03_LLM\agent-plugin\engine-agent-plugin\src
  engine-sim.exe --help   # 输出 init/doctor/workflow/compressor/turbine/combustion/... 旧项目子命令
  ```
- `pyproject.toml` 只声明 3 个 console script，但环境中多出一个指向**另一个项目**的 `engine-sim.exe`（`engine_sim-0.1.0` editable）。这是环境隔离问题，不是仓库源码缺陷，但会让“跑一下 CLI”的测试拿到别的项目的代码。

**12. 数据迁移 / schema 升级（建议补测，未取得结论）**
- 探测命令：用 `sqlite3` 造一个 `PRAGMA user_version=999` 的库，调用 `SqliteSessionRepository(path)`，检查是否抛 `UnsupportedSchemaVersionError`；并运行 `$PY scripts/migrate_runtime.py --help`。此方向仓库有 `tests/unit/test_migration_pipeline.py`，但审计未触碰。

---

## 二、探测中新发现的、有证据的缺陷（补充到缺陷清单）

- **[打包/P1] 陈旧 `build/lib` 把已删除模块带入 wheel，发布审计闸门失败**
  - 复现：见上“方向 1”。仓库根构建 → `scripts/audit_wheel.py` exit=1；干净源码副本构建 → exit=0（558 entries）。
  - 证据：`build/lib/engine_agent/engineering/compressor/models/{diffusion_unet,prior_unet,vit}.py` 存在，而 `src/engine_agent/engineering/compressor/models/` 中不存在。
- **[i18n/P2] Viewer 与 CFD Monitor 界面完全无 i18n，英文路径不可用**
  - 证据：见上“方向 8”（143/32 处中文字面量，`data-i18n` 计数 0）。
- **[可观测性/P3] 无任何持久日志/日志配置**
  - 证据：见上“方向 7”（无 handler/config，runtime 无日志文件，741 处 `print`、22 处 `traceback.print_exc`）。
- **[环境/P3，非源码缺陷] 环境安装了指向另一项目的 `engine-sim.exe`/`engine_sim-0.1.0` editable**
  - 证据：见上“方向 11”。

---

## 三、已确认 35 项缺陷的共同根因

- **根因 A：UI 推荐语是第二套“能力规范”，与后端 planner/能力注册表不同步**
  - 覆盖：#2、#3、#4、#8、#24、#25、#27（#26 部分）。`core.js` 的 hint/推荐 prompt 手写死文本，既不知道后端真实任务类型，也没有中英文一致的意图映射；`hintTexts` 甚至没有入口调用。
  - 修复方向：推荐语与 hint 从后端能力注册表生成，或至少建立“推荐语→意图→能力”的单一映射并加合同测试。
- **根因 B：意图/规划的关键词规则过于狭窄，且只覆盖中文/单一语序**
  - 覆盖：#1、#5、#6、#7（以及 #8/#24/#25 的英文侧）。压气机/燃烧室“名动式/启动/进行”式请求落到 chat；总体跨部件计划丢失燃烧室；`生成N个方案`多出 chat。
  - 修复方向：意图判定改为规范化+动词/名词槽位匹配，并让多部件计划对每个部件显式校验“已分配任务”，而非静默丢弃。
- **根因 C：Web blueprint 层缺少统一的请求校验 / 错误归一化边界**
  - 覆盖：#9、#10、#11、#13（#12 为路由注册顺序）。各 blueprint 各自 `request.get_json`，有的直接把 `str(exc)` 或 Python 异常文本回给客户端，没有全局请求体大小/字段长度上限，也没有统一 4xx/5xx 映射。
  - 修复方向：集中式请求 schema + 统一错误映射 + 全局 body 上限；静态路由 `/trashed` 注册顺序修正。
- **根因 D：会话写入路径缺少状态守卫，且汇总元数据是压气机专用 + 时间语义混用**
  - 覆盖：#14、#15、#16、#17。`created_at` 混用本地 naive 与 UTC；`task_count/design_count` 只统计 compressor；`conversation_count` 把 `agent_update` 系统事件算入；写路径不校验 trashed/archived。
  - 修复方向：会话状态机在写入前统一校验；元数据聚合按部件通用化；时间统一 UTC aware。
- **根因 E：Run/Artifact 完成不是一次原子事务，manifest 登记不去重**
  - 覆盖：#18、#19、#20。结果目录先原子 move、再写 `.completion.json`，中间失败即孤儿；目录 artifact 与子文件/逻辑目录重叠登记导致 `retention_bytes` 虚高；`reconcile` 忽略 `include_key_files=false`。
  - 修复方向：把“移动 + 完成标记 + 登记”纳入同一可恢复事务，或先写完成标记再发布；登记时按 artifact 根去重。
- **根因 F：跨部件边界条件没有类型化合同承载**
  - 覆盖：#21、#22、#23。总体→压气机 CFD 进口气动参数不传递；涡轮质量流量误用压气机进口流量；目标流量为 0 时未保护除法。
  - 修复方向：定义统一的“设计点/边界条件”数据契约，各部件从该契约取值；对 0/负流量等边界显式校验。
- **根因 G：前端表现层与后端能力/数据无合同**
  - 覆盖：#26、#27、#33、#34、#35。硬编码中文、hint 与能力不一致、Pareto 单点仍标 trade-off、色标语义反转、`engine_cutaway.png` 是从 Web 静态资源复制的固定图。
  - 修复方向：可视化标题/图例/色标由数据驱动生成，静态示意图标注为示意或按设计生成。
- **根因 H：平台/库版本相关的运行时假设未被测试覆盖**
  - 覆盖：#28、#29、#30。pymoo 编译扩展整型 dtype（Windows）、CFX 收敛门控默认阈值与合同断言不一致、PyVista `extract_surface` 未传 `algorithm`。
  - 修复方向：对这些第三方边界加最小运行时冒烟（可在 CI 用 stub/假数据，不启动求解器）。
- **根因 I：仓库卫生与静态基线未纳入闸门**
  - 覆盖：#31、#32。未跟踪的 `Backup/` 目录破坏发布边界测试；`black --check` 162/527 文件不通过。
  - 修复方向：把 `Backup/` 等本地目录移出工作区或加入边界测试忽略；格式检查纳入提交前闸门。
