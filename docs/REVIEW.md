# 既有测试失败清理验收（2026-11-16）

本轮按用户要求修复测试替身和过时断言，并移除GA/PSO固定种子搜索快照。没有修改业务实现，也没有通过新增skip/xfail绕过断言。下方原有22项失败的记录属于历史基线，当前状态以本节为准。

| 原失败数 | 范围 | 当前验证要求与处理 |
| --- | --- | --- |
| 4 | 结构发布3项、性能投影1项 | 结构替身补可选rotation_speed，实际执行发布成功/发布失败恢复/结果落位检查；性能投影使用完整Settings，仍要求CFD原始数据不被演示投影覆盖 |
| 2 | 涡轮默认值、优化目标 | 未指定核数/迭代数由请求配置提供，既有真实入口测试验证显式参数优先；效率为单侧下限且继续最大化，流量/膨胀比为双侧约束，并验证偏离目标的反例 |
| 2 | 批处理上下文 | 子线程继承本次实际绑定的runtime与execution，使用请求Settings；离开绑定后ContextVar复位 |
| 1 | CFD失败短路 | 网格失败保留诊断，不计入完成步骤，solve/post不得被调用 |
| 3 | 非法追问分类 | 显式deep模式，真实执行分类结果校验，非法JSON/非布尔值继续原任务；相邻模型异常/取消/切任务测试也要求确实调用替身模型，fast模式仍禁止调用模型 |
| 2 | 前端切工作区/切会话 | 切部件保留共享对话SSE与协作历史，切会话清理；同步静态边界断言，并加强既有真实JS场景中的SSE、消息清理及视图重置检查 |
| 1 | 运行中恢复 | 支持只读200响应，恢复前后内存对象、会话内容、checkpoint和运行轮次不得改变 |
| 2 | 重启恢复 | 验证冷启动读取持久checkpoint与会话，返回正确历史和等待续接信息；读操作不改变checkpoint、轮次或会话内容，不再依赖立即创建内部Web缓存 |
| 1 | Web路由 | 验证六个蓝图与注入对象，新增配置入口的归属和GET/PATCH方法；完整路由集合继续由既有route golden检查 |
| 2 | 工具schema与SSE golden | 工具仅同步两处“文件检查不等于环境预检”的说明，参数结构未变；SSE补timestamp且验证真实传输保留生产者时间 |
| 1 | GA/PSO seeded golden | 按用户要求移除搜索轨迹断言及对应数据，保留同一用例中的参数往返、指标归一化与奖励数学golden；算法实现未改 |
| 1 | 根目录白名单 | 保留检查；工作区已有output/playwright目录，不在允许根目录集合内，本次未删除目录或放宽白名单 |

验证过程：定向48个不同用例通过；中间修正一次测试配置参数错误。首次全仓尝试发现两份JSON的CRLF格式问题，已中止该轮并改为仓库要求的LF，canonical JSON定向1项通过，随后重新执行完整非外部全仓。

最终完整运行命令为 `C:\Users\DTRC-ZXL\miniconda3\envs\turbo-agent\python.exe -B -X utf8 -m pytest -q`，结果：**2149 passed、1 failed、6 skipped、3 deselected、1 warning，192.90秒**。相较原2128通过的基线，20项测试维护问题已通过，原GA/PSO混合用例保留的数学部分也通过；未新增测试用例或跳过标记。

- 唯一失败：`tests/contract/test_release_boundaries.py::test_checkout_root_contains_no_cache_legacy_or_machine_local_assets`。本地根目录已有 `output/`，其下为一个空的 `playwright/` 子目录；该顶层名称不在白名单。未删除本地目录，也未改变测试边界。
- 6项跳过：设计发布链接目录保护1项、RunManager发布链接产物保护1项、runtime/legacy目录越界保护2项、会话文件链接保护1项、存储清理链接保护1项。均在创建符号链接时因本Windows账户权限不足跳过，包含WinError 1314；这些场景仍属未完成验证。
- 3项deselected：入口主动排除external_assets；`tests/external`目录本来不纳入本次非外部基线，不将这些项目计入6项跳过。1项warning来自trustcall对LangGraph Send的弃用导入。
- 完整日志：`tmp/test-contract-refresh-20261116/full-pytest.txt`；中止尝试：同目录 `interrupted-pytest.txt`。全仓后仅更新文档，未改代码或再跑完整全仓。

边界：仅使用turbo-agent、临时数据、受控替身及真实本地Python/JS组件；不执行真实LLM、模型权重或商业求解器。Windows符号链接权限用例仍保留，未通过修改账户权限或跳过条件回避验证。

---

# 三项新增审查缺陷修复验收（2026-11-16）

## 当前状态

用户随后批准实施三项修复。**CR3-01～03 均为 FIXED**，下方 OPEN、旧行号和探针输出保留为修复前证据，当前状态以本节为准。前两轮10项修复保持不变；本次未扩入原有22项测试失败。

