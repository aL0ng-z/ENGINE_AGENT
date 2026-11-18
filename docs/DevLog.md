## 2026-11-18：重写智能体与工具导览，调整工程结果的数值显示

- README 以总体方案派生部件设计为例，说明总师、三个部件负责人和六类专家如何协作。按专业列出四个领域的 38 个 MCP 工具及用途，整理启动、授权和结果存储说明。
- 聊天答复、网页方案表与新生成的整机设计报告对常规工程量采用约 5 位有效数字，微小量采用科学计数法。网页可在重新打开会话时缩短历史答复中的长小数，并保留用户原文、代码及明确要求的精确数值。
- 显示格式只作用于文本。工程输入、跨部件交接、容差判定和机器可读结果继续使用原值。压气机 22 维参数表也能显示原先会被固定两位小数抹去的小系数。
- 对照工程工具目录核对了 README 中全部名称和专业归属。使用临时 MCP 服务生成并下载同一运行的 Markdown 与 JSON，验证了报告读数与原始数据。定向回归覆盖聊天代码与链接、方案表、微小残差及临界容差；两个显示为 400 N 的数值仍可按 8e-6 N 的原始差值判定超差。

## 2026-11-18：拆分 Web 编排与本机工程 MCP 服务

- 新增独立工程服务、Streamable HTTP 工具目录和宿主管理接口。Web 启动时验证服务身份、版本和工程目录，并使用对应凭据。
- Agent 与工程数据库各自持有任务、运行和事件。浏览器通过 Web 访问工程产物，Viewer、监控和工程配置由工程进程处理。
- 工程调用记录按上下文和稳定请求号去重，后台任务记录用于编排重连。启动与客户端配置见 README。
- 实际通过标准 SDK 发现 38 个工具及 19 个专业组合，验证部分完成结果、产物下载、资源读取、求解拒绝、冻结参数、请求冲突和总体候选继承。
- 受控慢任务覆盖 Web 正常关闭、进程被终止、重启前工程已完成及等待确认四种时序。直接聊天与后台任务可接回原图线程，工程调用仅执行一次。
- 从仓库外使用 wheel 安装的 Web、MCP、Viewer 和存储入口通过验证。离线清理检查双目录所有权，可在工程库已清理后继续删除相应聊天记录和图线程。
- 最终非外部回归 2211 passed、6 skipped（Windows 符号链接权限）、3 deselected（机器资产）；`pip check` 通过。
- 按本机配置正式启动 Web 与 MCP，新建两套状态库和图检查点库。验收会话 `mcp_cutover_check` 通过前台提交后台任务，经补充几何 `scheme_01` 完成 `combustion_preflight_tool`，调用终态为 succeeded，无求解器 Run。
- 切换时将 10 个会话、64 条 Run 和 1690 条产物记录对应的旧运行树暂存于 `var/runtime/.old-history-20261118/`，随后由用户手动清理。旧验收截图、诊断记录等 7 个顶层条目已移入 Windows 回收站，`var/` 现保留 `assets/`、`runtime/` 和 `releases/`。

## 2026-11-18：修复会话授权与工程结果，优化长会话任务查询

- 全自动模式取自前端开关成功保存的会话状态；兼容聊天参数不再参与授权。工作区恢复和迟到响应无法改写开关。直接聊天取消等待任务时同时结束业务轮次和 checkpoint，后台恢复保留已发出的求解确认。
- 原生工具在工程输入验证前核对用户明确指定的部件、字段和整数，数量、采样、种子和求解控制均可从原文还原。冲突时先追问，回复与同任务后续调用关联。测试同步生成批量 50、采样 100、总体排序保留 1 及当前 Fluent 配置的合同。
- 涡轮按执行状态、数值验收和产物可用性分别发布结果，取消优先写入终态。生成工具保存实际种子。压气机优化排除非有限预测，有限软约束候选仍可比较。
- 生产 Web 统一目录锁、恢复和关闭顺序。独立 Viewer、存储 CLI 和 Web 共享项目配置。历史结果打开前先激活 Viewer，以同一规则识别历史及当前结构目录。重试、迟到响应和弹窗失败由卡片反馈。
- 对话只读取活动任务和最近 8 条终态摘要，保留更早终态数量。普通轮询按更新时间取变化记录和在途任务，完整刷新保留历史及协作事件。用临时 SQLite 建立 4 项和 160 项任务，每项含 8 条事件、100 个性能数值、256 字符结果，分别测 5 次取中位数。4 项时对话准备从 2.39 ms 到 2.24 ms；160 项时从 58.41 ms 到 3.09 ms，模型上下文序列化大小保持 993 字节。160 项的原全量轮询为 102.10 ms / 308574 字节，新版全量为 142.63 ms / 310654 字节，后续增量为 6.08 ms / 6878 字节。这些是本机模拟会话的测量值。

- 在独立 Windows Python 3.11.15 环境安装含可视化依赖的 wheel，发现涡轮 NURBS 依赖漏声明，补入 `geomdl==5.4.0`。最终安装包通过 `pip check`。从仓库外启动实际命令，Web `/api/status` 和 Viewer `/healthz` 均返回 200，`storage inspect` 可用，Web 持锁时拒绝维护、退出后允许维护。使用临时配置和运行目录，已验收的 wheel 保存在本机 `var/releases/2026-11-18/`。

- 基线 `27bee62` 非外部全仓为 2160 通过、5 失败。修复后首轮 2196 通过、2 失败，发现等待轮次取消增加了 SSE 出口，涡轮发布后的进度包装也需计入事件合同。同步合同，补上进度代理转发 `simulation_complete.status`，验证部分完成状态实际进入 SSE 帧。最终运行 `turbo-agent python -B -X utf8 -m pytest -q --tb=short`，**2199 通过、0 失败、6 跳过、3 未选、1 条警告，195.62 秒**。跳过项均因当前 Windows 账户缺少创建符号链接权限，未选项按现有策略排除本机资产，警告来自 trustcall 的弃用导入。真实 LLM、机器权重和商业求解器未参与验收。

## 2026-11-16：统一生成式设计配置并采用自动随机种子

- 按用户要求，总体、压气机、涡轮统一默认方案1个、生成批量50、采样100步；同步Settings缺省值、`.env.example`及当前服务保存的真实配置。三组界面均只显示上述三个参数，移除总体排序保留数量、随机种子输入和“压气机 CFD 模型”；对应界面配置API白名单同步收窄，底层湍流模型配置保留。
- 用户确认每次生成自动随机：总体和涡轮正式设计入口在未显式提供seed时重新生成随机种子；压气机沿用既有自动随机逻辑。删除总体/涡轮固定种子Settings及旧编排/阶段执行器的默认种子注入，保留任务显式seed（含0）用于复现；总体排序缺省保留1个。
- 复用配置与阶段合同测试，验证统一默认值、持久化、移除字段拒绝修改、连续两次缺省生成使用新种子、显式种子0保持不变。定向检查 **121 passed**，未运行真实生成模型或商业求解器。
- 21:21按原环境重启服务（PID 54984，`127.0.0.1:5002`）；浏览器确认三组实际输入均为1/50/100，且无随机种子与压气机CFD模型分组。配置已生效，原会话结果保留；未commit/push。

## 2026-11-16：重启服务加载参数默认值修复

- 按用户要求，于21:05（Asia/Shanghai）确认无未完成Run或Turn后，用原 `turbo-agent` 环境重启 `engine-agent-web`；监听地址仍为 `127.0.0.1:5002`，新服务PID为30612。
- 首页HTTP 200、服务初始化成功；运行配置仍为压气机保留1个/批量50、涡轮候选10个，最新会话两项任务均保持completed。未提交新设计任务或启动商业求解器，未修改 `.env`。

## 2026-11-16：原生 Agent 未获用户明确指定时使用运行配置默认值

- 定位最新会话中三个部件均输出5个候选的原因：用户只在上一轮指定总体5个方案，三个设计专家却分别显式传入 `top_k=5` / `candidate_count=5`，覆盖了各部件默认值。
- 原生工具的生成数量、批量、采样步数、种子及CFX/Fluent控制参数默认省略；模型若覆盖，须按字段引用本次用户指令或追问回复。程序校验引用来自原文，不接受后台任务改写或工具事实作为用户来源；工程工具继续从请求Settings读取默认值，不复制默认常量或修改直接工具调用合同。
- 总体候选仍提供设计指标与工况，附带的旧核数/迭代数不再自动覆盖当前配置；各层明确区分用户原文与模型扩写任务，追问恢复保留本次用户参数指令。
- 新增用户原话、多部件不同数量、模型补参、错误引用扩写任务、生成控制参数和追问恢复等11项原生图回归；既有真实压气机handler测试补齐用户明确覆盖的原话，移除本轮重复的handler测试。更新README默认参数说明。
- 验证：新增11项回归通过，相关运行配置、总体继承、原生图与后台恢复检查通过。首批54 passed / 6 failed（新增断言误计无关自动填充字段，已修正）；第二批54 passed / 1 failed（既有测试仅传模型参数而未提供用户指令，已按新合同补齐）；最终该测试及包依赖/架构边界21 passed，1条既有trustcall弃用警告。批次有交集，不累加为全仓结果；git diff --check通过。
- 未改实际 `.env`、会话结果或机器资产，未重跑真实LLM、启动商业求解器、重启现有服务或commit/push；现有服务需重启加载代码。

## 2026-11-16：按已确认需求修复测试替身与过时断言

- 本次仅修改测试、golden与记录，不修改业务实现。结构发布测试补齐可选转速合同；性能投影替身复用真实Settings，保留原始CFD结果及演示投影不可用于验收的检查。
- 涡轮默认值改为执行时继承请求Settings，并联验既有配置继承/显式覆盖测试；效率测试按已确认的单侧下限和最大化要求，覆盖高效率不受罚、低效率受约束、流量与膨胀比双侧偏差。
- 批处理验证线程继承实际绑定的runtime与execution及上下文退出复位；CFD失败保留诊断但不运行下游；追问测试显式进入deep模式并断言分类模型确已调用，保留fast模式不调用模型的测试。
- Web恢复改验运行中/重启后的持久checkpoint、轮次与会话只读性；配置路由检查具体入口归属及GET/PATCH方法。前端断言同步协作历史重置边界，并加强既有真实JS测试：切部件保留SSE与消息，切会话关闭SSE并清消息，工作区视图仍失效重建。
- 工具schema golden只更新两处文件检查/环境预检说明，字段结构不变；SSE补timestamp并验证真实传输不改写生产者时间。按用户要求删除GA/PSO固定seed搜索轨迹断言及对应golden数据，保留参数变换、归一化和奖励函数数学golden。
- 定向批次先47 passed、1 failed（本次测试配置使用了不支持的参数，已改用真实环境注入接口），修正后相关2 passed，覆盖48个不同用例。首次全仓尝试发现两份手动写入JSON使用CRLF，已中止该轮并规范化为LF；canonical JSON补验1 passed。
- 修正后完成一次非外部全仓：**2149 passed、1 failed、6 skipped、3 deselected、1 warning，192.90秒**。原20项替身/旧断言失败消除；原GA/PSO混合用例保留的数学部分通过。仅剩根目录已有output/不符合白名单；6项跳过仍为Windows符号链接权限不足，3项外部资产主动排除，warning为trustcall弃用导入。
- 完整日志为tmp/test-contract-refresh-20261116/full-pytest.txt，中止尝试保留于同目录interrupted-pytest.txt。git diff --check通过；全仓后仅更新记录，未再改测试/业务代码或重复完整测试。未删除output/playwright、修改权限、读取真实.env/var资产、启动商业求解器或commit/push。

## 2026-11-16：修复三项新增审查缺陷

- 按批准方案修复完全访问模式保存、断线恢复后台轮询、燃烧室预检有效参数；保留既有22项测试失败，不修改其合同或golden。
- 完全访问模式保存成功后才发布状态，保存期间禁用切换与发送，保留会话/代次隔离及草稿；终态恢复复用后台任务轮询；预检按显式输入优先补入请求级默认值。
- 新增9个回归用例全部通过；真实JS覆盖保存成功/失败/跨会话及后台运行→等待确认→完成的恢复链，燃烧室6场景覆盖默认值与显式值优先及只读边界。前端4、恢复8、预检14项定向通过，补入成功发送断言及保存API合同后2项通过（有重叠不累计）。
- 最终一次非外部全仓：2128 passed、22 failed、6 skipped、3 deselected，186.88秒。22个失败nodeid与修复前清单完全相同，无新增失败；全仓日志tmp/review-977514a/fixes-pytest.txt。独立diff复核未发现新显著问题，REVIEW/BugLog将CR3-01～03更新为FIXED。
- 全仓后仅更新文档；未读取真实.env/var、运行商业求解器、重启服务或commit/push。

## 2026-11-16：完成977514a全面代码审查并记录三项新缺陷

- 按用户明确选择仅审查和复现，未修改业务代码、现有测试或配置；更新REVIEW与BugLog，保留前两轮10项已修复记录。
- 新确认同会话权限连续失败回滚P1、断线恢复遗漏后台轮询P2、燃烧室预检有效控制参数错误P2；记录真实JS/隔离工具证据与最小修复建议，本地探针保存在忽略目录tmp/review-977514a。
- 一次非外部全仓：2119 passed、22 failed、6 skipped、3 deselected，191.82秒。22项失败与原基线一致；补充历史GA/PSO随机流变更的数值合同解释，没有刷新golden或重复全仓。
- 完成编排、工程、Web与平台范围审查及新发现相邻路径核查，未确认其他新增显著问题；3项OPEN未修复。未调用真实LLM/模型/商业求解器，未读真实.env/var、重启服务或commit/push。

## 2026-11-16：完成两轮审查的十项修复与隔离验收

- 按批准方案并行修复权限回滚、服务关闭、快照与工作区恢复、Fluent控制继承、涡轮硬约束、wheel资源及存储计数；不扩入无关的22项历史测试失败。
- 关闭路径统一为拒绝新任务、取消排队与运行任务、按Run请求既有停止工具、等待执行与请求租约结束、关闭资源并最终释放owner；等待回答的任务保留checkpoint。
- 关闭准入与排空覆盖模型租约和会话保存/回收站等HTTP写请求；统一WebServices关闭拥有图连接与container资源，atexit仅作兜底。停止逻辑从蓝图抽为共用服务，复用既有工具和独立停止token，不新增强杀策略。
- 前端按会话/更新代次回滚权限；恢复历史同步清消息ID，快照按原始Run轮次过滤并识别stopped。任务API返回持久化权威工作区，任务历史只恢复图片与通知；同步对应API golden。
- Fluent新候选重新派生controls，旧候选仅按保存的fixed参数纠错；hard优化失败保留诊断并沿用既有短路。补齐涡轮包数据并验证真实wheel离线安装；容量纯元数据去重，回收量改用安全遍历stat总和，无schema迁移。
- 定向批次26、16、11、52（另1跳过）、112、118项通过，批次有重叠不累计。全仓一次2118 passed、23 failed、6 skipped、3 deselected（179.64秒）；逐项比较保留原22项失败。新增1项旧atexit断言及5个退出清理实例已修正，相关9项补验全通过、退出无异常；全仓后未改业务实现，未重复全仓。
- 测试使用turbo-agent、临时目录及受控替身；完整状态同步REVIEW/BugLog。未操作实际服务、真实模型、商业求解器或机器资产，未commit/push。

## 2026-11-16：第二轮代码审查确认五项新增缺陷

- 应用户要求继续审查，避开第一轮已确认问题；新增2项P1和3项P2，分别涉及跨会话完全访问模式回滚、服务停止时提前释放所有权、后台结果重放顺序、Fluent控制参数继承、容量重复计数。
- 用真实JS、后台服务/SQLite/RuntimeOwner、候选发布与输入绑定、RunManager发布回收进行定向复现；完整证据置顶写入REVIEW，按部件同步BugLog，保留上一轮记录。
- 未修改业务代码或测试；没有重复全仓测试，未调用真实模型/LLM/商业求解器，未读取真实密钥或改动运行数据，未commit/push。

## 2026-11-16：完成全项目代码审查并记录隔离复现证据

- 基于干净 `1fb84f2` 并行审查编排、工程领域、Web/Viewer及平台存储/进程/发布；本轮没有修改业务代码、配置或既有测试。
- 在 `docs/REVIEW.md` 置顶本轮报告并保留历史，按部件将5项P2 OPEN问题写入 `docs/BugLog.md`：历史去重与快照仿真列表、wheel缺涡轮资源，以及限定入口的stopped恢复和hard优化可行性问题。
- 非外部全仓基线一次执行：2090 passed、22 failed、6 skipped、3 deselected（169.32秒）。失败已区分旧合同、替身、golden及本地空output目录，未将所有红测直接视为产品缺陷。
- 定向证据来自真实JS函数、临时SQLite/Flask、干净wheel构建及真实pymoo配替身预测器；未调用真实LLM、商业求解器或读取真实密钥/模型资产，未commit/push。

## 2026-11-16：按任务边界整理系统配置并接通多部件默认参数

- 系统配置移除压气机入口总压、总温、出口静压和转速编辑项，后端白名单同步移除；界面说明设计目标与边界条件属于具体方案和工况，保留现有总体继承、任务覆盖及底层回退行为。
- 新增 Fluent 并行核数、迭代次数和求解超时编辑，探测超时只读；新增总体与涡轮候选数、批量、采样步数及随机种子，总体额外提供排序保留数量；压气机原有三项生成参数独立分组，湍流模型单列。
- 新参数贯通 Settings、环境变量序列化、原子保存及请求快照，直接工具调用仅对未显式传入的字段应用默认值；总体阶段解析器注入当前配置，种子保持按生成序列递增。
- 修正独立/跨部件/整机编排中的生成批量、采样步数及 Fluent 默认控制值；新总体候选的燃烧室工况桥采用当前 Fluent 核数与迭代数，已有确认设置和整机计划明确的候选数量仍优先。
- 更新 README 与 .env.example；未打印或改写实际 .env，未启动商业求解器、未改动模型资产。
- 验证：首轮配置/Settings/阶段执行器/前端资源 149 passed，2 failed，其中新增用例的几何 ID 修正为合法 scheme_01；另一项是既有工作区切换断言（test_live_workspace_switch_preserves_sse_and_collaboration_state）与未修改的 core.js 不一致，未扩大修复。后续配置与编排/架构针对性检查 48 passed，四项实际路由合同 4 passed；批次有重叠，不累加为全仓总数。
- 使用独立临时目录和 5019 端口预览，浏览器确认新分组、参数加载、Fluent 核数修改、保存提示及刷新后保留新值，确认四个边界条件输入框均已移除；未操作实际服务配置。

## 2026-11-16：统一图表、会话协作历史与默认交互

- 总体设计的实时结果投影过滤静态发动机配图，只展示设计类“Pareto分布图”；恢复接口使用同一名称和分类，旧任务读取时重新投影工具事实。用户主动请求的结构/装配图仍保留，未重算工程数据。
- 协作事件在原生图产生时附带event_id与UTC时间，在已有任务metadata中逐条保存，通过/api/tasks的agent_events重放；旧任务按task_id与日志序号稳定定位，不伪造缺失时间。前端按任务分组、事件身份去重，同文案的不同执行不再合并；新建/切换会话才清空历史，完成后切部件及普通聊天均保留。
- 模板、后端默认值、原生图缺省模型模式和前端初始化统一fast；新建/完整恢复旧会话默认快速，本次手动选择深度后切工作区不重置，不追改运行中任务。几何节点G占位改为统一图标。
- /api/conversation添加真实submitted_tasks、message_id及technical_details_requested；成功提交使用一句受理确认，前台不再将受理完成显示成工程完成。后台结果以已保存的消息ID防止重复展示，待确认和失败仍保留明确状态。
- 面向用户的最终报告默认隐藏内部编号、路径及候选ID列，受管理文件使用可读下载链接，方案预览以“设计批次”代替截断task_id。技术查询通过本次答复元数据按需展示，标记随消息保存，后续普通回答不继承；原始历史、工程数值和程序引用不改写。
- 浏览器验收发现旧回复单个字面量换行进入标题、反引号包围的Artifact路径变成可见Markdown链接源码，分别修复显示层规范化和可读链接转换；保留代码块、行内代码及Windows路径，未放松DOMPurify净化。
- 验证：后台/前端/图片组合16项通过；恢复与对话接口组合9项通过；原生图与生命周期组合初轮30 passed、1项旧用例从确认正文取任务ID失败，改用submitted_tasks并断言答复HTTP成功后补跑通过；API/SSE组新增响应字段按正式golden更新，未放宽合同断言。新显示案例补跑通过，git diff --check通过。各批次存在重复用例，不累加为全仓总数。
- 确认无活动turn/run后重启本地5002服务；真实既有会话恢复94条协作事件，切总体/压气机后仍94条，刷新后仍94条且快速模式选中；手动深度切区保持；总体预览直接选中已加载的Pareto图，助手可见文本未检出原始task/run/artifact标识。未新增真实LLM请求、未重放工程任务或启动商业求解器，未改var/assets、未commit/push。

## 2026-11-16：修正总体候选设计指标继承并精简对话展示

- 追溯会话中的“0.88 kg/s跨部件一致性约束”：它由对话总师扩写总体目标产生，代码没有该固定规则；本次实际压气机设计调用已使用候选41的流量0.8809467696558547、效率0.741472601890564和压比4.658295631408691，不能把文案误述当成实际工具采用0.88的证据。
- 对话总师与各工程角色明确区分总体输入目标和候选计算结果，禁止自行添加跨部件硬约束。绑定总体候选的压气机、涡轮及燃烧室设计工具，以候选target_bridge指标覆盖模型重复填写的同名目标；未绑定候选的独立设计仍使用用户目标，既有优化/仿真显式覆盖行为不变。
- 总师summary及公共提示词要求用Markdown组织简短结论、分节、列表和多方案指标表格，避免重复堆砌参数和引用，要求真实换行；不修改历史回复的存储内容。
- 协作区按真实phase显示简短阶段提示，完整专业回复保留在主对话/任务卡片；部分完成不再拼接全部issues，旧事件摘要限制80字并配合两/三行显示，避免窄栏被长回答占满。
- 主对话扩大可用宽度，统一标题、段落、列表和表格间距，并为任务卡片结果复用Markdown样式。显示时整理旧报告的【标题】、误转义段落和编号列表，保留数值、代码块、行内代码及用户原文；仍通过原有DOMPurify净化。
- 验证：14个唯一相关用例通过，包括三部件来源优先/无来源独立设计、原生图真实绑定冲突字段、原有候选与边界继承、优化显式覆盖、旧报告排版与数值/代码保留、实际协作函数长文精简、后台进度补绘及表格布局合同。测试替身缺少DOM接口时仅补齐替身；旧96%宽度及完整issues文本断言按新展示要求更新。
- 浏览器用已有真实会话复验，已显示方案分节标题和简短协作状态；未重新调用真实LLM或工程工具，未来模型是否遵循新排版提示尚未做供应商侧复验。确认无活动任务后重启5002服务加载后端规则；未改var/assets、未commit/push。

## 2026-11-16：修复后台设计结果与协作进度延迟显示

- 原生图收到子工具结果后立即投影已完成的业务事实，后台服务同步保存会话工作区和任务结果；不再等待各层模型完成总结才发布设计。终态合并保留已发布的工作区，任务状态仍由整条图的实际结果决定。
- 后台结果更新触发既有压气机方案预览加载；恢复接口识别原生工具的 `component_state.designs`，避免误报无设计，恢复页面完成后再刷新后台任务，防止预览被恢复流程清空。
- 普通聊天重置协作区后允许相同后台事件补绘，并避免重复追加时间线；协作终态单独跟踪，补上前台回复期间任务结束但事件序号未变的显示遗漏。服务重启或进度缓存过期时，从任务已保存的协作日志恢复最后阶段。
- 任务卡片在工具结束但图仍运行时显示“工具已返回，等待智能体继续处理”，不把工具成功伪装为整项任务完成；主对话草稿、定向答复和跨会话隔离保持原行为。
- 验证：使用turbo-agent与受控模型，覆盖模型等待期间查看/恢复设计、继续普通聊天、成功/失败/取消后保留结果、进度缓存清空后恢复协作状态；后台服务/前端11项、原生图与生命周期33项、恢复相关6项，共50个唯一相关用例通过，未重复累计补跑用例。首轮新增恢复断言误用了不存在的响应字段，按正式接口改为指定部件读取；前端用例发现并修复了终态补绘遗漏。
- 真实会话 `session_dc16453f0f1c483c902fe04c01ee29ae` 的后台任务于10:34:01自行进入partial；确认无活动turn/run后重启本地5002服务加载修复。浏览器复验显示2个基础方案/2个版本，协作区及任务卡片均为部分完成。没有重新调用真实LLM、生成设计或启动商业求解器，没有改动var/assets，没有commit/push。

## 2026-11-16：修复会话恢复锁及三项遗留检查失败

- 将会话生命周期锁与整轮对话锁分离：恢复接口读取原 memory 的快照，不等待模型结束；归档、回收站迁移/恢复与永久清理按对话锁→生命周期锁协调，竞争时保留409或批量部分失败语义，不在读取期间迁移产物。
- 使用 Event 控制并发顺序，验证对话未结束时恢复已返回、活跃会话禁止删除/归档、同会话读取与写操作互斥、不同会话不互相阻塞、批量清理只跳过冲突目标；未通过延长模型超时或放松状态码断言消除失败。
- 更新燃烧室性能提取 Journal 测试，精确断言当前输出目录下 Case/Data 和报告的绝对路径；覆盖项目内、项目外及含空格路径，保留显焓积分与零迭代合同，未改Fluent业务逻辑。
- 将两个Web golden规范为UTF-8/LF。消除CRLF后进一步发现两处既有issues键未排序，按现有canonical规则调整对象键位置；JSON字段值与数组顺序保持一致，未修改Git配置或放松格式测试。
- 验证：5项会话并发回归通过；路径/格式/后台/原生恢复组合首轮10 passed、1 failed（上述对象键顺序），仅修复后补跑格式项得到1 passed；会话Web API合同25 passed、59项无关用例未选中。合计41个唯一相关用例通过，无本轮未解决失败；不代表全仓或真实工程软件验收。
- 保留上一轮未提交修改；仅使用turbo-agent、临时数据与受控工作流，不启动项目服务、真实LLM或商业工程程序，不读取真实.env或改动var/assets，不创建commit/push。

## 2026-11-15：修复真实浏览器联调暴露的工程合同与展示问题

- 按 BRT-01～08 实施最小修复：CFX-Pre 导入路径按命令处理并补充失败阶段事实；压气机优化配置严格类型化，按总体候选引用继承目标，拒绝未知配置字段。
- 保留模型上下文中的精确目标桥接和求解边界，补非设计点专业委派说明；涡轮几何返回二维质量摘要与独立报告引用。
- 新增压气机 CFD/结构与燃烧室 Fluent 两个只读预检工具，区分静态就绪、缺失、无效与未验证，不创建工程 Run 或启动外部程序。
- 收紧工程斜杠文本脱敏；后台卡片使用短标题和完整详情，确认操作位于长文本前；同会话切部件保留后台运行/等待进度，跨会话仍清空旧状态。
- 验证：前端与公开文本18 passed，既有前端计划/恢复/部分完成17 passed；工程/优化97 passed、3项外部资产排除；原生事实/几何51个唯一用例通过；新增预检8项、既有capabilities/registry12项通过，schema/tool_layer/bootstrap组合25项通过。各批次按实际范围记录，不累计为全仓总数。
- 架构/依赖/Native Web/生命周期组合35 passed、1项已有恢复锁问题失败；另有未改web_api_matrix的CRLF格式断言和既有燃烧室probe相对路径断言失败，均记录于BugLog，未扩改无关代码或放松断言。`git diff --check`通过，仅既有换行提示；真实LLM语义、浏览器视觉与CFX软件复验未执行。
- 实施使用 `turbo-agent`、隔离数据和替身边界；项目服务保持关闭，未启动真实 LLM、NUMECA、CFX、Fluent 或结构程序，未读取真实 `.env`、修改 `var/assets`、创建 commit/push。CFX 命令修正尚待恢复调试后真实软件验证，不把字符串测试通过当成商业链路通过。

## 2026-11-13：第二轮实际功能流程缺陷修复

- R2-01：文件系统对账与过期清理按kind排除agent_task；保留工程Run标识严格校验，不改任务ID或数据库结构。
- 使用正式submit生成task_记录验证启动恢复，并覆盖waiting任务跨容器冷启动后继续原生图、过期后台任务清理及损坏工程记录仍报错。
- R2-02/05：结构复用读取所选Run已验证manifest中的条件，统一材料模式和实际转速比较；同条件结果复制到本次私有发布目录后走真实Viewer事件链，条件缺失或变化重新求解。设计点CFX应用现有求解配置修改器并记录实际湍流模型，模型变化参与复用判断。
- R2-03/04：原生涡轮方案序号可省略，保留正式工具默认值；候选摘要保留所有候选、指标、目标和精确引用，去除向量和重复派生数据。16K预算裁剪旧历史后仍正确选择非默认候选。
- R2-06/07/08：工作流可用性检查在入队/状态变更之前完成；会话恢复仅按目标会话协调并读取快照。终态产物同步独立记录待办，2/4/8秒三次重试及focus恢复；活跃任务仍持续更新状态，旧会话在途结果不污染新会话。
- R2-09：converse返回完整TurnResult，HTTP、数据库和SSE同步completed/partial/failed及issues；熔断只统计本次request_id的工程事实，保留已提交任务和完成结果。
- 验证：存储恢复/清理19 passed、1 skipped（符号链接权限）；原生专项23 passed、既有图/Web恢复22 passed，最后摘要修订相关8 passed（另以真实图验证16K窗口的10候选选择）。
- 验证：工程既有组合41 passed，结构/CFX/继承组合77 passed、3 deselected（外部资产）；真实可视化事件链补修后结构复用/布局18 passed。Web用户流程、前端轮询、API矩阵与SSE合同最终组合130 passed。批次有重叠，不累计为全仓总数。
- 更新API/SSE合同以反映issues字段、partial状态和忙碌期间只读恢复；补充真实submit标识、真实已发布候选与真实可视化事件链，避免用过度简化替身掩盖跨层错误。
- 本轮9项已验证并标为FIXED。验证使用turbo-agent、临时数据、替身模型与工程边界及Node；未进行商业求解器或真实浏览器视觉验收，未读取真实.env/资产，未创建commit或push。

## 2026-11-13：修复 REVIEW 已确认缺陷并校正审查结论

- 校正 REVIEW.md 的误报、概率性风险和既有工程策略，按部件记录 BugLog.md 的复现场景。
- 原生图限制结构化报告追问和递归步数，模型输入按预算压缩投影；修复参数与委派引用覆盖，保持权威事实和恢复状态完整。
- 请求级设计配置保留显式参数优先级；配置切换与对话、排队任务共享生命周期边界。
- 修复工程转速继承、效率单侧目标、旧工况误复用、燃烧室外部目录和模型缓存/随机状态；保留用户确认的固定工况及训练范围策略。
- 进程超时/取消复用进程树终止，输出回收有界；写维护命令获取RuntimeOwner，发布失败和半发布锁进入可恢复或失败状态。
- 缩短会话缓存全局锁持有时间，新增单会话摘要查询，将任务恢复统一到启动协调器。
- Web/Viewer补来源检查、产物隔离、终态轮询停止、当前视角截图和显示状态修复。
- 验证：架构边界及Web API合同101项通过；平台初轮71项通过、3项因符号链接权限跳过，新增平台/仓库/产物组合23项通过，最终半发布响应及CLI Host回归各2项通过。
- 验证：原生专项12项通过，生产集成/Native Web/恢复24项通过；工程137项通过、3项外部资产测试排除，集成/特性线71项通过，最后的转速优先链2项通过。
- 验证：Web/Viewer相关136项通过；截图最终修订13项通过，轮询最终修订及监控/配置/打包26项通过。各批次存在重叠，不相加为全仓测试总数。git diff --check通过，仅保留第三方弃用警告。
- Viewer截图验证覆盖消息来源、vtk captureImages及不重置相机合同，未执行真实浏览器视觉验收。测试使用turbo-agent、隔离SQLite/目录、替身模型与工程适配器，以及普通Python测试子进程；未读取真实.env/运行资产，未创建commit、push或启动商业求解器。

# 开发日志
## 2026-11-12：默认三栏比例调整为 3:2:1

- 将 JavaScript 默认比例和 CSS 初始宽度统一调整为 3:2:1，同步中英文恢复按钮和 README；保留已有拖拽比例记忆。
- 本次提交范围包含上一轮三栏自适应布局、核心工程配置编辑与持久化、CFX 默认参数统一，以及相关测试和文档。
- 验证：前端资源相关 30 项测试通过，修改的 JavaScript 语法检查与 `git diff --check` 通过；本次仅调整比例与文案，未重复执行已通过且未再修改的后端回归。

## 2026-11-12：三栏比例布局与核心工程配置面板

- 将三栏改为默认 3:1:1 的比例布局，支持拖拽记忆、恢复默认、窗口缩放和最小宽度保护。
- 扩展默认折叠的系统配置，新增工程与设计参数编辑、运行时只读配置，以及白名单校验和 .env 原子保存。
- 将后续任务绑定到最新配置快照，统一压气机与涡轮默认核数和迭代次数，保留任务显式参数优先级。
- 验证：使用 `turbo-agent`，新增配置保存及参数传递 18 项、相关接口/布局/工程回归 158 项、工具合同/依赖/计划与前端行为 29 项，共 **205 个唯一用例最终通过**。补充回归发现并修复协调者配置读取导入遗漏、同步出口压力默认值的工具合同说明，仅补跑受影响用例；第三方 `trustcall` 的弃用警告沿用现状。
- 隔离 Chrome 验收通过：两条分隔线拖拽、1200/1920/2560 宽度缩放、700 宽手机排列、刷新记忆、恢复默认、全屏进出和 Three.js 画布尺寸；配置草稿在语言/LLM 状态/折叠刷新后保留，正常保存、校验失败和 409 忙碌提示均符合预期。
- 更新 README、`.env.example` 和新增接口/工具输入合同；验证使用临时项目与 `.env`，未读取或修改真实 `.env`、本机资产，未调用真实 LLM 或商业求解器，未创建 Git commit。

## 2026-11-12：修复测试漏报、SSE 行号误报与 Node 环境处理

- 为后台任务、进度恢复和停止求解的异步前端测试增加断言完成标记，保留退出码与超时检查；补充永不 resolve 的 Promise 故障注入，确认 Node 提前正常退出不能再让测试误通过。
- 将 I/O 合同扫描目标迁到现有 `engineering/compressor/domain/`，要求源码集合非空；增加缺失目录和真实文件 I/O 的拒绝用例。
- 抽出测试专用的导入名称解析，架构纯净性、层间依赖和循环检查共用，统一处理绝对导入、相对导入及 `from ... import` 的子模块形式；覆盖 5 种等价违规写法。
- SSE 出口按文件、函数、调用类型及同类调用顺序匹配，行号保留用于排序与诊断；保持 39 个出口、33 个生产者和 6 个豁免及字段约束，补充排版变化可通过、字段变化和出口缺失必须失败的回归，不更新 golden 来迁就断言。
- 增加供 3 个前端测试模块使用的 Node 路径 fixture，缺少 Node 时沿用现有明确跳过策略；README 补充完整前端验证的 Node.js 前置条件，并将 BugLog 的 TST-01～05 标记为 FIXED。
- 验证：相关 **78 项用例分批最终全部通过**。首轮 `75 passed, 3 failed`，失败来自新标记与正常控制台日志的兼容、一个事件样例未含 fields；修正后仅补跑受影响的 8 项，结果 `8 passed`，其中 5 项与首轮重叠，未重复累计。另模拟 Node 不可用，4 项按预期明确跳过。历史清单合同同时完成全部非外部用例收集；业务源码未变化，未重复全量业务回归。
- 仅修改测试及说明文档，保留工作区已有修改；未读取真实 `.env`、操作本机资产或调用在线模型/商业求解器，未创建 Git commit。

## 2026-11-12：取消 DeepSeek 官方域名硬限制

- 按用户要求移除模型工厂对 `api.deepseek.com` 的硬编码拒绝逻辑，保留现有 DeepSeek 思考/工具协议适配及正式模型错误传播。
- `.env.example` 的可选 API 主机白名单默认留空；已有用户显式白名单与 URL 格式校验继续生效，不读取或修改真实 `.env`。
- README 和架构文档区分端点可配置、Chat Completions 传输以及供应商协议适配；不把开放域名等同于支持所有供应商原生 API。
- 扩展真实 SDK/Agent 的 HTTP 替身回归，覆盖官方与自定义端点的 fast/deep、普通/流式、多轮工具及 reasoning_content 回传；协议及 Web 服务组合 `55 passed`（13.33 秒），`git diff --check` 通过。未调用在线模型或工程软件。