| 编号 | 修复行为 | 验收证据 |
| --- | --- | --- |
| CR3-20261116-01 / P1 | 完全访问模式保存成功后才更新内存、sessionStorage和图标；同会话保存串行，期间禁用切换与发送并保留草稿；恢复状态使旧响应失效，finally不误解禁新会话或运行中聊天 | 真实JS验证409/网络失败、重复点击、成功开启/关闭后的请求值、同会话恢复与跨会话迟到成功/失败；既有跨会话回归及真实保存API合同通过 |
| CR3-20261116-02 / P2 | 有效快照恢复终态后调用现有后台展示刷新与pollBackgroundTasks，沿用既有轮询并发保护/重试/停止规则 | 真实progress.js与background_tasks.js联合执行：初始空任务、POST断网、直接终态及running→终态；运行卡、等待确认/reply及完成结果可见；无重复主POST/并行查询/多余计时器，旧会话和404保持隔离，模式保存期间不解禁发送 |
| CR3-20261116-03 / P2 | 预检按请求Settings优先runtime，仅补齐未显式提供的cores/iterations；Journal与effective_inputs消费同一payload | 6场景覆盖runtime12/80、请求8/60、显式4/20、单字段覆盖及显式旧默认24/10；真实Journal参数一致，禁止写文件、创建Run及启动进程 |

## 验证结果

- 新增9个回归用例均通过；先在修复前确认对应失败，再验证修复。定向批次为前端4 passed、恢复/任务面板8 passed、预检14 passed；补入成功发送断言及保存API合同后2 passed（其中1项与前端批次重叠，不累加为独立用例）。
- 最终仅执行一次非外部全仓：`turbo-agent python -B -X utf8 -m pytest -q`，**2128 passed、22 failed、6 skipped、3 deselected、1 warning，186.88秒**。与修复前2119 passed相比新增9项通过；逐项比较失败nodeid，22项完全相同，无新增失败。
- 6项跳过仍为本Windows账户符号链接权限限制；warning仍为trustcall的LangGraph Send弃用导入。未修改旧测试合同、数值golden或本机output目录。
- 全仓日志保存在忽略目录 `tmp/review-977514a/fixes-pytest.txt`，修复前失败清单为同目录 `baseline-summary.txt`。全仓后只更新文档，没有再改业务代码或重复全仓测试。
- 独立只读diff复核未发现新增显著问题。未进行真实浏览器断网、真实LLM、模型权重或商业求解器端到端验收；未读取真实.env/var、重启服务或commit/push。

---

# 修复前审查记录（2026-11-16，977514a）

## 结论与范围

- 基线：`977514a`（`fix: 修复两轮审查发现的十项问题`），开始时工作区干净。按用户明确选择，本轮仅审查、复现和记录，不修改业务代码或测试。
- 新确认 **3 项显著问题：1 项 P1、2 项 P2，均为 OPEN**。以下为当前待修复项；下方前两轮的 10 项已修复问题仍维持 FIXED，不重复计数。
- 并行审查覆盖 Web 前后端、后台任务/会话/权限/SSE 恢复、Native 图与计划执行、来源绑定/参数继承/上下文、四部件工程接口、存储/发布/回收/进程/Viewer/打包边界。针对新发现的相邻路径继续核查后，没有确认其他新增显著问题。此结论不等于当前代码已无问题。
- 使用 `turbo-agent` Python 3.11、Node、隔离临时资产和真实本地组件。未调用真实 LLM、模型权重或商业求解器，未读取真实 `.env`/`var` 数据，未重启服务、commit 或 push。

## 新发现（OPEN）

### CR3-20261116-01 / P1 / Web：连续保存失败会错误开启完全访问模式

- 定位：`src/engine_agent/web/static/js/app/core.js:355-358`；入口 `:368-376`、`web/templates/index_multi_agent.html:73`；保存锁 `web/blueprints/sessions.py:1050`；求解确认 `orchestration/adapters/langgraph/native_graph.py:643`。
- 触发：初始完全访问模式关闭，后台工程任务仍在运行；用户快速点击开启、再关闭，两次保存尚未完成。后台执行持有 `execution_lock`，两个保存请求都返回 409；前台受理后 `isProcessing=false`，按钮允许继续点击，也没有保存中的禁用状态。
- 根因：第二次请求的 `previous=true` 来自第一次尚未保存的乐观状态。第一次失败被更新代次检查忽略，第二次失败则回滚到这个未经确认的 true。现有跨会话/代次保护不能确保回滚值已经成功保存。
- 证据：Node 加载真实 `core.js` 和 `progress.js` 中的函数，以受控 fetch 返回双 409，再调用真实 `sendMessage()`：

```json
{"saveRequests":[{"full_access_mode":true},{"full_access_mode":false}],"finalMode":true,"nextChat":{"url":"/api/conversation","full_access_mode":true}}
```

- 影响：界面、sessionStorage 和下一条请求都恢复为开启，违背用户最后关闭的选择。在委派仍允许求解的前提下，Native 会跳过逐次求解确认；本轮未实际启动任何求解器，不代表任意工具均可无条件执行。
- 建议：串行化保存期间的切换，或将失败回滚基准改为最后成功确认的值，保留已有跨会话保护。

### CR3-20261116-02 / P2 / Web：请求断线恢复后遗漏后台任务轮询

- 定位：`src/engine_agent/web/static/js/app/progress.js:544-550`；关联 `:1782-1789`、`:1799-1806` 和 `background_tasks.js:301-316`。
- 触发：页面初次查询没有任务，轮询已经停止；首次工程请求在服务端已提交后台任务，但 `/api/conversation` 响应网络中断。随后快照成功恢复主对话轮次终态。
- 根因：异常分支设置 `recoveringRequest=true`，跳过 finally 中的 `pollBackgroundTasks()`。快照终态分支只恢复聊天、输入框并关闭 SSE，也未启动后台任务刷新。后台任务使用独立 turn_id，主对话 succeeded 不代表工程完成，主轮次 SSE 不会继续交付后台事件。
- 证据：执行真实完整 `progress.js`，模拟 POST 断线、快照 running→succeeded，以计数器观察轮询调用与定时器；请求没有重复提交，但任务轮询从未启动：

```json
{"postCount":1,"taskPolls":0,"remainingTimers":0,"sendDisabled":false,"terminalStates":["completed","completed"]}
```

- 影响：任务仍可在后端运行或等待确认，界面却不出现任务卡、回答入口和完成结果，直到用户重新聚焦窗口、再次发消息或刷新。限定于没有既有活动轮询的路径；不是后台数据丢失。
- 建议：断线恢复终态后同步恢复后台任务刷新，与正常请求完成时一致，并保持不重复提交工程请求。

### CR3-20261116-03 / P2 / 燃烧室：预检有效参数与实际仿真不一致

- 定位：`src/engine_agent/engineering/combustion/application/preflight.py:94-95`；内部 Journal 参数 `:66-67`；实际默认值解析 `application/simulate.py:56-63`。
- 触发：系统 Fluent 配置改为 8 核、60 次迭代，调用 `combustion_preflight_tool({"geometry_id":"scheme_01"})`，不显式覆盖 cores/iterations。
- 根因：预检渲染 Journal 时采用请求 Settings 的迭代次数，但 `effective_inputs` 直接展开输入模型，仍带 24 核、10 次旧默认值；正式仿真入口则对未显式提供字段补入 8/60。
- 证据：复用现有 `test_engineering_preflight.py` 的临时资产 fixture，执行真实 ToolSpec、资产校验与 Journal 渲染，包装渲染函数捕获迭代数，并禁止 `subprocess.Popen`：

```json
{"settings":{"cores":8,"iterations":60},"status":"success","static_ready":true,"validated_journal_iterations":[60],"effective_inputs":{"cores":24,"iterations":10},"run_directory_created":false}
```

- 影响：用户依据预检核对运行条件时看到错误的有效参数，与实际执行不一致。本项与之前总体候选 controls 未同步的缺陷不同，那个缺陷已修复。
- 建议：预检采用与仿真一致的默认参数解析，供内部检查和对外 effective_inputs 共同使用，显式参数仍保持优先。

## 验证与复现证据

- 全仓非外部基线仅执行一次：`C:\Users\DTRC-ZXL\miniconda3\envs\turbo-agent\python.exe -B -m pytest -q`，结果 **2119 passed、22 failed、6 skipped、3 deselected、1 warning，191.82 秒**。
- 22 个失败与已有基线逐项一致，没有新增失败；历史测试失败分类见下方第一轮记录。6 项跳过均涉及本 Windows 账户不能创建符号链接；warning 为 trustcall 的 LangGraph Send 弃用导入。
- 特别核查数值 golden：历史 `ga.py`/`pso.py` 在 `2a76ee6` 从 MT19937 全局接口切到 PCG64 `default_rng(seed)`，同 seed 轨迹变化并非数值等价。正式优化服务使用 pymoo，不能据此认定正式 Web 优化输出错误，也不应未经合同判断直接刷新 golden。
- 新缺陷证据是受控真实 JS / 工具执行；未进行真实浏览器网络断连、LLM 供应商、模型精度或商业工程链端到端验收。Web 两项另经独立源码交叉核对生产调用链，未重复运行已通过的探针。
- 本地可执行证据保存在忽略目录 `tmp/review-977514a/`，不属于产品测试或发布内容。下面从仓库根目录执行；第一个脚本绑定本机仓库绝对路径，第二个脚本须以 `node -e` 调用以保持 argv 位置：