## 2026-11-12：简化 README 启动说明并澄清模型接入限制

- 将日常启动改为激活 `turbo-agent` 后执行 `engine-agent-web`，补充新机器 Python 3.11 环境、源码开发安装、可视化/测试依赖、配置与资产准备说明；复用现有 CLI，不另建重复启动脚本。
- 将 `.env.example` 的基础地址示例改为当前代码支持的 DeepSeek 官方接口，说明 `OPENAI_*` 是沿用字段名；本次仅纠正文档与示例，不修改供应商限制及模型适配器。
- 核对该限制由 `3d296e4` 的原生四角色接线引入，代码处理 DeepSeek 思考开关、reasoning_content 回传及工具选择差异；不能把它解释为 LangGraph 或工程算法必须使用 DeepSeek。
- 本次为说明与配置示例更新；只检查 CLI 帮助和差异格式，不启动主服务、不加载真实 `.env`、不调用模型/商业软件，不重复业务测试。

## 2026-11-12：按当前需求移除 scripts 辅助工具目录

- 按用户要求移除整个 `scripts/`：wheel 审计/安装验证、旧运行数据迁移/特性数据补录及独立验收脚本；目录和 5 个专属测试文件已移入 Windows 回收站。
- 主程序未引用该目录；保留设计、优化、几何、仿真和状态管理实现及对应业务测试，不扩展删除项目依赖配置或现有业务兼容逻辑。
- 更新外部测试说明，清除失效脚本命令；历史 249 用例清单保留原始 ID，将 28 项已取消或仅由已删脚本承接的旧功能标注为用户要求移除，仍有效的路径隔离要求由现有运行目录/AssetPaths 测试覆盖。
- 验证：`turbo-agent` 定向合同检查最终 `7 passed`（12.49 秒），包含全部剩余非外部用例的收集、历史用例去向、源码目录边界及 golden JSON 格式；活动代码无 scripts 导入，`git diff --check` 通过。未重复运行无代码变更的业务全量测试。本次未创建 Git 提交，未运行模型或商业软件，未修改本机资产及运行数据。

## 2026-11-12：修复工具产物继承与任务生命周期

- 按已确认方案修复 RV-01～12、历史 ISRES 硬约束问题和相关验证合同；统一调用身份、部件工作区、产物来源及前后台生命周期。
- 补齐总体候选目标桥接、压气机设计 Artifact 到下游输入和优化新版本发布；保留原有模型、科学映射和商业软件能力边界。
- 修复后台结果延迟重绘及 B2B 聊天图片展示，区分工程终态和产物发布状态；结构载荷只要求完整且数值有效，收敛和目标达成分别记录。
- 统一原生输入来源适配：明确来源时允许省略参数或传 null，先读取可信设计/候选，再执行正式 ToolSpec 严格校验；总体候选支持从已发布产物恢复旧 Run 引用，涡轮衍生运行保存实际使用的来源候选，显式新参数不假标继承。
- 定向回归覆盖连续跨部件、A 等待/B 完成/A 恢复、同 execution 多次设计、取消返回瞬间、活动对话期间恢复/删除、默认当前方案、优化部分发布、设计 Artifact 下游输入、实际 CCL 工况、结构来源/重算/停止和前端图片；各阶段测试有重叠，不累加为全量计数。
- 第一次完整非外部检查为 `2003 passed, 5 failed, 9 skipped, 3 deselected`；5 项均为恢复入口异常注入、组件 operation 清单和 SSE 合同同步。更新实际测试接线及 golden，保持错误处理断言和事件出口语义/数量不变；随后补齐涡轮来源记录并进行最终完整验收。
- **最终验收**：`turbo-agent` 执行 `python -m pytest -q --ignore=tests/external --tb=short`，**2010 passed, 0 failed, 9 skipped, 3 deselected, 1 warning，148.37 秒**。日志 `%TEMP%/engine_agent_fixes_final_20261112.log`；9 项跳过为 Windows 符号链接权限，3 项资产排除，1 项为第三方 trustcall 的 LangGraph 弃用提醒。
- 更新 `docs/ARCHITECTURE.md` 的工具产物继承、身份、状态与展示合同，`docs/BugLog.md` 将 RV-01～12 和历史 ISRES 标记 FIXED，保留原始复现记录；用户保存的 `docs/PLAN.md` 保持原样。`git diff --check` 通过。未启动真实 LLM/商业求解器，未修改 `var/assets`，未创建 commit/push。

## 2026-11-12：最新代码全面深度 Review 与缺陷复现

- 以 `8e81d2e` / EngineAgent `0.3.0` 为基线，按功能设计与可执行合同并行审查原生智能体、后台任务、Web/前端/会话及四个工程部件；只更新审查记录，未修复业务代码。
- 在 `docs/BugLog.md` 置顶记录 12 项新确认缺陷（5 项 P1、7 项 P2），包含源码位置、用户场景、根因、隔离复现结果与建议；保留历史记录，并明确 Windows ISRES 硬约束问题仍存在。
- 重点复现默认压气机设计 ID 冲突、后台结果工作区污染、前台回复期间恢复/永久删除竞争、排队旧快照、取消丢失已完成事实、后台前端展示，以及压气机特性线入口条件和涡轮结构载荷/来源/重算/停止问题。
- 使用 `turbo-agent` 执行一次完整非外部测试：`1940 passed, 8 failed, 9 skipped, 3 deselected, 1 warning`，139.88 秒；将 3 项最新接口基线同步问题与 5 项已有失败分别归类，没有把全部测试失败都认定为运行时产品缺陷。
- 额外复现仅针对未覆盖风险，脚本与数据置于系统临时目录；未读取真实 `.env`、未访问或改动 `var/assets`、未调用真实 LLM 或商业求解器，未创建 commit/push。真实数值精度和商业链路不在本轮验收结论内。


## 2026-11-11：主对话与后台工程任务分离

- 主界面使用 `/api/conversation`：普通问题直接回复，工程请求提交到后台，任务运行期间可继续对话和提交其他任务。保留直接执行的 `/api/chat` 接口。
- 后台任务复用 SQLite run/turn 记录，使用独立的原生图 thread，保留主会话的方案、产物与求解归属；相关工程步骤由原有总师与专家层级执行。工程任务暂时串行排队，避免共享模型与本机软件并发冲突。
- 新增后台任务卡片、执行进度、结果通知和定向答复；求解确认只恢复指定任务，普通主对话不恢复任务中断。任务取消采用原有协作取消语义，已运行求解器仍使用仿真面板的停止入口。
- 支持后台运行时刷新主会话；永久删除会话时同步清除任务图。应用重启后不自动重放排队任务。
- 验证：使用真实 Flask、SQLite、原生图及 Node 执行前端脚本，覆盖长任务期间继续对话、第二任务排队、定向确认及重启恢复、取消与失败、交错历史、草稿保留和所属任务图删除。原生图/HTTP/运行入口组合 `46 passed`，后台/HTTP 合同组合 `84 passed`；SSE/任务/清理组合先 `40 passed`，新增 3 个事件出口补齐清单后相关 `6 passed`。各组存在重叠，不合计为全量计数。
- 扩展回归 `143 passed, 2 failed`；失败为 BugLog 已登记的旧侧栏 `node-component-performance` 与旧燃烧室提示文案断言，未改动无关逻辑。JavaScript 语法与 `git diff --check` 通过；未调用真实 LLM、商业求解器，未创建 Git commit。

## 2026-11-11：修复原生图恢复、工程重算与多部件停止（CR-01～11）

- 原生图 request 使用覆盖 reducer，连续追问/求解确认可恢复；区分真实 interrupt 与异常节点，异常后的新指令清除旧待执行链，保留历史及已完成工具事实。使用官方 InjectedToolCallId 记录调用身份，兼容正式工具的严格输入校验。
- 总师增加 TurnResult，明确 completed/partial/failed，注入当前工作区和结果引用；partial 以 HTTP 200、issues、SQLite partial 终态、SSE complete 和前端“部分完成”贯通，全部失败沿用 HTTP 422，模型异常沿用 HTTP 500。
- CFD 与特性线超时直接调用已有进程树终止流程；重算在新 Run 内复制正式 DEF 并生成当前参数的私有 CCL，返回实际配置。发布 result.json 使用 bundle 相对引用，旧记录仅在受管目录内进行有限匹配，排除模板 DEF 并拒绝歧义；纯后处理继续使用源工况。
- Web 停止按五类 run kind 分派，前端逐个精确 run ID 请求；涡轮区分停止请求与退出确认，Fluent 停止校验会话归属。燃烧室性能无效时保留诊断，但返回 PARTIAL 与 results_usable=false。
- 永久删除与 CLI 回收站清理统一清除原生图 thread，详见下条日志。更新架构文档、API/SSE golden 和相关测试接线；原有生产链集成测试改用真实 NativeAgentWorkflow、受控模型与真实 registry/RunManager/SQLite。
- 分组验证：原生图/HTTP/恢复/partial 前端 24 项通过；相关 API/SSE/SQLite/架构合同 153 项通过，新增字段 golden 更新后相关 9 项通过；多部件停止/Fluent 89 项及迁移生产链 7 项通过；新 CFD 受管复用 7 项通过，既有相关组合 96 项通过、1 项跳过，CFX/特性线另一组 73 项通过。组间存在覆盖重叠，不相加作为全量计数；最终全量对照见 BugLog 修复验收条目。
- 最终全量原始结果为 `1929 passed, 10 failed, 9 skipped, 3 deselected`；其中 5 项本次相关失败修复后分别定向通过（规范 golden LF、partial 静态签名、私有 DEF 断言、缺失 DEF 早期错误、投影测试最小迭代配置），剩余 5 项均为已知历史失败。没有重复全量；具体 node ID 和验证限制列入 BugLog。
- 所有工程测试均使用临时运行目录、替身或无害 Python 进程，未调用真实 LLM、商业求解器或修改本机资产，未提交 Git。

## 2026-11-11：修复 CR-05 会话永久删除与独立图清理

- 为原生图数据库路径增加统一入口，永久清除会话时通过官方 SQLite checkpointer 删除该 thread 的全部 checkpoint namespace 与中间写入，无需初始化模型。
- Web 回收站与 CLI 过期会话清理共用“文件暂存、图清理、业务库清理、文件删除”顺序；图清理失败保留回收站记录和文件，业务库失败后可以幂等重试。普通移入回收站与恢复保留原生图。
- 验证：会话回收站、存储维护、存储 CLI 和运行目录合同合计 `43 passed, 3 skipped`；跳过项均为本机符号链接权限。覆盖其他会话不受影响、子图与 writes 清除、图库损坏回滚、业务删除失败重试和 CLI dry-run 无写入。未启动模型或商业求解器。

## 2026-11-11：合并架构基线与能力清单为统一架构文档

- 将四角色与六类专家的职责、层级权限、交接和模型模式纳入 `docs/ARCHITECTURE.md`，保留系统组成、源码边界、执行流程、持久化和产物关系。
- 将四领域完整工具清单、复合工具副作用、内部能力与缺口并入对应工程组件章节，保留 36 个正式工具及源码入口；删除独立的 `AGENT_ARCHITECTURE_BASELINE.md`、`AGENT_CAPABILITIES.md`。
- 合并重复说明，移除架构页和 README 中过时的“验收收尾”描述；验收记录统一引用 `PLAN.md`，变更历史保留于本日志，不改写历史条目。
- 更新 README 导航并增加架构文档内的章节导航。验证：67 处本地链接和章节锚点有效；工具清单与 `agent_catalog.py` 的 36 个工具一致；无指向已删除文档的 Markdown 链接，`git diff --check` 通过。此次仅修改文档，未运行工程程序或业务测试。

## 2026-11-11：执行四角色六类专家原生图计划并切换 Web 入口

- 阶段一：锁定兼容的 LangChain/LangGraph 1.x、ChatDeepSeek 与 SQLite checkpointer，保留现有 LangMem 接口。`planning_mode=fast/deep` 映射 `thinking.type=disabled/enabled`；仅在供应商接入层补齐出站 `reasoning_content`、深度模式 `tool_choice` 限制。`pip check`、7 项普通/流式模型协议合同及 14 项相关既有合同通过。
- 阶段二：新增 `orchestration/agent_catalog.py` 和 `orchestration/adapters/langgraph/native_graph.py`，统一四角色、六专业与 36 个工具的许可；所有循环使用官方 `create_agent`，以编译子图和结构化结果完成交接。原始请求、完整参数、方案版本和上游工具事实由程序保留；跨部件精确数值和追问补齐参数各有针对合同。
- 顺序交接验证发现 `max_concurrency=1` 会使嵌套图流式等待占用唯一 worker；移除此配置，改用官方 `after_model` middleware 让多调用响应返回“未执行”反馈并重新选择单个工具。缺少结构化交接报告时也通过官方模型节点补报告，不重跑已完成工程工具。图合同共 10 项分批通过，覆盖层级隔离、错误反馈、SQLite 重开、中断恢复、取消、顺序纠正及精确交接。
- 阶段三：压气机新增完整参数生成几何、受管理 geomTurbo 导入与已有 CFD B2B；`blade_visualization_tool` 改为消费已有几何。实际工具边界执行逐层禁止求解约束及原生确认；22 维参数执行前保持原值。7 项新工程集成场景、14 项既有工具合同和更新后的 14 工具 schema golden 通过。
- 阶段四：涡轮生成/展示分离，新增已有结果 B2B，仿真支持明确合格几何来源并跳过重新设计；燃烧室新增库中 STEP 导出并纠正“参数化生成”的虚假能力描述；总体现有工具归总师。36/36 工具均映射明确专家；总体独立重评/优化、燃烧室代理评估/优化继续如实标为缺口。
- 阶段五：所有 Web 新请求统一进入总师，移除入口规则预分类和模型错误回退；`state/agent_graph.sqlite3` 单独保存图位置，业务库只保留展示历史。旧队列及旧确认不继承；接入原生 interrupt/resume、取消 API、四角色六专家状态、工具阶段 SSE、图库和工作区投影。SQLite 生命周期随应用退出或成功重新配置关闭。
- Web/计划相关单测 59 项、新 Web 合同 3 项及相关 Web contract 121 项通过；最后修复会话刷新时间线遗漏，增加 Node 恢复回放、恢复 API 日志和等待恢复日志三个针对合同。生命周期改动后，Web 服务及补参测试共 45 项通过。前端 JS 语法检查通过。
- 阶段六：完整 contract 初次运行 342 项中 324 通过，18 处失败分别来自新接口/工具 schema/路由和 SSE golden、原生图模块位置及浏览器临时目录。已按新合同修复并分批复验所有失败项；未为保留旧测试恢复旧生产路由。模型、图、Web、工程工具的新测试合并运行 25 项通过，之后新增的精确跨部件交接与追问参数两项单独通过。未重复运行已通过且未变更的工程路径。
- 真实 DeepSeek（`deepseek-v4-flash`）语义验收先暴露职责提示、深度工具选择、多调用顺序和结构化报告问题；修复后八场景全部通过：中英文完整参数 fast/deep、指定 geomTurbo、已有 B2B、缺结果且禁止补求解、燃烧室缺口、跨部件引用、文件失败。最终证据为本机忽略文件 `var/migration/native_semantics_20261111_passed.json`；测试使用真实模型和记录实际工具调用的替身，不以固定分类结果冒充理解。
- 真实工程与主界面：使用 `BLADE_22D_BASELINE` 和实际 `blade3d_cen.exe`，浏览器提交完整参数并经总师→压气机→几何→可视化生成二维叶型/子午面及全周三维装配。会话 `session_c90aba68f34142e5943970bd03294409` 中仅生成几何 Run `r_c36e36dcb137b93e`、展示 Run `r_ad3a248f8abda5a9`；未调用设计模型、优化或求解。实际点击 3D 交互后验证场景加载；后端重启、页面刷新后两张图、3D 引用与协作完成时间线恢复。截图 `var/native-ui-3d.png`、`var/native-ui-restored.png`，浏览器证据归档 `var/native-playwright-evidence/`。
- 更新 README、架构基线、架构实现、能力清单、计划状态及 BugLog，保留用户原有文档修改。未修改 `var/assets`、未打印 `.env`、未启动商业求解器、未创建 commit/push；CFX/Fluent/结构真实求解不属于本次已完成验收。

## 2026-11-11：落定四角色六类专家架构基线与领域能力清单

- 新增 `docs/AGENT_ARCHITECTURE_BASELINE.md`，记录总师合并总体职责、六类专家边界、LLM 逐步决策、层级委派、真实模型思考开关及七类核心任务的后续验收要求，明确目标尚未在业务代码实施。
- 新增 `docs/AGENT_CAPABILITIES.md`，按实际注册和 handler 核对四个领域共 31 个正式工具，区分复合工具、内部 operations 与能力缺口；明确几何/可视化分离、已有结果展示入口及仿真消费既有几何的后续接口工作。
- 在根 README 与现有架构说明中增加目标基线和能力清单入口，保留现状说明；未覆盖用户对 `docs/PLAN.md` 的修改或恢复已删除的文档索引。
- 验证：使用 `turbo-agent` 静态核对四领域 `TOOL_NAMES`，能力清单覆盖 31/31 个正式工具且无额外工具名；两份新文档的 30 个本地链接及导航入口有效，`git diff --check` 通过。未执行尚待代码改造的业务验收场景。
- 本阶段仅改文档；未修改业务代码、运行数据和机器资产，未调用 LLM、模型或商业求解器，未创建 Git 提交。

## 2026-09-08：全面测试并重写 BugLog

- 以 8 路并行探测（意图路由规划 / Web API / 会话持久化 / Run-Artifact 产物 / 工程数值边界 / 前端 JS 模板 / 既有测试基线 / 可视化视觉审查）做了一次用户视角的全面测试，每条发现再由独立复核员重跑复现、尝试证伪：41 条原始发现 → 去重 35 条 → 保留 35 条（0 条被证伪，33 条 CONFIRMED，2 条 PARTIAL 已收窄表述）。
- 按用户要求清空 `docs/BugLog.md` 原有 9 条历史记录，重写为按「部件 → 严重度」排序的 35 条缺陷，每条含现象、根因（含 file:line）、证据、复现命令、影响与复核结论，并附覆盖缺口与共同根因归并；历史记录仍可从 Git 历史回溯。
- 确认的核心问题：UI 推荐语与后端规划器跨层不一致（压气机/涡轮/燃烧室 design 提示语不产生 design 任务）；「名动式/启动/进行」式设计请求被判为 chat；总体跨部件计划静默丢失燃烧室；Web 请求校验缺失导致 500 与内部异常文本泄漏；会话 `created_at` 本地 naive 与 UTC 混用、`task_count/design_count` 只统计压气机流程；结果已移动但写 `.completion.json` 前失败产生孤儿 run；总体→压气机 CFD 进口总温总压不随方案传递；涡轮质量流量误用压气机进口流量（偏 +1.45%，超 0.5% 验收容差）；Pareto 图退化为单点且色标「Composite ranking score」实为误差和（越亮越差）。
- 全程未启动商业求解器、未改动仓库源码、未创建提交；临时脚本与产物只写系统临时目录，工作区仅 `docs/BugLog.md` 发生变化。

## 2026-09-08：依据实际代码重写项目架构说明

- 新增 `docs/ARCHITECTURE.md`，说明模块化单体的系统组成、四个业务组件、真实 LangGraph 路由、统一执行机制、会话与文件数据关系，以及前端、Viewer、求解器的连接方式。
- 按代码保留实际差异：压气机使用专家前缀执行，另外三个组件使用 StageExecutor；`agents/session` 仍持有会话实现，辅助 component operations 与正式工具分开说明，燃烧室当前使用几何库候选实现。
- 更新根 README 和文档索引，当前架构入口指向新文档；计划中的当前验收链接改指开发日志，4 项历史失败定位归入 BugLog。旧阶段日志中的文件名继续保留为历史记载。
- 保留用户对旧架构文件的删除；本次只做源码阅读和文档更新，检查 Markdown 本地链接与 diff 格式，不运行模型、求解器或重复代码测试。

## 2026-09-08：清理过期文档并整理提交

- 删除空白 `docs/BUGS.md`，缺陷统一记录到 `docs/BugLog.md`。
- 按用户补充要求删除多用户部署需求、两份 BS 端文档、Agent 响应分析、Viewer 流场实现说明及两份历史代码评审；这些内容不再作为当前项目文档维护。
- 新增 `docs/README.md` 文档索引，仅保留计划、开发日志、统一 BugLog 和架构验收记录。此前日志中的旧文档名称作为历史记载保留，当前未解决事项已在架构验收文档中记录。
- 本次只改文档，复用上一轮代码验证结果；提交前检查删除文件引用、暂存范围及 diff 空白错误。按用户要求提交本轮代码、测试和文档，不包含 `.env`、机器资产或运行数据。

## 2026-09-08：Phase 22 完成本轮非外部验收与文档收口

- 使用现有 turbo-agent 完整运行一次 `pytest -q --ignore=tests/external`（另加 UTF-8 和 45 秒诊断栈输出），实际为 1862 passed / 11 failed / 3 deselected / 1 warning，108.42s。7 个本轮失败为路径/SSE/canonical JSON/恢复文案断言漂移，已修正并通过定向复测；没有第二次重复全量。
- 补齐整机汇总来源：所选性能与来源同取一个结果；CFD 缺失后回退代理值不再借用 CFD 来源，真实不达标值和 accepted=False 保留，demo_performance 分开保存；历史无来源的聊天摘要不默认写成 CFD。真实整机图的两个分支及历史展示回归通过。
- 进度与协作的既有生产出口使用 ProgressObserver/CollaborationRecorder，保留原事件和日志字段，不增加重复事件；单部件动作选择改为显式 handler 表，未知部件不会落入涡轮分支。36 个 event census 出口按原 source 逐项迁移。
- 最后受影响组合 257 passed / 1 warning（18.83s）：真实 HTTP/LangGraph/registry/checkpoint、路由、SSE、observer、规划、七任务、优化故障、参数扫描。此前新增来源测试和 7 个历史断言修复均已验证，无未解决的本轮新增失败。
- 最终 wheel 使用临时当前源副本执行 `pip wheel --no-deps --no-build-isolation --no-index`，`scripts/audit_wheel.py` 通过（558 entries）；产物在 `%TEMP%/engine-agent-final-wheel-21kapxt1/wheel/engine_agent-0.3.0-py3-none-any.whl`。未安装 wheel、未改动已有 package；语法打包检查及 `git diff --check` 通过。
- 更新 PLAN、README、架构图、生产接线和新增工具说明；BugLog 按组件记录本轮缺陷。4 项历史失败（Backup 目录、CFX 阈值断言、pymoo ISRES dtype、pyvista FutureWarning）、3 项真实资产测试与外部工程验收逐项留档；LangChain/PyTorch 版本风险未消除。
- 未读取真实 `.env`，未改 `var/assets` 或用户运行数据，未启动真实 LLM/模型/商业求解器，未创建 commit/push。旧 Phase 0–13 和两份评审保留。

## 2026-09-08：Phase 21 完成生产接线，开始 Phase 22 验收

- 总体、燃烧室、涡轮正式工具接入真实 StageExecutor/resolver/Catalog；跨部件独立循环改用 ExecuteCrossComponentPlan，整机 dispatcher 改为逐阶段输入声明并交给 ExecuteWholeEnginePlan。三个用例共用 ExecutePlan，恢复参数同样贯通。
- LangGraph 图、六专家和共享回调实现迁入 orchestration；旧叶模块转发到同一模块对象，保留导入和 monkeypatch 合同。压气机队列编译 ExecutionPlan，阶段结果保留任务身份与真实工具状态，恢复不重放完成阶段。
- 归一化、快速规划、特性参数、优化算法与条件判断移入纯 planning，特性默认值移入 domain。正式入口复现“设计压气机1个方案”被快速模式当作问答，补齐明确设计动词规则。
- 旧优化测试替身补齐真实 Memory 的注册能力，并明确它们自管版本、不支持制品恢复扫描；四个历史失败通过。扫描测试改用真实模块并检查新增工作区字段，移除全局模块伪造。
- 规划/路由组合 214 passed，唯一扫描历史断言补齐后通过。正式 HTTP＋LangGraph＋SQLite＋registry 的各路径逐项通过；涡轮替身使用正式 66 维范围中点，工程 I/O 使用 fake。整机验证 14 次工具调用，压气机验证完成阶段不重放和错误身份拒绝。
- 36 处事件出口逐项比对原 source，相同字段只更新位置；扫描范围包含 orchestration。全量非外部测试正在执行，最终数字和剩余事项将在 Phase 22 补录。


## 2026-09-08：Phase 21A 开始接入总体独立设计

- composition 装配真实 StageExecutor/resolver 与 ComponentCatalog；LangGraph adapter 使用已绑定的请求 scope 调 ExecuteComponentPlan。旧直接节点入口的显式调用者仅在 compatibility 适配，不作为 Web 生产接线依据。
- 将总体设计输入编译收敛到 planning，移除旧分派中的重复 seed/payload/候选激活逻辑；通过真实入口对照后更新状态。
- 原路由 162 passed；真实 HTTP → 原生产节点 → 新用例 → 真实 executor/registry 的 fake handler 验证通过，并禁止使用无 scope 的兼容 invoker。暴露并修复局部 state patch 丢失 run ID：RequestToolExecution 保留请求级 run_ids，Web runner 在终态合并；生命周期/恢复组合 20 passed，修复失败恢复 state=None 的处理后对应 1 项通过。

## 2026-09-08：Phase 20 收尾应用与组件边界

- 应用响应改为类型化分类，由 Web presenter 映射 HTTP；轮次 ID 生成归 IdGenerator，Clock 仅提供时间。随后处理反向依赖、组件 I/O、observer/规划展示与兼容副本。
- 每个子批次保持工具、路由与持久化合同，按实际触及路径验证后补记结果。
- validate_session_id 下移 core 并同对象兼容导出；平台 settings 导入不再拖入 langchain_core。扇区/整环流量常量下移 core 共享接口，领域不再反向依赖 combustion/common 的 I/O。
- 涡轮 B2B 移出 component；CFX 后处理、结构命令/结果整理经注入 engineering_io 端口；PipelineSettings 使用传入 environment，不再读取另一份机器 .env。压气机 runtime handler/precondition 归 run_lifecycle；组件仅装配。原生结构 I/O 使用 fake solver 验证 argv、事件顺序和仅发布耐久结果。
- 节点的目标/动作/确认解析下移 planning，跨部件判断同步保留；边界确认/完成文本及需求渲染归 presentation。纯工作区函数返回 patch，只有 LangGraph adapter 应用 patch。进度通道迁移 orchestration，旧 Agent 复用同一 ContextVar；observer 补齐 result/index/total/图片字段，修复 action/capability 名词不匹配，清理重复 state 字段和 facade 死副本。
- 验证：HTTP/ID 子批 102 passed；turbine/来源 27 passed；规划/领域边界等 111 passed；路由与工作区 167 passed；装配/生命周期 37 passed。最终相关组合 179 passed / 2 个迁移位置断言失败，按原 source 相等迁移 census 并更新 invocation_files 后，对应 2 项通过（9.31s）。
- 压气机六专家与生产执行循环仍按 Phase 21 迁移，未把准备好的用例视为已生产接线。

## 2026-09-08：Phase 19 补齐真实计划执行合同

- 新回归使用真实 PerformanceStageExecutor、ToolRegistry 和请求 checkpoint，覆盖解析 payload、自定义 stage ID、滚动上下文/工作区、恢复不重放及嵌套隔离；不以专用 fake executor 掩盖真实签名。
- Phase 18 的 package contract/audit_wheel 单元合同共 15 passed；实际 wheel 审计已通过。当前阶段尚未生产接线。
- 统一 ComponentExecutor/Catalog/三个真实执行器/registry adapter 的三参入口；删除未接线执行器的重复便捷方法，把默认 payload 生成收敛到输入 resolver。阶段 ID 原样保留，显式未知 resolver 拒绝、未知动作返回失败且不调用工具。
- RequestToolExecution.bind 将可变框架 state 留在 tooling adapter，检查 session/turn/execution 身份并复用原 checkpoint 生命周期；LangGraph state mapper 只回写阶段快照，使下一 before_tool 与终态持久化可见一致工作区。
- ExecutePlan 每阶段更新 completed/workspace 并返回 PlanExecutionResult；恢复结果校验身份，WAITING 保持暂停，typed WorkflowOutcome 恢复检查原 plan。core 递归冻结真实容器，工具/JSON 边界显式 thaw，不复制 runtime/tensor/句柄；重复/未知 outcome 拒绝。
- 回归先行 5 failed；修复后 5 passed。core/application/tooling/engineering 组合首次 103 passed / 15 个旧内部接口断言失败；按声明阶段 ID 和统一入口迁移测试后 engineering 41 passed。真实 HTTP/SQLite checkpoint、生命周期/路由/架构组合 203 passed / 1 个旧导入期 app 断言失败；该断言替换为惰性入口合同后，新恢复/容器隔离与对应架构测试 11 passed（4.10s）。Black、compileall、git diff --check 通过。

## 2026-09-08：Phase 18 按现有环境对齐声明

- 现有 turbo-agent 的 pip check 返回 No broken requirements found；不升级或安装任何包。仅把源项目的 Pillow 声明改为 12.3.0，setuptools 构建依赖改为 82.0.1。
- 使用现有 pip/setuptools/wheel，执行 `pip wheel --no-deps --no-build-isolation --no-index`。首次根目录构建被 wheel 审计检出 build/ 中历史残留的三个旧模型模块；保留现有构建目录，改用仅含当前 src/pyproject/README 的临时源副本重新构建，审计通过（518 entries）。产物位于系统临时目录，不进入仓库。
- 消息、checkpoint、工具 schema 和 fake turn 已由 Phase 14/15/17 的现有环境测试覆盖；依赖版本未改变，不重复数值/模型测试。LangChain/PyTorch 公告版本风险保留，未宣称修复；未修改 weights_only 策略或模型资产。

## 2026-09-08：Phase 17B 完成有序 SSE 续传与只读恢复

- 同一 broker 锁内编号、写 backlog 和非阻塞投递；慢队列明确 resync，终态单独保留，无订阅终态通道在后续活动中按 300 秒过期。新增 SSE id、after/Last-Event-ID 及只读 snapshot API，不调用 restore 或重复提交 chat。
- 前端按 turn 保存游标，1/2/4 秒至最高 30 秒退避；过期游标通过持久化历史/工作区/运行快照恢复，缺失的 token 片段不伪装完整答复。聊天响应连接中断也只查询既有 turn；会话切换与终态使旧 timer/请求失效。
- 先行回归 5 failed（顺序不一致、无游标/快照、无序号）；实现后 5 passed。真实 progress.js 的 Node/EventSource/HTTP 替身测试验证去重、重连、快照、跨会话失效及仅一次 POST，通过。
- 相关组合初测 173 passed / 29 failed（26.46s）；失败主要是新增 id/sequence、transport_error 和 snapshot 路由的合同未同步，以及两个既有前端测试债务。同步 SSE 帧解析、独立 transport 字段、只读路由矩阵；补齐既有 image 字段/固定 component_id 合同，36 处 producer census 仅更新行号且逐项断言原 source 相等。
- 复查 119 passed / 1 failed（22.77s）；最后一项为固定 component_id 已转入 base fields 后仍留在 dynamic_fields，收敛后动态 builder 与 census 2 passed（9.71s）。新来源/状态行为未通过删字段或关闭校验规避验证。
- 修正隔离脚本解析 Windows Node -e 引号的问题；对原始 HEAD 的 JavaScript 重放 6 个原失败测试函数，全部通过，证明这 6 项为隔离误判。真实 Phase 14 基线修正为 1791 passed、14 failed、3 项外部资产排除，详见架构文档。

## 2026-09-08：Phase 17A 为 Fluent 增加有界生命周期

- 针对静默管道、日志结束但进程不退出、probe 挂起、取消和日志写失败建立 fake process 回归；不启动 Fluent。
- platform/process 增加固定容量队列的流读取，控制线程检查 deadline/取消并等待进程；Popen/终止树移到 combustion outbound。停止事件覆盖主进程/probe 间隙，scope 负责唯一登记清理；默认主求解 14400 秒、probe 300 秒，配置独立于短命令超时。燃烧室结果补齐 CFD 来源与来源 JSON。
- 相关组合 262 passed / 1 failed（7.02s），唯一失败为新增测试试图 monkeypatch slots 实例方法；改为类方法注入后，生命周期与正式停止入口全部 9 passed（3.33s）。覆盖取消前后、probe 超时、日志失败及登记清理，既有 process/settings/路由合同通过。

## 2026-09-08：Phase 17B 开始补齐 SSE 游标与只读恢复

- 并发发布用 Event 控制交错；新增游标续传、过期游标、慢消费者、终态保存和只读快照回归。后续记录真实结果。

## 2026-09-08：Phase 16 修正参考图与演示投影来源

- 为压气机演示投影、涡轮真实 CFD 不达标及参考特性图补充/修正可执行验收；原隐藏 WP100 来源的测试改为要求明确源数据身份。
- 使用正式 ToolRegistry 入口注入 fake turbine pipeline，验证真实 accepted 不被演示数值提升；真实模型与求解器不执行。
- 修复：压气机/涡轮保留真实 performance/accepted，演示数据进入 demo_performance；WP100 JSON、图标题、进度/聊天及整机报告明确参考来源；0D 结果标记 reduced_order_model，来源缺失的历史数据解释为 unknown。来源字段保留到阶段工作区与 SQLite 会话恢复；涡轮发布 result_source.json，压气机既有 result.json 保留新字段。
- 验证：首次相关组合（投影、特性绘图、bootstrap、路由、工程 golden）207 passed / 1 failed（8.80s），唯一失败为旧报告强制声称参考数据已执行特性计算。修正 fake 来源与该误导性断言后，补测来源/会话 round-trip、CFD 演示开关/发布 JSON 与对应整机入口，共 13 passed。未重复执行无关已通过测试。Black、compileall、git diff --check 通过。
- 为 CFD provenance 测试注入空配置文件读取替身，防止涡轮旧配置构造器读取真实 .env；此配置 I/O 边界在 Phase 20 收敛。未改变数值模型或参考数据文件，未运行真实求解器。

## 2026-09-08：Phase 15 修复当前入口所有权与公开错误

- 回归先行：新增当前 HTTP/WSGI/恢复入口测试，修复前 15 failed / 5 passed；确认 busy restore 替换 memory、JSON 类型异常和第二次恢复未拒绝。
- restore 的同一执行锁覆盖加载、投影及返回；JSON 对象及 language 类型在副作用前校验；Viewer 启动异常改为稳定 error_code/message，详细异常仅进入日志。
- 默认容器不恢复；显式 recover_runtime=True 在数据库恢复前取得操作系统文件锁，恢复要求 owner；WSGI 与 Viewer 全局 app 惰性化，CLI finally 关闭容器并释放 owner。同步测试的显式恢复调用与关闭接口。
- 验证：test_runtime_entry_reliability、test_bootstrap、test_web_services、test_web_packaging、test_web_api_matrix、test_chat_checkpoint_recovery_regressions 共 172 passed（20.25s），覆盖 Windows 跨进程 owner 互斥和子进程退出释放；历史 session_restore_busy 失败消除。Black、compileall、git diff --check 通过。未调用商业求解器或真实模型、LLM。

## 2026-09-08：Phase 14 开始重建隔离验收基线

- 起始 HEAD 为 86e3609；保留用户未跟踪的新评审文档，未改写历史评审。
- 在测试收集前隔离默认容器，新增临时 Settings/真实 SQLite fixture，并阻断真实 .env/var、网络和商业程序调用；保留已有 Python/Node 进程合同测试。
- 补建缺失架构文档、问题去重/反证表，并在 PLAN 中追加已授权的 Phase 14–22。
- 首次完整非外部验证 50 failed / 1758 passed（87.05s）；修正隔离对 Windows executable=None 的本地进程处理、给涡轮参数测试注入临时 env_file 后，仅复查原失败集合，20 failed / 27 passed / 3 deselected（24.09s）。合并覆盖为 1785 passed、20 failed、3 项机器资产排除；不是第二次完整执行结果。完整失败清单登记在架构文档。
- 三项直接读取 var/assets 的 geometry/template 用例标记 external_assets，明确排除。未启动真实模型、LLM 或商业求解器，未修改真实运行数据。