```powershell
node .\tmp\review-977514a\full-access.js
& 'C:\Users\DTRC-ZXL\miniconda3\envs\turbo-agent\python.exe' -B -c "from pathlib import Path; import subprocess; s=Path('tmp/review-977514a/interrupted-task.js').read_text(encoding='utf-8'); raise SystemExit(subprocess.run(['node','-e',s,str(Path('src/engine_agent/web/static/js/app/progress.js').resolve()),'succeeded']).returncode)"
& 'C:\Users\DTRC-ZXL\miniconda3\envs\turbo-agent\python.exe' -B .\tmp\review-977514a\combustion-preflight.py
```

- 已排除但不列为缺陷的具体疑点包括：首个 checkpoint 前取消丢失恢复状态、托管多产物发布冲突、结构几何误选、CFD/特性线条件复用与既有跨会话权限回滚。未证实的假设不计入问题总数。
- 本轮止于审查报告交付；3 项 OPEN 和既有 22 项测试失败均保留，按用户要求未实施修复。

---

# 两轮审查问题修复验收（2026-11-16）

## 当前状态

累计10项问题（2项P1、8项P2）均已完成代码修复并通过对应隔离回归。下文两轮审查中的OPEN及原行号保留为修复前记录，当前状态以本节为准。未执行真实LLM、模型权重或商业软件验收，未重启实际服务，未commit/push。

| 审查编号 | 修复结果 | 验收证据 |
| --- | --- | --- |
| CR2-20261116-01 | 完全访问模式绑定请求会话及更新代次，迟到失败不得回滚当前选择 | 真实JS验证跨会话、同会话较新选择及下一次请求的模式值 |
| CR2-20261116-02 | 统一关闭入口；先拒绝新任务，取消排队/运行任务并按Run停止，等待后台、模型租约与所有HTTP写请求收尾，最后释放owner | Event控制CLI、后台和手动保存；退出前第二owner不可取得，异常保留owner，waiting重启可恢复，关闭幂等；5种运行类型按精确Run分派停止 |
| CR2-20261116-03 | `/api/tasks`新增权威component_workspaces，历史任务不再覆盖当前工程状态 | 真实后台A等待→B完成→A恢复及取消场景；前端按权威值更新，保留历史图库/通知 |
| CR2-20261116-04 | 新总体候选重投影controls，旧候选仅以其保存的fixed控制值只读纠正；显式输入仍优先 | 8核60次的新候选/实际绑定一致，旧矛盾候选读取纠正，显式4核20次保留且原文件不变 |
| CR2-20261116-05 | 产物按最外层路径去重；purge返回实际删除树的文件字节 | 1MiB嵌套发布不重复计算，兄弟路径不误合并，missing/trash语义保留，回收包含日志/完成标记，失败返回warning/0 |
| CR-20261116-01 | 重建历史前重置消息ID集合 | 连续两次真实JS恢复仍保留历史，随后重复通知不重复插入 |
| CR-20261116-02 | 在原始Run上按轮次过滤，再生成公开仿真投影 | 同会话不同轮次及另一会话归属隔离，完整会话查询仍保留全部Run |
| CR-20261116-03 | 声明涡轮配置、基准几何、示例和模板资源 | 干净构建wheel并离线安装到临时目录，确认导入来自安装目录、66维契约及默认资源可读，不包含机器资产 |
| CR-20261116-04 | stopped/cancelled作为取消终态结束恢复 | 关闭流和重连计时器，恢复输入，取消状态不误报失败 |
| CR-20261116-05 | hard且不可行返回success=False；沿用stage error与流水线短路 | 真实4个体×1代GA验证hard不可行/可行和soft行为；不可行时selected为空且不进入几何/CFD |

## 验证结果与限制

- 定向批次分别为：关闭/停止26 passed；前端16 passed；工程与wheel安装11 passed；存储52 passed、1 skipped；任务API/生命周期112 passed；补入HTTP写请求收尾后118 passed。批次有重叠，不累加为独立用例总数。
- 非外部全仓执行一次：**2118 passed、23 failed、6 skipped、3 deselected，179.64秒**。逐项比较确认包含第一轮全部22个既有失败，另1项是本次关闭所有权调整后旧测试仍要求注销单独工作流atexit回调。
- 已将该直接受影响的断言改为验证统一关闭入口、不重复关闭旧图，并修正停止接口测试遗漏的人工活动会话清理。对应 **9项定向复验通过，退出日志无atexit异常**。最终没有新增未解决失败；原22项基线失败按用户确定的范围保留，原因分类见第一轮报告。
- 全仓后只修改上述测试断言/清理，没有再改业务实现，未重复已通过的全仓检查。测试日志位于本地忽略目录 `tmp/review-fixes-pytest.txt` 和 `tmp/review-fixes-cleanup-pytest.txt`。
- 未迁移数据库，未改写已发布候选或历史产物；现有schema、SSE格式和优化stage状态枚举保持不变。关闭等待期间继续持有owner，不能保证尚未返回的供应商模型请求立即退出。

---

# 第二轮审查记录（修复前，2026-11-16）

## 新结论与范围

- 应用户要求再次审查，继续以 `1fb84f2` 的业务代码为基线；第一轮只新增了审查文档，本轮没有修复业务代码。
- **新增5项：2项P1、3项P2**，均与第一轮5项不同；两轮累计10项OPEN。没有把上一轮红测、已知缺陷或尚未证实的疑点重复计数。
- 本轮集中检查关闭/重启、跨会话异步状态、后台等待恢复、配置向工程工具传递及文件容量统计。验证使用真实本地组件与受控替身，不重复全仓基线。
- 未调用真实LLM、商业求解器或模型权重；未读取真实 `.env`、改动实际运行数据/资产；仅追加审查文档，未commit/push。

## 新发现（OPEN）

### CR2-20261116-01 / P1 / Web：旧请求失败会开启新会话的完全访问模式

- 位置：`src/engine_agent/web/static/js/app/core.js:328-331`；下游确认边界 `orchestration/adapters/langgraph/native_graph.py:632-635`。
- 场景：旧会话已开启完全访问，用户点击关闭；保存请求尚未返回时新建会话，新会话默认关闭；旧保存请求随后因网络或HTTP错误失败。
- 根因：`setFullAccessMode()` 只捕获旧值 `previous`，没有捕获请求所属会话或更新代次。catch回滚修改全局模式，并用**当前**sessionId写sessionStorage。保存期间不设置会话切换忙碌状态，新建会话可并发执行。
- 证据：Node执行源码中的真实 `setFullAccessMode()` 与 `sendMessage()`：旧请求为 `{session_id:'session_old', full_access_mode:false}`；新会话模式在旧失败前为false、失败后变true，新会话storage也变为 `'true'`；随后真实sendMessage生成的 `/api/conversation` body包含 `{session_id:'session_new', full_access_mode:true}`。
- 影响：新会话未经用户开启该模式，后续获准的求解委派可能跳过原本应有的确认interrupt。其他委派求解许可仍有检查；不是声称任意工具都会自动执行。本轮没有启动求解器。
- 建议：回滚绑定发起会话与更新代次，迟到结果不能改写其他会话或更新后的选择。

### CR2-20261116-02 / P1 / 生命周期：后台任务结束前提前释放运行目录锁

- 位置：`src/engine_agent/cli.py:81-82`；关联 `composition/container.py:95-97`、`web/services/background_tasks.py:45-46`、`web/services/__init__.py:79`。
- 场景：有后台工程任务时停止Web服务（例如Ctrl+C），随后重启服务。
- 根因：`web_main()` 在HTTP服务返回后只关闭container并释放runtime owner，未先停止接收任务并协调后台executor结束。后台关闭仅登记为atexit，工作线程可能仍在执行，排队任务也没有在此边界撤销。本机Werkzeug `serve_forever()` 捕获KeyboardInterrupt并正常返回，因此这是正常停止路径可达的问题。
- 隔离复现：真实container、RuntimeOwner、BackgroundTaskService.submit、SQLite；替身工作流用Event暂停。只将 `Flask.run` 替换为“提交任务、等待任务进入运行、模拟HTTP服务结束返回”，调用真实 `cli.web_main()`：
  - 返回码0，但 `OLD_PENDING=True`，任务仍为running；
  - 第二个 `recover_runtime=True` 容器成功取得同一目录owner，将该任务标记为interrupted；
  - 释放旧worker后，同一数据库任务被旧线程改写为succeeded。
- 影响：旧写入者在新实例冷恢复之后仍可发布结果、改写状态；两实例的进程内执行锁不共享，存在同时操作本机工程链的风险。本轮证明了所有权重叠及状态覆盖，没有实际启动双求解器。
- 建议：在释放runtime owner前完成后台任务的停止/排空策略及资源关闭；只要旧worker还能写此目录，就必须保留所有权。

### CR2-20261116-03 / P2 / 后台结果：刷新后新方案可能被较早结果覆盖