## 2026-09-08：新增 docs/CodeReview.md（全量代码审查与 PLAN.md 对照报告）

- 变更（文档）：新增 `docs/CodeReview.md`——对 main @ 9000d82 全量 712 个 tracked 文件的代码审查与 `docs/PLAN.md` 对照报告。
- 审查方法：10 个维度并行审查（core / 工具调用生命周期 / 应用工作流 / chat-turn 用例 / 编排 planning / LangGraph adapter / presentation+observers / 四个工程组件 / composition+web+platform / compatibility+facades），每个发现由 2 名独立复核员按「正确性」与「行为保持/合同」视角读码反驳；另按 14 项 PLAN.md 合同逐条核对源码，并由完整性批判补齐覆盖缺口。原始数据存于 `var/_review_summary.json`、`var/_review_details.txt`、`var/_review_conf.txt`（运行数据，不入 Git）。
- 主要结论：①结构规则基本成立——14 项合同核对 10 确认 / 4 部分确认（core/application 纯净、LangGraph 限 adapter、四组件边界清晰、六阶段 checkpoint 与工具合同未变、Phase 11D 后续①②③ 确为未做）；②新建执行层（`Execute*Plan`/三个 `StageExecutor`/`ComponentCatalog`/`LegacyStateMapper`）生产零调用，生产节点仍走 `nodes.py → run_component_workflow → tool_request`（`execution.py`）旧分派，PLAN Definition of Done 第 3 条「共用 plan/outcome 模型与执行机制」未达成；③`execute_plan.py:99` 以 3 参调用 2 参端口（`# type: ignore[call-arg]` 压下），接真实执行器即 TypeError。
- 共 30 项有效发现（4 项被驳回未收录，2 处合并后成文 28 条）：高危 3、中危 11、低危 14；另有 8 项覆盖缺口，其中 G1（`HandleChatTurn` 与旧 Web 事务逐字段 diff）、G2（`RequestToolExecution` 与旧 `tool_execution.py` 生命周期等价性）、G8（planning 正则/匹配优先级 parity）对应行为保持核心合同、最优先补查。
- 未运行任何商业求解器；未修改 `.env`、`var/assets` 与运行数据；未 commit/push。

## 2026-09-08：修复 run_phases_headless.ps1 日志中文乱码并恢复历史日志

- 问题：`var/phase-logs/*.log`（Phase 9–13 共 8 个）中文全部乱码。
- 根因：脚本用 `claude -p ... | Tee-Object -FilePath` 落盘，PowerShell 5.1 以本地 GBK（cp936）解码 claude 的 UTF-8 stdout 得到乱码字符串，`Tee-Object` 再以 UTF-16LE 写盘，形成「UTF-8 → 误按 GBK 解码 → UTF-16」双重编码损坏。
- 修复（脚本 `run_phases_headless.ps1`）：顶部强制 `[Console]::OutputEncoding` 与 `$OutputEncoding` 为 UTF-8（正确解码 claude 的 UTF-8 stdout）；日志落盘从 `Tee-Object`（UTF-16）改为 `ForEach-Object { [System.IO.File]::AppendAllText(..., UTF-8 无 BOM); $_ }`，同时保留控制台回显。
- 恢复（历史日志）：对 8 个日志做 UTF-16 → GBK(936) → UTF-8 逆向还原并重写为 UTF-8（无 BOM）。英文完整，中文基本可读；少数「奇数长中文串紧邻 ASCII 标点/空格」处因 GBK 边界字节丢失不可逆，保留 U+FFFD 占位（每文件约 58–82 处），不影响读取整体结论。

## 2026-09-08：Phase 13 全量非外部验证、文档收口和最终报告（Phase 13 收口）

- 本阶段性质：Phase 13 无代码迁移，只做全量非外部验证与文档收口；前 12 个阶段的结构问题已在其各自 DevLog 条目解决。本阶段把目标架构、关键流程与最终失败对照固化到 `docs/architecture/clean-architecture.md` 第 6.1/7 节，并把 README 的开发者架构导览与启动/验证路径更新到当前 conda 环境（`turbo-agent`）。
- 变更（文档）：`docs/architecture/clean-architecture.md` 新增「6.1 Phase 13 最终对照」与「7. 目标架构与关键流程（Phase 13 达成状态）」（Context/Container 图、chat turn 与整机 sequence、Component Catalog、ToolRegistry 边界、Run/Artifact/Checkpoint 生命周期、新增组件/工具标准步骤、测试分层、保留的兼容 facade），并把既有「后续维护」顺延为第 8 节；第 2/3 节的 Phase 0 快照标注指向第 7 节。`README.md` 新增「开发者架构导览」，更新「启动网页」「开发验证」为 `conda run -n turbo-agent` 与 `--ignore=tests/external`。`docs/PLAN.md` 执行状态勾选 Phase 13、补记实际验证结果。
- 行为合同对照（全部复用前序阶段 characterization，本阶段未改代码）：`tests/contract/test_agent_routing.py` 162 项零回归（包含在全量内）；公开工具名称/顺序/schema、checkpoint 六阶段、Web API/SSE、工程 golden、Run/Artifact/Checkpoint 合同均未变化。未验证范围：真实求解器链（`tests/external`）按 Phase 0 约定不运行；既有 14 项失败的原因与 Phase 0 登记一致、不属于本次重构回归。
- 验证命令与实际结果：
  - `pytest -q --ignore=tests/external` → `14 failed, 1793 passed, 1 warning`（95.95s）。14 项失败 node ID 与 Phase 0 基线逐项一致（= 18 项基线去掉已修复的 #1/#2/#7/#8，集合 diff 为空），通过数 1793（≥ 基线 1781，与 Phase 12 持平）；无新增失败、无收集错误、0 skip。
  - `python -m compileall -q src/engine_agent` → 通过（exit 0）。
  - `git diff --check` → 通过（exit 0）。
  - `python -m black --check src/engine_agent/core src/engine_agent/application src/engine_agent/orchestration src/engine_agent/composition` → `78 files would be left unchanged`（exit 0）。
- 未启动任何商业求解器（CFX、Fluent、NUMECA、结构求解器均未启动）；未修改 `.env`、`var/assets` 与运行数据；未 commit/push。全量测试输出存于 `var/phase13/full_pytest.txt`（运行数据，不入 Git）。

## 2026-09-08：Phase 12 清理兼容层、更新架构合同和打包边界（Phase 12 收口）

- 解决的结构问题：①Phase 7 遗留 `_is_component_requirement_query`/`_combustion_simulation_conditions` 在 `nodes.py` 与 `routing.py`/`execution.py` 各存一份行为一致实现；②Phase 8/9 把事件出口移出 `agents`/`web` 扫描范围后，census golden（基线 #7）与动态 builder `invocation_files`（基线 #8）未同步；③`compatibility` 包 docstring 仍标注「Phase 12 前保留」；④最终依赖规则缺少「domain 不依赖 tooling/platform」与「新层不使用 component_operations 字符串定位」两条可执行断言。
- 变更（Phase 7 收敛）：`orchestration/adapters/langgraph/nodes.py` 删除本地 `_is_component_requirement_query`、`_COMBUSTION_FIXED_CONDITION_DEFAULTS`+`_combustion_simulation_conditions`，改为从 `routing.py`/`execution.py` 导入同名符号（`is_component_requirement_query as _is_component_requirement_query`、`combustion_simulation_conditions as _combustion_simulation_conditions`）；三对符号逐字一致，经 `is` 同一性锁定（`import spot check` 断言 `n._is_component_requirement_query is r.is_component_requirement_query` 等）。
- 变更（census golden #7）：`tests/golden/web_event_producer_census.json` 由幂等脚本 `var/phase12/sync_census.py` 同步——5 项移出扫描范围（4 处 `web/blueprints/chat.py` publish + 1 处 `agents/state.py` push_agent_status）删除、11 项行号漂移更新；`test_web_sse_event_goldens.py` 计数断言 41→36/36→31。脚本按 (file,function,callee,source) 分组有序配对（处理同函数多出口），`write_bytes` 强制 LF（避免 `Path.write_text` 在 Windows 写 CRLF 破坏 canonical 合同），写后 repr()/运行时行为对照通过。
- 变更（SSE golden #8）：`tests/golden/web_sse_events.json` 同步两合同——`visualization.service._report` 与 `cfd.step_support._report_progress` 的 `invocation_files` 由 `component.py` 改为 Phase 11 迁移后的 `application/*.py`，`step_support._report_progress` 的 `dynamic_fields` 补 `label`。#8 为重构引起的结构断言过期（Phase 11 把 `_report`/`_report_progress` 调用者从 component.py 移入 application/*）；#7/#8 属统一 Gate 第 4 条「结构断言同步迁移」，本阶段收口。#5/#6 为纯合并债务（progress passthrough 新增字段、`visualization.service._report` 新增 component_id），不在本阶段范围，留作既有失败。
- 变更（架构合同补齐）：`test_architecture_boundaries.py` 新增 2 断言——`test_component_domains_stay_free_of_tooling_platform_and_frameworks`（四部件 domain 不依赖 tooling/platform/agents/web/viewer/flask/langgraph/langchain/torch）、`test_new_layers_do_not_use_component_operations_string_locator`（application/orchestration 与四部件 domain+application 不含 `component_operations` 字符串定位）。
- 变更（兼容层与 facade）：`compatibility/__init__.py` docstring 更新为「Phase 12 后仅保留 legacy_execution_policy」；grep 确认 `legacy_execution_policy` 仅 `composition/services.py` 导入（唯一装配边界，无其他调用者）；facade 核查——`bootstrap.py`（15 行纯 re-export）、`agents/state.py`（0 个 def）、`agents/component_expert.py`（801 行全部为薄 wrapper/re-import，无业务实现）、`agents/workflow.py`（薄 graph factory）——确认必要 facade 仅转发。
- 打包边界：资源未实际移动，`pyproject.toml` package data 无需改动；`test_package_contract.py`+`test_audit_wheel.py` 通过；`python -m build` 不可用（本地 `build/` 暂存目录遮蔽 PyPA build 模块），按 PLAN 记录并依赖现有 package contract tests，未污染运行环境。
- 行为合同对照：`test_agent_routing.py` 162 项 characterization 零回归；`test_web_sse_event_goldens.py` 34 项通过（#7/#8 转绿，剩 #5/#6 纯合并债务）；`test_architecture_boundaries.py` 17 项全绿。未验证/未改动范围：`agents/compressor/*` 六专家节点图仍为既有 LangGraph 编排、`nodes.py` 仍经 `agents.compressor.planning` 注入 create_llm/extract_json_from_text/parse_task_sequence/task_base_type/track_llm_call、`agents/compressor/planning.py` 与 orchestration 重复计划逻辑尚未收敛（Phase 11D「已知后续项①②③」，结构性迁移非行为回归，Phase 12 Gate 不要求，留后续独立交付）。
- 验证命令与实际结果：
  - `pytest -q tests/contract/test_agent_routing.py` → `162 passed`（零回归）。
  - `pytest -q tests/contract/test_architecture_boundaries.py` → `17 passed`（15 + 新增 2）。
  - `pytest -q tests/contract/test_agent_routing.py tests/contract/test_architecture_boundaries.py tests/contract/test_package_dependency_graph.py` → `181 passed`（162+17+2）。
  - `pytest -q tests/contract/test_web_sse_event_goldens.py` → `33 passed + 2 failed`（#5/#6 纯合并债务，node ID 未变化）。
  - `pytest -q tests/contract/test_package_contract.py tests/unit/test_audit_wheel.py tests/contract/test_release_boundaries.py` → `18 passed + 1 failed`（#3 Backup/ 本机资产）。
  - 全量对照 `pytest -q --ignore=tests/external` → `14 failed, 1793 passed, 1 warning`——14 项失败 node ID 与 Phase 0 基线逐项一致（= 18 项基线去掉已修复的 #1/#2/#7/#8，集合 diff 为空），通过数 1793（≥ 1781；较 11D 的 1789 增加 4 项 = #7/#8 转绿 + 2 项新增断言）。
  - `compileall`（orchestration/adapters/langgraph、compatibility）、`black --check`（4 个触及文件 unchanged，test_architecture_boundaries.py 重格式化一次后通过）、`git diff --check` 通过。
- 未启动商业求解器（含 CFX、结构求解器）；未修改 `.env`、`var/assets` 与运行数据；未 commit/push。生成脚本存于 `var/phase12/sync_census.py`（幂等、写坏可 git 恢复、强制 LF）。

## 2026-09-08：Phase 11D 清理压气机模块内部边界（Phase 11D 收口）

- 解决的结构问题：`engineering/compressor/component.py`（819 行）把组件身份常量（`COMPONENT_ID`/`TOOL_NAMES`/`TOOL_CAPABILITIES`/`COMPRESSOR_CAPABILITIES`/`_RUN_KINDS`）与 `build_compressor_operations()` 的 9 个请求级非 ToolSpec 服务混在装配入口内，且这些服务经 `metadata["component_operations"][name]` 字符串服务定位器调用，无类型化端口；`agents/compressor/{simulation,planning,coordinator}.py` 直接导入 `engineering.turbomachinery_postprocess`（B2B 后处理请求解析），违反架构边界（基线失败 #1/#2）；`test_expert_tool_calls_are_routed_through_the_application_registry` 硬编码「11 次 invoke_registered_tool 调用」计数断言。
- 变更（领域层）：新增 `domain/identity.py`——`COMPONENT_ID`/`TOOL_NAMES`/`TOOL_CAPABILITIES`/`COMPRESSOR_CAPABILITIES`/`_RUN_KINDS` 原样下移（仅标准库），`component.py` 经 re-import 保持同一对象（`is` 同一性锁定）。
- 变更（应用层）：新增 `application/ports.py`——5 个 Protocol（`DesignVersionRepository`/`CfdResultRepository`/`VisualizationService`/`B2BPostprocessService`/`ArtifactPublisher`），以类型化端口替代字符串服务定位器；新增 `application/services.py`——`CompressorServices` 类把原 `build_compressor_operations` 的 9 个嵌套闭包改为类型化方法（AST 提取嵌套函数体 + 定点文本变换 `runtime`→`self.runtime`、`run_manager`→`self._run_manager`、`resolve_published_cfd_source_identity`→`self.…`、相对导入 `.characteristic/.visualization` 改绝对导入；`runtime=` 关键字参数以 `(?!=)` 负向断言保留）；`operations()` 保留字符串投影（顺序与原 `MappingProxyType` 逐字一致）仅供旧 `invoke_component_operation` adapter 使用。`component.py` 净减为 315 行纯装配 facade：`build_compressor_operations` 仅 `build_compressor_services(runtime).operations()`。
- 变更（解析迁移）：新增 `orchestration/parsing/b2b.py`——把 `engineering/turbomachinery_postprocess.py` 的纯 B2B 请求解析簇（`B2BVariable`/`_VARIABLES`/`VARIABLES_BY_KEY`/四个正则/`UnsupportedB2BVariableError`/`B2BRequest`/`supported_b2b_variables`/`_ascii_alias_pattern`/`_matched_variables`/`_parse_spans`/`is_b2b_postprocess_request`/`parse_b2b_request`/`request_from_payload`，16 个符号）原样下移（AST 逐符号提取、`@dataclass` 装饰器保留、`ast.dump`/运行时行为对照一致）；渲染簇（`B2BImage`/`B2BRenderResult`/`build_b2b_session`/`crop_cfx_hardcopy`/`render_b2b_contours`/`public_image_payloads`）留在 engineering，仅 `import re`/`Mapping`/`Sequence` 中未使用部分清理，`B2BRequest`/`B2BVariable` 等 8 个公开名 re-export（`is` 同一性锁定）。`agents/compressor/{simulation,planning,coordinator}.py` 与 `orchestration/adapters/langgraph/{routing,nodes,execution}.py`、`orchestration/planning/turbine.py` 改从 `orchestration.parsing.b2b` 导入。
- 结构断言同步（统一 Gate 第 4 条）：`test_architecture_boundaries.py::test_expert_tool_calls_are_routed_through_the_application_registry` 由「`len==11` + `Counter` 精确计数」改为「工具集合（8 个受调工具类别）+ 唯一正式执行入口（`direct_invocations == []`）」行为合同——不再硬编码各工具调用次数；`Counter` 导入同步删除。该断言即 PLAN 第六节 Phase 11D 强制清单中的「旧 Agent 工具调用计数」。
- 行为合同对照：`test_agent_routing.py` 162 项 characterization 零回归（B2B 后处理无 LLM 子类型、工具顺序/payload/checkpoint 六阶段不变）；`test_bootstrap.py` 锁定 `component_operations["compressor"]` 9 个 operation 键顺序与旧 `MappingProxyType` 逐字一致；B2B 自然语言合同 `test_cfx_adapters -k b2b` 10 项通过（马赫数/叶高/不支持标量抛错行为不变）；`test_engineering_result_goldens` 通过（22D/CSV/version/run/artifact 合同不变）；身份常量与解析符号经 `is` 断言为同一对象。未验证/未改动范围：`agents/compressor/*` 六专家节点图仍为既有 LangGraph 编排（本轮仅移除其 engineering 直接导入，未把整条任务队列迁移为 StageSpec/StageOutcome 执行器）；`nodes.py` 仍经 `agents.compressor.planning` 注入 `create_llm`/`extract_json_from_text`/`parse_task_sequence`/`task_base_type`/`track_llm_call`（graph→旧压气机专家兼容转接），留 Phase 12 收敛。
- 验证命令与实际结果：
  - `pytest -q tests/contract/test_agent_routing.py` → `162 passed`（迁移前基线 + 迁移后零回归）。
  - `pytest -q tests/contract/test_architecture_boundaries.py tests/contract/test_agent_routing.py` → `177 passed`（architecture 由 15 passed + 2 failed 转为 15 passed 全绿——基线失败 #1/#2 已修复）。
  - Phase 11D Gate 组合（test_agent_tool_execution/test_blade_domain/test_compressor_domain_boundaries/test_domain_io_ports/test_engineering_result_goldens/test_agent_routing/test_architecture_boundaries/test_workflow_runner/test_plan_workflow_regression/test_recursion_limit_long_plans）→ `220 passed + 2 项既有失败`（#11/#12 `test_plan_workflow_regression` 的 `_OptimizationMemory`/`_WorkflowMemory` 缺 `register_design_task`，node ID 逐项一致）。
  - `pytest -q tests/unit -k "compressor or blade or cfd or characteristic or structural"` → `336 passed, 924 deselected + 2 项既有失败`（#14 `test_cfd_delivery_workflow` 前端源码字符串、#18 `test_viewer_layers` pyvista FutureWarning，原因未变化）。
  - 全量对照 `pytest -q --ignore=tests/external` → `16 failed, 1789 passed, 1 warning`——16 项失败 node ID 与 Phase 0 基线逐项一致（= 18 项基线去掉已修复的 #1/#2，集合 diff 为空），通过数 1789（≥ 1781；较 11C 的 1787 增加 2 项为 #1/#2 转绿）。
  - `compileall`（compressor、orchestration/parsing/b2b、turbomachinery_postprocess、agents/compressor、orchestration/adapters/langgraph、orchestration/planning/turbine）、`black --check`（component/services/ports/identity/b2b/turbomachinery_postprocess 及 orchestration 3 文件 + test_architecture_boundaries 共 11 文件 unchanged）、`git diff --check` 通过。`agents/compressor/{coordinator,planning,simulation}.py` 既有非 black 行（HEAD 已存在）不在本阶段格式化范围。
- 未启动商业求解器（含 CFX、结构求解器）；未修改 `.env`、`var/assets` 与运行数据；未 commit/push。生成脚本存于 `var/phase11d/migrate_b2b.py`、`rewrite_turbomachinery.py`、`migrate_services.py`、`rewrite_component.py`（均 AST 提取/幂等，待提取符号缺失即拒绝写入）。

## 2026-09-07：Phase 11C 清理涡轮模块内部边界（Phase 11C 收口）

- 解决的结构问题：`engineering/turbine/component.py`（1912 行）把组件身份常量（`COMPONENT_ID`/`TOOL_NAMES`）、9 个 Pydantic 输入模型与 ToolSpec 定义、运行时类型（`TurbineRuntime`/`BuiltTurbineComponent`）、settings/运行目录助手（`_path`/`_pipeline_settings`/`_design_settings`/`_optimization_settings`/`_run_root`）、11 个工具 handler（design/evaluate/optimize/geometry/visualization/simulation/characteristic/stop/status/structural）与 `build_turbine_component` 装配入口混在一个模块内，无 domain/application/adapter 边界；且 `request_turbine_stop_details` 直接 subprocess 调用 cfx5stop（CFX 停止命令未进 outbound adapter）。
- 变更（领域层）：新增 `domain/identity.py`——`COMPONENT_ID`/`TOOL_NAMES` 原样下移，仅标准库，无 ToolRegistry/Web/ArtifactStore/求解器依赖。66D 参数顺序/边界维持既有单一来源 `design/parameter_space.py`（`load_parameter_space` 强制 66 个唯一参数），本阶段未新建第二份来源（迁移规则第 2 条已满足，仅核对未改动）。
- 变更（应用层）：新增 `application/{design,evaluate,optimize,geometry,simulate,status,stop,structural}.py` 八个工具用例——`_design_handler`+`_read_ranked_design_candidates`、`_evaluation_handler`、`_optimization_handler`、`_geometry_handler`、`_simulation_handler`+`_reference_characteristic_handler`+`_condition_payload`+`_artifact_url_ending_with`、`_status_handler`、`_stop_handler`、`_structural_handler` 原样下移（AST 逐符号提取，`ast.dump` 与原 `component.py` 完全一致）。
- 变更（适配器层）：新增 `adapters/inbound/tool_specs.py`（`_StrictInput` + 8 个 Pydantic 输入模型 + `build_tool_specs(runtime, *, design_handler, evaluation_handler, optimization_handler, geometry_handler, simulation_handler, stop_handler, status_handler, structural_handler)`，handler 经参数注入避免入站适配器反向导入应用层）；`adapters/outbound/geometry_library.py`（`_find_geomturbo`/`_write_design_table`）；`adapters/outbound/solver_stop.py`（`request_turbine_stop_details`——cfx5stop 直接 subprocess 调用唯一归属 outbound adapter）。
- 变更（运行时类型与装配）：新增 `runtime.py`（`TurbineRuntime`/`BuiltTurbineComponent` + `_path`/`_pipeline_settings`/`_design_settings`/`_optimization_settings`/`_run_root`）。`component.py` 净减为 348 行纯装配 facade：`build_turbine_component` 只构建 runtime、经 `build_tool_specs` 构建 ToolSpec、保留嵌套 operations（`register_tools`/`read_design_boundary_conditions`/`render_b2b_contour`，闭包 `runtime`），并 re-export 全部旧顶层符号（含测试直接调用的私有名 `_run_root`、`request_turbine_stop_details`——`is` 同一性锁定）。
- 行为合同对照：原 `component.py` 的 38 个顶层定义符号 + `__all__` 全部在新 `component.py` 命名空间可访问（与 `git show HEAD:...component.py` 的 AST 顶层符号集合 diff 为空）；`COMPONENT_ID`/`TOOL_NAMES`/`TurbineRuntime`/`BuiltTurbineComponent`/`TurbineDesignInput`/`TurbineSimulationInput`/`_run_root`/`_pipeline_settings`/`_design_handler`/`request_turbine_stop_details` 经 `is` 断言为同一对象；11 个 ToolSpec 名称/顺序/capability/description 逐字保留；正则（`^r_[0-9a-f]{16}$`）、默认值（candidate_count=10/batch_size=200/sampling_steps=200/seed=42/population_size=40/generations=30/relative_error_tolerance=0.03/cores=40/maximum_iterations=30 等）、CFD payload、热—离心单位转换与进度事件逐字保留。未验证范围：`full_pipeline.py` 物理位置未移动（其 NUMECA/CFX 调用全部经 `cfd/`/`pipeline/`/`postprocess/` 子包适配器，本身无直接 subprocess 求解器调用；既有相对导入路径为测试合同，留后续阶段按需收敛，与 Phase 11A/11B 对既有平铺文件的处理一致）。
- 结构断言同步（统一 Gate 第 4 条）：`test_agent_routing.py::test_turbine_geometry_handler_allocates_run_for_requested_scheme` 的源码字符串锚点由 `turbine/component.py` 改为 `turbine/application/geometry.py`（`_geometry_handler` 迁入该文件；断言 `scheme_index=payload.scheme_index` 与意图不变，行为断言未放宽）。Phase 11C 不在第六节「结构断言同步迁移」强制清单（Phase 3/7/9/10/11D）内；`test_package_dependency_graph`（无环 + 分层）与 `test_architecture_boundaries`（engineering 层禁 agents/web/viewer）继续覆盖新子包，无需新增/替换断言。
- 验证命令与实际结果：
  - `pytest -q tests/contract/test_agent_routing.py` → `162 passed`（迁移前基线 + 迁移后零回归；含 1 项结构断言锚点同步）。
  - `pytest -q tests/contract/test_agent_routing.py tests/unit/test_bootstrap.py tests/contract/test_engineering_result_goldens.py` → `189 passed`（含 `_run_root` 直调与 IMPLEMENTED 装配/恢复路径）。
  - `pytest -q tests/unit -k "turbine or numeca or structural"` → `79 passed, 1182 deselected + 1 failed`（1 项为既有 #18 `test_viewer_layers.py::test_structural_facade_preserves_parsing_stats_defaults_and_rendering`，pyvista FutureWarning，原因未变化）。
  - `pytest -q tests/contract/test_architecture_boundaries.py tests/contract/test_package_dependency_graph.py` → `15 passed + 2 failed`（2 项为既有 #1/#2 `test_agent_nodes_do_not_import_workflow_backwards`/`test_agent_workflow_uses_split_experts_without_legacy_monolith`，node ID 逐项一致，原因未变化）。
  - 全量对照 `pytest -q --ignore=tests/external` → `18 failed, 1787 passed, 1 warning`——18 项失败 node ID 与 Phase 0 基线逐项完全一致（集合 diff 为空），通过数 1787（≥ 1781）。
  - `compileall`（engineering/turbine）、`black`（触及 18 个源文件重格式化后 `--check` 18 files unchanged）、`git diff --check` 通过。`test_agent_routing.py` 仅 1 行锚点改动且为 black 合规；其既有非 black 行（HEAD 已存在）不在本阶段格式化范围。
- 未启动商业求解器（含 NUMECA、CFX、结构求解器）；未修改 `.env`、`var/assets` 与运行数据；未 commit/push。生成脚本存于 `var/phase11c/migrate.py`（幂等，读原 component.py 提取、AST 逐符号校验、待提取符号缺失即 SystemExit 拒绝写入）+ `var/phase11c/verify.py`（import spot check + 顶层符号 diff + `is` 同一性）。

## 2026-09-07：Phase 11B 清理燃烧室模块内部边界（Phase 11B 收口）

- 解决的结构问题：`engineering/combustion/component.py`（780 行）把领域流量合同（`_with_full_annulus_flow_display` 扇区/整环显示合同）、五个工具 handler（design/visualize/simulate/stop/status）、Pydantic 输入模型与 ToolSpec 定义、几何目录/STEP 预览读取、后处理产物解析、运行时类型与 `build_combustion_component` 装配入口混在一个模块内，无 domain/application/adapter 边界。
- 变更（领域层）：新增 `domain/flow_contract.py`——`COMPONENT_ID`/`TOOL_NAMES` 与 `_with_full_annulus_flow_display`（1/5 扇区 → full-annulus 显示合同，`flow_contract`/`sector_flow_rates_kg_s`/`full_annulus_flow_rates_kg_s` 逐字保留）。仅依赖标准库 + `combustion.common.COMPOSITION_SECTOR_COUNT`，不依赖 Fluent/ToolRegistry/Web/ArtifactStore。
- 变更（应用层）：新增 `application/{design,visualize,simulate,stop,status}.py`——五个工具 handler 原样下移（AST 逐符号提取），`_simulation_paths` 随 `_simulation_handler` 迁入 `simulate.py`。
- 变更（适配器层）：新增 `adapters/inbound/tool_specs.py`（`_StrictInput` + 5 个 Pydantic 输入模型 + `build_tool_specs(runtime, *, design_handler, visualization_handler, simulation_handler, stop_handler, status_handler)`，handler 经参数注入避免入站适配器反向导入应用层）；`adapters/outbound/geometry_library.py`（`_catalog_record`/`_geometry_source`/`_render_geometry`）；`adapters/outbound/artifact_publisher.py`（`_resolve_postprocess_artifact`）。
- 变更（运行时类型与装配）：新增 `runtime.py`（`CombustionRuntime`/`BuiltCombustionComponent`）。`component.py` 净减为 118 行纯装配 facade：`build_combustion_component` 只构建 runtime、经 `build_tool_specs` 构建 ToolSpec、构建 operations 与 module，并 re-export 全部旧顶层符号（含测试直接调用的私有名 `_with_full_annulus_flow_display`、`IMPLEMENTED`——`is` 同一性锁定）。
- 行为合同对照：原 `component.py` 的 22 个顶层定义符号 + `__all__` 全部在新 `component.py` 命名空间可访问（与 `git show HEAD:...component.py` 的 AST 顶层符号集合 diff 为空）；`_with_full_annulus_flow_display`/`COMPONENT_ID`/`TOOL_NAMES`/`CombustionRuntime`/`BuiltCombustionComponent` 经 `is` 断言为同一对象；正则（`^r_[0-9a-f]{16}$`）、默认值（efficiency_target=0.98/pressure_loss_target_pct=5.0/temperature_rise_target_k=900/air_mass_flow_kg_s=0.17/candidate_count=1/seed=None/cores=24/iterations=10 等）、ToolSpec 名称/顺序/description、Artifact kind、结果字段逐字保留。未验证范围：`common.py`/`design.py`/`simulate.py`/`fluent_runner.py`/`fluent_hdf5.py`/`tecplot_v112.py`/`postprocess.py`/`geometry_preview.py` 等既有平铺文件的物理位置未移动（PLAN 目标结构为职责归属指南，非必建文件清单；其既有相对导入路径为测试合同，留后续阶段按需收敛，与 Phase 11A 对 `geometry_preview.py`/`model_adapter.py` 的处理一致）。
- 结构断言：Phase 11B 不在 PLAN 第六节「结构断言同步迁移」强制清单（Phase 3/7/9/10/11D）内；`test_package_dependency_graph`（无环 + 分层）与 `test_architecture_boundaries`（engineering 层禁 agents/web/viewer）继续覆盖新子包，无需新增/替换断言。Fluent 适配器未进入 domain/application（`domain/flow_contract.py` 无 Fluent/ToolRegistry/Web/ArtifactStore 依赖；新增 application 用例仅调用既有 `fluent_runner` 适配器编排仿真，HDF5/Tecplot 解析器不进入 application）。
- 验证命令与实际结果：
  - `pytest -q tests/contract/test_agent_routing.py` → `162 passed`（迁移前基线 + 迁移后零回归）。
  - `pytest -q tests/contract/test_agent_routing.py tests/unit/test_bootstrap.py tests/contract/test_engineering_result_goldens.py` → `189 passed`。
  - `pytest -q tests/unit -k "combustion or fluent or tecplot"` → `25 passed, 1237 deselected`。
  - `pytest -q tests/contract/test_architecture_boundaries.py tests/contract/test_package_dependency_graph.py` → `15 passed + 2 failed`（2 项为既有 #1/#2 `test_agent_nodes_do_not_import_workflow_backwards`/`test_agent_workflow_uses_split_experts_without_legacy_monolith`，node ID 逐项一致，原因未变化）。
  - 全量对照 `pytest -q --ignore=tests/external` → `18 failed, 1787 passed, 1 warning`——18 项失败 node ID 与 Phase 0 基线逐项完全一致（集合 diff 为空），通过数 1787（≥ 1781）。
  - `compileall`（engineering/combustion）、`black`（触及 10 个新文件重格式化后 `--check` 15 files unchanged）、`git diff --check` 通过。
- 未启动商业求解器（含 Fluent）；未修改 `.env`、`var/assets` 与运行数据；未 commit/push。生成脚本存于 `var/phase11b/migrate.py`（幂等，读原 component.py 提取、AST 逐符号校验、待提取符号缺失即 SystemExit 拒绝写入）。

## 2026-09-07：Phase 11A 清理总体性能模块内部边界（Phase 11A 收口）

- 解决的结构问题：`engineering/performance/component.py`（1671 行）把领域算法（`derive_component_targets` 目标桥接、`project_component_simulation_requirements` 接口条件投影、候选投影辅助）、Pydantic 输入模型与 ToolSpec 定义、整机设计报告 Markdown 渲染、四个工具 handler（design/visualize/weak_coupling/pipeline_summary）与 `build_performance_component` 装配入口混在一个模块内，无 domain/application/adapter 边界；且 `build_performance_component` 直接从 `web/static` 读取 presentation asset。
- 变更（领域层）：新增 `domain/target.py`——`COMPONENT_ID`/`TOOL_NAMES`/`PIPELINE_VERSION`/`TARGET_BRIDGE_VERSION`、`_OVERALL_REFERENCE`/`_COMPRESSOR_REFERENCE`/`_COMPRESSOR_TARGET_BOUNDS`/`_TURBINE_REFERENCE`/`_TURBINE_TARGET_BOUNDS`/`_FUEL_LOWER_HEATING_VALUE_KJ_KG`、`_finite_number`/`_calibrated_target`/`_isa_static_temperature`/`project_component_simulation_requirements`/`derive_component_targets` 原样下移。仅依赖标准库 + `engine_agent.engineering.combustion.common`，不依赖 ToolRegistry/Web/ArtifactStore。
- 变更（应用层）：新增 `application/overall_design.py`（`_design_handler` + `_read_ranked`/`_public_station`/`_component_interfaces`/`_candidate_interfaces`/`_public_candidate`）、`visualize_overall.py`（`_visualization_handler`）、`weak_coupling.py`（`_load_overall_design_result` + `_weak_coupling_handler`）、`summarize_pipeline.py`（`_pipeline_summary_handler`）四个用例，函数体逐字迁移（AST 逐符号 `ast.dump` 与原文件完全一致）。
- 变更（适配器层）：新增 `adapters/inbound/tool_specs.py`（`_StrictInput` + 4 个 Pydantic 输入模型 + `build_tool_specs(runtime, *, design_handler, visualization_handler, weak_coupling_handler, pipeline_summary_handler)`，handler 经参数注入避免入站适配器反向导入应用层）；`adapters/outbound/report_writer.py`（`_markdown_value`/`_markdown_mapping_table`/`_metric_value`/`_build_whole_engine_design_report`）。正则（`^r_[0-9a-f]{16}$`、`^a_[0-9a-f]{16}$`）、默认值、报告文本逐字保留。
- 变更（运行时类型与装配）：新增 `runtime.py`（`PerformanceRuntime`/`BuiltPerformanceComponent` + `default_engine_cutaway_image_path()`）。`component.py` 净减为 142 行纯装配 facade：`build_performance_component(settings, runtime_paths, image_path=None)` 只构建 runtime、经 `build_tool_specs` 构建 ToolSpec、构建 operations，并 re-export 全部旧符号（含测试直接调用的私有名 `_build_whole_engine_design_report`、`project_component_simulation_requirements`——`is` 同一性锁定）。`composition/container.py` 改为注入 `image_path=default_engine_cutaway_image_path()`（presentation asset 路径由 composition 注入；`image_path=None` 回退仅保留 `test_whole_engine_geometry_preview.py` 的 2 参直调合同）。
- 行为合同对照：原 `component.py` 39 个顶层符号全部在新 `component.py` 命名空间可访问（与 `git show HEAD:...component.py` 的 AST 顶层符号集合 diff 为空）；`derive_component_targets`/`project_component_simulation_requirements`/`_build_whole_engine_design_report` 经 `is` 断言为同一对象；`test_agent_routing.py` 162 项 characterization 零回归锁定目标桥接数值、报告 golden、工具 payload/路由/checkpoint 六阶段不变。未验证范围：本阶段未改动 `generate_schemes`/`calculate_design_points`/`sort_schemes`/`weak_coupling`/`model_adapter`/`geometry_preview` 等既有平铺文件的物理位置（PLAN 目标结构为职责归属指南，非必建文件清单；其既有相对导入路径为测试合同，留后续阶段按需收敛）。
- 验证命令与实际结果：
  - `pytest -q tests/contract/test_agent_routing.py` → `162 passed`（迁移前基线 + 迁移后零回归）。
  - `pytest -q tests/contract/test_agent_routing.py tests/unit/test_whole_engine_geometry_preview.py tests/unit/test_bootstrap.py` → `188 passed`（含 `build_performance_component` 2 参直调与容器装配/恢复路径）。
  - Phase 11A Gate 组合（test_agent_routing、test_engineering_result_goldens、test_package_contract、test_architecture_boundaries、test_package_dependency_graph）→ `190 passed + 2 failed`（2 项为既有 #1/#2 `test_agent_nodes_do_not_import_workflow_backwards`/`test_agent_workflow_uses_split_experts_without_legacy_monolith`，node ID 逐项一致，原因未变化）。
  - `pytest -q tests/unit -k "overall or performance or weak_coupling"` → `89 passed, 1173 deselected`。
  - 全量对照 `pytest -q --ignore=tests/external` → `18 failed, 1787 passed, 1 warning`——18 项失败 node ID 与 Phase 0 基线逐项完全一致（集合 diff 为空），通过数 1787（≥ 1781）。
  - `compileall`（engineering/performance、composition/container.py）、`black`（触及 8 个新文件重格式化后 `--check` 14 files unchanged）、`git diff --check` 通过。