- 位置：`src/engine_agent/web/static/js/app/background_tasks.js:202-206`，结果应用在 `:258`；关联 `core.js:100-109`、`agents/session/repository.py:585`。
- 场景：任务A先创建并等待回答；任务B随后完成；用户回答A，A产出最新结果；随后刷新页面。
- 根因：API按任务创建时间倒序返回，前端反转后按创建顺序重放全部任务的工作区。A虽最后完成，却先被应用，B的较早结果最后无条件覆盖component_state。
- 证据：真实后台服务/SQLite按A等待→B完成→回复A完成执行，持久工作区为 `A-resumed-latest`，API仍按 `[B, A]` 返回。Node执行实际background_tasks.js及 `rememberLiveComponentWorkspace()`，fresh轮询后的缓存为 `B-completed-earlier`。
- 影响：总体、涡轮等依赖工作区缓存的预览可能回退旧方案，后端持久结果仍正确。压气机另有SolutionPreview独立查询，不能泛称所有表格均错误。
- 建议：恢复当前工作区以持久最新投影为准，或按实际结果版本/更新顺序合并，不用任务创建顺序决定最新方案。

### CR2-20261116-04 / P2 / 总体→燃烧室：旧控制参数覆盖新系统配置

- 位置：`src/engine_agent/engineering/performance/application/overall_design.py:238-241`；消费方 `orchestration/presentation/overall_inputs.py:25,55-57`、`engineering/combustion/application/simulate.py:62-64`。
- 场景：系统配置改为Fluent **8核、60次迭代**，生成新的总体候选，再按此候选进行燃烧室仿真，用户没有另外指定控制参数。
- 根因：`derive_component_targets()` 已生成两份独立字段：`combustion_fixed_cfd` 与 `component_simulation_controls.combustion`。后续只更新前者，后者仍为24核、10次。Native的 `bind_overall_inputs()` 读取旧controls并写入payload，Pydantic将其视为显式输入，阻止了请求级默认值的补齐。
- 证据：临时Settings设8/60，真实registry、RunManager、SQLite完成候选发布，只替换生成/热力计算边界：`FIXED_CFD=8/60`，`CONTROLS=24/10`，`ACTUAL_BOUND_INPUTS=24/10`。未执行Fluent。
- 影响：正常Native继承路径仍使用旧核数与迭代数，可能额外占用计算资源或过早停止迭代，两份候选配置互相矛盾。
- 建议：在生成目标桥之前注入有效控制值，或更新固定配置后同步派生controls，确保来源一致。

### CR2-20261116-05 / P2 / 存储：目录和子文件重复计入容量及回收空间

- 位置：`src/engine_agent/agents/session/repository.py:371-377`；同类统计在 `platform/maintenance.py:133-142`，回收值消费在 `platform/session_trash.py:251`。
- 场景：正常Run发布一个结果目录，同时登记其下可下载文件，用户查看文件管理容量或清空回收站。
- 根因：RunManager按合同分别注册主目录、逻辑子目录及文件；目录的size_bytes已经包含子文件。统计直接SUM全部Artifact大小，重复计算重叠路径；purge又将此和作为reclaimed_bytes返回。
- 证据：临时真实RunManager发布仅含 **1,048,576字节** `output.res` 的bundle，目录和文件各登记1,048,576字节。整个Run实际文件总量（含完成标记）为 **1,049,224字节**，会话total_artifact_bytes、inspect.retention_bytes和purge.reclaimed_bytes却均为 **2,097,152字节**。
- 影响：文件管理容量与预计/报告的回收空间被高估；含嵌套逻辑目录时可重复更多次。这不是多份实体文件，不应相加。测试临时回收操作未触及用户数据。
- 建议：按去重后的实体文件/不重叠目录计算空间，明确区分逻辑Artifact大小与磁盘回收量。

## 复核说明

- 本轮只运行针对新疑点的隔离探针，没有重复第一轮全仓测试；第一轮的2090通过/22失败不能当作本轮修复验收（本轮没有修复）。
- 未证实的其他疑点没有列入缺陷：submit/reply/cancel锁序、会话回收站互斥、涡轮显式来源优先、请求级Settings传播、Viewer渲染锁等仅作为覆盖范围。

---

# 第一轮审查记录（修复前，2026-11-16）

## 基线与结论

- 基线：`1fb84f2`（`feat: 优化系统配置面板并接通多部件默认参数`），开始审查时工作区干净。
- 确认 **5 项 P2 缺陷**：Web 快照恢复 2 项、wheel 打包 1 项；另有 `/api/chat` 停止轮次恢复、涡轮硬约束 Python API 各 1 项，后两项有明确入口限制。此次没有确认新的 P0/P1。
- 本轮仅审查、复现和记录，**未修复业务代码**。下面的 OPEN 项与后文历史 FIXED 项属于不同轮次。
- 使用已有 `turbo-agent` Python 3.11；未调用真实 LLM、未启动商业求解器、未读取真实 `.env` 或模型资产、未操作实际运行数据，未 commit/push。

## 主要发现（OPEN）

### CR-20261116-01 / P2 / Web：断线恢复会清掉已显示的聊天历史

- 位置：`src/engine_agent/web/static/js/app/sessions.js:142-149`；关联 `progress.js:519-520,1820-1824`。
- 场景：页面已经展示带 `message_id` 的历史，随后发生 SSE 丢帧/网络中断并读取进度快照；或同轮连续恢复两次快照。
- 根因：`restoreConversationMessages()` 先 `replaceChildren()` 清空 DOM，再经 `addMessage()` 重建，但没有清空 `displayedMessageIds`。已经见过的 ID 全部被去重跳过。普通完整会话恢复的外围重置掩盖了该问题，快照入口直接调用此函数。
- 证据：Node VM 执行源码中的真实 `addMessage` 与 `restoreConversationMessages`，连续恢复同一组两条带 ID 消息，聊天 DOM 数量为 **2 → 0**。
- 影响：已有聊天记录从界面消失；数据库历史仍在。现有快照测试把历史恢复替换为计数 stub，未覆盖两函数组合。
- 修复方向：整体重建历史时同步重置消息 ID 集合，验证首次/重复快照与正常会话恢复都保留历史。

### CR-20261116-02 / P2 / Web：快照过滤掉所有仿真运行

- 位置：`src/engine_agent/web/blueprints/progress.py:95-98`；关联 `web/services/simulation_runs.py:278` 起的投影和 `web/static/js/app/progress.js:530`。
- 场景：当前轮次已有 CFD/结构运行，前端在断线后恢复进度快照。
- 根因：快照以 `item.get("turn_id") == turn_id` 过滤 `project_simulation_runs()`，但该投影根本没有输出 `turn_id`，因此过滤结果恒为空。
- 证据：在临时目录使用真实 container、SQLite、RunManager 和 Flask test client 创建一个当前轮次的 CFD run（仅登记，不启动求解器）；直接投影返回 1 项、无 `turn_id` 字段，快照返回 0 项。
- 影响：前端执行 `restoreSimulationRuns([])`，清空运行卡片及运行中的求解记录，监控/停止入口暂时消失，直到其他刷新路径重新取回运行列表。
- 修复方向：在原始运行记录上按轮次过滤，或在投影合同中保留并正确传递 `turn_id`。

### CR-20261116-03 / P2 / 发布：wheel 缺少涡轮必需资源

- 位置：`pyproject.toml:69-73`；关联 `engineering/turbine/pipeline/resources.py:37-49`。
- 场景：常规构建/安装 wheel 后调用涡轮几何或工程流水线。
- 根因：package-data 只声明 Web、Viewer、压气机参数 CSV 和总体 maps；未声明涡轮的 `resources/configs`、基准几何及文本模板。这些不是 `var/assets` 中需排除的机器资产，而是已入库且运行代码按包路径读取的资源。
- 证据：将 `src`、`pyproject.toml`、`README.md` 复制到干净临时目录，排除旧 egg-info 后使用 `setuptools.build_meta.build_wheel`；zip 清单中 `turbine/resources/` **0 项**，`performance/resources/` 4 项。
- 影响：安装后的 `load_resource_bundle()` 找不到默认 `pipeline.wp100.v1.json`，在执行工程软件前就抛出 `FileNotFoundError`。源码 editable 安装不受此遗漏影响，现有所谓 packaging 测试也主要在源码路径运行。
- 修复方向：按实际需要声明涡轮包内资源，并用构建产物而非源码目录验证资源可读取；继续排除模型权重、EXE 和机器资产。

## 有入口限制的补充发现（OPEN）

### CR-20261116-04 / P2 / Web API：停止轮次的快照不能结束重连

- 位置：`src/engine_agent/web/static/js/app/progress.js:531`；后端状态来源 `application/turns/handle_chat_turn.py:403-416`。
- 场景：`/api/chat` 的取消轮次已经持久化为 `stopped`，同时请求中断，需要通过快照恢复终态。
- 根因：前端 terminal 集合含 `cancelled`，却没有后端实际使用的 `stopped`；快照被当成仍运行，重新订阅而不关闭进度流、不解除忙碌状态。
- 证据：执行真实 `recoverProgressSnapshot()`，注入 `turn_status='stopped'`、`requestInterrupted=true`，得到 `reconnections=1, closes=0, isProcessing=true, sendDisabled=true`。
- 影响：该恢复路径可能持续重连并阻止继续发送。**不能据此声称默认 `/api/conversation` 的后台任务卡片必然受影响**：该前台聊天入口使用 completed/partial/failed，后台卡片还有独立轮询路径。
- 修复方向：终态集合及显示映射对齐实际持久化状态，停止后应退出重连并恢复输入。

### CR-20261116-05 / P2 / 涡轮 Python API：硬约束无可行解仍返回成功