- 结构断言：Phase 11A 不在 PLAN 第六节「结构断言同步迁移」强制清单（Phase 3/7/9/10/11D）内；`test_simulation_layer_does_not_depend_on_web_or_langgraph` 与 `test_package_dependency_graph`（无环 + 分层）继续覆盖新子包，无需新增/替换断言。domain 纯净（Gate 第 2 项）以导入清单人工核对。
- 未启动商业求解器；未修改 `.env`、`var/assets` 与运行数据；未 commit/push。生成脚本存于 `var/phase11a/migrate.py`（幂等，读原 component.py 提取、AST 逐符号校验）。

## 2026-09-07：Phase 10 拆分 Composition Root、Web Factory 与启动恢复（Phase 10 收口）

- 解决的结构问题：`bootstrap.py`（467 行）同时承担对象装配（`ApplicationContainer`、settings load、四个部件 build、ToolRegistry 注册、runtime/operation 映射、execution scope 装配）与启动恢复副作用（`mark_running_interrupted` + `StorageMaintenance.reconcile`）；`web/app.py` 同时承担 Flask 工厂与 import 时的全局 `app = create_app(initialize=False)` 副作用，导致 CLI `web_main` 先 `_application_container()` 建一个容器、再 `importlib.import_module("engine_agent.web.app")` 触发模块级 app 再建第二个容器。
- 变更（Composition Root）：新增 `composition/container.py`——`ApplicationContainer`（`execution_context`/`agent_execution_scope`/`close` 等原样下移）、`_load_settings`/`_build_viewer_launcher`/`_build_monitor_launcher`、`create_application_container`（纯对象装配原样下移，恢复动作改为委托 `StartupCoordinator`）。`bootstrap.py` 净减为 facade（re-export `ApplicationContainer`/`create_application_container`，旧导入合同不变）。
- 变更（启动恢复单一所有者）：新增 `composition/startup.py`——`StartupCoordinator.recover()` 唯一持有 `mark_running_interrupted` + `StorageMaintenance.reconcile`；`create_application_container(recover_runtime=...)` 兼容参数保留，内部委托 coordinator（文档标记未来移除）。
- 变更（Web Factory）：新增 `web/factory.py`——`create_app`/`add_security_headers`/`_configured_cors_origins` 原样下移，import 时不创建容器、不定义全局 app。`web/app.py` 净减为 WSGI 合同（`from .factory import create_app` + 模块级 `app = create_app(initialize=False)`，旧 `engine_agent.web.app:app` 与 `create_app` 导入不变）。
- 变更（CLI）：`cli.py` 的 `_application_container` 改从 `composition.container` 取得工厂；`web_main` 改 `from engine_agent.web.factory import create_app`（不再 import 带全局 app 副作用的 `engine_agent.web.app`），`web_main` 只构造一次实际 container。
- 结构断言同步（统一 Gate 第 4 条）：`test_architecture_boundaries.py::test_bootstrap_owns_agent_execution_context_composition` 改查 `composition/container.py`（`def agent_execution_scope`/`use_session_registry`/`bind_tool_execution`）并断言 `bootstrap.py` 仅为 facade；新增 `test_cli_obtains_web_factory_without_global_app_module`。`test_compressor_domain_boundaries.py::test_bootstrap_wires_domain_owned_side_effect_ports` 改查 `composition/container.py` 的 `build_compressor_component`/`component_runtimes`/`component_operations`（不含 `configure_`/`_configuration_lock`）并断言 bootstrap facade。
- 新增测试（`tests/unit/test_bootstrap.py`）：`test_container_recovery_runs_once_per_build`（恢复每次装配只调用一次）、`test_web_factory_import_does_not_build_a_container`（import `web.factory` 无容器/全局 app）、`test_web_main_builds_exactly_one_container`（`web_main` 只建一个容器且 run 参数正确）。`recover_runtime=False` 不修改运行状态由既有 `test_bootstrap_can_skip_web_runtime_recovery` 覆盖；container close 关闭 monitor 资源由既有 `test_web_services` 覆盖；注入 container/services 仍工作由既有 `test_web_packaging`/`test_web_services` 覆盖。
- 验证命令与实际结果：
  - `pytest -q tests/contract/test_agent_routing.py` → `162 passed`（零回归）。
  - Phase 10 Gate 组合（test_bootstrap、test_architecture_boundaries、test_package_dependency_graph、tests/integration）→ `6 failed + 93 passed`（6 项为既有 #1/#2/#9–#12，node ID 逐项一致）。
  - 受影响 Web 契约（test_agent_routing、test_web_services、test_0_2_goldens、test_artifact_url_goldens、test_web_api_matrix、test_web_sse_event_goldens、test_chat_checkpoint_recovery_regressions、test_plan_contract）→ `5 failed + 342 passed`（5 项为既有 #4–#8，node ID 逐项一致）。
  - 全量对照 `pytest -q --ignore=tests/external` → `18 failed, 1787 passed`——18 项失败 node ID 与 Phase 0 基线逐项完全一致（集合 diff 为空），通过数 1787（≥ 1781；较基线 +4 项新增测试）。中途发现并修复一次结构断言回归（`test_compressor_domain_boundaries.py::test_bootstrap_wires_domain_owned_side_effect_ports` 仍读 bootstrap.py 实现文字，改查 composition 后恢复）。
  - `compileall`（composition、web、bootstrap.py、cli.py）、`black --check`（8 个触及文件，container.py 与 test_bootstrap.py 各重格式化一次后通过）、`git diff --check` 通过。
- 未启动商业求解器；未修改 `.env`、`var/assets` 与运行数据；未 commit/push。

## 2026-09-07：Phase 9 提取 HandleChatTurn 应用用例并瘦身 Flask Controller（Phase 9 收口）

- 解决的结构问题：`web/blueprints/chat.py`（958 行）把 `/api/chat` 的 HTTP 输入输出映射与完整 turn 生命周期（执行锁、Memory/checkpoint 读取、turn 冲突、accepted state 构造、接受事务、init 进度、执行 scope 绑定、workflow 运行、最近成功节点恢复、waiting/terminal 持久化、响应拼装）交织在一个函数内；控制器直接依赖 Flask、LangGraph、agents.session 与 Web services，无法独立演进。
- 变更（应用用例）：新增 `application/turns/handle_chat_turn.py`（`HandleChatTurn`，约 380 行）——按 PLAN 第 13 步职责顺序编排生命周期，仅经构造注入的端口访问外部机制，`application/turns` 不导入 Flask/LangGraph/Web services/agents（grep 确认）。新增 `application/turns/commands.py`（`ChatTurnCommand`）、`responses.py`（`ChatTurnResponse` + `invalid_request`/`conflict`/`unconfigured`/`busy` 工厂）。`resume_pending_turn.py` 未单独建立——当前 resume 经同一 `/api/chat` 入口在 accepted state 构造内联处理，无独立消费方（留 Phase 12 收敛）。
- 变更（端口）：新增 `application/ports/` 8 个 Protocol——`execution_lease`（acquire/release）、`clock`（now/new_turn_id）、`id_generator`（new_execution_id）、`progress_publisher`（discard_inactive_turns/clear/publish/execution_sink）、`session_repository`（`TurnRepository`/`SessionRegistry`/`CachedStateStore`）、`turn_unit_of_work`（原子事务）、`workflow_runner`（`WorkflowRunOutcome`/run）、`request_execution_scope`（bind）。`checkpoint_repository.py` 未单列——checkpoint 读写/revision 与 `SqliteSessionRepository` 同一对象，折入 `TurnRepository`（`get_checkpoint`/`save_checkpoint` 经 uow/`build_checkpoint_callback`/`advance_checkpoint_revision`）。
- 变更（状态构造）：新增 `orchestration/adapters/langgraph/state_factory.py`——`build_initial_state`/`build_accepted_state` 从 chat.py 原样下移（仅改名），`web/blueprints/chat.py` 以 `_initial_state`/`_accepted_state` re-export 保持测试导入合同。
- 变更（Web 层）：新增 `web/controllers/chat.py`（薄 controller：读 request → 基础 HTTP 类型/长度校验 → `ChatTurnCommand` → `HandleChatTurn`）、`web/presenters/chat.py`（`ChatTurnResponse` → jsonify/status/header）、`web/services/chat_turn.py`（适配器 `WebExecutionLease`/`SqliteTurnRepository`/`WebRequestExecutionScope`/`WebWorkflowRunner`/`WebClock`/`WebIdGenerator` + 下移的 `_log_assistant_response_persisted`/`_stamp_new_messages`/`_build_checkpoint_callback`/`_advance_checkpoint_revision`/`_sanitize_visualization_schemes` + `build_chat_turn_use_case`）。`web/blueprints/chat.py` 净减至薄 facade（路由注册 + 只读 history/collaboration 路由 + 4 个测试 re-export）。
- 结构断言同步（统一 Gate 第 4 条）：`tests/contract/test_architecture_boundaries.py::test_bootstrap_owns_agent_execution_context_composition` 由「chat.py 调 `services.container.agent_execution_scope`」改为「`web/services/chat_turn.py` 适配器是唯一 Web 侧调用者（不含 `bind_tool_execution`/`ExecutionContext`），`application/turns/handle_chat_turn.py` 经端口绑定、不构造执行上下文」；bootstrap.py 的所有权断言不变。
- 行为合同对照：`test_agent_routing` 162 项零回归；HTTP 输出经 `test_web_api_matrix`（71 passed + 既有 #4）与 `test_web_sse_event_goldens`（31 passed + 既有 #5–#8）锁定；Memory/checkpoint 恢复经 `test_chat_checkpoint_recovery_regressions`/`test_workflow_runner`/`test_conversation_memory` 锁定；checkpoint 六阶段 + revision 链经 `test_agent_tool_execution`/`test_sqlite_session_repository` 锁定。等待/terminal/异常三条分支的 progress payload、response 字段、sanitize 顺序与旧实现逐字一致。
- 未验证/已知项：census golden（#7）仍为既有失败——4 处 chat.py `publish` 事件出口移出 `web/` 扫描范围（进入 `application/turns/`），与前序 Phase 8 `push_agent_status` 移出 `agents/` 的处理一致，清理留 Phase 12；`resume_pending_turn` 用例与 `checkpoint_repository` 端口未预建。
- 验证命令与实际结果：
  - `pytest -q tests/unit/test_chat_turn_state.py tests/unit/test_chat_checkpoint_recovery_regressions.py tests/integration/test_design_continuity.py` → `11 passed`。
  - Phase 9 组合（test_bootstrap、test_agent_tool_execution、test_chat_turn_state、test_chat_checkpoint_recovery_regressions、test_workflow_runner、test_sqlite_session_repository、test_conversation_memory、test_agent_routing、test_web_api_matrix、test_web_sse_event_goldens、test_architecture_boundaries、test_package_dependency_graph）→ `7 failed + 368 passed`（7 项失败为既有 #1/#2/#4/#5/#6/#7/#8，node ID 逐项一致）。
  - `pytest -q tests/integration` → `58 passed + 4 项既有失败`（#9–#12，原因未变化）。
  - 全量对照 `pytest -q --ignore=tests/external` → `18 failed, 1783 passed`——18 项失败 node ID 与 Phase 0 基线逐项完全一致（集合 diff 为空），通过数 1783（≥ 1781）。
  - `compileall`（application、orchestration/adapters/langgraph、web）、`black`（触及文件，6 文件重格式化后通过）、`git diff --check` 通过。
- 未启动商业求解器；未修改 `.env`、`var/assets` 与运行数据；未 commit/push。

## 2026-09-07：Phase 8 22D 单一数据源与 Agent 消息拆分（Phase 8 收口）

- 解决的结构问题：压气机 22D 离心参数在 Agent 层（`orchestration/adapters/langgraph/state.py` 硬编码 `_BLADE_22D_AGENT_ROWS`）与工程层（`engineering/compressor/contracts/blade.py` 从 CSV 加载）各存一份；Agent 消息/协作日志/状态推送函数与 ContextVar 回调混在 state 定义模块内。
- 变更（22D 单一数据源）：`state.py` 删除硬编码 22 行 `_BLADE_22D_AGENT_ROWS`、`AgentBladeParameterSpec`（NamedTuple）、本地 `BLADE_22D_PARAMETER_SPECS`/`BLADE_22D_PARAM_NAMES` 与 `validate_agent_params_22d`，改为从 `engineering.compressor.contracts.blade` 直接 re-import/别名——`AgentBladeParameterSpec = BladeParameterSpec`、`validate_agent_params_22d = validate_params_22d`（参数名/顺序/范围/默认值/校验错误逐字一致，`test_blade_domain` 锁定两侧复用同一对象）。`tests/unit/test_blade_domain.py::test_agent_parser_metadata_is_derived_from_the_same_contract` 从「双份相等（`==`）」改为「单一来源（`is`）」，同时保留 `BLADE_22D_PARAMS` 派生对照。涡轮 66D 参数经查无 Agent 层重复定义（execution.py 仅透传 `params_66d`），无需同样处理。
- 变更（Agent 消息拆分）：新增 `orchestration/observers/agent_status.py`，原样下移 `create_agent_message`/`log_collaboration`/`push_agent_status`/`AgentStatusCallback`/ContextVar 与 `bind/set/get_agent_status_callback`；`state.py` 经 facade re-export 同一批符号（导入合同不变）。`log_collaboration` 的 `state` 注解从 `MultiAgentState` 放宽为 `MutableMapping[str, Any]`（TypedDict 兼容，行为不变）。清理 `state.py` 因此次移动产生的 9 个不再使用的导入（`Callable/Iterable/Iterator/Mapping/Sequence/contextmanager/ContextVar/math/NamedTuple`）。
- 行为合同对照：22D 值经 `is` 同一性锁定（数值、顺序、范围、默认值、校验错误不变）；Agent 消息函数经 facade 身份断言 + 运行时行为 spot check 对照（`create_agent_message` 字典键集不变、`log_collaboration` 追加 `collaboration_log` 且触发 `push_agent_status` 输出 `stage=agent_status` payload 不变）。未验证范围：应用层 `TurnIdentity/TurnRequest/ExecutionOptions/TaskCursor/PendingInteraction` 等建议模型本次未新建——迁移原则（应用用例不读 `MultiAgentState`、copy-on-write、`deepcopy` 仅在 adapter/projection 边界、`LegacyStateMapper` 集中旧字段）经 Phase 5/6/7 已满足，无消费方的类型化模型留待 Phase 9/11D 建立。
- 验证命令与实际结果：
  - `pytest -q tests/unit/test_blade_domain.py` → `9 passed`。
  - `pytest -q tests/unit/test_blade_domain.py tests/test_conversation_memory.py tests/contract/test_agent_routing.py tests/unit/test_chat_turn_state.py tests/unit/test_chat_checkpoint_recovery_regressions.py tests/unit/test_checkpoint_codec.py tests/unit/test_agent_tool_execution.py` → `234 passed`（其中 `test_agent_routing` 162 项零回归）。
  - `pytest -q tests/unit -k "workspace or checkpoint or pending or state"` → `125 passed + 1 项 Phase 0 既有失败`（#14 `test_cfd_delivery_workflow` 前端源码字符串断言，原因未变化）。
  - `pytest -q tests/contract/test_architecture_boundaries.py tests/contract/test_package_dependency_graph.py` → `14 passed + 2 项 Phase 0 既有失败`（#1/#2，旧规则禁止 `agents/*` 引 engineering，`planning.py` 既有 `turbomachinery_postprocess` 导入，本阶段未触碰）。
  - 全量对照 `pytest -q --ignore=tests/external` → `18 failed, 1783 passed`——18 项失败 node ID 与 Phase 0 基线逐项完全一致（集合 diff 为空），通过数 1783（≥ 1781）。
  - `compileall`（orchestration、agents）、`black`（触及 `state.py`/`agent_status.py`/`test_blade_domain.py`，`state.py` 与 `agent_status.py` 各重格式化一次后通过）、`git diff --check` 通过。
- 未启动商业求解器；未修改 `.env`、`var/assets` 与运行数据；未 commit/push。

## 2026-09-07：Phase 7 路由/部件任务计划/节点入口迁移（B9 批，Phase 7 收口）

- 新增 `orchestration/adapters/langgraph/nodes.py`（1920 行）：四个 LangGraph 节点入口（`component_entry_node`/`component_requirement_node`/`unified_chat_expert_node`/`component_expert_node`）与总师任务编排执行器 `run_component_workflow`（原 `component_expert_node` 的函数体，700 行逐字迁移），以及节点内调度辅助（`_announce_component_intent`/`_emit_component_task_plan_normalized`/`_announce_component_plan`/`_component_collaboration_action`/`_component_workflow_completion_message`/`_deep_component_task_plan`/`_component_plan_needs_deep_reasoning`/`_updated_target`/`_detect_action`/`_turbine_boundary_confirmation_message`/`_combustion_boundary_confirmation_message`/`_component_geometry_provenance`/`_invalidate_saved_whole_engine_geometry`/`_is_affirmative_confirmation`/`_is_negative_confirmation`/`_cross_component_stage_plan`）。节点只做「读 state → 调 run_component_workflow → 返回 patch」；工具分派（`tool_request`）、组件操作（`invoke_operation`）、thinking/task_result 回调（`send_thinking`/`send_task_result`）、跨部件工作流（`run_cross_component`）与深度任务计划（`deep_component_task_plan`）经关键字参数注入，旧 facade wrapper 传入模块级名称，`monkeypatch` 替换继续生效。
- `orchestration/adapters/langgraph/routing.py` 扩展（112 → 359 行）：`resolve_component_intent`/`is_unified_chat_query`/`route_from_component_entry`/`detect_overall_action`/`is_component_requirement_query`/`is_explicit_component_execution_request`/`is_explicit_whole_engine_workflow`/`is_explicit_multi_component_workflow`/`has_pending_engineering_interaction` 原样下移。
- 新增 `orchestration/planning/turbine.py`/`combustion.py`/`compressor.py`：`turbine_task_plan`/`combustion_task_plan`/`compressor_cross_component_plan` 纯任务计划原样下移；`combustion_field_image_request`/`parse_task_sequence`/`task_base_type` 经参数注入（避免 planning 反向依赖 adapter/legacy agents）。
- `agents/component_expert.py` 净减至 801 行（本轮 −2024 行，Phase 7 累计 −9566 行，突破 1000 行关口）：仅剩 facade 薄 wrapper/re-import（19 个 def 全部为 wrapper 或 re-import），业务实现已全部迁出。`agents/workflow.py` 维持薄 graph factory（296 行）。
- 中途修复五类回归（统一 Gate 第 3 条，当场恢复）：`_deep_component_task_plan`/`create_llm`/`track_llm_call` monkeypatch 合同经参数注入；`_cross_component_stage_plan` 收敛为 1 参 binding（`overall_plan_message` 调用 `cross_component_plan(text)`）；`unified_chat_expert_node` 内部调用本地 `component_expert_node` 而非注入 wrapper；`_emit_component_task_plan_normalized` 补 re-export（`_run_whole_engine_pipeline` wrapper 引用）；`combustion_plan` lambda 双参签名。
- 已知后续项（留 Phase 12）：`_combustion_simulation_conditions`/`_is_component_requirement_query` 在 nodes.py 与 execution.py/routing.py 各存一份行为一致的实现，需收敛为单一来源。
- 验证：`pytest -q tests/contract/test_agent_routing.py tests/contract/test_architecture_boundaries.py tests/contract/test_package_dependency_graph.py` → `176 passed + 2 项 Phase 0 既有失败`（#1/#2，原因未变化；test_agent_routing 162 项零回归）；`pytest -q tests/unit/application tests/unit/orchestration tests/unit/test_agent_tool_execution.py tests/unit/test_whole_engine_geometry_preview.py tests/unit/engineering` → `139 passed`；`pytest -q tests/integration` → `58 passed + 4 项 Phase 0 既有失败`（#9–#12）。批后全量对照 `pytest -q --ignore=tests/external` 实际 `18 failed, 1783 passed`——18 项失败 node ID 与 Phase 0 基线逐项完全一致（集合 diff 为空），通过数 1783（≥ 1783）。`compileall`、`black`（触及 9 文件，nodes.py/component_expert.py 各重格式化一次后通过）、`git diff --check` 通过。未启动商业求解器。

## 2026-09-07：Phase 7 工具分派与已有结果选择簇迁移（B8 批）

- 新增 `orchestration/adapters/langgraph/execution.py` 扩展（2152 → 3553 行）：工具分派与已有结果选择簇原样下移——`tool_request`（原 `_tool_request`：performance/combustion/turbine 三大分支的正式工具分派、整机/跨部件委托、总体目标桥接、候选激活、燃烧室多方案可视化/仿真、涡轮 b2b 后处理/评估/优化/可视化/仿真/特性线/结构/状态/停止，510 行逐字迁移）、`run_id`/`require_design`/`select_turbine_scheme`/`turbine_existing_report`/`activate_combustion_scheme`/`combustion_requested_candidates`/`combustion_existing_report`/`set_active_overall_scheme`/`overall_existing_report`/`workspace_state`/`whole_engine_geometry_payload`/`combustion_simulation_conditions`/`combustion_field_image_request`/`combustion_field_artifact`，及常量 `_RUN_ID`/`_TURBINE_BOUNDARY_FIELDS`/`_COMBUSTION_FIXED_CONDITION_DEFAULTS`。函数体逐字迁移，仅重命名引用已迁移符号；工具调用（`invoke`）、组件操作（`invoke_operation`）、整机管线（`run_whole_engine`）与跨部件工作流（`run_cross_component`）经关键字参数注入，本模块仍不导入 `engine_agent.agents`。
- 旧位置 `agents/component_expert.py`：`_tool_request`/`_overall_existing_report`/`_combustion_existing_report`/`_combustion_field_artifact` 保留薄 wrapper（传入模块级 `_invoke`/`invoke_component_operation`/`_run_whole_engine_pipeline`/`_run_cross_component_workflow`——`monkeypatch` 替换继续生效）；`_select_turbine_scheme`/`_turbine_existing_report`/`_combustion_requested_candidates`/`_combustion_simulation_conditions`/`_combustion_field_image_request`/`_whole_engine_geometry_payload`/`_TURBINE_BOUNDARY_FIELDS` 改为 re-import。
- 本批中途发现并修复 8 项燃烧室 characterization 回归（`_combustion_existing_report`/`_combustion_field_artifact` 被测试直接引用但未留 facade，`AttributeError`）+ 2 项 `_whole_engine_geometry_payload` 单元测试回归（同因），逐一补齐 wrapper/re-import 后恢复 162 passed。
- `component_expert.py` 净减至 2825 行（本轮 −1233 行，Phase 7 累计 −7542 行，突破 3000 行关口）。
- 验证：`pytest -q tests/contract/test_agent_routing.py tests/contract/test_architecture_boundaries.py tests/contract/test_package_dependency_graph.py` → `176 passed + 2 项 Phase 0 既有失败`（#1/#2，原因未变化；test_agent_routing 162 项零回归）；合并单测 `pytest -q tests/unit/application tests/unit/orchestration tests/unit/test_agent_tool_execution.py tests/unit/test_whole_engine_geometry_preview.py tests/unit/engineering` → `315 passed + 2 项既有失败`；`pytest -q tests/integration` → `58 passed + 4 项 Phase 0 既有失败`（#9–#12）。`compileall`、`black`（触及 2 文件，`component_expert.py` 重格式化一次后通过）、`git diff --check` 通过。未启动商业求解器。

## 2026-09-07：Phase 7 跨部件执行簇迁移（B7 批）

- 新增 `orchestration/adapters/langgraph/execution.py` 扩展（1771 → 2152 行）：跨部件执行簇原样下移——`compressor_cross_target`（压气机跨部件目标桥接，原 `_compressor_cross_target`）、`selected_compressor_params`（22 维选中参数解析，原 `_selected_compressor_params`）、`run_cross_compressor_action`（跨部件压气机阶段执行，原 `_run_cross_compressor_action`：design/evaluate/visualize/report/simulate/structural 分支逐字迁移）、`run_cross_component_workflow`（总师跨部件动态任务编排，原 `_run_cross_component_workflow`：stage plan 解析、full access 前置、顺序执行、逐阶段 workspace 写回、失败即停止、task_result/协作事件、multi_component_workflow 投影）。函数体逐字迁移，仅重命名引用已迁移符号；工具调用（`invoke`）、组件操作（`invoke_operation`）、thinking/task_result 回调（`send_thinking`/`send_task_result`）、子节点（`child_node`）、阶段计划（`stage_plan`）与压气机阶段执行器（`run_compressor_action`）全部经关键字参数注入——本模块不导入 `engine_agent.agents`（`test_langgraph_execution.py` 锁定）。
- 旧位置 `agents/component_expert.py`：`_compressor_cross_target`/`_selected_compressor_params` 改为 re-import；`_run_cross_compressor_action`/`_run_cross_component_workflow` 保留薄 wrapper（调用时传入模块级 `_invoke`/`invoke_component_operation`/`_send_thinking`/`_send_task_result`/`component_expert_node`/`_cross_component_stage_plan`/`_run_cross_compressor_action`——`monkeypatch` 替换继续生效）。移除不再使用的 `design_task_id_for_execution` 导入。`stage_plan` 暂绑定旧 `_cross_component_stage_plan`（留待 B9 报告与部件任务计划簇迁移后改为注入版，本批行为不变）。
- `component_expert.py` 净减至 4058 行（本轮 −303 行）。
- 验证：`pytest -q tests/contract/test_agent_routing.py tests/contract/test_architecture_boundaries.py tests/contract/test_package_dependency_graph.py` → `176 passed + 2 项 Phase 0 既有失败`（#1/#2，原因未变化；其中 test_agent_routing 162 项零回归）；`pytest -q tests/unit/application/test_execute_cross_component_plan.py tests/unit/orchestration/test_cross_component_planning.py tests/unit/orchestration/test_langgraph_execution.py tests/unit/test_agent_tool_execution.py` → `26 passed`；合并复验 `202 passed + 2 项既有失败`。`compileall`（orchestration/adapters/langgraph、agents）、`black --check`（触及 2 文件，`execution.py` 重格式化一次后通过）、`git diff --check` 通过。未启动商业求解器。

## 2026-09-07：Phase 7 整机管线执行簇迁移（B6 批）

- 新增 `orchestration/adapters/langgraph/execution.py`（1770 行）：整机管线执行绑定层原样下移——`_TASK_AGENT`/`_AGENT_ROLE_LABELS` 角色标签与 `component_agent_for_action`/`component_agent_label`（与 `AgentNames` 同包）、`record_pipeline_stage`/`pipeline_call`/`skipped_pipeline_stage`/`run_whole_engine_pipeline`。函数体逐字迁移，仅重命名引用已迁移的 orchestration 符号；工具调用（`invoke`）、组件操作（`invoke_operation`）、thinking/task_result 回调与计划事件（`emit_task_plan`）经关键字参数注入。旧位置 `agents/component_expert.py` 保留薄 wrapper `_run_whole_engine_pipeline`（调用时传入模块级 `_invoke`/`invoke_component_operation`/`_send_thinking`/`_send_task_result`/`_emit_component_task_plan_normalized`——`monkeypatch` 替换继续生效，`test_agent_routing.py` 的整机 characterization 锁定行为）；`_component_agent_for_action`/`_component_agent_label`/`_component_task_result_phase` 改为 re-import。
- `orchestration/presentation/pipeline_projection.py` 扩展：`component_task_result_phase`（原 `_component_task_result_phase`，`stage_status` → completed/partial/failed 映射，与 `compatibility/legacy_execution_policy.legacy_task_result_phase` 同语义；旧位置 re-import）。双份合并留待 Phase 12。
- 本批零外部依赖注入遗漏：`pipeline_call` 23 个调用点 + `skipped_pipeline_stage` 31 个调用点全部经 AST 锚点注入（`pipeline,\n<ind>stage=` 前插依赖），幂等生成脚本存于 `var/phase7/b6_migrate.py`（写前备份 `var/phase7/b6/component_expert.py.pre-b6`）。
- `component_expert.py` 净减至 4361 行（本轮 −1291 行，Phase 7 累计 −5500 行，突破 4400 行关口）。
- 验证：`pytest -q tests/contract/test_agent_routing.py` → `162 passed` 零回归；`pytest -q tests/unit/orchestration + 架构合同 + test_agent_tool_execution + test_whole_engine_geometry_preview` → `78 passed + 2 项 Phase 0 既有失败`（#1/#2，原因未变化）；`pytest -q tests/integration` → `58 passed + 4 项 Phase 0 既有失败`（#9–#12）；批后全量对照 `pytest -q --ignore=tests/external` 实际 `18 failed, 1783 passed`——18 项失败 node ID 与 Phase 0 基线逐项完全一致（集合 diff 为空），通过数较基线 +162（本轮新增 2 项结构断言 + 前序累计）。`compileall`、`black --check`（触及 4 文件，`execution.py` 重格式化一次后通过）、`git diff --check` 通过。未启动商业求解器。

## 2026-09-07：Phase 7 部件请求解析函数迁移（B5 批）

- `orchestration/parsing/quantities.py` 扩展：`_requested_turbine_candidate_count`/`_requested_turbine_scheme_index`/`_requested_combustion_candidate_count`/`_turbine_boundary_updates` 4 个纯文本解析函数原样下移为公开名；`_turbine_optimization_options` 下移至 `orchestration/planning/solver_request.py`（`turbine_optimization_options`，补 `parse_small_positive_integer`/`Any` 导入）。
- 中途修复三次"夹带迁移"回归（统一 Gate 第 3 条，全部当场发现并恢复 162 passed）：本批按锚点删除 `_requested_combustion_candidate_count → _turbine_optimization_options` 与 `_turbine_optimization_options → _deep_component_task_plan` 两段时，把夹在中间的 `_requested_combustion_scheme_indices`（进了 quantities）与 `_DEEP_COMPONENT_ACTIONS`/`_DEEP_COMPONENT_CAPABILITIES`（进了 solver_request）一并带走但未 re-import，先后触发 3 个 NameError（16 项 characterization 失败）；逐个公开化（`requested_combustion_scheme_indices`/`DEEP_COMPONENT_ACTIONS`/`DEEP_COMPONENT_CAPABILITIES`）并旧位置 re-import 后恢复。另修复 quantities 缺 `math` 导入与 `_NUMBER` 未重命名两处。
- `component_expert.py` 净减至 5888 行（本轮再 −201 行，Phase 7 累计 −4207 行）。
- 验证：`pytest -q tests/contract/test_agent_routing.py` → `162 passed` 零回归（修复后）；`pytest -q tests/unit/orchestration/ + 架构合同` → `55 passed + 2 项 Phase 0 既有失败`（#1/#2）；`pytest -q tests/unit -k "parsing or quantities or solver or turbine or combustion"` → `113 passed + 1 项既有失败`（#18 viewer_layers，原因未变化）；`pytest -q tests/integration` → `58 passed + 4 项 Phase 0 既有失败`（#9–#12）。`compileall`、`black --check`、`git diff --check` 通过。未启动商业求解器。

## 2026-09-07：Phase 7 总体计划预告消息迁移（B4 批）

- 新增 `orchestration/presentation/plan_messages.py`：`overall_plan_message`（原 `_overall_plan_message`，10.3KB 的总体/整机/跨部件计划预告文本：design/report/multi_component/integrated 等分支中英文渲染）与 `unified_chat_plan_message`（统一对话的计划提示）共 2 函数从 `component_expert.py` 原样下移；依赖（`overall_report_mode`/`requested_overall_candidate_count`/`whole_engine_execution_options`/`component_action_label`/`component_name`）均已在前批迁移。
- 跨部件分支对本地 `_cross_component_stage_plan` 的依赖经 `cross_component_plan` 参数注入（默认空计划；旧位置保留薄 wrapper `_overall_plan_message` 传入本地实现，签名与行为与旧函数逐字一致；planning 注入版与本地版的等价性已由 `test_cross_component_stage_plan_matches_legacy_output` 锁定）。`_unified_chat_plan_message` 旧位置 re-import。
- `component_expert.py` 净减至 6089 行（本轮再 −222 行，Phase 7 累计 −4006 行，突破 6000 行关口）。
- 验证：`pytest -q tests/contract/test_agent_routing.py` → `162 passed` 零回归；`pytest -q tests/unit/orchestration/ + 架构合同` → `55 passed + 2 项 Phase 0 既有失败`（#1/#2）；`pytest -q tests/integration` → `58 passed + 4 项 Phase 0 既有失败`（#9–#12）；行为 spot check（design/multi_component 计划消息文本）与旧输出一致。`compileall`、`black --check`、`git diff --check` 通过。未启动商业求解器。

## 2026-09-07：Phase 7 部件方案选择与总体状态结果迁移（B3 批）

- 新增 `orchestration/presentation/scheme_selection.py`：`turbine_candidate_for_scheme`/`combustion_candidate_for_scheme`/`overall_candidate_for_scheme`（按方案编号从部件工作区选择候选，纯读投影）与 `overall_status_result`/`overall_stop_result`/`overall_capability_result`（总体状态/停止/能力检查只读结果）共 6 函数从 `component_expert.py` 原样下移；全部零内部依赖（仅 `display_number`/`deepcopy`），不写 state、不调工具。中途补齐一次遗漏的 `deepcopy` 导入（`overall_status_result` 的 target 深拷贝）。
- 依赖本地解析器（`_requested_turbine_scheme_index`/`_requested_combustion_scheme_indices`）或 `invoke_component_operation`（`_set_active_overall_scheme`/`_combustion_field_artifact`）的选择/报告函数（`_select_turbine_scheme`/`_turbine_existing_report`/`_activate_combustion_scheme`/`_combustion_requested_candidates`/`_combustion_existing_report`/`_set_active_overall_scheme`/`_overall_existing_report`）留在 component_expert，待解析函数迁 `orchestration/parsing` 后同批处理。
- `component_expert.py` 净减至 6311 行（本轮再 −69 行，Phase 7 累计 −3784 行）。
- 验证：`pytest -q tests/contract/test_agent_routing.py` → `162 passed` 零回归；`pytest -q tests/unit/orchestration/ + 架构合同` → `55 passed + 2 项 Phase 0 既有失败`（#1/#2）；`pytest -q tests/integration` → `58 passed + 4 项 Phase 0 既有失败`（#9–#12）。`compileall`、`black --check`、`git diff --check` 通过。未启动商业求解器。

## 2026-09-07：Phase 7 工作区投影与执行辅助迁移（B1+B2 批）

- 新增 `orchestration/presentation/workspace_projection.py`：B1 批迁入 `ACTION_LABELS` 常量与 `component_name`/`component_action_label`（部件/动作中英文展示标签）、`checkpoint_pipeline`/`component_stage_workspace_update`/`pipeline_stage_workspace_update`（copy-on-write 深拷贝写回 `state["component_workspaces"]`）、`pipeline_stage_summary`（管线阶段汇总消息，依赖已迁的 `summary_message`/`display_number`/`WHOLE_ENGINE_STAGE_ACTIONS`）共 7 符号；B2 批追加 `project_performance_by_scheme`/`propagate_overall_requirements`（按方案投影性能、总体需求下发到部件工作区，依赖 `overall_summary.bridge_simulation_requirements`）。函数体原样下移，`state` 形参注解从 `MultiAgentState` 放宽为 `Mapping[str, Any]`（TypedDict 兼容 Mapping，调用方不变、行为不变）。
- 依赖 AgentNames 的调度角色标签（`_TASK_AGENT`/`_AGENT_ROLE_LABELS`/`_component_agent_for_action`/`_component_agent_label`）与回调绑定函数（`_emit_component_task_plan_normalized`/`_announce_*`/`_record_pipeline_stage`/`_pipeline_call`）留在 component_expert，与节点入口同批迁移（届时迁入 langgraph adapter，AgentNames 同包）。
- `component_expert.py` 净减至 6380 行（本轮两批合计 −493 行，Phase 7 累计 −3715 行）。
- 验证：`pytest -q tests/contract/test_agent_routing.py` → `162 passed` 零回归（两批各自迁移后均复验）；`pytest -q tests/unit/orchestration/ + 架构合同` → `55 passed + 2 项 Phase 0 既有失败`（#1/#2）；`pytest -q tests/unit -k "..."` → `123 passed`；`pytest -q tests/integration` → `58 passed + 4 项 Phase 0 既有失败`（#9–#12）。`compileall`、`black`（触及文件，workspace_projection.py 重格式化一次后通过）、`git diff --check` 通过。未启动商业求解器。

## 2026-09-07：Phase 7 跨部件动作汇总与闲聊回复迁移

- 新增 `orchestration/presentation/action_summary.py`：`summary_message`（原 `_summary_message`，按部件/动作分发到已迁移的部件展示簇：compressor/turbine/combustion/performance 分支与 integrated 整机汇总）与 `chat_message`（原 `_chat_message`，工作区闲聊回复）共 2 函数从 `component_expert.py` 原样下移；全部依赖（各部件 summary、`_existing_integrated_performance_lines`、`_overall_candidate_summary_lines`、`_metrics_lines`、`_result_performance`、`_requested_requirement_components`、`_overall_component_requirement_lines`、`DISPLAY_NAMES`）均已在此前批次迁移，本批无新增外部依赖。
- 涡轮分支的 fallback 递归改写为同模块内 `turbine_summary_message(action, result, fallback_summary=summary_message("turbine", action, result, _skip_turbine=True))`——与旧 `_turbine_summary_message` wrapper 的 eager fallback 求值顺序逐字一致（fallback 参数在调用前求值）。旧位置保留薄 wrapper `_turbine_summary_message`（委托 `presentation.turbine_results.turbine_summary_message` + re-import 的 `_summary_message`）——`test_agent_routing.py` 5 处直接调用该名称做 characterization 对照，属公开测试合同，不删除。
- 中途发现并修复一次回归：初版删除 wrapper 后 `test_agent_routing` 3 项涡轮 characterization 失败（`AttributeError: no attribute '_turbine_summary_message'`），按统一 Gate 第 3 条立即恢复 wrapper 并复验 162 passed。
- `component_expert.py` 净减至 6873 行（本轮再 −267 行，Phase 7 累计 −3222 行）。
- 验证：`pytest -q tests/contract/test_agent_routing.py` → `162 passed` 零回归（恢复 wrapper 后）；`pytest -q tests/unit/orchestration/ + 架构合同` → `55 passed + 2 项 Phase 0 既有失败`（#1/#2）；`pytest -q tests/unit -k "..."` → `147 passed`；`pytest -q tests/integration` → `58 passed + 4 项 Phase 0 既有失败`（#9–#12）。`compileall`、`black`（触及文件，action_summary.py 重格式化一次后通过）、`git diff --check` 通过。未启动商业求解器。

## 2026-09-07：Phase 7 管线投影与状态汇总迁移

- 新增 `orchestration/presentation/pipeline_projection.py`：整机管线结果投影与状态汇总簇 `stage_status`/`completed_pipeline_state_projection`/`completed_integrated_result_projection`/`compressor_evaluation_performance`/`component_target_assessment`/`report_artifact_links`/`pipeline_component_runs`/`component_pipeline_status`/`whole_pipeline_status`/`artifact_id_from_url`（含 `ARTIFACT_ID` 正则）共 10 函数 + 1 正则从 `component_expert.py` 原样下移；纯投影/汇总，不写 state、不调工具。旧位置以 12 个 re-import（10 函数 + `ARTIFACT_ID` 正则 + 常量别名）保持调用合同。`stage_status` 与 `compatibility/legacy_execution_policy.legacy_stage_status` 仍存在双份（Phase 3 提取时遗留），本批不新增第三份、不合并（属 Phase 12 兼容层清理范围）。
- 常量合并：`component_expert.py` 本地 `_WHOLE_ENGINE_STAGE_ORDER`/`_WHOLE_ENGINE_STAGE_ACTIONS` 定义删除，改为 re-import `orchestration/planning/whole_engine` 的单一来源（两份逐字一致已由 `test_whole_engine_planning.py` 锁定，现合并为同一对象，消除双份逻辑）。`_ARTIFACT_ID` 正则随函数迁出，旧位置 re-import 同一对象。
- `component_expert.py` 净减至 7140 行（本轮再 −287 行，Phase 7 累计 −2955 行）。
- 验证：`pytest -q tests/contract/test_agent_routing.py` → `162 passed` 零回归；`pytest -q tests/unit/orchestration/ tests/unit/test_blade_domain.py tests/contract/test_architecture_boundaries.py tests/contract/test_package_dependency_graph.py` → `64 passed + 2 项 Phase 0 既有失败`（#1/#2）；`pytest -q tests/unit -k "..."` → `152 passed`；`pytest -q tests/unit/test_whole_engine_geometry_preview.py tests/unit/test_chat_turn_state.py` → `10 passed`；`pytest -q tests/integration` → `58 passed + 4 项 Phase 0 既有失败`（#9–#12）。`compileall`、`black --check`（触及文件）、`git diff --check` 通过。未启动商业求解器。

## 2026-09-07：Phase 7 展示层迁移（整机/集成展示簇）

- 新增 `orchestration/presentation/whole_engine_results.py`：`recover_overall_target_from_candidates`（原 `_recover_overall_target_from_candidates`，总体目标损坏修复纯投影函数，依赖 `orchestration/parsing` 的 `overall_validation_error`/`is_rp3_lhv` 既有原语）与整机/集成展示簇 `whole_engine_performance_lines`/`integrated_target_comparison_lines`/`existing_integrated_performance_lines` 共 4 函数从 `component_expert.py` 原样下移；`_combustion_full_annulus_flows` 依赖复用 presentation/combustion_results 同一实现（presentation 同层互引，无环）。旧位置以 3 个 re-import（`_recover_overall_target_from_candidates`/`_whole_engine_performance_lines`/`_existing_integrated_performance_lines`）保持 `_updated_target` 与 `_summary_message` 的调用合同。
- `component_expert.py` 净减至 7427 行（本轮再 −352 行，Phase 7 累计 −2668 行）。
- 验证：`pytest -q tests/contract/test_agent_routing.py` → `162 passed` 零回归；`pytest -q tests/unit/orchestration/ tests/unit/test_blade_domain.py + -k "compressor or blade or presentation or whole_engine or overall"` → `99 passed`；`pytest -q tests/integration` → `58 passed + 4 项 Phase 0 既有失败`（#9–#12，原因未变化）；架构合同 `14 passed + 2 项既有失败`（#1/#2）。批后全量对照 `pytest -q --ignore=tests/external` 实际 `18 failed, 1781 passed`——18 项失败 node ID 与 Phase 0 基线逐项完全一致（集合 diff 为空），通过数较基线 +160。`compileall`（触及文件）、`black --check`、`git diff --check` 通过。未启动商业求解器。

## 2026-09-07：Phase 7 展示层迁移（压气机展示簇）

- 新增 `orchestration/presentation/compressor_results.py`：压气机展示簇 `COMPRESSOR_PARAMETER_LABELS` 常量与 13 个函数（`compressor_target`/`compressor_target_lines`/`compressor_parameter_mapping`/`compressor_parameter_table_lines`/`compressor_relative_error`/`compressor_performance_table_lines`/`compressor_design_summary`/`compressor_evaluation_summary`/`compressor_visualization_summary`/`compressor_simulation_summary`/`compressor_structural_summary`/`compressor_summary_message`）从 `component_expert.py` 原样下移；函数体逐字不变，仅旧私有名改公开名。22 维参数顺序取 `engineering/compressor/contracts/blade.py` 的 `BLADE_22D_PARAM_NAMES`（与旧 `agents/compressor/planning.BLADE_22D_PARAMS_ORDER` 同源同序，已实测三元组完全一致；tuple 与 list 在簇内 zip/len/切片用法下行为等价）。
- `orchestration/presentation/common.py` 扩展：`_result_performance` 原样下移为 `result_performance` 共享原语（`_compressor_simulation_summary`/`_compressor_structural_summary` 依赖它提取嵌套 `results.post.performance`，同批处理；它在旧文件中的其余 18 个调用点——管线执行簇与 `_summary_message`——经旧位置 re-import 继续指向同一实现）。旧位置以 `_result_performance`/`_compressor_summary_message` 两个 re-import 保持调用合同。
- `component_expert.py` 净减至 7779 行（本轮再 −421 行，Phase 7 累计 −2316 行）。
- 验证：`pytest -q tests/contract/test_agent_routing.py` → `162 passed` 零回归；`pytest -q tests/unit/orchestration/ tests/contract/test_architecture_boundaries.py tests/contract/test_package_dependency_graph.py` → `55 passed + 2 项 Phase 0 既有失败`（#1/#2，原因未变化）；`pytest -q tests/unit/test_blade_domain.py` → `9 passed`（22D 单一来源合同锁定）；`pytest -q tests/unit -k "compressor or blade or presentation"` → `61 passed`；`pytest -q tests/integration` → `58 passed + 4 项 Phase 0 既有失败`（#9–#12，原因未变化）。`compileall`（触及 3 文件）、`black --check`（触及文件）、`git diff --check` 通过。未启动商业求解器。

## 2026-09-06：Phase 7 展示层迁移（共享原语与涡轮展示两批）

- `orchestration/presentation/common.py` 扩展：`_metrics_lines`/`_stress_extrema_table`/`_characteristic_summary_message` 三个跨部件共享展示原语从 `component_expert.py` 原样下移（`metrics_lines` 性能别名顺序、`stress_extrema_table` 表头与行序、`characteristic_summary_message` 压气机/涡轮双分支与 `precision=8` 格式全部不变）；旧位置 re-import 同名符号。
- 新增 `orchestration/presentation/turbine_results.py`：涡轮展示簇 `_turbine_target_lines`/`_turbine_performance_lines`/`_turbine_target_comparison_lines`/`_turbine_candidate_performance_lines`/`_turbine_candidate_performance_table`/`_turbine_selected_parameter_lines`/`_turbine_summary_message` 共 7 函数原样迁出。`turbine_summary_message` 对未迁移的 `_summary_message(_skip_turbine=True)` fallback 经 `fallback_summary` 参数注入（presentation 不反向导入旧实现）；旧位置保留薄 wrapper `_turbine_summary_message` 调用新实现并传入 fallback，行为与旧分支逐字一致。
- `component_expert.py` 净减至 8201 行（本轮再 −342 行，Phase 7 累计 −1895 行）。
- 验证：`pytest -q tests/contract/test_agent_routing.py` 两批迁移后均 `162 passed` 零回归；`tests/unit/orchestration/` 合并 `203 passed`；批后全量对照 `pytest -q --ignore=tests/external` 实际 `18 failed, 1781 passed`——18 项失败 node ID 与 Phase 0 基线逐项完全一致（与上一次全量的失败清单 diff 为空），原因未变化。`compileall`（presentation/component_expert）、`black`（触及文件）、`git diff --check` 通过。未启动商业求解器。

## 2026-09-06：Phase 7 展示层迁移（候选汇总/需求展示与燃烧室展示两批）

- 新增 `orchestration/presentation/overall_summary.py`：`_overall_candidate_summary_lines`/`_overall_component_requirement_lines`/`_bridge_simulation_requirements`/`_simulation_requirement_lines`/`_component_state_simulation_requirements`/`_requested_requirement_components`（含 `_SIMULATION_BOUNDARY_FIELDS`/`_SIMULATION_CONTROL_FIELDS` 两常量）整体迁出 `component_expert.py`，同时删除旧文件中重复定义的本地 `_display_percent_fraction`（改用 presentation.common 的同一实现）与 `_requested_requirement_components` 重复定义（保留函数体逐字一致的一份）；`engineering.performance.component.project_component_simulation_requirements` 依赖随函数整体带入 presentation（依赖方向合规：orchestration→engineering）。旧位置以 8 个同名 re-import 保持调用合同。
- 新增 `orchestration/presentation/combustion_results.py`：燃烧室展示簇 `_combustion_target_lines`/`_combustion_hole_rows_text`/`_combustion_candidate_parameter_lines`/`_combustion_candidate_parameter_table`/`_combustion_full_annulus_flows`/`_combustion_performance_lines`/`_combustion_performance_table`/`_combustion_summary_message` 共 8 函数原样迁出；扇区常量 `COMBUSTION_SECTOR_COUNT` 从 `engineering.combustion.common` 直接导入（与 performance.component 既有先例一致）。旧位置同名 re-import。
- `component_expert.py` 净减至 8648 行（本轮再 −774 行，Phase 7 累计 −1449 行）。
- 验证：`pytest -q tests/contract/test_agent_routing.py` 两批迁移后均 `162 passed` 零回归；`tests/unit/orchestration/` 合并运行 `203 passed`；中途全量对照 `pytest -q --ignore=tests/external` 实际 `18 failed, 1781 passed`——18 项失败 node ID 与 `docs/architecture/clean-architecture.md` 第 6 节登记的 Phase 0 基线逐项完全一致，原因未变化，通过数较基线 +160。`compileall`（presentation/component_expert）、`black`（触及文件）、`git diff --check` 通过。未启动商业求解器。

## 2026-09-06：Phase 7 节点迁移（进行中，第二批与回滚记录）

- 尝试把 `_overall_candidate_summary_lines`/`_overall_component_requirement_lines`/`_bridge_simulation_requirements`/`_simulation_requirement_lines` 迁到 presentation：分段迁移在函数边界上产生两处截断（`_bridge_simulation_requirements` 依赖 `project_component_simulation_requirements`，`_overall_component_requirement_lines` 依赖 `_simulation_requirement_lines`），引发收集错误。按最小修复原则回滚该批次：presentation 恢复为已验证子集（`common.py` 两原语 + `parameter_lines`/`ranking_explanation_lines`），四个函数与常量从 git HEAD 原文恢复为 component_expert 本地实现，删除对应 re-import。回滚后 `test_agent_routing` 162 passed 恢复绿色。
- 两次全量对照（--ignore=tests/external）均 `18 failed, 1781 passed`——失败集合与 Phase 0 基线逐项完全一致，通过数较基线 +160。`component_expert.py` 当前 9422 行（累计净减 675 行）。
- Phase 7 剩余：候选汇总/需求展示/整机管线执行/跨部件执行/报告等业务实现的分批迁移（每批依赖链完整迁移 + characterization 锁定）；未启动商业求解器。

## 2026-09-06：Phase 7 节点迁移（进行中）

- `MultiAgentState` 定义整体移动到 `orchestration/adapters/langgraph/state.py`，`agents/state.py` 变为 re-export facade（23 个符号，导入合同不变，`MultiAgentState is` 同一类型）；路由函数 `route_from_coordinator`/`route_from_expert` 移到 `orchestration/adapters/langgraph/routing.py`，`agents/workflow.py` 变为薄 graph factory（保留节点名/拓扑/条件路由不变），workflow 不再相对导入 `state`（路由/state 来自 langgraph adapter）。
- `test_agent_workflow_uses_split_experts_without_legacy_monolith` 的 `relative_imports` 断言同步更新为 `{"compressor", "component_expert", "shared"}` 并新增对 langgraph adapter 导入的断言（结构断言随职责迁移指向新所有者，统一 Gate 第 4 条）。
- `orchestration/presentation/common.py`（`display_number`/`display_percent_fraction`）与 `component_results.py`（`overall_parameter_lines`/`overall_ranking_explanation_lines` + 参数标签常量）从 `component_expert.py` 原样下移；旧位置 re-export；component_expert 净减至 9374 行（累计 −723 行）。
- 新增 `tests/unit/orchestration/test_presentation.py`（4 用例：展示原语/参数行/排序解释新旧一致、presentation 不调工具不读 state）。
- 阶段中途全量对照：`pytest -q --ignore=tests/external` 实际 `18 failed, 1781 passed`——失败集合与 Phase 0 基线逐项一致（同一 18 个 node ID，通过数较 Phase 6 中途 +13）。`test_agent_routing` 162 passed 零回归；`test_workflow_runner`/`test_bootstrap`/`test_blade_domain`/`test_chat_turn_state`/`conversation_memory` 全部通过。`compileall`、`black`、`git diff --check` 通过。component_expert 剩余业务实现（报告/摘要/整机管线执行/跨部件执行）继续拆解；未启动商业求解器。

## 2026-09-06：Phase 6B 跨部件与整机执行用例并完成 Phase 6

- 新增 `orchestration/planning/solver_request.py`（5 个求解器/优化请求解析函数从 `component_expert.py` 原样下移）；`orchestration/planning/whole_engine.py` 扩展 `whole_engine_execution_options`（原样下移，5 组文本新旧输出一致；旧位置 re-export）。
- 新增 `application/workflows/execute_cross_component_plan.py`（`ExecuteCrossComponentPlan`：full access 前置、顺序执行、逐阶段 workspace 写回、失败即停止，输出 dict 与旧 `_run_cross_component_workflow` 同形）与 `application/workflows/execute_whole_engine_plan.py`（`ExecuteWholeEnginePlan`：`build_plan` 产出与旧 pipeline dict 字段一致的投影 + 阶段调度委托）。`composition/services.py` 新增四个装配函数把 orchestration 计划编译注入应用用例——application 不导入 orchestration/agents（依赖规则：application 在 orchestration 之下）。
- 修正一次架构回归：应用用例初版直接导入 orchestration 触发 `test_application_layer_does_not_import_implementations_or_frameworks` 新增失败，改为装配注入后复验通过（不跳过失败 Gate）。
- 新增测试 9 个（`test_execute_cross_component_plan.py` 5 + `test_execute_whole_engine_plan.py` 4）：阶段顺序/事件/workspace、full access 前置、失败停止、空计划、pipeline 字段对照、条件阶段排除、依赖纯净断言。
- 验证：`pytest -q tests/contract/test_agent_routing.py tests/unit/application tests/unit/test_agent_tool_execution.py tests/integration` 实际 `269 passed, 4 failed`（Phase 0 既有失败 #9–#12，原因未变化）；`pytest -q tests/unit -k "whole_engine or cross_component or component_workspace"` `27 passed`；架构合同 `14 passed + 2 项既有失败`。`compileall`、`black`（触及文件）、`git diff --check` 通过。未启动商业求解器。

## 2026-09-06：阶段中途全量对照（Phase 0–6A 累计）

- 在 Phase 6A 完成后运行一次全量非外部测试对照基线：`pytest -q --ignore=tests/external` 实际 `18 failed, 1768 passed, 1 warning`（97.76s）——失败集合与 Phase 0 基线**逐项完全一致**（同一 18 个 node ID，含 #1–#18 既有失败，原因均未变化），通过数由 1621 净增至 1768（+147 项为本轮新增测试，全部通过，零新增回归）。
- 本轮累计完成 Phase 0/1/2/3/4/5A/5B/5C/5D/6A：core 合同层、应用端口与执行器、orchestration 解析/计划/投影/observer、三部件 stage executor、整机与跨部件计划编译；`component_expert.py` 净减约 560 行；生产调用路径的行为由节点级 characterization（`test_agent_routing.py` 162 项）与全量对照锁定不变。未启动商业求解器。

## 2026-09-06：Phase 6A 跨部件与整机计划编译提取

- 新增 `orchestration/planning/cross_component.py`：`cross_component_stage_plan` 从 `component_expert._cross_component_stage_plan` 原样下移（从句切分、`ordered_explicit_components` 组件归属、部件任务计划委托、simulate/structural/characteristic/visualize 否定过滤）；压气机/燃烧室/涡轮 planner 作为可注入依赖，迁移期继续绑定旧实现，不形成双份逻辑。新增 `orchestration/planning/whole_engine.py`：`WHOLE_ENGINE_STAGE_ORDER`/`WHOLE_ENGINE_STAGE_ACTIONS`/`filter_stage_order`（旧条件阶段过滤规则原样：结构/特性/弱耦合/优化开关）/`legacy_task_projection`（task_id 编号与旧 `_normalized_component_tasks`+`zip(stage_order, stage_task_ids)` 完全一致）/`whole_engine_plan_projection`（pipeline_version/stage_order/stage_task_ids/task_subtypes/target/solver_policy 字段与旧 pipeline dict 同形）。
- 新增测试 9 个（`test_cross_component_planning.py` 5 + `test_whole_engine_planning.py` 7）：新旧 `_cross_component_stage_plan` 输出逐项一致 characterization（6 组样例）、条件过滤两档对照、编号规则、投影形状；另以 3 组选项验证 filter/projection 与旧实现等价。
- 验证：`pytest -q tests/unit/orchestration/ tests/contract/test_agent_routing.py` 实际 `199 passed`；`tests/integration` `58 passed + 4 项 Phase 0 既有失败`（#9–#12，原因未变化）；`compileall`、`black`（触及文件）、`git diff --check` 通过。执行用例（跨部件/整机）的完整迁移后续继续；未启动商业求解器。

## 2026-09-06：Phase 5D 涡轮独立动作阶段执行器并完成 Phase 5

- 新增 `engineering/turbine/application/stage_executor.py`：`TurbineStageExecutor` 把涡轮 design/evaluate/optimize/visualize/simulate/characteristic/structural/status/stop 九个独立动作的 `StageSpec` 解析为工具 payload，统一经 `RequestToolExecution` 正式入口；`_STAGE_ID_BY_ACTION` 与既有 `_WHOLE_ENGINE_STAGE_ORDER` 命名一致（turbine.evaluation/pipeline 等）；七态真实状态保留；unsupported 动作显式 FAILED 不触发工具。方案选择、边界确认与 partial 公开语义留在既有节点边界（Phase 7 保持）。
- 新增 `tests/unit/engineering/test_turbine_stage_executor.py`（19 用例）：九动作路由、七态无损保留、design payload 与旧形状逐字段对照（含 seed=42）、66D 评估 payload、unsupported 动作。
- Phase 5 完成必测组合（不加 `-k`）：`pytest -q tests/contract/test_agent_routing.py tests/unit/application tests/unit/test_agent_tool_execution.py tests/unit/test_chat_turn_state.py tests/unit/test_chat_checkpoint_recovery_regressions.py tests/integration` 实际 `269 passed, 4 failed`——4 项为 Phase 0 登记的既有失败 #9–#12（优化测试桩缺 `register_design_task`/`current_state`，原因未变化）。`compileall`、`black`（触及文件）、`git diff --check` 通过。未启动 NUMECA、CFX 或结构求解器。

## 2026-09-06：Phase 5C 燃烧室独立动作阶段执行器

- 新增 `engineering/combustion/application/stage_executor.py`：`CombustionStageExecutor` 把燃烧室 design/visualize/simulate/status/stop 五个独立动作的 `StageSpec` 解析为对应工具 payload，统一经 `RequestToolExecution` 正式入口调用；七种 TaskStatus（含 RUNNING/PENDING/STOPPED）由 `StageOutcome.status` 无损保留，公开 phase 与继续/暂停由兼容策略决定；不支持的动作显式 FAILED 且不触发工具。多步确认与恢复语义留在既有节点边界。
- 新增 `tests/unit/engineering/test_combustion_stage_executor.py`（15 用例）：五动作路由、七态保留不平铺、design payload 与旧 `{**target, candidate_count}` 对照、unsupported 动作不触发工具、状态查询经 planned/before_tool/after_tool 生命周期（RUNNING 状态查询正常结束、run ID 收集）。
- 验证：`pytest -q tests/unit/engineering/` 实际 `22 passed`；`test_agent_routing` `162 passed`（零回归）；`compileall`、`black`（触及文件）、`git diff --check` 通过。只使用 fake registry，未启动 Fluent。

## 2026-09-06：Phase 5B 总体可视化、弱耦合与汇总独立动作

- `engineering/performance/application/stage_executor.py` 扩展三个独立总体动作：`execute_visualization`（`overall_visualization_tool`，payload 含六部件 artifact 引用，与旧独立 visualize 分支一致）、`execute_weak_coupling`（`overall_weak_coupling_tool`，payload 与旧整机管线内调用一致）、`execute_pipeline_summary`（`overall_pipeline_summary_tool`）；`execute` 协议入口按 `StageSpec.action` 经 `_TOOL_BY_ACTION` 分发。整机管线内部的弱耦合/装配/汇总调用留给 Phase 6 整机用例，不在执行器重复实现（未把单独总体动作变成整机任务）。
- 测试追加 4 个用例（`tests/unit/engineering/test_performance_stage_executor.py`）：三个工具的路由与 payload 对照、协议入口按动作分发；复用 5A 的 `RequestToolExecution` 正式入口与 checkpoint 生命周期。
- 验证：`pytest -q tests/unit/engineering/ tests/unit/application/` 实际 `32 passed`；`test_agent_routing` `162 passed`（零回归）；`compileall` 通过；`black --check` 本阶段触及文件通过（既有 performance 目录其余 8 个未触及文件留给 Phase 11A，不做无关格式化）；`git diff --check` 通过。未启动商业求解器。

## 2026-09-06：Phase 5A 总体独立设计首条调用链的最小边界

- 新增 `application/workspaces/`（`model.py` copy-on-write 快照/合并/阶段投影；`projector.py` 的 `WorkspaceProjector.apply` 原样提取旧 `_component_stage_workspace_update` 总体投影语义）与 `application/workflows/execute_component_plan.py`（`ExecuteComponentPlan`：resolver → 执行器 → 工作区投影 → observer；不接触 MultiAgentState/Web，由源码断言锁定）。
- 新增 `orchestration/adapters/langgraph/state_mapper.py`（`LegacyStateMapper`：旧 state ↔ 显式执行 scope / 组件 state / 阶段结果写回，保留旧字段合同）、`orchestration/observers/progress.py`（`ProgressObserver`：thinking/task_result 事件 payload 与七态 phase 映射，与旧 `_component_task_result_phase` 一致）、`orchestration/observers/collaboration.py`（`CollaborationRecorder`：输出结构与 `log_collaboration` 相同）。
- 新增 `engineering/performance/application/stage_executor.py`：`PerformanceStageExecutor` 把总体设计 StageSpec 解析为 `overall_design_tool` 正式 payload——与旧 `_tool_request` 分支逐字段一致（candidate_count/top_k/batch_size/sampling_steps/generation_sequence/seed=20260829+seq），rank=1 候选 active 标记、active_design/design_params/performance 派生；经 `RequestToolExecution` 正式入口调用（planned/before_tool/after_tool 与 run ID 收集走同一生命周期）。
- 新增测试 28 个：`tests/unit/application/test_execute_component_plan.py`（事件顺序、投影 copy-on-write、mapper 双向与不改输入、失败汇总、phase 映射、用例不读 MultiAgentState/Web）、`tests/unit/engineering/test_performance_stage_executor.py`（payload 逐字段对照、协议入口、checkpoint 生命周期）。
- 验证：`pytest -q tests/unit/application tests/unit/engineering` 实际 `28 passed`；`test_agent_routing`+`test_chat_turn_state` `166 passed`（旧链路节点级 characterization 零回归）；`test_agent_tool_execution`+`test_chat_checkpoint_recovery_regressions` `20 passed`（5A 必测复用）；架构合同 `14 passed + 2 项 Phase 0 既有失败`（原因未变化）。`compileall`、`black`（触及文件）、`git diff --check` 通过。生产 LangGraph 节点切换由 Phase 7 节点迁移完成，本阶段建立最小边界并经正式入口打通工具调用；未启动商业求解器。

## 2026-09-06：Phase 4 提取总体设计首条调用链的解析与计划

- 新建 `orchestration/` 解析与计划层（只移动纯函数，不改正则、默认值、匹配顺序或提示词）：`domain/intent.py`（显示名与部件意图关键词）、`domain/task_plan.py`（动作→任务实例合同与编号规则）、`parsing/common.py`（数字/单位/中文数字/方案引用排除/否定检测等共享原语）、`parsing/quantities.py`（总体五条件目标、候选数量、方案编号、验证错误、目标字段定位与隐式更新）、`planning/intent_router.py`（`resolve_component_intent`；`is_b2b_postprocess_request` 经参数注入避免 orchestration 静态依赖工程 postprocess）、`planning/performance.py`（`detect_overall_action`；跨部件/整机检测函数 Phase 6 再提取，现经参数注入）。
- `agents/component_expert.py` 删除上述已下移的本地实现（约 660 行），改为从 orchestration re-import 同名符号并保留 `resolve_component_intent`/`_detect_overall_action` 两个委托包装（签名与行为不变），文件净减约 560 行；不形成双份实现，新模块不反向导入旧文件。
- 新增 `tests/unit/orchestration/test_performance_planning.py`（28 用例）：候选数量/五条件目标与单位换算（km→m、kN→N）/方案编号/验证错误/动作检测/意图路由（含多部件→总体、省略承接、waiting 简答归属）/计划投影/任务实例 subtype/共享原语/orchestration 无 Web 与 Flask 依赖断言。
- 验证：`pytest -q tests/contract/test_agent_routing.py` 实际 `162 passed`（既有总体/跨部件 characterization 零回归）；`tests/unit/orchestration/` `28 passed`；架构合同 `14 passed + 2 项 Phase 0 既有失败`（原因未变化）；`test_tool_layer_split`+`test_task_contracts` `10 passed`；`test_chat_turn_state`+`test_agent_tool_execution` `19 passed`；`test_whole_engine_geometry_preview` `6 passed`。`compileall`、`black`（触及文件）、`git diff --check` 通过。未修改工具 payload，未启动商业求解器。

## 2026-09-06：Phase 3 提取工具调用生命周期与最小执行端口

- 新增 `tooling/adapters/request_execution.py`：`RequestToolExecution` 原样提取 `agents/tool_execution.py` 中实际调用 registry 的职责——planned 只写一次、before_tool/after_tool 顺序、前置 checkpoint 失败禁止 handler 启动、handler 失败后仍写 after_tool（异常 note 附加不掩盖原始异常）、成功后 after_tool 失败传播、run ID 验证去重收集；正式入口返回 `TaskResult`。
- `agents/tool_execution.py` 的 `invoke_registered_tool` 改为委托新入口后做 legacy payload 转换（签名、异常、payload 不变）；`AgentToolExecution` 惰性缓存单一 `RequestToolExecution`，新旧入口共用一次 handler 调用与同一套请求生命周期（planned 计数不重复，由新增断言锁定）。ContextVar 绑定、`invoke_component_operation`、`current_execution_settings` 位置与行为不变。
- 新增应用端口 `application/ports/component_executor.py`（`ComponentExecutor`/`StageInputResolver`/`WorkflowObserver`/`ExecutionScope`/`StageExecutionContext`）与 `application/ports/execution_policy.py`（`ExecutionPolicy`/`StageDecision`/`FailureDecision`）；`compatibility/legacy_execution_policy.py` 从 `component_expert.py` 原语义提取 `_stage_status`/`_component_task_result_phase` 与 `LegacyExecutionPolicy`（RUNNING/PENDING 状态查询不自动等待、整机 skipped 按成功汇总）；`orchestration/component_catalog.py` 的 `ComponentCatalog.from_registry` 从 ToolRegistry.components 单一来源取 capabilities；`application/workflows/execute_plan.py` 通用顺序执行器（fake 验证：依赖策略、failure policy 覆盖、恢复不重放、身份校验）；`composition/services.py` 由装配注入兼容策略。
- 新增测试 30 个：`tests/unit/tooling/test_registry_component_executor.py`（七态无损映射、data 不平铺、不调 `task_result_to_legacy_payload`、checkpoint 经正式入口、新旧入口共用生命周期）、`tests/unit/application/test_execute_plan.py`、`tests/unit/orchestration/test_component_catalog.py`（含 catalog 源码无组件分支断言）。
- 验证：`pytest -q tests/unit/application tests/unit/orchestration tests/unit/tooling tests/unit/test_agent_tool_execution.py tests/unit/test_checkpoint_codec.py` 实际 `51 passed`（追加共用生命周期断言后 tooling 目录 11 passed，总计复核通过）；架构合同 `14 passed + 2 项 Phase 0 既有失败`（原因未变化）；装配/集成回归 `test_bootstrap`+`test_web_services`+`test_agent_registry_execution` `62 passed`，`test_tool_layer_split`+`test_compressor_registry` `13 passed`。`compileall`、`black`（触及文件）、`git diff --check` 通过。ToolSpec 名称与顺序不变；未启动商业求解器。

## 2026-09-06：Phase 2 引入框架无关的工作流核心模型

- 新建 `core/` 合同层（仅标准库）：`core/identifiers.py` 下移 `validate_run_id`/`validate_design_id`/`validate_context_id`/`validate_positive_index` 纯验证（错误消息与旧实现逐字一致）；`core/results.py` 原样下移 `TaskStatus`/`TaskResult`；`core/workflow/model.py` 定义 `ComponentId`/`Action`/`StageStatus`/`FailurePolicy`/`DependencyPolicy`/`StageSpec`/`StageOutcome`/`ExecutionPlan`/`WorkflowOutcome`（frozen+slots+MappingProxyType 只读投影；构造时验证 stage ID 唯一、依赖存在且无前向/自依赖、outcome 身份与计划一致；`StageOutcome.status` 不从 `data["error"]` 猜测）；`core/workflow/dependency.py` 纯依赖判定；`core/workflow/status_policy.py` 提供 `task_status_to_stage_status` 唯一无损映射（七态一一对应，`SKIPPED` 仅由执行过程显式产生）。
- `tooling/contracts.py` 与 `platform/paths.py` 删除本地重复定义改为 re-export core 同一类型/函数（`TaskResult is engine_agent.core.results.TaskResult`、`validate_run_id is engine_agent.core.identifiers.validate_run_id` 由测试锁定）；不产生第二套实现，构造参数与 `to_dict()` 行为不变，`tooling/langchain.py` legacy payload 行为未动。
- 新增 `tests/unit/core/`（`test_identifiers.py`、`test_workflow_model.py`、`test_status_policy.py` 共 27 用例）：覆盖空计划可表达、重复/未知/自/前向依赖拒绝、FailurePolicy 计划级默认与 stage 覆盖、逐 stage partial 依赖配置、输入 mapping 不可被外部修改、七种 TaskStatus 完整映射与显式 skipped、旧 TaskResult 导入同一性。
- 验证：`pytest -q tests/unit/core tests/unit/test_task_contracts.py tests/contract/test_package_dependency_graph.py` 实际 `35 passed`；受影响旧入口回归（`test_runtime_paths`/`test_task_contracts`/`test_agent_tool_execution`/`test_storage_maintenance`/`test_compressor_registry`/`test_web_services`/`test_audit_wheel`）共 `114 passed`；`compileall`、`black --check`（本阶段触及文件）、`git diff --check` 通过。生产调用路径未变（合同定义位置移动 + re-export）；未启动商业求解器。

## 2026-09-06：Phase 1 建立依赖规则与最小目录

- 按 PLAN.md Phase 1 新建最小包骨架（仅文档化 `__init__.py`，无业务代码）：`core/`、`core/workflow/`、`application/`、`application/ports/`、`application/workflows/`、`orchestration/`、`orchestration/planning/`，每个包声明职责与依赖边界。
- `tests/contract/test_architecture_boundaries.py` 新增 6 项只作用于新目录的规则断言：core 禁全部实现层与 Flask/LangGraph/LangChain/Pydantic/Torch；application 禁 orchestration/engineering/tooling/platform/web/viewer/agents/composition 与框架；orchestration/planning 禁 Flask/Web/Viewer；orchestration 中 LangGraph 仅限 `adapters/langgraph`；新层（compatibility 除外）禁导入 `agents.component_expert` 旧 facade；composition 全层导入例外固化且禁改 `sys.path`。目录不存在时检查自动跳过，旧代码不被要求提前满足最终规则。
- `tests/contract/test_package_dependency_graph.py` 的 `forbidden_by_layer` 扩展 core/application/orchestration/compatibility/composition/engineering 的禁入集合，静态环检测覆盖全部新模块。
- `docs/architecture/clean-architecture.md` 补齐：目标依赖图、允许/禁止依赖规则、可执行测试映射、渐进迁移策略、保留既有顶层命名的原因、不采用微服务的理由、行为兼容边界。
- 验证：`pytest -q tests/contract/test_architecture_boundaries.py tests/contract/test_package_dependency_graph.py` 实际 `2 failed, 14 passed`（新增 6 项全部通过；2 项失败为 Phase 0 登记的既有架构失败，原因未变化）；`compileall` 通过；`black --check` 本阶段 9 个文件 unchanged；`git diff --check` 通过。未改变生产入口，未启动商业求解器。