- 位置：`src/engine_agent/engineering/turbine/optimization/stage.py:357-363`；辅助选择逻辑 `:228-237`。
- 场景：通过公开 Python API 设置 `TurbineOptimizationSettings(constraint_mode="hard", ...)`，搜索结束时整个种群均不可行。
- 根因：pymoo 的 `result.X` 为空时回退到违约最小的种群成员，然后无条件 `success=True`；上层 stage 只检查此布尔值，仍标记成功。直接调用整条 `run_turbine_pipeline(optimization_settings=...)` 时缺少硬约束可行性阻断，可继续后续阶段。
- 证据：真实 pymoo GA、种群 4、1 代，目标 `(流量0.88, 膨胀比2.1, 效率0.87)`；替身预测器对所有参数返回 `(2.0, 4.0, 0.8)`，得到 `success=True`、`constraint_mode='hard'`、`feasible=False`，流量相对误差 `1.272727272727273`、膨胀比相对误差 `0.9047619047619047`。未执行后续几何或求解。
- 范围：当前 `TurbineOptimizationInput` 不公开 `constraint_mode`；正式 runtime 使用 `_read_env=False` 且默认 soft。**这是公开 Python API 缺陷，不是当前默认聊天优化路径的已证实问题。**
- 修复方向：hard 模式无可行解时返回明确的 infeasible/失败状态；可以保留诊断候选，但不能作为成功方案自动推进。

## 测试基线与失败解释

执行一次 `C:\Users\DTRC-ZXL\miniconda3\envs\turbo-agent\python.exe -m pytest -q`：**22 failed, 2090 passed, 6 skipped, 3 deselected，169.32 秒**。测试入口自动排除外部资产用例并阻止真实网络及工程程序；6 项跳过均为本 Windows 账户不具备符号链接创建权限。1 项 warning 来自 trustcall 对 LangGraph Send 的弃用导入。

22 个失败不是 22 个已确认产品 bug；以下按实际失败原因分组，未为使审查变绿而修改断言：

| 数量 | 失败组 | 判定 |
| --- | --- | --- |
| 3 | LangChain 完整工具 schema golden、GA/PSO seeded golden、SSE optional fields golden | 合同/基线未同步；SSE 明确多了 timestamp，优化数值 golden 是否需要更新仍需按期望算法确认，不能只刷新快照 |
| 2 | 涡轮 simulation `cores==40`、效率等式目标 | 延迟注入核数与历史已批准的效率单侧下限/最大化策略使旧断言失效 |
| 4 | 结构发布/失败恢复/结果写出 3 项、性能投影 1 项 | 测试替身缺 `rotation_speed` 或 `cfx_outlet_pressure_atm`，未到其原本要验证的路径 |
| 2 | CFD/结构批处理 ContextVar | 旧测试断言 runtime 对象 identity；当前请求绑定复制 runtime 注入 Settings，线程仍传播 ContextVar |
| 1 | CFD 失败短路 | 当前保留失败 mesh 诊断后立即 return；旧断言只接受 geometry 结果，不代表后续求解被启动 |
| 3 | 非法 followup 分类输出 | 默认模式现为 fast，旧测试未显式 deep，mock LLM 未被调用 |
| 2 | 工作区切换、会话重置静态前端断言 | 与已变更的协作历史/重置实现不一致，需按当前行为合同更新 |
| 1 | busy restore 预期409 | 当前明确支持运行中只读恢复并返回200，旧预期失效 |
| 1 | 蓝图路由数量 | 当前31条，旧断言30条 |
| 2 | 重启恢复后 `state.sessions[...]` | 当前恢复接口只读投影；下一轮由持久 checkpoint/memory 构造状态，旧内部缓存断言过时 |
| 1 | 仓库根目录白名单 | 工作区预先存在空 `output/` 目录（时间为11月12日）；本轮未创建或删除该目录 |

新增缺陷采用定向探针验证：实际 JS 函数、真实临时 SQLite/Flask、干净 wheel 构建、真实优化器配替身预测器。这些证据不与全仓测试数累加，也不等同真实浏览器、供应商模型或商业软件验收。

## 覆盖与限制

- 并行覆盖：agents/orchestration/application/composition/tooling 的计划与原生图执行；platform 的存储、发布、进程、配置和恢复；Web/Viewer 的会话、后台任务、SSE、Artifact 与前端；压气机、涡轮、燃烧室、总体的主要领域与工程接口。
- 本轮在原生编排链未确认新的可达 P1/P2。旧协调器含“取消并重新设计”被直接结束的行为，但未确认正式 Web 使用该旧图，不列作当前生产入口缺陷。
- 此审查结合静态调用链和隔离执行，不代表逐行证明、物理模型精度验收或外部工程链端到端通过。真实供应商响应、模型权重、商业求解器与现场浏览器未在本轮重跑。
- 优先处理 CR-01/02 的快照一致性，再补发布资源；CR-04/05 按对应公开入口修复。测试基线应与已确认产品合同重新对齐，数值 golden 不能未经判断直接接受。

---

# 历史审查：工作树功能流程复核（第二轮，2026-11-13）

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