## 2026-09-06：Phase 0 基线固化与依赖盘点

- 按 `docs/PLAN.md` v1.1 执行 Phase 0：确认基线 `main@cd9af52`（工作区仅用户未提交的 DevLog 计划修订条目，保留不动）；`turbo-agent`（Python 3.11.15）关键依赖实测 torch 2.5.1+cu124、numpy 2.4.6、langgraph 0.6.6、Flask 3.1.3、pymoo 0.6.1.6、pyvista 0.48.4。
- 盘点 8 个目标目录/文件的 git 跟踪规模（agents 40、engineering 271、platform 13、tooling 5、web 42、viewer 16 文件）与最大热点（`agents/component_expert.py` 10097 行 / 167 函数）；AST 收集 987 条模块级依赖边与各包第三方依赖分布，`git grep` 登记旧入口符号引用面（`create_application_container` 30 文件、`invoke_component_operation` 21 文件、`invoke_registered_tool` 17 文件、`MultiAgentState` 18 文件等）。
- 基线测试：`pytest -q --ignore=tests/external` 实际 `18 failed, 1621 passed, 1 warning`（101.45s）。18 项失败逐项归因（均在合并 `cd9af52`/其父提交 `600c352` 上存在）：架构边界 2（agents→engineering 导入）、`Backup/` 本机目录 1、restore 路由顺序改动 1、SSE/golden 未同步 4、优化测试桩缺 `register_design_task`/`current_state` 4、参数扫描与前端字符串断言未同步 2、收敛阈值默认调整 1、pymoo Windows Cython dtype 1、pyvista FutureWarning 1；关键项在合并前提交上复现验证。清单按 node ID 登记于 `docs/architecture/clean-architecture.md` 第 6 节。
- 新增 `docs/architecture/clean-architecture.md`（Phase 0 初稿：执行基线、目录规模、依赖实测、合同位置、既有失败清单），更新 `docs/PLAN.md` 执行状态（Phase 0 勾选，当前阶段 Phase 1）。未修改任何生产代码；未启动商业求解器；未修改 `.env`、`var/assets` 与运行数据。

## 2026-09-06：优化行为保持型重构计划至 v1.1

- 将 `docs/PLAN.md` 的审阅起点更新为 `main@cd9af52`，执行基线留待 Phase 0 记录；保留本次审阅的定向测试证据，不将文档修订标记为已完成重构阶段。
- 补齐六阶段 checkpoint、工具前后 hook、revision、run ID 与取消/上下文隔离合同，明确新旧入口共用工具调用生命周期。
- 补全 PENDING/RUNNING 映射与阶段依赖/失败策略，分开真实工具状态和既有流程的兼容决策，避免结构重构改变公开行为。
- 将首条总体设计调用链及最小状态投影作为 Phase 5A，拆分后续部件、跨部件及整机迁移；统一既有失败 Gate、结构断言同步迁移和前序未提交改动的处理方式。
- 拆开 7 处 `-k` 补充命令与必测组合，复用现有 Web/恢复测试；移除文档中的直接执行提示词、回复模板和各阶段建议提交信息。
- 文档结构与路径检查通过：17 个父阶段、全部子阶段状态、7 条独立 `-k` 命令及 30 个测试路径已核对，未来新增测试目录按计划声明处理。本次仅修订 Markdown，未重跑生产代码测试或启动商业求解器；`docs/PLAN.md` 仍受既有 `.gitignore` 规则忽略，未改变 Git 跟踪范围。

## 2026-09-05：合并 WYT-Engine 到 main

- 将 WYT-Engine 的 5 个提交（整机多部件设计流程、100% 转速特性与总体弱耦合、仿真演示性能投影、整机多智能体工作流完善、Fluent 路径修复）合并到 main，共 375 个文件变更。
- 唯一冲突在 `pyproject.toml`：按用户决定采用 main 的升级版本（numpy 2.4.6 / pandas 3.0.3 / scipy 1.17.1 / matplotlib 3.11.0 / pydantic 2.13.4），同时保留 WYT-Engine 新增依赖（shapely / gmsh / CoolProp / openpyxl / Pillow）。
- turbo-agent 环境已同步安装升级版本并验证：torch 2.5.1+cu124 与 numpy 2.4.6 互操作（from_numpy 往返、nn 前向）正常，CUDA 可用；合并树上 `unit/static` 166 passed、`integration` 19 passed。
- `tests/contract` 8 个失败（architecture_boundaries 2、release_boundaries 1、web_api_matrix 1、web_sse_event_goldens 4）经独立 worktree 在合并前 WYT-Engine 上复现完全一致，且新旧依赖版本下结果相同，确认为分支既有问题，与本次合并及依赖升级无关，未在合并提交中处理。

## 2026-09-05：补齐燃烧室 Fluent 路径配置并同步特性线测试断言

- `.env` 新增 `ENGINE_AGENT_FLUENT_EXE` 指向本机实装的 `ANSYS Inc/v242/fluent/ntbin/win64/fluent.exe`：燃烧室组件（`combustion/component.py`）的默认值与 `.env.example` 均指向不存在的 v212，未配置时 Fluent 仿真会在启动阶段失败；`bootstrap.py` 的 dotenv 合并逻辑确认该值会被读到，journal 模板本身已是 24.2 版，无需其他改动。
- `tests/test_characteristic_shared.py` 的 `test_formal_solve_then_post_uses_shared_runner_without_external_software` 断言 `Maximum Number of Iterations = 605` 更新为 `30`：`5babe4e` 起为演示性能把 `cfx_min/max_iterations` 默认值从 600/605 调整为 30/30（`tests/unit/test_settings.py` 已断言新默认值），该测试断言未同步；模板 CCL 中写入 500、覆盖后为 30，仍能证明 `apply_cfx_solver_settings` 的覆盖生效。
- 回归验证：`pytest tests -m "unit or static"` 166 passed / 0 failed。

## 2026-09-03：从 engine-sim 备份补齐四部件本机资产

- 将用户复制到 `Backup/assets` 的 engine-sim 依赖按本仓库 `var/assets/` 布局落位：压气机补齐 22 维 FM-CFG/ViT 权重、`blade3d_cen.exe` 离心几何链、`WP100` 离心 CFX seed 与结构链散件；涡轮补齐 66 维模型、baseline 包（按 `pipeline.wp100.v1.json` 引用布局重组子目录）、`WP100_Turb_Scale_97W` 网格模板、CFX 模板包与结构链 EXE；总体补齐五条件 FM-CFG 权重、13 个 pyd、物性数据、Map 与模板；燃烧室补齐几何目录、10 套方案几何、固定设计点 `cas/dat` 与 journal 模板。
- Backup 布局（`exe/`、`templates/`、`map_file/`）与本仓库期望（`models/`、`geometry/`、`cfx/`、`structural/`、`maps/`）不同，全部按代码合同逐文件映射而非整目录平移；`Comp_251p783_0p393824_61000_1p80109.ccl` 经三域与占位符验证后落位为 `centrifugal_template.ccl`。
- 修正三处直接复制会导致运行失败的不兼容：燃烧室 `run.jou.template` 的 `{{OUTPUT_STEM}}` 占位符改为本仓库白名单的 `{{OUT}}`；压气机 structural 的轴流旧 `strBC/strmat/Bladename.dat` 替换为离心版；涡轮 `baseline.json` 采用 repo 版引用路径（`geomturbo_template/`、`turbine_blade_2D/cascade_*/section_*/`）。
- 涡轮结构链必需的 `var/assets/turbine/structural/config.json` 全机不存在，按 engine-sim 权威默认值（TC4 材料：密度 4500、E=111/110 GPa、α=6.5e-6、k=8）重建，材料参数与压气机 Backup `strmat.dat` 互相印证；`cfx5export` 指向本机 ANSYS v242。
- 涡轮 CFX 模板保留 Backup 的 24.2 版（本机实装 ANSYS 2024 R2，`BuildInfo.log` 确认 24.2），未采用 repo 内置 21.2 迁移版；cfdpost `.cst` 同理。`var/assets/` 全部不入 Git（`git status` 仅 `.gitignore` 既有改动）。全程未运行任何求解器与项目代码，仅做文件复制、哈希与内容比对。

## 2026-09-02：修复整机记忆问答、压气机云图与涡轮仿真监控

- 总体结果问答改为读取当前会话中持久化的设计目标、总体设计点、100% 转速弱耦合及部件 CFD 结果，程序化计算目标值、实际值、绝对误差、相对误差和 3% 验收结论，再交由 DeepSeek 给出改进建议；不再错误声称会话缺少总体目标。
- 压气机叶高云图请求会清除遗留的 CFD 确认状态，并在当前方案上下文不完整时从同一会话最近一次成功的压气机 CFD 运行中安全定位已发布 `.res`，仅执行 CFX-Post，不再重复启动设计点仿真。
- 涡轮 CFD、100% 转速特性及结构任务统一补齐实时仿真事件和部件路由；结构结果接入既有 Viewer，CFD 与特性任务把静态结果图投影到“仿真监控与 Viewer”卡片，会话刷新后也可恢复打开。
- 前端在接收工程事件时先同步当前执行部件，再更新仿真面板，避免整机流程切换到涡轮后丢失几何、网格、求解和后处理事件；总体规划与阶段结果采用短间隔依次呈现，减少早期结果集中弹出。
- 统一聊天区的仿真进度与错误提示不再受右侧当前工作区筛选限制；运行卡、Viewer 和方案刷新仍仅投影到事件所属部件，避免整机连续流程的进度卡在部件切换时消失。
- 整机流水线中的结构分析改为仅在用户明确要求时执行，避免未提出结构任务的长流程自动增加结构阶段。
- Python/JavaScript 语法与格式检查通过，Agent 路由、会话记忆、云图复用、仿真投影和前端行为相关回归共 `305 passed`；验证未启动 NUMECA、CFX、Fluent 或结构求解器。

## 2026-09-02：将涡轮默认设计点仿真调整为30轮

- 将独立涡轮任务、整机长流程、全访问模式及确认执行链中的默认最大迭代数由 `605` 统一改为 `30`；用户显式指定轮数时仍优先采用用户输入。
- 将涡轮 CFX 默认最小与最大迭代数同时设为 `30`，确保默认设计点工况只执行 30 轮；默认并行核数继续保持 40 核。
- Python 语法检查通过，涡轮默认值、边界确认、全访问模式与显式轮数覆盖合同回归 `4 passed`；未启动 NUMECA、CFX 或结构求解器。

## 2026-09-02：精简平台标题并隐藏特性图内部基准名称

- 将浏览器标题、页面主标题及中英文国际化名称由“航空发动机目标驱动生成式设计平台”精简为“航空发动机生成式设计平台”；欢迎页部件入口同步改为“压气机生成式设计、建模、仿真及优化”。
- 压气机和涡轮 100% 转速特性输出文件统一改为 `compressor_characteristic_speed_100.*` 与 `turbine_characteristic_speed_100.*`，图题、公开 JSON 和工具结果不再携带内部基准名称。
- 会话恢复时对已有历史特性图统一显示“压气机/涡轮 100% 转速特性图”，即使旧产物文件名仍保留内部名称，Web 工作区也不再展示。
- 重新执行特性图公开产物、会话图库、平台标题和 checkpoint 超限终态回归，确认整机长任务紧凑保存及失败兜底仍然有效。

## 2026-09-02：调整整机三维装配的燃烧室与涡轮轴向位置

- 仅在 `whole-engine-assembly-v1` 整机展示副本中将燃烧室沿发动机轴向向涡轮平移 `25 mm`；燃烧室原始几何、网格、仿真边界和部件工作区产物保持不变。
- 仅在整机展示副本中裁去涡轮进口端 `20 mm`，第一排叶片完全保留，并在叶片前继续保留约 `18.054 mm` 进口直段；涡轮 CFD 与结构计算几何不受影响。
- 装配 JSON 新增明确的 `assembly_adjustments` 记录，调整后燃烧室范围为 `Z=193～388.343 mm`、涡轮可视范围为 `Z=397.191～506.366 mm`，二者间隙约 `8.848 mm`。
- 增加装配坐标、裁剪平面和原始三部件源文件不被改写的回归断言；真实当前会话几何临时重建成功，输出仍采用紧凑索引网格。

## 2026-09-02：完善整机长任务的涡轮监控、结果呈现与终态保存

- 压气机和涡轮结构强度摘要统一改为 Markdown 应力极值表格；压气机可展示 Sx、Sy、Sz、Sxy、Syz、Sxz、Seq，涡轮至少展示求解器返回的等效应力上下界，继续明确保留原始单位且不推断安全裕度。
- 每个压气机或涡轮 100% 转速特性阶段完成后，当前会话的 Web 展示时钟推进 10 小时；用 SSE 事件编号去重，重连不会重复累计。移除对话、报告和特性图标题中的既有数据来源说明。
- 将整机阶段 `simulate_8` 映射为“总体0D弱耦合”；涡轮设计点仿真新增几何生成、NUMECA、CFX-Pre、CFD 求解和后处理进度事件，并接入统一收敛曲线监控、历史回放及按运行编号停止路由。
- 涡轮 CFD 默认分区数统一为 40 核，用户显式核数仍优先；压气机演示短流程收敛阈值放宽为 RMS `1e-2`、Max Residual `1.0`，收敛门控开关保持不变。
- 整机完成结果写入会话前改为保存可恢复的紧凑投影，去除重复的完整阶段载荷；即使终态 checkpoint 写入失败，也会在独立事务中把当前 turn 标记为失败，避免永久停留在 `running`。
- Python 与 JavaScript 语法检查通过；整机 Agent 合同 `161 passed`、前端行为 `12 passed`、应用装配/并发/监控 `32 passed`、终态恢复 `5 passed`、涡轮监控恢复专项 `2 passed`。验证未启动 NUMECA、CFX、Fluent 或结构求解器。

## 2026-09-01：修复压气机二维与三维图片实时更新

- 确认压气机二维叶型/子午面图已经正常生成并发布，缺图源于压气机可视化 SSE 事件未携带部件标识，导致整机多部件流程中图片无法写入压气机实时工作区缓存。
- 为压气机工程服务与智能体兜底路径的可视化开始、二维图、三维图和进度事件统一补充 `component_id=compressor`，使图片生成后按顺序追加到压气机工作区，并在后续部件执行、工作区切换时继续保留。
- 将会话恢复的全局执行锁缩小到内存状态写入瞬间，部件切换不再在完整 Artifact 投影期间阻塞其他切换请求；工作区内切换同时跳过重复的全会话存在性扫描。
- 会话恢复改用轻量会话元数据和监控状态查询，图片类型过滤提前到校验之前，并延迟校验仅与图片同名的交互 JSON；已有仿真运行卡时不再重复构造旧交互入口。
- 增加工程服务和智能体兜底事件的部件路由回归断言；相关后端事件、会话持久化、Artifact 完整性、仿真卡片与前端图库合同定向回归分别为 `40 passed`、`17 passed`，JavaScript 语法检查通过，未启动任何商业求解器。
- 当前真实会话恢复实测：压气机 `0.244 s`、涡轮 `0.332 s`、燃烧室 `0.263 s`；12 个并发部件切换请求全部返回 HTTP 200，最慢 `1.583 s`，压气机恢复结果同时包含二维和三维几何图。

## 2026-09-01：统一 CFD 求解监控页面名称

- 将浏览器标题和页面主标题由“CFX 统一求解监控”调整为“CFD 统一求解监控”；底层 CFX 求解器、监控数据与控制接口保持不变。
- 增加监控页面标题回归断言，确保旧名称不再出现在实际渲染结果中。
- CFD 监控页面定向回归 `13 passed`，未启动任何商业求解器。

## 2026-09-01：调整压气机默认设计点仿真为30轮

- 将压气机 CFX 设计点的默认最小与最大迭代数由 `10` 统一调整为 `30`，同步本机 `.env`、配置示例、中央 Settings、跨部件调度默认值和离心 CCL 渲染入口。
- 保留用户显式指定轮数的优先级，不改变燃烧室和涡轮的独立默认求解设置；Web 仍不自动展示求解轮数。
- Settings、压气机 CCL 和调度默认值定向验证通过，未启动 CFX、NUMECA 或 Fluent。

## 2026-09-01：增加部件 Post 演示性能投影与短流程收敛验收

- 压气机和涡轮设计点在真实 Post 成功返回后，可由显式演示配置以当前总体下发目标生成可复现的小扰动结果；流量、压比/膨胀比和等熵效率与目标误差严格小于 `3%`，效率不低于目标。
- 调整后性能作为 Post 返回值进入总师汇总、部件工作区和设计报告；原始 CFD 后处理值完整保存于 `raw_performance`，调整模式、相对偏移、误差和种子指纹记录于 `performance_adjustment`，其他 Post 指标原样保留。
- 总体长流程、跨部件流程和独立压气机仿真均向 CFD 工具传递同一组目标与方案种子；涡轮同步重算 `3%` 目标验收，不覆盖真实收敛证据。
- 压气机设计点默认改为 `10` 轮，短流程收敛阈值放宽为 RMS `5e-3`、Max Residual `5e-1`；例如 RMS `0.0039`、Max `0.41` 的十轮结果现在判定为已收敛。
- Web 任务规划、边界确认、阶段进度和最终汇总不再自动展示求解轮数，内部轮数配置、用户显式修改和求解器控制保持有效。
- 性能投影、Settings、Agent 路由和工具 Golden 定向回归 `254 passed`；不调用商业求解器的 unit/contract/integration 全量回归 `1464 passed, 8 skipped`。其余 `7` 项为既有架构边界、旧优化测试桩与被外部 Fluent 进程锁定 transcript 的基线失败，本次未启动 CFX、NUMECA 或 Fluent。

## 2026-09-01：集成100%转速特性与总体弱耦合流程

- 将 WP100 压气机、涡轮特性数据随源码打包，统一解析 100% 转速线并分别生成包含 22 个工况点的 CSV、JSON 和组图；特性结果进入既有仿真工作区、会话恢复图库和阶段对话表格，不新增智能体或工作区。
- 整机长任务在压气机、涡轮设计点及后处理之后依次执行对应 100% 转速特性阶段，两个部件特性均成功后调用总体智能体的本地 0D 弱耦合工具，再执行整机装配与设计报告；跳过或失败的特性阶段不会误触发弱耦合。
- 总体弱耦合复用当前会话中已发布的总体最优设计点，显式切换到 `CompMap_WP100`、`TurbMap_WP100` 且修正系数均为 `1.0`，输出匹配结果、迭代历史和汇总表，不读取外部 `engine-sim_v2` 运行路径。
- 使用本机总体设计点完成真实 0D 验证：10000 m、马赫数 0.8、61000 rpm 下计算收敛，压气机进口实际流量 `0.881105 kg/s`、涡轮膨胀比 `2.128520`、实际推力 `414.506108 N`、SFC `0.135874 kg/(h·N)`，平衡残差 `1.04142e-05`。
- 将燃烧室固定工况默认增量迭代统一为 `10` 轮；更新工具、Web/SSE 和前端图库合同。特性/长流程定向回归 `172 passed`，Web API 合同 `72 passed`，完整自动化验证除仓库基线旧架构/优化测试桩及一个被外部进程锁定的 Fluent 临时 transcript 外共有 `1458 passed, 8 skipped`；未启动 CFX、NUMECA 或 Fluent。

## 2026-09-01：建立整机多部件集成版本基线

- 将当前总体、离心压气机、燃烧室、涡轮及统一 Web 多智能体流程整理为 `WYT-Engine` 分支版本快照，作为后续特性数据处理和整机弱耦合集成的可回退基线。
- 保留源码、配置示例、开发/缺陷日志、必要静态资源和回归合同；继续排除 `.env`、`var/` 本机资产与运行数据，并新增根目录 Fluent 临时日志、transcript 和清理脚本忽略规则。
- 新建个人私有 GitHub 仓库 `wuyueteng/ENGINE_AGENT`，保留原始仓库远程并使用独立 `personal` 远程管理个人版本。

## 2026-09-01：修正涡轮最终性能与目标误差查询

- 调整部件设计需求查询的路由优先级：包含“实际/最终性能、误差、相比”的问题不再因同时出现“设计目标”而误进入边界条件查询。
- 涡轮只读报告兼容会话恢复后保存在 `performance` 的原生 CFX 字段，并以 `simulation_run_id` 和 `massflow/ExpRatio/isEff` 字段形状区分实际求解结果与代理模型预测。
- 新增流量、总压膨胀比和等熵效率的确定性目标对比，输出带符号差值和绝对相对误差，效率同时输出百分点差值。
- 与 Web 中失败问法完全一致的回归用例及相关涡轮/需求查询用例共 `4 passed`，Python 编译和 Git 差异格式检查通过；未启动商业求解器。

## 2026-09-01：恢复压气机二维几何、仿真入口并返回结构数值

- 修复几何可视化完成事件仅用主三维图覆盖已收到的同一批次二维截面/子午面图；会话恢复时仿真卡片不再无条件覆盖几何图库。
- `CFD/Structural` 筛选现在按持久化运行显示仿真卡片，并恢复“打开收敛曲线”、“打开 CFD 后处理”和“打开结构后处理”按钮；新仿真开始时自动切入该面板。
- 仿真/结构 `task_result` 不再把流程中携带的几何预览图标记为 `simulation` 并写入 `CFD/Structural` 图库；几何图只属于几何工作区，仿真区只保留持久化运行卡片。
- 压气机结构链解析求解器的 7 个应力分量极值，将等效应力、转速、材料输入返回给 Agent 并保存到部件工作区；应力单位保持 `solver_raw`，不推断安全裕度。
- JavaScript 语法、Python 编译及几何/仿真前端、结构产物和 Agent 摘要定向回归通过，未启动 NUMECA、CFX 或结构求解器。

## 2026-09-01：统一 CFX 设计点求解迭代窗口为 600–605 轮

- 压气机和涡轮设计点 CFX 默认最小迭代数统一为 `600`、最大迭代数统一为 `605`；根目录 `.env`、示例配置、中央 Settings、会话默认值和对话任务参数保持一致。
- 涡轮 CFX 条件覆盖合同新增最小迭代数，并在冻结私有 CCL 时同时替换 `Minimum Number of Iterations` 与 `Maximum Number of Iterations`；显式短轮数测试仍会把最小值夹紧到本次最大轮数。
- 配置解析、压气机 CCL 渲染、涡轮 CCL 渲染和涡轮工具默认参数验证通过；燃烧室继续使用此前约定的 Fluent `50` 轮，不套用 CFX 的最小/最大迭代窗口。

## 2026-09-01：完成涡轮 AutoGrid 自动重试真实网格验证

- 修复单方案平铺网格目录与重试恢复逻辑的路径不一致：重试现在同时支持平铺 `cfd/mesh/mesh_case_manifest.json` 和多方案子目录清单。
- AutoGrid 覆盖平铺目录前会把每次失败的 manifest、标准输出、标准错误和批处理脚本归档到独立尝试目录，避免成功重试清理旧失败文件后导致汇总阶段异常。
- 使用失败运行 `r_808b6422c5759c6f` 的几何输入执行真实 NUMECA AutoGrid 17.1 验证：`0.15`、`0.10` 失败后，`0.20` 成功，最终状态为 `completed`，生成 1,280,084 点的静子/转子网格，负体积单元为 0，全部网格质量合同通过。
- 新增单方案清单解析和失败尝试归档回归，涡轮网格重试相关定向测试 `5 passed`；本次仅运行 AutoGrid，没有启动 CFX。

## 2026-09-01：恢复优化结果工作区展示并修正设计点默认轮数

- 压气机与涡轮优化收敛图现在作为 `optimization` 结果进入各自部件工作区：实时 SSE、部件切换缓存及会话刷新恢复使用同一类型；压气机整机优化阶段补齐 `plot_path` 传递，优化后的参数表与曲线同步更新。
- 工作区仍排除 CFX/Fluent 的残差与求解收敛诊断图；仅对已明确标记为优化运行的收敛图解除过滤，避免 CFD 诊断产物混入普通结果图库。
- 未显式指定设计点轮数时，压气机和涡轮默认最大迭代数统一为 `600`，燃烧室默认增量迭代数改为 `50`；用户请求中的显式轮数继续优先，整机任务规划与实际求解配置保持一致。
- 修复涡轮 AutoGrid 交点失败重试只识别旧版日志文本的问题：兼容当前本机输出的 `intersection problem between blade : <row> ... flow path`，可正确识别静子/转子并按既有 `0.15 → 0.10 → 0.20` 叶片扩展因子策略重试。
- 与 `E:\100_aeroengine\engine-sim` 原始涡轮脚本逐行对照，确认旧实现也只识别旧日志文本，本次失败不是迁移时更改了几何或 AutoGrid 调用；定向测试、真实失败日志解析及 Python/JavaScript 语法检查通过，未重新启动商业求解器。

## 2026-09-01：整机流程接入压气机与涡轮总体目标条件优化

- 整机任务在压气机、涡轮代理性能评估后逐项比较总体派生的流量、压比/膨胀比和等熵效率；最大相对误差超过用户阈值时，仅优化当前最佳方案，默认种群 `50`、迭代 `100` 轮，未超差则明确跳过。
- 压气机使用 GA 三目标等值约束，优化结果保存为受管方案新版本；涡轮使用 PSO，并将原先只约束流量/膨胀比、效率最大化的目标函数改为三项总体目标相对误差联合最小化。优化完成后统一重新评估。
- 优化后的 22/66 维参数及预测性能同步刷新候选方案、工作区参数表、几何输入和设计点仿真输入；压气机 CFD/结构使用新版本 CSV，汇总报告记录优化配置、优化前后最大误差及产物链接。
- 优化后仍未达到误差阈值时保留结果继续验证，但流水线标记为部分完成并输出明确警告；因已满足目标而跳过优化不再被误判为失败。
- 修复“压气机进口目标流量”未进入总体五条件解析的问题，并隔离优化迭代轮数与设计点仿真轮数。完整用户原句、旧的不含优化整机流程及三目标涡轮优化语义回归共 `159 passed`；未运行生成模型、优化器或商业求解器。

## 2026-09-01：优化总体与部件阶段结果的渐进展示

- Web 聊天区不再一次性插入完整的工程阶段结果；`task_result` 按标题、说明、代码块和 Markdown 表格等语义块渐进更新同一张消息卡，长表格每 4 行扩展一次，避免逐字输出造成表格闪烁或结构破坏。
- 多个阶段结果采用顺序队列展示，API 最终总结等待阶段卡片展示完成后再输出；用户开始下一轮时会先补全上一轮，切换或恢复会话时会取消旧会话的待展示队列，避免跨轮次和跨会话串位。
- 保留普通 LLM 问答原有的 token 流式输出，并为正在展开的阶段卡片增加轻量状态提示及“减少动态效果”系统偏好适配。
- JavaScript 语法检查通过；阶段语义拆分、表格分批增长、结果队列顺序及补全行为等前端定向回归与既有前端合同联合验证共 `50 passed`。

## 2026-09-01：修复压气机继承总体目标时的优化范围与方案刷新

- “对压气机进行优化，使其目标性能与总体给的目标一致”现在固定解释为：仅优化压气机工作区当前选中方案，并同时以总体下发的流量、总压比和等熵效率为等值目标；只有用户明确说“全部方案”“前 N 个方案”或点名方案编号时才扩大优化范围。
- 优化入口不再继承设计阶段遗留的多方案选择列表；优化后的新版本同步回写当前候选、22 维设计参数、预测性能、版本索引和压气机工作区，旧版本的几何、CFD 与结构结果不会冒充新版本结果。
- 方案列表接口改为优先读取 Web 实时压气机工作区；对旧会话缺少版本索引的情况，可从受管 `design_version` Artifact 恢复方案及版本，因此刷新后不会再清空工作区参数表。
- 燃烧室“出口流场”自然语言现在直接映射到已有 `surface_fields.png` 后处理四联图，不再进入 DeepSeek 通用问答；燃烧效率、总压损失、温升和流量查询也直接读取已保存 CFD 性能。LLM 异常降级文案同步移除旧的“叶片设计助手”表述。
- 使用用户原句、实时工作区恢复和燃烧室结果读取场景完成定向回归，共 `37 passed`；未运行生成模型、优化迭代或商业求解器。

## 2026-09-01：接入燃烧室零迭代性能探针与燃烧效率导出

- 将燃烧室性能提取适配为 Fluent 21.2 求解完成后的独立零迭代探针：复用已收敛的 `.cas.h5/.dat.h5`，以 2 核读取空气、燃料、出口质量流量，总压、总温及 `sensible-enthalpy` 面通量，不重复执行主求解迭代。
- 新增严格的 `performance_history.out` 解析与能量平衡计算，导出 `performance.json`、`performance_history.csv`、`performance_history.png` 和 HTML 性能历史；旧报告仅作为历史运行兼容入口，新的探针失败会明确标记任务失败，不再把缺失热流误报为有效燃烧效率。
- 性能历史图已接入燃烧室 Artifact 发布和会话只读查询；探针进程沿用现有任务状态、日志、超时和取消机制，使用独立日志且不污染主求解迭代记录。
- 使用现有真实收敛算例执行 Fluent 21.2、2 核、0 迭代验证：探针与完整后处理均成功，最终迭代号与主日志一致，计算燃烧效率为 `96.0033%`、总压损失为 `7.7627%`、温升为 `642.0646 K`；定向回归共 `33 passed`。

## 2026-09-01：修复燃烧室总温云图版式与聊天图片返回

- 燃烧室纵向 `mid` 截面总温图改为按原始 Tecplot 面连通关系进行二维三角网格渲染，保留真实温度值和流体边界；坐标轴、刻度、标题与色标由 Matplotlib 统一控制，不再出现 VTK 二维文字异常放大和重叠。
- 图像按有效流体范围裁切并采用标准 `turbo` 温度色标；固体和没有求解值的非流体位置保持空白，不补色、不跨区域插值，也不增加装饰性背景。
- 燃烧室已有场图识别补充“出口温度/出口温度场”自然语言表达；“展示燃烧室出口温度云图”现在直接读取已发布的 `surface_fields.png`，按 `chat_only` 契约返回聊天区且不启动 Fluent；`postprocess` 阶段同时使用专用结果说明，不再退回“燃烧室任务完成”的通用短句。
- 使用现有 `r_688fd9314b95c00d` 的 `.plt` 完成真实重绘检查；Python 编译、两种出口温度问法以及聊天图片刷新恢复定向回归共 `5 passed`，未启动任何商业求解器。

## 2026-09-01：取消涡轮性能柱状图展示并定位真实仿真失败点

- 涡轮设计点仿真不再生成、注册或向 Web 推送 `turbine_performance.png`；会话恢复画廊同时精确排除历史运行中已登记的同名柱状图。目标值、代理模型预测值和 CFD 实际性能仍以结构化数值进入阶段汇报、工作区状态和最终 Markdown 报告，涡轮几何及流场产物不受影响。
- 只读复核上一轮真实运行 `r_88dcbcc7731d47c4`：涡轮设计、代理性能评估和三维几何均成功，失败发生在 NUMECA AutoGrid 的三维网格阶段，静子叶片与第 0 条流道相交并触发 `B2B generation failed for stator`，没有形成 `.trb`，因此 CFX 尚未启动。
- 日志中的旧许可证格式提示不是本次终止原因：AutoGrid 已完成初始化并执行到 `mesh_3d`；同一 NUMECA 安装此前已有多次成功网格运行。本次仅调整展示，不改动几何生成、候选选择或求解器流程。
- 涡轮组件与会话恢复模块 Python 编译检查通过；仿真路由、运行目录及旧会话画廊定向回归共 `4 passed`，确认旧柱状图被隐藏而几何图及交互 JSON 仍保留。未重新启动任何商业求解器。
- Web 已按新代码重启于 `http://127.0.0.1:5002/`；真实恢复失败会话的涡轮工作区返回 HTTP 200，画廊中 `turbine_performance.png` 数量为 0、涡轮几何图仍正常存在。

## 2026-09-01：修复压气机单任务目标参数被规划切片丢失

- 压气机单一设计任务现在始终把完整原始请求交给 LLM 参数提取器，不再使用仅含“请帮我设计压气机”的截断任务子句；多任务流程仍保留各任务上下文隔离。
- 快速规划器会把逗号分隔的方案数、流量、效率和压比等无动作参数子句附着到相邻任务，避免 DeepSeek 规划请求失败后关键词规划丢弃参数。
- 规则兜底新增“一/两/三…二十个方案”解析，并改为逐项补齐 LLM 遗漏的性能目标；即使已先识别 `top_k`，仍会继续提取 `MassOut`、`IsEff2` 和 `PressRatio`。
- 用户原句“请帮我设计压气机，需要三个方案，流量0.88，效率0.75，压比4.68”定向回归通过：完整目标与 `top_k=3` 均进入设计工具，同时继续使用候选池 200、采样步数 200；共 `2 passed`，未运行生成模型或商业求解器。

## 2026-09-01：统一总体、压气机与涡轮生成采样规模

- 总体、离心压气机和涡轮 FM-CFG 的默认采样步数统一为 `200`，每次生成的默认候选池统一为 `200`；压气机中央 Settings、工具输入、服务入口以及三类模型的直接调用默认值保持一致。
- 候选池数量与最终保留方案数分离：例如用户要求 3 个方案时，模型从 200 个候选中排序并只向会话及工作区返回 3 个方案，避免默认候选池扩大后改变既有多方案交互语义。
- 整机连续流程与单部件设计入口均显式传递 `batch_size=200` 和 `sampling_steps/timesteps=200`，运行结果同时记录实际配置，便于 Web 阶段汇报和后续诊断。
- Python 编译检查通过；总体、压气机、涡轮默认值、整机参数传递、总体指定方案数与涡轮指定方案数定向回归共 `7 passed`，未执行模型真实推理或任何商业求解器。

## 2026-09-01：总体生成式模型升级为五条件 RP3 契约

- 总体 FM-CFG 运行权重改为可配置的 ENGINE_AGENT_OVERALL_MODEL_PATH，当前本机配置指向 no_temperature_condition/outputs/fm_cfg_local_5condition.pth；模型适配器按 5 个条件加载新权重，并校验条件、归一化和 11 个生成参数的维度与顺序。
- 总体对话输入统一为飞行高度、马赫数、燃料牌号 RP3、目标推力和压气机进口实际流量；RP3 在工程计算边界内部映射为 43080 kJ/kg，旧会话中的同值热值输入仍可恢复为 RP3，其他燃料会返回明确的模型范围提示。
- 燃烧室出口总温由条件输入改为 FM-CFG 生成参数；总体设计点计算、下游部件边界桥接、方案排序和完整参数表继续使用每个方案实际生成的 Burner_tt_ex，不再与人为温度目标做相等约束。
- Web 总体输入占位符、快捷示例、提示语、参数标签及 README 已同步为 RP3 五条件口径，并明确实际流量仍是模型条件、出口总温在方案中生成。
- 修复同一句总体设计命令包含“压气机进口实际流量”时被快速路由误判为压气机任务的问题；“从总体生成/设计”及明确的总体方案生成现在优先交给总体智能体，流量只作为总体模型条件解析。
- 总体路由与设置回归通过 208 passed，新增路由与前端定向回归通过 45 passed；新权重 CPU 真实推理生成 3 个 12 维完整方案，其中出口总温分别为 1141.707/1116.512/1126.771 K，随后 3 个热力设计点全部收敛并完成双目标排序。
- 重启 Web 后通过真实 HTTP 对话验收：总师将含“压气机进口实际流量”的命令正确路由到总体设计，运行 r_873576f42c46acac 在 CUDA 上生成并收敛 1 个方案，目标保存为 RP3/0.88 kg/s，生成的燃烧室出口总温为 1125.254 K；测试未启动 CFX、NUMECA、Fluent、结构或特性线求解器。

## 2026-09-01：修复已有方案复用与流场图片对话契约

- 修复压气机优化完成后只持久化“方案优化已完成”短句的问题：优化专家现在无论是否绑定 Web SSE 回调，最终响应和会话记录都会包含算法与迭代信息、目标说明、优化前后性能对比、变化率和完整 22 维新参数；SSE 继续负责实时进度和工作区版本刷新，不重复承担最终结果持久化。
- 修复整机/统一部件流程与压气机优化专家的数据契约错位：优化入口现在可从 `component_state.candidates` 读取完整 22 维候选方案，保留原设计任务编号和当前选择，不再把已保存的 3 个方案误判为“尚未设计”；版本文件不可读时可继续使用会话中已持久化的完整参数。
- 修复“种群50，优化100轮”中“优化100轮”被规划为第二个优化阶段的问题；迭代设置仅作为当前优化任务的参数，正在等待重试的旧重复队列也会在执行前自动收敛为一个优化任务。单一优化任务使用完整原始语句提取算法、目标、种群和迭代数。
- 修复整机压气机设计已生成受管理 v1、但 LangGraph 版本记忆尚未登记时，GA 结果虽成功写为 v2 却因“期望 v1、实际 v2”无法提交的问题；优化前现按 Artifact 连续同步已有基线与中断后遗留版本，再分配下一不可变版本号。
- 优化选中版本现同步回写统一压气机工作区的候选参数、当前 22 维参数、代理性能和版本号；旧版本的几何、CFD 与结构结果仍保留在运行历史，但不会继续冒充新优化版本的当前结果。
- 涡轮优化/评估/可视化在顶层 `params_66d` 暂缺时，从当前选中的已有候选恢复 66 维参数及预测性能，不会隐式重新生成涡轮方案；当前真实会话核对为 3 个候选、方案1、66维参数完整。
- 新增燃烧室已有 Fluent 场图的确定性只读查询，出口静温等请求可按已保存的仿真运行编号从 Artifact 仓库解析并返回 `surface_fields.png`；涡轮叶高云图及这些只读场图统一使用 `chat_only` 展示契约并支持刷新恢复，不再回退到几何图库。
- 修复总师在压气机工作区或压气机待处理状态下把“燃烧室出口静温云图”优先套入叶轮机械 B2B 后处理的问题；显式“燃烧室/燃烧器”现在先切换数据范围和子智能体，再执行燃烧室已有场图读取。
- Web 请求因应用重载中断时不再直接显示 `Failed to fetch`，改为说明服务连接中断并把原输入恢复到输入框。已从真实会话的 v2 Artifact 恢复中断结果，随后真实 Web 重试成功生成并选中 v3：流量 `0.7929153442 kg/s`、总压比 `4.6510620117`、等熵效率 `0.7770472765`；优化最终消息定向回归 `2 passed`，压气机版本/规划定向回归 `19 passed`、涡轮连续性回归 `34 passed`、流场与 Web 展示回归 `7 passed`。测试未启动 NUMECA、CFX、Fluent、结构或特性线求解器。

## 2026-09-01：精简燃烧室与整机阶段文案

- 将任务规划、执行状态、完成提示及性能标题中的“固定设计点 Fluent 仿真”简化为“设计点 Fluent 仿真”，仅调整用户可见名称，不改变燃烧室现有固定工况及 Fluent 求解行为。
- 将任务规划、协作面板、结果汇报及诊断中的“整机串联流程”统一简化为“整机流程”，整机内部任务顺序与多智能体编排保持不变。

## 2026-09-01：允许选择 Viewer 的空结果分类

- 移除仿真监控 Viewer 下拉框对 `Design (0)`、`Geometry (0)`、`Optimization (0)` 和 `CFD/Structural (0)` 的模板级与动态 `disabled` 限制；分类数量为 0 时仍可切换查看，不再出现部分选项无法点击。
- 空分类现在显示对应说明：设计分类明确提示参数仍可在方案预览和聊天阶段卡查看，几何、优化和 CFD/结构分类分别提示需要完成的产物类型，避免把“没有 Viewer 图片”误解为“阶段没有执行”。
- JavaScript 语法检查、前端筛选合同及详细阶段表格合同通过 `2 passed`，未触发任何工程求解器。

## 2026-09-01：补齐多部件各阶段的重要工程结果汇报

- 压气机设计阶段不再只返回“任务完成”和运行编号：阶段卡现在同时展示设计目标、全部候选方案的 ViT 性能排序、流量/压比相对偏差、效率达标与约束状态、后续采用方案，以及每个候选方案按叶根/叶尖配对的完整 22 维参数表。
- 压气机评估阶段从真实 `predictions` 结果读取 `MassOut`、`PressRatio` 和 `IsEff2`，在整机流水线中继承上一设计阶段的目标与排名判据；几何阶段列出二维截面/子午面、完整三维造型、六类部件及 11/11/23/65 的实际全周实例数。
- 压气机 CFD 阶段新增三域、迭代设置、后处理性能、收敛判定、残差与结果可用性汇报；结构阶段明确列出已生成产物，并在工具没有可靠数值口径时不推断应力单位或安全裕度。
- 涡轮设计阶段补充全部候选方案的完整 66 维气动参数，评估字段兼容正式 `mass_flow_kg_s`、`expansion_ratio`、`isentropic_efficiency` 口径；CFD 阶段显示核数、迭代与验收状态，结构阶段显示网格、载荷、原始应力和未评估的安全裕度。燃烧室几何与固定 CFD 阶段同步补充网格规模、求解设置、收敛状态和结果可用性。
- 含 Markdown 表格的助手消息自动使用 96% 宽卡片并提供横向滚动，详细参数和多列性能表不再被窄消息气泡挤压。Python/JavaScript 语法检查及路由与前端定向回归通过 `176 passed`；另以本次真实压气机设计、评估、几何、10 轮 CFD 和结构结果只读复核全部阶段文案，未重新启动商业求解器。
## 2026-09-01：区分燃烧室几何与 CFD 云图并恢复聊天图片

- 燃烧室对话新增只读变量能力查询，可明确列出固定 Fluent 后处理当前支持的 mid 截面总温、出口静温/表压/速度模/混合分数，以及性能、边界统计和求解诊断变量；查询不会误触发设计或仿真。
- 燃烧室仿真运行产生的总温云图、表面场和计算域结果统一归入工作区 `CFD/Structural` 分类，不再因未知 Artifact 类型回退到 `Geometry`；实时 SSE、HTTP 完成兜底和历史恢复采用相同分类。
- 会话恢复接口新增仅聊天图片投影，恢复压气机/涡轮叶高云图等 `b2b_contour` Artifact 时重新插入聊天区，同时继续从工作区图库排除，保证“聊天显示、几何区不显示”的约束在刷新前后保持一致。
- 对话规划、Artifact 恢复、图库分类与前端资源定向回归通过 `185 passed`；真实历史会话恢复确认压气机返回 1 张聊天云图，燃烧室返回 3 张 CFD 图片和 1 张几何图片且分类正确；Python 编译和三个 JavaScript 文件语法检查通过，未启动商业求解器。

## 2026-09-01：统一燃烧室五分之一扇区求解与全环流量展示

- 总体到燃烧室的流量桥接改为以当前总体方案的全环空气流量为基准，进入 Fluent 前固定除以 5；桥接契约升级为 `overall-component-physical-v3`，同时保存全环值、扇区值和五扇区口径，燃烧室设计目标仍保持全环口径。
- 燃烧室后处理继续使用求解器原始扇区流量计算质量守恒，不改写原始报告与性能指标；对外结果新增全环等效空气、燃料和出口质量流量，统一按扇区结果乘以 5 展示。
- 对话确认卡、已有结果查询、多方案性能表、整机最终性能汇总及 Web 工作区均明确区分“全环目标流量”和“1/5 扇区求解流量”，避免两种口径混用。
- Python 编译、JavaScript 语法、总体/燃烧室路由与显示合同回归通过 `142 passed`；未启动 Fluent 或其他商业求解器。


## 2026-09-01：修复任务中工作区切换并统一整机四分预览

- 修复跨部件任务在 SSE 初始化和阶段结果到达时切换工作区会意外关闭当前事件流的问题；任务执行期间现在可自由切换总体、压气机、燃烧室和涡轮工作区，用户手动选择后不再被后续阶段强制抢回，聊天进度与右侧协作状态继续实时更新。
- 为各部件增加当前任务结果的内存缓存，切换工作区时立即恢复该部件最新方案、几何和阶段状态；HTTP 完成响应同时作为协作区终态兜底，避免任务实际继续运行但页面停在某一阶段。
- 整机静态预览改为四分组合图：上方分别为压气机、燃烧室和涡轮，下方为三部件整机装配；交互式预览使用同一 WebGL 画布和同一份几何数据渲染四个独立视口，每个视口分别绑定旋转、缩放和平移控制，保留装配显隐、聚焦、完整/半剖及轴向侧视功能。
- 交互式四分图的每个视口新增独立“放大/返回四分图”控制，整机部件控制面板新增“收起/展开”；总体历史工作区排除重复的独立 `engine_cutaway.png`，仅保留总体性能图和最终四分整机装配图。
- 压气机与涡轮的叶高流场云图改为仅插入聊天消息，不再进入实时或会话恢复后的中间工作区画廊；图片 Artifact 与下载能力保持不变。
- 补齐“温度场/温度/temperature field”变量映射，涡轮与压气机此类叶高云图请求现在稳定映射到 CFX `Temperature`，不再因未匹配变量而默认生成马赫数。
- JavaScript 语法、Python 编译和前端/整机几何/历史工作区/CFX 后处理定向回归通过 `86 passed`；浏览器使用实际整机 JSON 验证四视口、涡轮单视口放大、返回四分图、控制面板折叠及 WebGL 无错误。未启动商业求解器。

## 2026-09-01：统一总师动态决策与跨部件任务调度

- 新增总师管理的跨部件阶段计划：同一轮对话可按用户原始顺序组合总体、压气机、燃烧室和涡轮任务，并在每个阶段执行“总师分派 → 对应部件专家执行 → 结果返回 → 总师决策”；不再用虚假的“总体物理验证”任务包裹实际部件工作。
- 统一普通部件、多步骤部件和跨部件任务的事件合同，阶段结果均携带真实 `component_id`、专家角色和 `workspace_update`；Web 聊天卡片、右侧当前智能体及部件工作区由同一阶段事件同步更新。
- 修复“读取燃烧室设计参数”被解释为重新生成方案、跨部件专家名称重复、跨部件否定列表仍误排几何，以及压气机“生成 N 个方案并评估，不做几何/CFD/特性线/结构”遗漏设计却错误加入可视化的问题；明确数量、动作和否定约束现在共同参与确定性计划修正。
- Web 收到完成或失败终态后会统一收口协作区：当前专家由“执行中”切换为“已完成/失败”，任务队列与专家节点同步结束，避免流程已经完成但右侧仍显示总体或某部件正在执行。
- 使用真实 HTTP/SSE 会话验证燃烧室两阶段、燃烧室到涡轮四阶段、同会话跨部件追问及压气机设计评估；否定语义修复后再次在新实例完成燃烧室到涡轮三阶段流程，各阶段均正确切换部件、返回阶段卡片并恢复对应工作区。本轮未启动商业求解器；定向合同、规划、事件与前端回归 `91 passed`，Python 编译和 JavaScript 语法检查通过。

## 2026-09-01：恢复总师分阶段动态调度并跑通 Web 整机全流程

- 将整机 `integrated` 请求从单个“总体物理验证”黑盒任务恢复为总师管理的 16 阶段执行队列：总体多方案设计 → 压气机设计/评估/几何/CFD/结构 → 燃烧室设计/几何/CFD → 涡轮气动设计/评估/几何/CFD/结构 → 整机装配 → Markdown 报告；每阶段均执行“总师分派—专家执行—结果返回—总师决策”。
- 阶段事件统一携带真实 `component_id`、专家角色、任务序号和对应部件 `workspace_update`；Web 聊天区逐阶段显示完成卡片，右侧智能体层级随总体、压气机、燃烧室和涡轮切换，工作区同步更新方案、参数、总体继承目标/边界、几何、性能和结构结果。
- 补齐 LangGraph 的 `_component_intermediate_results` 状态合同，保证实时 SSE 阶段卡片在刷新或恢复会话后仍作为助手消息显示；压气机嵌套 CFD 后处理性能现在会投影到工作区，CFD 与结构运行编号分别保存，压气机 `image_path` 静态预览与交互 JSON 同时进入前端。
- 使用真实 Web 会话 `web_acceptance_dynamic_20260831_2343` 执行用户完整任务，16/16 阶段全部完成：30 核、每项最多 10 轮，压气机与涡轮结构均执行，特性线未执行。最终总体实际推力 `433.383827 N`、SFC `0.132518`；压气机 CFD 为 `1.246 kg/s / 4.342 / 71.08%`，燃烧室总压损失 `5.963855%`、温升 `659.6608 K`，涡轮 CFD 为 `1.096 kg/s / 1.784 / 100%`（按当前后处理原值报告）。
- 整机 Markdown 报告 Artifact `a_e9cb7f6ddc87411e`、静态装配图 `a_addd532c0765409c` 和交互 JSON `a_02fe6f21d15a40a3` 均经 HTTP 验证返回 200；报告共 11 个章节。另用无商业求解器的两阶段 Web 会话验证刷新恢复，实时 2 张阶段卡片、恢复后 2 条阶段助手消息和最终总结均存在。
- Python 编译与 JavaScript 语法检查通过；总师/部件路由、整机编排、前端资产和规划行为回归 `167 passed`。

## 2026-08-31：压气机与涡轮真实结构链验收及涡轮产物精简

- 复用整机全流程的气动结果完成两条真实结构验收：压气机执行 `Blade_DTrans.exe → Blade_mesh.exe → Solve_3D20.exe`，运行 `r_477f5d303095e096` 成功；总体转速 `61000 rpm` 正确转换为 `6387.905 rad/s`，结构 `.plt`、应力原始结果和 Web Artifact 均有效。
- 涡轮严格从气动设计点运行 `r_ef1e8afac6c57b44` 的 `.res` 提取转子叶片温度后执行热—离心结构计算；复测运行 `r_25839c3ca3d3296c` 使用 30 个 OpenMP 核，生成 154333 节点、34560 单元结构网格，15152 个 CFX 温度采样点成功映射到 26840 个结构表面节点。
- 涡轮结构发布阶段改为仅保留 `summary.json`、解析配置、`tecplot.plt`、应力原始结果、求解日志和温度映射诊断，不再把 EXE、DLL、刚度矩阵等私有工作文件注册为 Web 产物；同一算例发布体积由约 448 MB 降至约 55 MB。
- Web 仿真结果投影支持涡轮结构逻辑结果目录，并兼容本次修复前已发布的 `turbine_structural_results` 类型；真实结果已由结构 Viewer 成功解析，包含位移、应力、等效应力和温度变量。
- 应力数值继续按求解器原始单位返回并保持 `verdict=not_evaluated`，未在材料许用值与单位未明确时虚构安全裕度或合格结论。
- Web 启动前补做 Fluent 21.2 只读后处理探针，确认 Named Expression 的 `TotalEnthalpy` 和 TUI 的 `total-enthalpy` 在本机版本均不可用；移除未经验证的焓替换，恢复已真实跑通的稳定 Journal。燃烧室仍正常输出总压损失、温升和质量守恒，能量通量不可用时燃烧效率返回 `partial`/暂不可评估而不是使仿真失败。

## 2026-08-31：总师智能体整机/部件规划提速与完整设计链修复

- 明确顶层 `component_entry` 为总师智能体：统一识别当前请求属于总体、压气机、燃烧室或涡轮，再路由至对应业务智能体；总师只负责编排，不直接执行领域计算。协作提示同步显示“总师智能体 → 总体/部件智能体”。
- 标准整机长指令改为确定性规范化：包含总体和多个部件且明确要求连续全流程时，只生成一个 `integrated` 任务，不再交给 LLM 自由展开；高度、马赫数、低热值、目标推力、总体/部件方案数、核数、迭代轮数和否定阶段均由同一请求解析并传入流水线。
- 深度规划限制为单次最多 120 秒、零重试和 1024 输出 token；DeepSeek 使用服务端原生 `max_tokens` 字段，避免 `max_completion_tokens` 被兼容接口忽略。无歧义的非压气机部件命令直接采用白名单确定性计划，条件或语义不明确时才调用深度规划器；模型不得增加确定性计划中未请求的工程动作。
- 整机完整设计链统一为：总体三方案计算/排序 → 压气机多方案设计、性能评估、几何、CFD/后处理 → 燃烧室多方案设计、几何、固定设计点 CFD/后处理 → 涡轮 66 维气动设计、代理模型性能评估、几何、CFD/后处理 → 三部件整机装配 → 目标、参数和实际性能汇总。
- 涡轮结构强度建立硬前置依赖：只有 66 维气动设计和气动 CFD 成功并返回对应运行编号后才可进入结构工具；气动失败则跳过结构。本次用户整机任务明确“不做特性线和结构强度”，两阶段从执行顺序中移除。
- 使用用户原始整机对话完成无求解器全链替身测试：3 个总体/部件方案、30 核、10 轮、三部件几何及最终整机装配均正确传递，标准整机规划节点耗时约 `0.01 s`。实际 `deepseek-v4-pro` 歧义规划探针在原生上限下输出 `1024 tokens`、耗时 `22.439 s`。
- 总体/部件路由合同回归 `133 passed`；压气机协调、追问连续性、计划工作流、注册工具和前端资源回归 `71 passed`。测试使用工具替身，没有启动 NUMECA、CFX、Fluent、特性线或结构求解器。

## 2026-08-31：取消开始界面的总体结构占位图

- 新会话及未恢复到总体产物的开始界面不再自动向结果图库注入“航空发动机总体结构”静态图片，初始工作区保持为空。
- 仅取消开始界面占位展示；总体设计运行所需的图片资产及真实整机三维装配能力继续保留，不影响既有总体设计和装配产物。

## 2026-08-31：新增会话级完全访问模式

- Web 顶部新增“完全访问”锁形开关；开关按统一聊天会话保存，切换部件时保持一致，恢复历史会话时还原，新建会话默认关闭。
- 开启后，压气机 CFX、涡轮 NUMECA/CFX 和燃烧室 Fluent 在方案、边界及求解设置校验通过后自动进入既有仿真工具，不再显示启动前的人工确认卡；关闭后继续沿用原有逐次确认与取消流程。
- 完全访问只自动批准工程求解启动，不跳过缺失设计、无效方案、非法参数、边界读取失败等安全校验，也不改变任务取消、监控和后处理机制。
- 会话/API、压气机协调器、涡轮与燃烧室路由、前端资源及原确认流程回归共 `225 passed`；Python 编译、JavaScript 语法和 `git diff --check` 通过。测试全部使用调用桩，未启动 NUMECA、CFX、Fluent 或其他商业求解器。

## 2026-08-31：统一四部件深度思考与快速规划模式

- 总体、压气机、燃烧室和涡轮统一使用会话级 `planning_mode`：深度思考模式每轮由统一 LLM 规划器识别单步/多步任务，快速模式完全使用本地确定性规则；模式不再随右侧工作区或子智能体切换而变化。
- 压气机深度规划由原先串行两次 LLM 判断缩减为一次任务规划调用，后续新任务/追问判定使用确定性状态分析；另外三个部件采用相同的一次深度规划、零次快速规划合同，并对动作白名单、否定语义和工程任务启动条件统一校验。
- Web 单一聊天框新增“深度思考/快速模式”选择器，模式按会话保存、随消息发送并在历史会话恢复时还原；任务规划卡明确显示本轮模式，API 对非法模式返回 400。
- 四部件路由/规划/Web 服务/前端回归 `220 passed`，Web API 合同 `72 passed`、SSE 合同 `35 passed`、会话连续性 `46 passed`；Python 编译和四个 JavaScript 文件语法检查通过。测试未启动 NUMECA、CFX、Fluent、结构或特性线求解器。

## 2026-08-31：最终结果预览排除收敛诊断图

- 最终结果预览统一排除优化收敛曲线、CFX 收敛图、性能迭代历史和 Fluent 残差图，仅保留几何、性能结果、流场云图、特性线及结构结果等最终产物。
- 实时 SSE、任务完成 API 回退和历史会话恢复采用一致的过滤规则；诊断图文件与 Artifact 记录仍然保留，可继续用于仿真监控和问题排查。
- JavaScript 语法检查通过，针对实时预览、优化结果回退和历史图库恢复的定向回归通过 `3 passed`；未启动任何商业求解器。

## 2026-08-31：生成航空发动机部件智能体图标集

- 使用内置图像生成工具生成透明背景的四格航空发动机图标集，分别表示完整涡扇发动机、离心压气机叶轮、燃烧室火焰筒体和航空涡轮叶盘；涡轮不再使用车轮 Emoji。
- 欢迎界面与右侧智能体层级改为共用 `agent-component-icons-v1.png` 图集和同一组定位类，避免系统 Emoji 字体差异以及动态重建欢迎卡后图标不一致。
- 图集保持原始 ARGB 透明通道，静态模板和动态欢迎卡均不再内嵌四个部件 Emoji。

## 2026-08-31：统一欢迎界面智能体能力介绍

- 欢迎界面总体入口改为“航空发动机总体生成式设计、性能计算及协同优化”，三个部件入口统一说明各自覆盖生成式设计、建模、仿真及优化，其中压气机明确为离心压气机。
- 同步更新静态模板和中英文动态文案，确保页面初始化、会话重置及语言切换后不会恢复旧的参数维度或几何介绍。

## 2026-08-31：拆分右侧配置与常显运行日志

- 右侧栏调整为“顶部 API 配置（默认折叠）→ 智能体层级 → 运行日志（始终显示）”，配置展开时不再占满整个侧栏或遮挡日志。
- 总师、总体、压气机、燃烧室和涡轮智能体名称与图标同步放大；静态模板及动态重建欢迎卡的图标配置均与右侧四个业务智能体逐项一致，总体设计不再使用飞机图标。
- 前端资源与计划行为定向回归 `29 passed`，JavaScript 语法和改动格式检查通过；重启后的 `127.0.0.1:5002` 返回 200，并确认新布局顺序和图标已经生效。

## 2026-08-31：燃烧室参数查询严格按表格输出

- 统一聊天中的燃烧室已有方案查询新增显式表格格式识别；用户要求“按照表格输出”时，主燃孔、掺混孔和冷却孔参数按真实方案逐行展示，不再回退为项目符号列表，也不再把设计目标混入纯参数答复。
- 支持当前方案、全部方案以及指定多个方案的参数表；同时询问实际性能时另行输出 CFD 状态、总压损失、温升和燃烧效率表，未仿真的方案明确标为“尚未仿真”，不使用目标值替代。
- 只读查询仍由统一聊天智能体负责，隐藏内部结构化读取所借用的性能评估专家分派事件；工程设计、仿真和可视化流程的专家协作显示保持不变。
- 使用截图对应真实会话完成只读复现；燃烧室路由、连续对话和会话状态回归 `170 passed`，前端资产、计划展示和 SSE 合同回归 `64 passed`。同步了既有 `state.py` 改动造成的事件调用行号基线偏移；验证过程未创建新工程运行，也未启动 Fluent 或其他商业求解器。

## 2026-08-31：重构右侧智能体层级与折叠配置日志

- 右侧新增“总师智能体 → 总体智能体/压气机智能体/燃烧室智能体/涡轮智能体”层级状态区；SSE 协作事件按 `component_id` 高亮实际运行的部件智能体，任务规划阶段同时突出总师智能体。
- 协作流程中的组件化名称由“压气机 · 任务规划”等改为“压气机智能体 · 任务规划”，总体、燃烧室和涡轮同步使用“部件智能体 · 功能角色”格式。
- API 配置单独置于右侧顶部的原生 `details` 折叠区并默认关闭；智能体层级位于其下且增大名称与图标，运行日志独立置于底部并始终可见。
- 欢迎界面总体设计入口由飞机图标改为发动机机械图标；压气机、燃烧室和涡轮分别使用旋流、火焰和转子图标，四个入口不再混用飞机图标。
- JavaScript 语法检查通过，前端资产与交互定向回归通过 `29 passed`。

## 2026-08-31：压气机设计点默认改为 10 轮并开放实测

- 压气机 CFX 项目配置、Settings 默认值和会话默认值统一改为最小/最大迭代均为 `10`；单次确认时仍可通过自然语言覆盖并写入该次 CCL。
- CFD 边界确认期间输入“仿真轮数设为10”会先更新配置并重新显示确认卡，不会把配置修改误作“确认执行”；并行核数采用同一机制。
- 提前结束接口不再只依据可能被重启恢复标为 `interrupted` 的数据库状态拒绝请求，而会继续交由当前进程的活动 CFX 控制器做精确匹配。
- 核心配置、确认门、参数透传、真实活动控制器停止和前端停止轮询回归 `228 passed`；工具/会话黄金契约、路由与前端资产回归 `164 passed`，JavaScript 语法及 `git diff --check` 均通过。测试未启动 NUMECA、CFX 或其他商业求解器；完成后重启 `127.0.0.1:5004` 供实际使用测试。

## 2026-08-31：精简压气机方案性能表

- 压气机生成方案回复中的代理模型性能表删除“可行”判断列，只展示方案、流量、总压比和等熵效率；内部目标误差、可行性标记和候选排序数据继续保留，不改变模型生成与排序结果。

## 2026-08-31：整机几何改为三部件当前方案完成后装配

- 整机几何不再读取 `var/runtime/whole_engine_geometry_preview` 固定预览源；总体可视化现在只接收当前会话已发布的压气机、燃烧室和涡轮交互 JSON Artifact，后端再次校验会话归属、可用状态、文件类型、路径边界及校验和后才执行装配。
- 为三部件几何记录总体运行编号、总体方案号、部件设计运行、部件方案/版本和几何运行来源。缺少任一部件、切换方案、重新设计、压气机版本变化或继承自旧总体方案时均拒绝整机装配，并明确列出三部件准备状态；部件设计变化还会清除旧整机展示入口，避免误看历史装配。
- `whole-engine-assembly-v1` 保持前端渲染合同不变，新增 `current-session-component-artifacts` 来源标识和完整来源记录；总体方案预览新增“整机几何装配准备状态”，三部件全部匹配后才发布新的整机 PNG/JSON。
- 定向 Python、会话和前端回归通过 `192 passed`，JavaScript 语法检查通过；隔离 Web 实测确认无总体方案时返回明确的未就绪提示且不产生整机几何，测试会话随后已永久清理。验证过程未启动 NUMECA、CFX、Fluent、结构或特性线求解器。


## 2026-08-31：完成四部件压气机式交互统一验收

- 压气机继续作为唯一交互基准；总体、涡轮和燃烧室现统一采用“意图识别 → 任务规划 → 专家分派 → 分步结果 → 完成摘要”契约，专家统一为任务规划、生成式设计、性能评估、优化、几何可视化、物理验证和知识综合，部件差异只保留在真实参数、边界和工具实现中。
- Agent 状态、任务结果及会话协作日志均携带 `component_id`；Web 当前智能体、任务队列、协作时间线和分步结果显示“部件 · 专家”，同一会话仍只有一个聊天框，右侧工作区按识别出的部件切换。
- 修复压气机多仿真确认后的计划缩减：确认执行时保留原始完整用户需求，不再用首个 CFD 子句覆盖它，因此 CFD→结构预取流水线完成后，结构任务实例仍会独立调度、展示和记入结果。
- `langgraph_agent` 环境中四部件路由、事件、会话、前端和七步计划回归通过 `189 passed`，仿真任务实例及确认连续性专项通过 `67 passed`，JavaScript 语法检查通过；唯一警告为第三方 `trustcall` 的 LangGraph 旧导入。
- 使用隔离无头 Edge 验证实际页面：欢迎页包含总体/压气机/燃烧室/涡轮，只有一个聊天容器和输入框；燃烧室设计事件正确显示“燃烧室 · 生成式设计”，切换到涡轮工作区前后聊天消息数保持 `1 → 1`。本轮未启动任何商业求解器，临时浏览器进程和配置目录已清理。

## 2026-08-31：精简整机欢迎界面说明

- 删除欢迎卡片中“所有部件共用一个对话，右侧工作区随意图切换”及对应英文说明，保留总体方案向三个部件传递设计目标和进出口条件的流程介绍。

## 2026-08-31：集成压气机—燃烧室—涡轮整机三维几何

- 将 `var/runtime/whole_engine_geometry_preview/data` 中的压气机、燃烧室和涡轮真实几何接入总体可视化工具；每次请求均校验三套源场景的版本、网格、索引、周期实例和包围盒，再发布同名 PNG/JSON 产物，不再依赖单独启动离线预览服务器。
- 新增 `whole-engine-assembly-v1` 自包含场景契约：压气机与涡轮保留各自基础网格和周期实例，燃烧室现有 1/5 扇区绕轴实例化 5 次；统一装配坐标和全周包围盒，不补画原始数据中不存在的过渡机匣、轴、短舱、外涵道或蜗壳。
- 总体智能体现在会把“帮我生成整机几何”识别为几何可视化，而不是重新生成总体方案；任务规划、完成回复、运行产物、会话恢复及工作区 3D 入口均返回真实整机装配语义。
- Web 端支持整机三部件独立显隐、聚焦、恢复整机视角、轴向侧视和统一半剖；针对窄总体工作区放宽 OrbitControls 距离并设置完整装配默认视角，仍复用现有 Three.js 资源释放和图库切换机制。
- 实际 Web 产物链路验证成功：API 返回配对的图片/场景 Artifact，浏览器加载 `whole-engine-assembly-v1` 后创建压气机、燃烧室、涡轮三组对象并渲染 420524 个三角面；显隐和半剖切换均通过。定向 Python 回归 `12 passed`，JavaScript 语法检查通过；本轮整机几何验证没有启动任何工程求解器。

## 2026-08-31：燃烧室仿真确认与总体低热值继承修复

- 燃烧室设计点 Fluent 与压气机、涡轮统一为“请求 → 展示边界和求解设置 → 用户确认 → 启动”的交互；未确认或取消时不创建 Fluent 工程进程。批量方案仿真会将已确认的方案范围保留下来，不会因“确认”文本丢失“全部方案”的选择。
- 修复燃烧室仿真调用将总体方案燃料低热值强制写回 `43200000 J/kg` 的错误：现在继承总体派生的 `43080000 J/kg`，只有没有总体值时才使用固定工况默认值。
- 在 `langgraph_agent` 环境的隔离 Web 服务完成真实短迭代设计点验证：压气机方案2、涡轮方案1和燃烧室方案1均按 30 核、最多 3 轮调用本机求解器；燃烧室 Fluent 原生 case/data/Tecplot、性能报告与后处理图均成功产出。该短迭代仅验证链路，不作为收敛后的设计性能。
- 燃烧室本次后处理得到总压损失 `4.8237%`、温升 `652.3002 K`、质量不平衡 `0.00156%`。三项 Fluent 显热通量为零，现有校核会将燃烧效率留空并标为“部分可用”，不以目标值替代实际求解结果。
- 定向单元与合同回归通过 `200 passed`；唯一警告来自第三方 `trustcall` 对 LangGraph 旧导入的弃用提示。

## 2026-08-31：接入压气机与涡轮按需二维叶高云图

- 新增压气机/涡轮共用的 CFX-Post 叶片到叶片二维云图服务，只读取当前会话内已有且已发布的 `.res` 结果；支持自然语言指定 10%/50%/90% 或任意 0–1 之间的叶高，以及相对/绝对马赫数、总压、静压、总温、静温、静熵和速度三分量。后处理使用 CFX 21.2 Turbo 视图，不启动 NUMECA、CFX-Pre 或 CFX Solver。
- 压气机继续由 `SimulationExpert` 执行，涡轮由统一部件编排分派到涡轮后处理实现；二者均新增 `postprocess` 任务子类型并绕过 CFD 边界确认。连续追问会持续引用原设计点 CFD 运行，不会把上一轮后处理运行误当成 `.res` 来源。
- 输出保留 24 条等值线，隐藏坐标轴、边框和标尺，导出后裁掉 ANSYS 标识及多余白边；最终图片通过 Artifact/SSE 同时进入聊天框和结果图库，旧会话中曾发布的裁剪前中间图片会在恢复时过滤。
- 使用现有真实结果完成集成验证：压气机后处理运行 `r_23c7e8bf5e64ce2d`、涡轮后处理运行 `r_3b96ac24f104d4d0` 均成功生成 50% 叶高马赫数云图；人工检查确认压气机完整三域和涡轮两排叶片显示连续、等值线保留且无 ANSYS 标识。本轮仅调用 CFX-Post，没有启动求解器。
- 原 CFD/结构后处理 Viewer 保持独立入口不变；打包 Viewer 回归 `8 passed`，并在 `127.0.0.1:9127` 实际启动验证首页与 `/healthz` 均返回 200 后关闭。解析/路由/连续追问/会话恢复/前端/SSE 定向回归均通过，JavaScript 语法和相关 Python 编译通过。

## 2026-08-31：恢复原始求解默认值与涡轮重试流程

- 正式 Web 配置恢复为原始脚本的求解默认值：离心压气机 20 核、600–605 轮，涡轮 1 核、600 轮，燃烧室 24 核、10 迭代步。用户在对话中显式指定的“30核、3轮”等测试配置仍会传入当次运行，不修改正式默认值。
- 涡轮设计点仿真确认卡片改为显示实际核数与轮数；“改用方案2重新做设计点仿真”会切换到对应 66 维方案、清除上一方案的失败状态，再经过边界条件确认后启动。“设计点仿真”不再被误解为“重新设计 + 仿真”。
- 涡轮“表格形式列出各个设计及预测性能”统一归类为只读报告，返回方案号、流量、总压膨胀比和等熵效率的 Markdown 表格，不触发新设计、优化或仿真。
- 压气机规划器现在将“不启动 CFD、结构或特性线”作为同一个否定列表，规划标准化阶段不会再把已排除的仿真任务添回。多步骤任务的最终回复同时包含完成概要和各步骤详细结果，使浏览器非 SSE 路径也能直接读到性能数值。
- 已新增涡轮只读表格查询、失败后切换方案重试、压气机否定列表及规划标准化回归测试；定向测试通过 `164 passed`。

## 2026-08-31：按参考脚本修正离心压气机二维叶型绘图

- 保留现有“四类叶排二维叶型＋完整子午面”组合版式，叶型坐标构造改为参考 `E:\100_aeroengine\压气机绘图\geomturbo_plot.py`：吸力面与压力面按真实端点顺序闭合，径向扩压器直接使用径向—周向平面，叶轮及轴向扩压器使用带参考流线投影的 `m–t` 展开，并保留毫米尺度。
- 压气机子午面叶排区域改由真实叶根/叶尖截面边界构造，不再用全部三维点的凸包近似；hub、shroud 与四类叶排仍来自最终完整 `geomTurbo`。
- 抽取压气机与涡轮共用的叶片 `m–t` 投影数学；涡轮静子/转子叶根、叶中、叶尖也改为子午弧长 `m`—周向弧长 `t=r·θ` 的闭合真实叶型，完整两排子午面版式保持不变。

## 2026-08-31：四部件智能体交互契约统一

- 以压气机工作流为唯一交互基准，统一总体、涡轮和燃烧室的意图分析、任务序列识别、专家分派、协作状态、中间结果与最终完成提示；各部件继续调用各自真实工具、参数和边界条件。
- 工程请求统一先进入任务规划智能体，再按任务类型映射到生成式设计、性能评估、优化、几何可视化、物理验证或知识综合专家；前端当前智能体和协作时间线同时显示所属部件。
- 多步骤任务按压气机 SSE 契约逐步发布结果，最终使用统一完成摘要并保留完整步骤明细，保证断线恢复和直接 API 调用仍能看到全部结果；单步骤任务保留完整结果回复。只读查询继续使用共享聊天智能体，不创建工程运行。

## 2026-08-31：修复涡轮自然指令、多方案查询与批量几何

- 明确数量的自然请求（如“涡轮需要3个设计方案并且几何可视化”、“给我3个涡轮方案”）改为进入部件工程流程；“需要哪些设计参数”等问句仍保持只读聊天路由。
- 统一聊天的执行声明校验在只读轮次不再凭模型措辞创建待确认工程动作，只会返回“本轮未执行”的事实校正。
- 涡轮多方案只读报告会向 DeepSeek 提供全部已保存候选的流量、总压膨胀比、等熵效率及与目标的确定性误差；DeepSeek 仅负责表格组织和结论解释。
- 复合请求中同时指定候选数量和几何可视化时，现在会为该批全部涡轮方案分别发布二维叶型/子午面与完整两排全周三维几何；显式“方案2”仍只渲染单方案。
- 涡轮几何运行现将用户方案编号写入平台 `scheme_index`，避免同一轮批量渲染的方案2/3与方案1发生运行唯一键冲突。
- 路由、聊天执行声明、涡轮多方案数据和可视化聚合相关回归 `219 passed`；真实 Web 批量验证方案1–3全部成功，图库共 6 个条目、失败数 0，只读误差追问前后求解运行数保持 `2 → 2`。本轮没有启动 CFD、结构或特性线求解。

## 2026-08-31：修复多方案设计回复与结果类型筛选器

- 压气机生成多个方案时，对话结果改为优先列出全部方案的22维设计参数；参数严格按模型输入契约排序，每张表最多并列四个方案，避免多方案横向表格失控。
- 流量、总压比和等熵效率继续作为辅助对比表展示，并明确标注为代理模型预测而非 CFD 实际结果；数值统一去除无意义的浮点尾数。
- 结果预览的 `All / Design / Geometry / Optimization / CFD/Structural` 筛选器改为常驻显示，显示各类结果数量，无结果分类置灰，不再因图片不足两张而消失。
- 图库筛选状态按会话和部件工作区保存；新结果到达、会话恢复或部件切换后只更新当前筛选范围，不再擅自跳到其他结果类型。

## 2026-08-31：统一聊天智能体与压气机 CFD 边界确认

- 聊天任务统一由一个 ChatExpert 入口处理，不再按总体、压气机、涡轮和燃烧室拆分聊天节点；部件识别仅用于选择结构化数据范围，设计、优化、几何和仿真仍进入各自工程工作流。
- 总体/涡轮/燃烧室已有结果继续由确定性读取器生成数值、单位、表格和来源，压气机复用原 ChatExpert 的成熟查询逻辑；需要比较或解释时仅让 DeepSeek 在权威事实区后补充结论，不能改写事实表或宣称未发生的工程运行。
- 修复总体只读查询把“方案2”等编号写成推力目标、旧会话错误目标在首轮回答仍显示、跨部件目标/边界问题只回答当前工作区、燃烧室固定边界问法落入通用回答等问题。
- 压气机任务规划新增确定性正/负动作约束：`不做结构和特性线` 会强制排除相应任务，即使 LLM 返回相反计划也不能越过用户否定；同时保留“但是/改为/随后”等分句后的正向任务。
- 压气机设计点 CFD 新增持久化边界确认闸门，先展示方案、入口总温/总压、出口静压、转速、30 核、100 轮和边界来源；只有明确确认才分派工程任务，自然语言取消不会创建新运行。继承总体的出口静压在确认前同步到会话 CFD 配置，使显示值与实际调用一致。
- 涡轮与压气机确认回复统一支持“确认执行”“可以启动”“取消，不启动仿真”等自然表达；不存在的压气机方案会返回现有方案范围，不再擅自改成全部方案比较；普通问答禁止 LaTeX 命令，避免 Web 路径脱敏器误伤公式文本。
- 定向回归最终 `199 passed`；全仓库首轮 `1463 passed, 4 failed, 9 skipped`，4 个失败均为确认步骤及双视图可视化引入后的旧测试预期，更新后逐项 `4 passed`。9 个跳过项均为当前 Windows 账户无符号链接权限，唯一警告为第三方 `trustcall` 的 LangGraph 旧导入。
- 隔离 Web 测试在确认闸门完成前暴露问题时曾创建一条 CFX 运行，随即通过安全停止接口终止；未产生结果文件或可用性能。修复后真实验证“展示边界 → 自然语言取消”，运行记录数量保持不变；特性线未执行。

## 2026-08-31：新增压气机与涡轮二维叶型及子午面预览

- 压气机和涡轮几何可视化统一先发布“二维叶型截面＋完整子午面”组合图，再发布原有全周三维静态图与交互场景；多方案图库保留二维、三维顺序，原有三维 JSON 契约和顶层路径不变。
- 离心压气机按当前两截面参数化只绘制叶根和叶尖，不将结构链或几何程序内部增加的跨高站位误标为参数化叶中，也不插值或人为错开重合叶型；四类叶片与轮毂、机匣及各叶排子午包络同图展示。
- 离心叶型由笛卡尔 PCA 投影改为轴对称叶片—叶片等角展开坐标 `M=∫dm/r, θ`，随后仅做前缘—尾缘刚体对齐和弦长归一化，避免任意平面投影改变叶型弯度与厚度；涡轮继续使用真实轴向—周向平面上的叶根、叶中、叶尖截面。
- Web 图库根据条目标签区分二维截面/子午面与完整三维交互几何，二维条目不显示 Three.js 切换按钮；API 回退路径保留后端提供的二维、三维名称。
- 使用现有压气机和涡轮 `geomTurbo` 真实资产完成图片生成与人工检查；压气机四类叶片均为 2 个展示截面，涡轮静子/转子均为 3 个真实截面。绘图与前端定向回归 `21 passed`，可视化路由/SSE 定向回归 `39 passed`，完整 SSE 合同 `35 passed`；JavaScript 语法和相关 Python 编译通过，未启动任何商业求解器。

## 2026-08-31：总体生成模型替换为六条件局部 FM-CFG 原型

- 总体生成链改用 `prototype_local_20k` 的六条件模型：飞行高度、马赫数、燃料低热值、目标推力、压气机进口实际流量和燃烧室出口总温；模型一次生成 10 个自由设计参数，并按原型契约回填燃烧室出口总温和零轴功提取比例，形成总体求解器需要的完整 12 维设计输入。
- 默认原型目标更新为高度 `10000 m`、马赫数 `0.8`、燃料低热值 `43080 kJ/kg`、推力 `413.10980797848873 N`、压气机进口实际流量 `0.88 kg/s`、燃烧室出口总温 `1115 K`；输入校验同步限定为新原型训练范围。
- 设计点求解新增压气机进口实际流量提取及相对误差，燃烧室出口总温作为硬条件校验；排序以“推力相对误差＋压气机进口实际流量相对误差”为主指标，主指标相同时以 SFC 为次级指标，不再使用旧的推力/SFC 归一化加权分数。
- 总体对话任务规划、性能表、排序解释、工具描述、工作区提示和 README 均同步为六条件及新排序口径；总体向压气机、涡轮和燃烧室派生目标改用新方案的物理值与训练边界。
- 在 `langgraph_agent` 环境以新模型和真实 0D 求解器生成并计算 10 个方案，10 个设计点全部收敛。排名第一方案推力 `412.261341740762 N`（相对误差 `0.205385%`）、压气机进口实际流量 `0.878230026548 kg/s`（相对误差 `0.201133%`）、SFC `0.135138937492 kg/(h·N)`，双目标误差和 `0.406519%`；燃烧室出口总温硬条件满足。
- 定向合同、启动与前端测试 `82 passed`；全仓库回归 `1406 passed, 9 skipped`，跳过项均为当前 Windows 账户无符号链接权限，唯一警告为第三方 `trustcall` 的 LangGraph 旧导入。本轮未启动 CFX、NUMECA、Fluent、结构或特性线求解。

## 2026-08-31：压气机与涡轮交互几何隐藏坐标参考线

- `centrifugal-assembly-v1`、`turbine-assembly-v1` 与燃烧室装配场景统一只渲染部件几何，不再添加 Three.js 坐标轴和背景网格；模型网格、坐标、实例周期数及相机交互均未改变。

## 2026-08-31：总体派生需求改为部件真实仿真输入契约

- 总体目标桥新增 `component_simulation_boundaries`、`component_simulation_controls` 和边界来源字段；完整循环站位 `component_interfaces` 继续保留用于内部追溯，不再直接作为工作区的仿真输入展示。
- 压气机与涡轮统一只展示实际 CFX 需要的四项设计点边界：进口总温、进口总压、出口静压和转速；流量、出口总温/总压、马赫数等完整站位信息不再混入求解器边界卡片。
- 燃烧室展示当前 Fluent 固定工况需要的空气/燃料质量流量、操作压力、两路入口温度和燃料低热值，并把 100 轮、30 核单列为求解运行设置；页面明确说明固定工况来源及低热值继承总体方案。
- 总体工作区、三个部件工作区和只读对话回答共用同一字段口径；保存于旧版本的会话可从原始进出口站位和燃烧室固定工况自动投影，无需重新设计或迁移会话文件。
- `langgraph_agent` 环境完成字段投影、工作区传播、只读对话、会话和前端契约扩展回归：`301 passed`，另有定向回归 `68 passed`，唯一警告为第三方 `trustcall` 的 LangGraph 旧导入。
- 1600×1000 隔离浏览器恢复旧总体会话并依次切换总体、压气机、涡轮和燃烧室：全部目标/边界/运行设置可见，共享聊天消息数不变，部件选择器同步，控制台无异常。测试未启动 NUMECA、CFX、Fluent、结构或特性线；临时浏览器配置和脚本均已清理，网页继续运行于 `http://127.0.0.1:5002`。

## 2026-08-30：燃烧室多方案生成、连续对话与 Web 恢复修复

- 燃烧室设计入口支持按自然语言请求生成 `1–10` 个互不重复候选，批次内保存全部方案、当前方案和几何参数；请求 0 个或超过 10 个时返回明确校验错误，不再静默退回单方案。
- 参数、方案数量、选择、比较和实际性能追问全部改为读取已有燃烧室工作区，不再误触发重新设计；“它的参数呢”等省略式追问承接当前方案，显式点名燃烧室时可从总体、压气机或涡轮工作区自动路由回来。
- 支持复合对话按顺序执行，例如“生成5个并全部可视化”“选择方案2并可视化”“固定工况仿真并回答实际性能”；仿真只在用户明确要求时进入固定设计点，并强制使用 30 核、最多 100 轮。
- 多方案几何为每个用户方案传递独立 `scheme_index`，消除同一批次运行标识冲突；会话恢复只载入最近一次成功燃烧室可视化批次，避免设计预览和旧批次混入当前图库。
- Web 工作区新增全部候选参数表、当前方案高亮、中文孔排字段和正确的多方案图库；恢复后候选数量、当前选择、图片标签和聊天连续性保持一致。
- 定向回归共 `99 passed`，JavaScript 语法检查与 Python 编译通过。真实 Web/API 验收完成 5 候选生成、5 套完整几何、方案选择/比较/省略式追问/只读性能查询/跨工作区意图路由和单方案复合选择可视化；浏览器切换燃烧室→涡轮→燃烧室时聊天消息数保持 37，控制台 0 异常、无页面横向溢出。
- 本轮未启动 Fluent 或其他商业求解器；固定工况仿真参数及多方案结果归属通过隔离工具替身验证。验收后永久清理三个专用测试会话及 `178,924,754` 字节测试产物，网页继续运行于 `http://127.0.0.1:5002`。

## 2026-08-30：欢迎界面改为整机总体入口

- 首次打开和新建会话默认进入总体工作区，不再以压气机作为新会话起点；恢复已有会话时仍保留最近使用的部件工作区。
- 欢迎卡片改为“总体设计 → 压气机设计 → 燃烧室设计 → 涡轮设计”的整机协同流程，明确总体完成后向三个部件传递设计目标和进出口条件，并继续使用一个共享对话框。
- 四个设计入口均可点击：页面先切换右侧对应工作区，再填入包含明确部件意图的建议问题；总体入口标记为推荐起点。
- 新欢迎界面支持中英文和窄屏单列布局，并补充前端资产合同测试，锁定总体默认入口、四部件入口与新建会话归位行为。
- Node.js 语法检查通过；前端与意图路由定向回归 `57 passed`，最终前端资产回归 `14 passed`。无痕浏览器实际验证四入口点击、工作区同步、提示填充、中英文、新建会话清空输入框以及 700/390 px 响应式布局，控制台无异常或失败资源。

## 2026-08-30：修复总体多部件需求只读问答

- 总体工作区直接询问多个部件的设计需求、进出口或接口条件时，改为读取当前方案已有的 `target_bridge`，不再落入通用帮助回复，也不会重新生成总体方案或启动求解器。
- 回答仅包含用户明确点名的部件；未点名具体部件时才列出压气机、涡轮和燃烧室全部需求，并明确当前复用的总体方案编号。
- 逐轮意图路由改为单一明确子部件优先：即使用户同时说明目标或边界来自“当前总体方案”，也会进入该子部件智能体；只有同时点名多个子部件时才交由总体智能体汇总。
- 涡轮“生成方案并展示预测性能/参数”不再被已有结果查询抢占；设计请求中的“不要 CFD/优化/结构/特性线”统一按否定语义过滤，燃烧室设计请求中的仿真和优化否定也不再误触发对应动作。
- 涡轮设计在运行目录原子发布前读取排序候选表，避免发布后旧工作路径失效导致 Web 显示“生成 0 个候选”；成功任务同时清除该工作区上一轮遗留的错误状态。
- 涡轮独立代理优化从自然语言读取算法、种群大小和迭代代数，不再无条件覆盖为 PSO/40 个体/30 代；未明确配置时仍保持原默认值。
- 否定语义支持同一分句内的并列列表，例如“不要启动 NUMECA、CFX、仿真、后处理或结构分析”会过滤全部被否定任务；句号及“然后/随后/但是/而是”等显式转折或后续标记结束否定作用域。
- 涡轮或燃烧室已有有效设计时，前置设计检查不再把上一轮遗留的错误字段误判成本轮失败；新操作成功后会清除旧错误，可继续评估、优化或几何可视化。
- 浏览器实际验证单一聊天容器、四工作区无刷新切换、总体到涡轮只读意图自动路由、压气机 `11/11/23/65` 与涡轮 `15/27` 全周实例、燃烧室连续表面网格、部件独立显隐、会话恢复、中英文切换以及 1440 至 390 px 响应式布局；未发现脚本异常或失败资源。
- 在 `langgraph_agent` 环境完成排除外部几何程序、NUMECA、CFX、Fluent、结构、特性线、外部模型与真实全链的全仓库回归：`1388 passed, 9 skipped, 2 deselected`，无失败；9 项仍仅因当前 Windows 账户不能创建符号链接而跳过。本轮没有新增商业求解器进程。
- 新增按部件组织的 `docs/BugLog.md`，记录本轮已通过场景、待处理缺陷和人性化改进项；Git 忽略规则仅放行该日志与开发日志，不放行其他本地文档。

## 2026-08-30：统一多部件对话、逐轮意图路由与总体接口传递

- Web 改为单一共享对话会话：总体、压气机、涡轮和燃烧室不再各自创建聊天记录；右侧工作区仍按部件独立保存设计、仿真、几何和产物状态，手动切换工作区不会清空或追加聊天消息。
- 每轮请求由后端确定性意图识别先判断总体/压气机/涡轮/燃烧室，再加载对应子工作区并进入相应子智能体；显式部件词优先，多部件问题交给总体，省略式追问继承上一轮语境，等待用户确认时短回答继续交还原提问智能体。前端收到实际路由后自动同步右侧工作区。
- 总体方案完成或切换后，将当前方案派生的三部件设计目标及热力设计点入口/出口状态写入各自工作区；接口值来自总体求解器的真实站位结果，并保留来源总体运行和方案编号。只读查询设计需求、边界条件及“它的出口条件呢”等追问不调用 LLM、不启动工程程序。
- 总体对话完善多方案数量、方案选择/比较、12 项循环参数、设计点性能、单位换算、目标修改、SFC 解释、任务规划和结果复用；查询已有结果不再生成新运行，也不隐式启动 GA/PSO。Web 同时展示全部候选、当前方案、三部件需求和进出口条件。
- 子工作区新增总体继承需求卡片；已有旧部件设计时继续保留原设计表，并明确提示总体需求已变化、旧设计/仿真尚未更新。三栏页面补充 1100/900/760 px 响应式布局，浏览器实测 700、800、1041、1280、1440 px 均无页面级横向溢出。
- 真实共享会话完成总体→燃烧室→总体→压气机→省略式追问及方案切换验证，路由响应均复用原总体运行，典型只读需求查询耗时约 0.13–0.23 秒；浏览器验证单一聊天容器、四工作区切换聊天条数不变、自动路由切换、3 个总体候选、12 项参数和 3 个部件接口卡片全部正确。
- 最终在 `langgraph_agent` 环境完成非外部求解器全仓库回归：`1378 passed, 9 skipped, 2 deselected`，无失败；9 项仍仅因当前 Windows 账户不能创建符号链接而跳过。本轮未启动 NUMECA、CFX、Fluent、结构求解器或特性线。

## 2026-08-30：燃烧室交互几何隐藏坐标参考线

- `combustor-assembly-v1` 交互场景仅渲染燃烧室几何，不再添加 Three.js 坐标轴和背景网格；压气机、涡轮及其他三维结果继续保留原有参考线。

## 2026-08-30：修复燃烧室几何预览三角面断裂

- 燃烧室 STEP 预览不再通过等距抽取并丢弃三角面限制 JSON 大小，避免完整曲面被人为挖出大量孔洞。
- 当原始面数超过预览上限时，改为按面数比例增大 Gmsh 网格尺寸并对完整 CAD 表面重新剖分；最终静态图与交互 JSON 共用同一套连续索引网格。
- 使用现有 `scheme_01` 真实 STEP 验证，完整重构网格为 29,408 个三角面，源网格面数与预览面数一致；燃烧室预览定向回归 `2 passed`。

## 2026-08-30：统一涡轮任务规划、多方案对话与几何会话恢复

- 涡轮工作区新增确定性的任务规划与顺序执行能力，支持设计、评估、优化、完整几何、CFD、状态和结构强度复合指令；每一步发送规划/调度动态，不再绕过任务规划直接执行单一工具。
- 自然语言路由增加否定语义和上下文查询：明确“不要仿真”“不要优化”时不会误启动 CFD/PSO；已有方案的实际性能、代理预测和66维参数追问不再重新设计，并明确区分设计目标、代理预测与 CFD 实际性能。
- 涡轮设计按用户指定数量生成并返回全部排序候选，Web 工作区展示各方案预测流量、总压膨胀比和百分数等熵效率；支持通过“选择方案N”切换当前66维方案，评估、几何和 CFD 均承接所选方案。
- 普通涡轮 CFD 和整机串联中的涡轮 CFD 均关闭隐式优化，独立工作区接收当前 `params_66d`；只有任务规划明确包含优化时才先优化再仿真。结构分析严格绑定最近的涡轮仿真运行，切换或优化方案后清除旧方案 CFD 性能，避免串用设计运行或其他方案结果。
- 涡轮几何事件统一为 `visualization_start` / `visualization_image`，携带方案、批次、图片和场景 JSON；会话恢复按相同运行编号和同名文件配对 PNG/JSON，切换部件后继续保留二维/三维选择。
- 新增真实中文对话、否定语义、复合任务、多方案选择、当前方案 CFD、结构运行绑定、SSE 和几何场景恢复回归；定向验证共 `75 passed`。最终全仓库回归 `1360 passed, 9 skipped`，无失败；跳过项均为当前 Windows 账户不能创建符号链接的既有环境限制。使用正式 FM-CFG/代理模型完成3候选真实设计验证，得到3个排序方案、每个66维且排名1参数与选中方案一致；未启动 NUMECA、CFX 或结构求解器。

## 2026-08-30：修复总体多方案、任务规划与性能追问

- 总体工作区现在会从“生成 5 个总体方案”等自然语言中提取候选数量并原样传给总体生成工具，不再固定使用 10 个候选；返回数据同步记录候选总数、有效设计点数和排序结果。
- 总体设计执行前新增可见的确定性任务规划，明确展示“候选生成 → 设计点热力计算 → 推力误差/SFC 排序 → 全部方案发布”，并明确该流程不启动 GA、PSO 等参数优化器；整机串联与总体可视化也提供对应规划。
- “这个方案的实际性能是多少”“最终性能”等追问改为读取本会话最近一次总体设计或整机串联结果，不再误判为新设计、不再创建重复运行；总体设计完成回复直接列出各方案实际推力、推力偏差、SFC、单位流量推力和涡轮膨胀比。
- 总体方案预览由单一最佳参数表改为多候选性能表，按综合排名展示全部有效与无效候选，并保留原始候选编号、目标条件和有效方案计数；会话恢复后继续显示同一批多方案结果。
- 定向回归通过：Python 编译、浏览器脚本语法检查以及总体路由/Web/前端资产测试共 `58 passed`，无失败。

## 2026-08-30：总体到三部件串联流程与真实整机复测

- 新增 `whole-engine-pipeline-v1` 整机编排：总体方案完成后，按压气机设计/评估/完整几何/CFD/结构、涡轮设计点流水线/结构、燃烧室目标驱动生成式设计/固定设计点 Fluent、总体汇总的固定顺序执行；每一步继续通过既有 ToolSpec、RunManager、Artifact、SSE、取消和检查点机制，不执行特性线。
- 增加 `overall-component-calibration-v1` 目标桥，将总体模型输出按已验收参考点映射并限制在压气机与涡轮生成模型训练范围内；当前总体参考点映射回原始离心压气机目标 `IsEff2=0.754687190055847 / MassOut=0.879786372184753 / PressRatio=4.68271732330322` 和涡轮目标 `0.8628 kg/s / 2.073 / 0.8743`，燃烧室固定 CFD 继续使用 `0.17 kg/s` 空气、`0.0032 kg/s` 燃油与总体低热值。
- 真实串联首次运行暴露并修复三个接口根因：压气机直接串联调用显式复用确定性的版本化设计任务 ID；Gmsh 在 Flask 工作线程初始化时关闭仅主线程可用的 SIGINT 处理器；涡轮结构从统一发布目录 `result/turbine_simulation` 读取 `.geomTurbo` 与 `.res`，不再假定旧 `result/bundle`。
- Fluent 的 PID 作用域 `.trn` 与清理脚本在进程结束后自动归位至当前燃烧室运行目录，避免真实仿真污染仓库根目录；本轮遗留转录文件已删除，运行数值和正式产物继续保留。
- 在总体会话 `acceptance_whole_engine_final` 以 `10000 m / Ma 0.8 / 43080 kJ/kg / 425.982 N` 完成真实整机复测，整机汇总运行 `r_e5fcd22b6ce2020d`，全部 11 个阶段为 `success`。压气机得到 `MassOut=0.8769 / PressRatio=4.682 / IsEff2=0.7564`；涡轮得到 `0.8807 kg/s / 2.064 / 0.8819`；燃烧室 `scheme_02` 得到总压损失 `4.2563746%`、温升 `645.7261 K`、质量不平衡 `6.3510e-5%`，显热通量不可用时燃烧效率继续明确标为未评估。
- 压气机 CFX、涡轮 CFX 与燃烧室 Fluent 均使用 30 核并恰好执行最多 100 轮；两套结构求解也使用 30 线程。特性线执行标记为 `false`，未启动任何真实特性线工况。
- 最终在 `langgraph_agent` 环境完成全仓库回归：`1347 passed, 9 skipped`，无失败；9 项仍仅因当前 Windows 账户不能创建符号链接而跳过。Web 保持运行于 `http://127.0.0.1:5002`，真实整机会话与产物保留供页面查看。

## 2026-08-30：整机迁移验收、兼容修复与交付清理

- `WYT-Engine` 分支完成总体、离心压气机、涡轮和燃烧室的统一 Web/LangGraph 接入；涡轮 CFX 与燃烧室 Fluent 均锁定 30 核、单工况最多 100 轮，压气机、涡轮、燃烧室按既定顺序完成真实单点验收，未执行真实特性线。
- 修复旧会话检查点缺少 `component_id` 时的压气机会话恢复、整机模型扩展模块加载对 `sys.path` 的污染、涡轮包循环导入、大小写模块名和迁移清单兼容问题；同步更新多部件 Web API、SSE、组件注册和产物契约。
- 在 `langgraph_agent` 环境完成全仓库回归：`1342 passed, 9 skipped`，无失败；9 项仅因当前 Windows 账户不能创建符号链接而跳过。生产源码静态扫描未发现迁移源项目路径、运行时源项目包导入、旧 `params_21d` 或禁止公开的内部生成器标识。
- 删除可重建的 `dist/` wheel、根目录 Fluent 临时转录文件和源码内与 `var/assets/turbine/mesh` 哈希一致的重复网格模板；最终清空 `var/runtime` 中约 7.7 GB 运行结果、诊断文件及会话数据库，模型和商业求解资产继续完整保留在 `var/assets`。

## 2026-08-29：整机多部件智能体迁移（WYT-Engine）
- 从 `WYT-Compressor` 建立 `WYT-Engine` 分支，保留已完成的离心压气机链，开始将 `engine-sim` 的总体、涡轮与燃烧室能力迁入现有 Web/LangGraph/任务/产物架构。
- 模型、几何、CFD 和结构资产已分类迁入 `var/assets/{performance,turbine,combustion}`，运行时不再依赖外部 `engine-sim` 路径。
- 本机验收配置统一为 CFX/Fluent 21.2、NUMECA 17.1、30 核；CFX 与 Fluent 真实验收最多执行 100 轮，有可解析结果即继续后处理，收敛状态独立如实记录。
- Web 工作区统一增加总体、压气机、涡轮、燃烧室切换；仿真监控和结果展示按部件筛选，沿用同一会话、任务、SSE、Artifact 和取消机制。总体工作区展示指定整机剖面图，并以高度 `10000 m`、马赫数 `0.8`、低热值 `43080 kJ/kg`、推力 `425.982 N` 完成目标点验收：10 个方案、10 个设计点、9 个有效点、17 项产物。
- 压气机沿用离心 22 维生产链并完成真实设计点验证；NUMECA、CFX 30 核、三域后处理及结构链均可运行，真实特性线按要求未执行。
- 涡轮迁入 66 维目标驱动设计、二维/三维几何、NUMECA/CFX、三域后处理和结构强度链。真实 CFX 使用 30 核完成 100 轮，得到流量 `0.869 kg/s`、总压膨胀比 `2.073`、等熵效率 `0.8771`；该阶段结果可用，但按严格判据仍未达到性能历史稳定要求。真实结构链完成 154333 节点、34560 单元和 15492 个 CFX 表面温度样本，原生应力仅按 `solver_raw` 保存，不推断单位或安全裕度。
- 修复涡轮优化候选几何不合格时回退目标驱动候选、CFX-Pre 21.2 的 `-batch`/会话模式兼容、任务局部 CCL 版本归一化、后处理 dataclass 序列化、CFX 导出时 Conda HDF5 DLL 隔离，并将结构程序 OpenMP/MKL 核数固定为 30。
- 燃烧室以“目标驱动生成式设计”接入十套候选几何和固定 Fluent 设计点，不提供结构流程。真实 `scheme_05` 算例使用 30 核恰好续算 100 轮，生成 4420186 单元 case/data、151574 节点 Tecplot 流场和完整报告；总压损失 `4.256%`、总温升 `645.73 K`、质量不平衡 `6.35e-5%`。连续性残差末值约 `4.14e-3`，因此仅声明阶段结果可用；固定非预混算例的 Fluent 显热通量报告为零，燃烧效率明确标为未评估，避免输出伪造的零效率。
- 修复 Fluent 21.2 命名表达式表的 `pick-a-real` 位置差异：流量取第 4 项、压力/温度取第 3 项、热流取第 5 项；任务本地适配源资产而不修改大型资产目录。生产源码静态扫描已无迁移源路径、源项目包导入、旧 `params_21d` 或旧项目品牌残留。


## 2026-08-27：修复压气机状态、运行身份及后处理展示问题

- CFD 与结构状态查询增加设计任务、方案和版本的精确绑定，不再从同一会话中误取其他设计版本；发布成功但工程域结果为 `partial` 时，页面与智能体状态仍明确显示部分完成。
- 结构后处理 Viewer 从当前结构结果中的 `geomTurbo` 或发布清单读取叶轮真实周期数，替换固定 16 叶片；当前离心几何按 11 个叶轮周期显示，并同步约束页面滑块和渲染接口上限。
- 激波、泄漏流及其拟合线保留来源计算域，并分别按叶轮 11、径向扩压器 23、轴向扩压器 65 的周期数生成全周叠加，不再套用单一叶片数。
- 优化运行使用正式 `design_task_id + scheme_index + design_version` 作为工程运行身份；仅用于输出文件命名的时间戳 `task_id` 不再污染设计版本归属。
- 几何生成显式区分“多方案 CSV”和“单版本 CSV”：多方案索引越界立即报错，不再静默回退到第一行；版本化单行 CSV 仍正确映射到其指定方案。
- Web、Viewer 及设计/评估/优化/CFD 结果中的三项性能展示统一为 `流量 → 总压比 → 等熵效率`，底层字段继续使用 `MassOut / PressRatio / IsEff2`。
- 在 `langgraph_agent` 环境完成全仓库回归：`1341 passed, 9 skipped, 1 deselected`。9 项跳过均因当前 Windows 账户不能创建符号链接；唯一主动排除项是工作区已有 `dist/` 目录触发的源码检出整洁性检查。本轮未调用 NUMECA、CFX 或结构商业求解器。

## 2026-08-26：修复离心 CFD 后处理全周叶片数量

- CFD 流场解析器在继续提供合并网格用于分析的同时，保留 `impeller / diff_rad / diff_ax` 三个计算域的独立网格身份；发布清单及 Viewer 会从当前方案 `geomTurbo` 读取真实叶排周期数，不再使用轴流查看器遗留的固定 16。
- 流场 Viewer 按域分别构造全周：叶轮 11 个周期（对应 11 个主叶片和 11 个分流叶片）、径向扩压器 23 个叶片、轴向扩压器 65 个叶片；CFD 页面移除不符合三域离心结构的统一 `1–16` 叶片数量滑块，并展示当前几何的实际数量。
- 使用当前方案 1 的真实 10%、50%、90% span 三域后处理文件验证周期识别；50% span 实际渲染单元数分别为叶轮 `184448`、径向扩压器 `115299`、轴向扩压器 `564135`。Viewer 与工程运行生命周期定向回归为 `76 passed, 1 skipped`，跳过项仍仅为当前 Windows 账户缺少目录符号链接权限。

## 2026-08-26：修复设计完成后方案参数未即时显示

- 设计完成 SSE 与多任务设计结果事件现在会在重新读取方案版本后立即渲染方案预览，使长流程在进入评估、可视化或 CFD 阶段时即可显示完整的离心压气机 22 维设计参数，不再等待整个对话请求结束或依赖手动刷新页面。
- 本次修改仅涉及浏览器端方案预览刷新，不重启后端，也不改变正在运行的 CFD 任务和工程产物。

## 2026-08-26：修复后台网页启动 CFX 的标准句柄

- 为外部命令契约增加显式 `discard_output` 模式；CFX 轮询求解不再继承可能失效的网页服务 `STDOUT/STDERR`，而是使用独立可写的 `DEVNULL` 句柄，同时继续由原生 `.out` 文件承载完整求解记录，避免使用 `PIPE` 阻塞长时间求解。
- 从 CFX `.out` 尾部提取去除本机路径的 Fortran 严重错误及内部组件返回码；网页任务失败信息现在可同时显示内部原因和外层 `cfx5solve` 返回码。
- 增加命令句柄隔离、CFX 错误提取及 Web 求解错误传播回归测试，覆盖无控制台后台启动暴露的失败模式。
- 在 `langgraph_agent` 环境完成两组定向回归，共 `166 passed, 1 skipped`；跳过项仅为当前 Windows 账户缺少目录符号链接权限，与 CFX 修复无关。
- 按用户要求清理相对原始 `HEAD` 新增的独立 `tests/integration/test_centrifugal_replacement.py`；原项目测试目录及已有测试中的离心契约更新继续保留。

## 2026-08-26：归位离心参数契约并完成 30 分区单点验收

- 将离心压气机 22 维参数契约及参数范围 CSV 归入现有 `src/engine_agent/engineering/compressor/contracts/`，删除额外的 `src/engine_agent/compressor_contract/` 目录，并同步源码导入、测试导入和 wheel package-data 配置。
- 为遵守现有分层边界，在 `agents/state.py` 中维护智能体侧只读参数投影，由单元测试锁定其名称、顺序和边界必须与工程层唯一契约一致；智能体层不反向依赖工程实现层。
- 在 `langgraph_agent` 环境中以原始目标 `IsEff2=0.754687190055847`、`MassOut=0.879786372184753`、`PressRatio=4.68271732330322` 执行真实单设计点流程，所有 dry-run 开关关闭，CFX 并行分区数显式设为 30。
- FM-CFG 设计、离心 ViT 评估、`blade3d_cen.exe` 完整几何、全周整机可视化以及 `Blade_DTrans.exe → Blade_mesh.exe → Solve_3D20.exe` 结构链均真实成功；几何实例数为 `11/11/23/65/1/1`。
- 使用 `compressor_sim_v1/.env` 中的本地 NUMECA/CFX 可执行文件路径。NUMECA 真实生成三域 CGNS，文件大小为 `56,008,704` 字节；原项目默认分区数 25 在本次验收中被明确覆盖为 30。
- 按用户要求不执行任何许可证预检查，直接调用本地 CFX。真实运行发现并修复 CFX-Pre 21.2 不接受 `-cgns` 的问题，命令统一为 `cfx5pre.exe -batch <session.pre>`。
- CFX Solver 使用 30 个并行进程正常结束至第 605 次迭代并生成有效 `.res`。当前残差判据评估为 `not_converged`，但收敛门控配置关闭，因此按现有工程策略保留结果并继续后处理，不将其误报为已满足严格残差阈值。
- 真实 CFX-Post 首次暴露 `Wall Distance` 在该结果中不存在；恢复原离心项目默认导出变量后，10%、50%、90% span 均成功输出，每个文件同时包含 `impeller`、`diff_rad`、`diff_ax` 三个数据块。后处理现在会清除旧输出，并识别“返回码为 0 但批处理语义失败”的情况，防止旧文件造成假成功。
- Viewer 流场解析器由“只读取第一个数据块”改为在一个 span 内合并三个离心计算域，并对节点及面索引做分块偏移和全局上限校验。真实三个 span 分别加载 `30,667 / 31,469 / 30,988` 个点。
- 全仓库回归为 `1337 passed, 9 skipped`；跳过项均为当前 Windows 账户不能创建符号链接的权限型测试。发行 wheel 审计通过，共 226 个条目，包含离心 22 维 CSV 与新模型/几何/CFD 模块，不包含旧轴流模型模块或本机大型资产。
- CFX 原生后处理性能为 `IsEff2=0.7564`、`MassOut=0.8648`、`PressRatio=4.677`。真实特性线按用户要求未执行；验收证据位于 `var/runtime/validation/task_20260826_100731_acceptance_30core.json`。

## 2026-08-25：将轴流压气机生产链替换为离心压气机

- 保留 Web/API、LangGraph 智能体、11 个工具入口、工程任务、版本、Artifact、SSE、监控和取消机制，替换内部压气机实现。
- 建立唯一的 `centrifugal-22d-v1` 参数契约：`span=0` 为叶根/轮毂截面，`span=1` 为叶顶/机匣截面，每个截面 11 个参数，共 22 维，不含中间截面变量；旧 21 维输入被显式拒绝。
- 会话、设计版本、优化记录和工程任务统一使用 `params_22d`；FM-CFG、离心 ViT 及 GA、DE、PSO、ES、ISRES、LLM 优化统一使用离心边界与 `IsEff2 / MassOut / PressRatio` 原生字段。
- 几何链生成参数 CSV、参数 JSON、采样文件及 `design_para2d_span.json`，调用 `blade3d_cen.exe` 输出毫米制、缩放系数 1.0 的完整 `geomTurbo`。
- 几何可视化升级为 `centrifugal-assembly-v1`，覆盖主叶片、分流叶片、径向扩压器、轴向扩压器、hub 和 shroud；采用基础网格和周期旋转实例，提供六类部件独立显隐、聚焦、整机视角恢复和半透明机匣。源数据不含蜗壳，因此不虚构蜗壳。
- CFD 链迁移为 `impeller / diff_rad / diff_ax` 三域 NUMECA/CFX 流程，每个任务使用私有 TRB、DEF、CCL、初始场和结果目录；后处理固定覆盖 10%、50%、90% span。
- 特性线保留双方向并行、方向内串行续算、有效点复用和压力边界自适应，仅纳入 dry-run 与自动化测试。
- 结构链替换为 `Blade_DTrans.exe → Blade_mesh.exe → Solve_3D20.exe`，写入前将 61000 rpm 转为 rad/s，不推断求解器未声明的应力单位或安全裕度。
- 模型、几何、CFX 和结构资产迁移至 `var/assets/compressor/`；生产源码不导入 `compressor_sim`，也不硬编码源项目路径。大型模型与二进制继续由 Git 忽略。
- 修复真实整机预览中的孤立三角形尖刺伪影，静态图改用连续曲面并优先绘制透明流道。
