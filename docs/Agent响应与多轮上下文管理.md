# EngineAgent 各 Agent 响应与多轮上下文管理

> 适用版本：EngineAgent `0.3.0`  
> 分析日期：2026-08-06  
> 分析范围：当前 `compressor` 组件的 Web 对话入口、LangGraph 编排、专家节点、会话记忆、checkpoint 与工具执行边界。

## 1. 核心结论

EngineAgent 当前采用的是“**中心协调者 + 顺序专家节点 + 共享结构化状态**”架构，而不是多个 Agent 彼此自由聊天：

1. 每个用户请求都从 `Coordinator` 进入。
2. `Coordinator` 将自然语言拆成一个或多个任务实例，并为每个实例保存独立的上下文、子类型、条件和结构化参数。
3. 专家 Agent 只执行自己负责的任务；一个专家完成后，如果还有后续任务，必须回到 `Coordinator`，再由它分派下一个专家。
4. 同一次 LangGraph 调用中的 Agent 通过同一个 `MultiAgentState` 交换结构化结果，不依赖自由文本的 Agent 间对话。
5. 跨 HTTP 请求的上下文由 `ConversationMemory + SQLite checkpoint` 共同保存；LangGraph 本身没有配置内置 checkpointer。
6. 正常新一轮只继承经过筛选的长期业务状态；如果上一轮正在等待用户回答，则恢复完整 waiting checkpoint，以保留未完成任务的局部参数和待办队列。
7. “持久化了完整对话”不等于“每个 Agent 都把完整对话送给 LLM”。当前只有规划、问答和任务引用改写显式使用有预算的历史上下文；领域专家主要读取当前任务子句和结构化业务状态。

整体主链如下：

```mermaid
flowchart TD
    U[用户请求] --> W[Web /api/chat]
    W --> A[保存 accepted memory、turn、checkpoint]
    A --> C[Coordinator]
    C --> P[规划任务实例与条件]
    P --> D{target_agent}
    D --> DE[Design Expert]
    D --> EE[Evaluation Expert]
    D --> OE[Optimization Expert]
    D --> VE[Visualization Expert]
    D --> SE[Simulation Expert]
    D --> CE[Chat Expert]
    DE --> N{还有后续任务?}
    EE --> N
    OE --> N
    VE --> N
    SE --> N
    CE --> N
    N -- 是 --> C
    N -- 否 --> T[terminal checkpoint]
    C -- 需要补充/确认 --> Q[waiting checkpoint]
    DE -- 需要补充 --> Q
    EE -- 需要补充 --> Q
    OE -- 需要补充 --> Q
    VE -- 需要补充 --> Q
    SE -- 需要补充/决策 --> Q
    CE -- 需要确认 --> Q
    Q --> U2[用户下一轮回复]
    U2 --> W
```

关键源码入口：

- 工作流拓扑与路由：[`src/engine_agent/agents/workflow.py`](../src/engine_agent/agents/workflow.py)
- 全局状态定义：[`src/engine_agent/agents/state.py`](../src/engine_agent/agents/state.py)
- Web 请求生命周期：[`src/engine_agent/web/blueprints/chat.py`](../src/engine_agent/web/blueprints/chat.py)
- 协调者：[`src/engine_agent/agents/compressor/coordinator.py`](../src/engine_agent/agents/compressor/coordinator.py)
- 任务规划与续调度：[`src/engine_agent/agents/compressor/planning.py`](../src/engine_agent/agents/compressor/planning.py)

## 2. 一条用户指令从进入系统到返回结果

### 2.1 Web 层接收请求

`POST /api/chat` 和 `POST /api/chat/stream` 共用同一个处理函数。请求进入后依次完成：

1. 校验 `message`、`session_id`、`turn_id` 和语言。
2. 获取进程级非阻塞执行锁；如果已有工程任务正在执行，返回 HTTP 409。
3. 激活当前 `session_id`，从 `SessionRegistry` 获取 `ConversationMemory`。
4. 优先从 SQLite 读取最新 checkpoint；只有不存在 checkpoint 时才使用进程内缓存状态。
5. 创建本轮 `execution_id`，构建 accepted 状态。
6. 先把用户消息加入 `ConversationMemory`。
7. 在一个数据库事务中同时保存 memory、turn 记录和 `accepted` checkpoint。
8. 绑定当前 session、回调、工具注册表、Artifact store、进度接收器和 checkpoint 回调。
9. 调用一次 `workflow.invoke(workflow_state)`。
10. 根据最终状态保存 `waiting` 或 `terminal` checkpoint，并返回响应。

这里有两个重要的一致性保证：

- 相同 `turn_id` 不能被重复接受，避免同一轮重复执行。
- accepted、waiting、terminal 等关键阶段会把 memory、turn 和 checkpoint 放在同一事务中提交；保存失败时不会只留下半套会话状态。

### 2.2 LangGraph 从 Coordinator 开始

工作流固定以 `Coordinator` 为入口。路由优先级为：

1. `waiting_for_user=True`：结束本次图执行，等待下一次 HTTP 请求。
2. 有 `error_message`：进入 `error_handler`。
3. 有 `target_agent`：路由到对应专家。
4. 没有目标：结束。

专家完成后的路由同样是确定性的：

- 等待用户：结束；
- 发生错误：进入错误处理；
- `next_action="to_coordinator"`：回到协调者继续多任务序列；
- 其他情况：结束。

因此，当前不存在 `Design Expert -> Evaluation Expert` 这样的直接边。实际路径是：

```text
Design Expert -> Coordinator -> Evaluation Expert
```

## 3. Coordinator 如何理解和分派用户指令

`Coordinator` 是系统的控制平面，负责“理解、拆解、校验、分派、恢复”，不直接执行工程算法。

### 3.1 任务规划

规划器将用户输入归一化为以下核心字段：

| 字段 | 作用 |
|---|---|
| `task_queue` | 有序任务实例，例如 `design -> evaluate -> simulate -> simulate_2` |
| `task_contexts` | 每个任务实例自己的自然语言子句，避免不同任务参数互相污染 |
| `task_subtypes` | 仿真子类型，例如 `cfd`、`structural`、`characteristic` |
| `task_conditions` | 用户明确提出的执行条件；无条件任务不写入 |
| `task_parameters` | 从当前请求提取的结构化参数快照 |
| `current_task_index` | 当前执行到任务队列的哪一个实例 |
| `task_results` | 已完成任务的结构化结果或结果信封 |

重复任务不会被去重，而是生成稳定实例 ID。例如：

```text
“先做 CFD，再做结构校核，再换一个工况做 CFD”

task_queue = ["simulate", "simulate_2", "simulate_3"]
task_subtypes = {
  "simulate": "cfd",
  "simulate_2": "structural",
  "simulate_3": "cfd"
}
```

这样能够保证三个仿真实例拥有独立的子句、参数、结果和执行身份。

规划首先调用 LLM 输出任务实例；如果 LLM 调用或 JSON 解析失败，则使用关键词规则回退。LLM 结果只是建议，最终还会经过白名单、任务实例编号、算法名称、特性图转速等确定性规则归一化。例如，用户要求整张特性图却没有提供转速集合时，系统不会接受 LLM 自行虚构的昂贵默认转速集合。

### 3.2 意图类型

在得到任务队列后，协调者还会判断当前请求属于：

- `new`：新任务；
- `continue`：补充上一轮缺失信息；
- `use_existing`：继续使用现有设计或结果；
- `sequence`：包含多个顺序任务。

该判断也采用“LLM 优先、关键词回退”。当已有多个设计方案，而用户只说“评估一下”或“画一下”时，协调者可能先询问是使用已有设计还是重新提供参数。

### 3.3 条件任务和动态引用

对于“若效率未达到 0.86，则优化效率最高的方案”之类请求：

1. `condition` 只保存显式的“若/如果/仅当/if/unless”条件。
2. 每次即将执行某个任务时，根据已经产生的数值结果确定性判断 `execute / skip / unknown`。
3. 对“效率最高的方案”“刚才那个方案”等模糊引用，协调者在上游结果产生后调用专用 rewrite 上下文改写成明确方案号。
4. 如果没有足够数值证据判断条件，不猜测，而是写入结构化 `pending_action` 并进入 waiting 状态。

### 3.4 分派证据

每次分派都会更新：

- `target_agent`
- `current_agent`
- `intent`
- `_task_dispatches`
- 前端 task event 和 `collaboration_log`

`_task_dispatches` 是本轮审计信息，会在新一轮请求开始时清空，避免上一轮的分派轨迹污染当前轮。

## 4. 各专家 Agent 如何响应用户指令

### 4.1 Design Expert

职责是根据性能目标生成叶片设计，入口为 `design_expert_node`。

输入优先级：

1. 如果是回答本专家的追问，使用本轮 `user_input`；
2. 否则使用当前设计任务实例的 `task_context`；
3. 再否则使用当前用户输入。

主要行为：

- 提取流量、效率、压比以及 `top_k / batch_size / timesteps`。
- 可以从会话中继承已有性能目标，但仍执行范围校验。
- 缺参数或参数越界时，保存已合法部分并设置 `pending_agent=design_expert`，向用户列出缺失项或有效范围。
- 参数完整后调用注册工具 `blade_design_tool`。
- 保存 `design_params`、`active_design_ref`、默认选中方案、任务结果和不可变版本引用。
- 返回目标配置、Top-K 方案和 21 维参数表。
- 另有参数扫描/敏感性分支：基于已有方案生成变体并调用性能评估工具比较趋势。

### 4.2 Evaluation Expert

职责是使用代理模型评估一个或多个方案的流量、效率和压比。

它支持两种输入模式：

1. 使用已有设计：解析方案号和版本号，从版本化设计制品中读取 21 维参数；
2. 手工输入：跨轮累积用户逐步给出的 21 个参数，完整且合法后固化为一个手工设计版本。

主要行为：

- 多方案但用户未明确选择时，询问要评估哪些方案。
- 显式版本优先；否则使用当前活动版本。
- 调用 `blade_performance_evaluation_tool`。
- 将结果同时写入 `evaluation_results`、`performance_by_scheme`、`task_results` 和 `ConversationMemory.task_executions`。
- 单方案返回详细指标，多方案返回 Markdown 对比表。

### 4.3 Optimization Expert

职责是基于已有设计和代理模型优化一个或多个方案。

主要行为：

- 提取算法、目标、约束、代数、种群规模和容差。
- 支持 `ga / de / pso / es / isres / llm`，并保留旧的 `all` 多算法比较模式。
- 重复优化任务的算法参数按任务实例隔离，避免前一个优化子句中的算法泄漏到后一个实例。
- 没有设计时反问用户先提供或生成设计；多方案未选择时询问方案。
- 先调用性能评估工具建立优化前基线，再调用 `blade_optimization_tool`。
- 只有成功且满足硬约束的完整 21 维结果才可被采纳。
- 每个可采纳结果写成新的不可变方案版本；最终选择全局最佳候选，更新 `selected_optimization_output` 和 `active_design_ref`。
- 算法失败或约束不可行的诊断会保留，不会伪装成成功版本。

### 4.4 Visualization Expert

职责是生成叶片几何图片、交互 JSON 和多方案图库。

输入模式与评估专家类似：

- 对已有设计解析方案号和版本号，并读取不可变版本参数；
- 或跨轮收集完整 21 维手工参数。

参数准备完成后调用 `blade_visualization_tool`，保存：

- `visualization_path`
- `visualization_json_path`
- `_visualization_all_schemes`
- 当前活动方案引用
- 会话中的可视化历史和 Artifact 引用

对外响应只暴露受控 Artifact URL，不把任意服务器路径直接返回浏览器。

### 4.5 Simulation Expert

当前 `Simulation Expert` 实际覆盖三类工程分析：

| subtype | 工具 | 典型目标 |
|---|---|---|
| `cfd` | `cfd_simulation_tool` | 几何、网格预处理、求解、后处理、流场可视化 |
| `structural` | `structural_simulation_tool` | 结构求解和强度可视化 |
| `characteristic` | `characteristic_line_tool` | 单转速特性线或多转速特性图 |

响应逻辑包括：

- 优先使用任务实例中显式的 subtype；只有旧式或不明确请求才调用 LLM 结合当前文件状态规划目标步骤。
- 解析方案、设计版本、目标阶段以及会话级 CFD/结构/特性配置。
- 特性图缺少转速集合时立即追问，并保证收齐转速前不启动求解器。
- 多方案任务可以按配置并发；线程任务通过 `copy_context()` 继承当前 session 和工具执行上下文。
- 相邻的 CFD 和结构任务可按方案形成 `CFD -> 结构` 流水线。
- 如果启用了设计目标/收敛门控，只有同一方案的 CFD 门控通过后才自动启动结构校核。
- CFD 未通过但结果可供用户判断时，构造可恢复决策：继续强度校核、返回优化后重做 CFD，或取消。
- 如果用户只要求求解，求解完成后可询问是否继续后处理或可视化；后续轮次使用保存的精确方案和版本，不重新让 LLM 猜测。
- 所有运行结果记录 `run_id`、方案、设计版本、状态、性能、可视化 Artifact 和实际配置快照。

### 4.6 Chat Expert

`Chat Expert` 不只是普通闲聊，它负责：

- 工程知识问答、已有结果解释和方案比较；
- 明确的 21 维叶片参数修改；
- CFD、结构、特性配置修改；
- 材料参数识别和确认；
- 在不实际执行工具时避免声称“已经完成仿真/优化”。

普通问答使用专门的 Chat 上下文并流式调用 LLM。对于修改请求，系统先区分“讨论某个参数”和“确实要求修改”，再执行确定性校验：

- 叶片参数修改会创建新方案版本，而不是覆盖旧版本；
- 仿真配置更新进入 `ConversationMemory.current_state.simulation_config`，并触发相应重新计算标志；
- 不明确的材料或可执行动作会生成追问或结构化待确认动作。

### 4.7 Error Handler

任一节点写入 `error_message` 后，路由优先进入 `error_handler`。它将错误包装成面向用户的最终提示，然后结束图执行。路由中“错误优先于已有 final_result”，避免专家已经写了部分输出时把失败误判为正常完成。

## 5. 同一轮中，不同 Agent 之间如何传递上下文

### 5.1 共享的是 MultiAgentState

一次 `workflow.invoke()` 内，所有节点读写同一个逻辑上的 `MultiAgentState`。重要字段可分为：

| 类别 | 代表字段 | 生命周期 |
|---|---|---|
| 请求身份 | `session_id / turn_id / execution_id / run_id` | 当前请求或工具运行 |
| 路由 | `current_agent / target_agent / next_action` | 节点间短生命周期 |
| 用户交互 | `user_input / waiting_for_user / user_question / pending_agent` | 当前轮或等待恢复 |
| 任务计划 | `task_queue / task_contexts / task_subtypes / task_conditions / task_parameters` | 当前任务序列 |
| 工程对象 | `design_params / active_design_ref / selected_scheme_indices` | 跨专家、可跨轮 |
| 结果 | `evaluation_results / optimization_result / task_results / accumulated_results` | 跨专家、部分跨轮 |
| 专家局部恢复 | `_sweep_context / _sim_followup_context / _characteristic_followup_context` | waiting checkpoint |
| 审计与展示 | `_task_dispatches / collaboration_log / agent_messages` | 当前轮 |

虽然 `messages` 声明了 LangGraph 的 `add_messages` reducer，当前节点大多直接对列表追加消息，而且工作流没有并行分支，所以现阶段实质上是顺序共享状态。如果未来让多个图节点并行写同一状态，需要重新审查 reducer 和原地修改行为。

### 5.2 结果交接经过 Coordinator

专家完成一个任务后调用 `_handle_next_task`：

1. 将结果加入 `accumulated_results`；
2. 写入 `ConversationMemory`；
3. 向前端发送当前子任务结果；
4. 将 `current_task_index` 加一；
5. 设置 `use_existing_result=True`；
6. 清空不应带入下一专家的 `partial_blade_params`；
7. 设置 `next_action="to_coordinator"`。

协调者重新取得控制权后：

- 检查上一任务是否真的完成；
- 根据新结果改写下一任务中的模糊引用；
- 判断下一任务条件；
- 检查设计依赖；
- 将设计结果同步到下游需要的字段；
- 再设置下一个 `target_agent`。

因此 Agent 间真正传递的是 `task_results`、活动设计引用、方案选择、版本号和任务子句。`collaboration_log` 主要用于审计/前端展示；`agent_messages` 当前只在状态中声明和返回，没有实际的消费逻辑，不能把它视为已实现的 Agent 消息总线。

### 5.3 示例：设计、评估、优化、CFD、结构

用户输入：

> 生成 3 个方案并评估，优化效率最高的方案，再对优化后的版本做 CFD，达标后做结构强度校核。

典型执行过程：

```text
Coordinator
  生成任务实例：design -> evaluate -> optimize -> simulate(cfd) -> simulate_2(structural)
  为每个实例保存独立 context/subtype/condition
      |
      v
Design Expert
  生成 3 个设计并保存 task_id、scheme、version
      |
      v
Coordinator
  将设计结果交给评估任务
      |
      v
Evaluation Expert
  评估 3 个方案，写入 performance_by_scheme
      |
      v
Coordinator
  把“效率最高的方案”改写成明确方案号
      |
      v
Optimization Expert
  为选中方案写入新版本，更新 active_design_ref
      |
      v
Coordinator
  CFD 使用新的 task/scheme/version 引用
      |
      v
Simulation Expert
  CFD 通过 -> 同方案结构校核
  CFD 未通过 -> waiting，询问继续结构/继续优化/取消
```

其中任何专家需要补充信息，整条序列都会在当前精确位置暂停，而不是丢弃后续队列。

## 6. 多轮对话上下文如何管理

项目实际上存在五层不同含义的“上下文”。区分它们是理解系统的关键。

| 层 | 对象 | 作用 | 是否进入 LLM |
|---|---|---|---|
| 1 | `MultiAgentState` | 一次图执行的路由、任务队列、中间结果 | 只有调用方显式投影的部分 |
| 2 | `ConversationMemory` | 跨轮对话、任务、设计版本、仿真配置与结果 | 经 `ContextBuilder` 裁剪后部分进入 |
| 3 | SQLite checkpoint | 恢复 accepted/planned/tool/waiting/terminal 状态 | 不直接进入，先恢复成 state |
| 4 | `ExecutionContext` | session/turn/execution 身份、工具注册表、Artifact、进度和取消 | 不进入 LLM |
| 5 | SSE/`agent_update`/协作日志 | 前端展示和审计 | 明确排除 |

### 6.1 正常的新一轮

如果上一个 checkpoint 不是 waiting，Web 层调用 `_initial_state`。它不会复制整个旧工作流，而只继承允许跨轮存在的业务投影，例如：

- `component_state`
- `performance_targets`
- `design_params`
- `active_design_ref`
- `selected_scheme_indices`
- `performance_by_scheme`
- `evaluation_results`
- `optimization_result`
- `task_results`
- `last_task / last_task_time`
- 仍待用户确认的结构化 `pending_action` 或 CFD 接受决策

同时清空当前轮的路由和轨迹：

- `task_queue / task_contexts / task_subtypes / task_conditions`
- `_task_dispatches / _task_decisions / _turn_run_ids`
- `collaboration_log / agent_messages`
- `final_result / error_message / run_id`
- 专家短生命周期的 follow-up 字段

这种“白名单继承”可以减少上一轮陈旧路由、错误和局部参数意外影响新请求。

### 6.2 上一轮正在等待用户

如果 checkpoint 中 `waiting_for_user=True`，Web 层不会创建普通新状态，而是：

1. 深拷贝完整 waiting state；
2. 将本轮用户回复追加到 `messages`；
3. 更新新的 `turn_id / execution_id / user_input`；
4. 清空上一轮的 final/error/target/run 和审计轨迹；
5. 保留 `pending_agent / pending_interaction`、任务队列、当前索引、部分参数、结构化待办和专家 follow-up 上下文。`pending_interaction` 在恢复时从旧字段自动推导（旧会话无须迁移），`pending_agent` 仍保留为兼容投影。

恢复后的第一站仍是 `Coordinator`，它按以下优先级处理：

1. CFD 性能校核后的结构/优化/取消决策；
2. 结构化 `pending_action` 的确认、拒绝或切换；
3. “是否使用已有设计”的确认；
4. 普通 `pending_agent` 追问恢复。

对于普通追问，协调者判断用户是在回答原问题，还是要切换/取消任务：

- 继续：路由回同一个 `pending_agent`，并暂时保留 `pending_agent / pending_interaction`，使专家能够识别这是 follow-up；
- 取消：结束当前未完成计划；
- 切换：清除旧任务队列和局部配置，再按新指令重新规划，但保留仍有效的长期设计/版本数据。

任务切换判断由协调者调用 LLM 完成，`is_task_switch` 只接受真正的布尔值；LLM 异常或输出非法时默认继续原任务，并保留 `pending_agent / pending_interaction`。“是否使用已有设计”菜单被消费后，先清除确认交互，再分派专家，避免回复 `"1"` 被二次解释为方案 1。

专家成功消费回复后调用 `clear_followup_state()` 同时清除 `pending_agent / pending_interaction` 两套字段。

### 6.3 ConversationMemory 保存什么

每个 session 的 `ConversationMemory` 主要保存：

- `conversation_history`：user、assistant 和 system 展示事件；
- `task_executions`：设计、评估、优化、可视化、CFD、结构、特性任务摘要；
- `current_state`：当前设计、活动版本、选择方案、性能、仿真配置、结果索引、token 用量；
- `design_tasks / scheme_versions`：设计任务和不可变方案版本；
- `visualization_history`；
- `simulation_results / characteristic_results / performance_comparison`。

`SessionRegistry` 在进程内使用有上限的 LRU 风格缓存，缓存缺失时从 SQLite 加载；当前 session 用 `ContextVar` 绑定，因此领域代码调用 `get_memory()` 时不需要显式层层传递 session ID。

### 6.4 真正送给 LLM 的上下文

项目把“完整记忆”与“LLM 输入投影”明确分为两层：

- **完整记忆**：`ConversationMemory` 保存全部历史，永不因裁剪而删除或改写原文。
- **LLM 输入投影**：`ContextBuilder` 把 `ConversationMemory + MultiAgentState` 投影为某次调用可读的上下文。它是记忆存储的只读投影，不删除、不压缩、不写 Memory；相同 Memory/state 快照与相同用途必定产生相同结果，构建过程不调用 LLM。

Planner、Chat 和 Rewrite 共享同一个可配置的模型上下文窗口（`ENGINE_AGENT_CONTEXT_WINDOW_TOKENS`，默认 `200,000`）。该窗口按每次 LLM 请求独立计算，不在同一 session 的多次 Agent 调用之间累计；session 只累计历史、token 用量与费用。原 6/12/4 轮限制、独立字符预算和旧任务 `last 20` 裁剪均已取消，正常情况下把全部合格的 session 历史交给 `ContextBuilder` 组织。

```text
ENGINE_AGENT_CONTEXT_WINDOW_TOKENS=200000  # 单次模型请求的统一窗口
```

Planner、Chat 与 Rewrite 取消 6/12/4 轮限制、独立字符预算、超长条目跳过和旧任务 `last 20` 裁剪，三者共享完整的合格 session 历史与任务记录，仅保留各自的章节组织顺序和用途差异。

裁剪规则：

- Planner 的优先级：最近对话 -> 显式引用 -> 活动设计 -> 当前运行 -> 旧任务。
- Chat/Rewrite 的优先级：显式引用 -> 活动设计 -> 当前运行 -> 最近对话 -> 旧任务。
- 对话按时间顺序展示；不再按轮数或字符数预先裁剪。
- 当前 `turn_id` 下的 user/assistant 消息会被排除，因为当前输入已经单独放进 Prompt，避免重复；同一轮中已完成的任务执行记录也一并排除，避免中间 Agent 结果在同轮后续调用中重复出现。
- 对旧数据防御：遇到已标记的当前 user 后，连续未标记的 assistant 消息也按当前轮排除。
- `role=system` 的 `agent_update` 和其他展示事件不进入 LLM 上下文。
- 单条超长历史消息不再使活动设计/当前运行等后续结构化章节消失；若完整请求超窗，由 `ContextCompressionService` 处理，而不是让 `ContextBuilder` 跳过条目或停止构建。

Planner 的 `task_results` 投影为紧凑结构化条目：只保留任务身份、状态、run/artifact 引用、结果字段名与短预览，不把数组、场数据或长工具原文重复复制到 Prompt；原始结果继续经 state/Memory/Artifact 保存。

### 6.5 超窗压缩（ContextCompressionService）

调用顺序分两阶段：

1. `ContextBuilder` 生成无裁剪的确定性投影；
2. 调用方组装完整 LLM 请求并估算是否超过统一窗口（每 4 个字符 ≈ 1 token 的保守近似）。

仅当超窗时，`ContextCompressionService` 才处理其中较早、可压缩的 conversation/tool 投影，随后用“滚动摘要 + 未摘要的较新消息 + 完整结构化活动状态”重建一次投影。压缩只影响送入 LLM 的投影，`ConversationMemory`、前端历史和审计记录始终保留原文。滚动摘要以普通 JSON 保存在 Memory 的 `current_state.rolling_summary` 中，包含 `summary`、`summarized_message_ids`、`last_summarized_message_id` 和 `updated_at`，避免重启后重复摘要同一批消息；不会把 LangMem dataclass 直接写入严格 checkpoint codec。

行为要点：

- 未达窗口时不生成滚动摘要；单条超长历史消息不会吞掉后续结构化章节。
- 首次接入时若旧 session 已超窗，按时间顺序分批摘要，每批只需能被摘要模型合法处理，不设固定比例或固定 token 配额；始终保留当前轮、最近未摘要消息和不可压缩的结构化活动状态。
- 摘要必须保留用户目标、约束、确认和纠正、方案/版本/task/run/artifact 身份、未决问题及失败状态，不以摘要替代结构化 active design/current run。
- 若本地估算未触发压缩但模型服务返回明确的 context-length 错误，执行一次压缩后重试原 LLM 调用；压缩或重试仍失败时返回受控错误，不无限重试，也不改写完整历史。
- 日志只记录是否触发压缩、压缩前后估算 token、摘要覆盖消息数和重试结果，不记录上下文或摘要正文。

需要特别注意：`MultiAgentState.messages` 的注释称其为“完整对话历史”，但当前普通新一轮实际上只初始化为本轮 `HumanMessage`。跨轮历史的主来源是 `ConversationMemory -> ContextBuilder`，不是把整个 `messages` 列表直接传给每个 Agent。只有 waiting 恢复会保留 checkpoint 中已有的消息列表。

## 7. Checkpoint、崩溃恢复和工具调用上下文

### 7.1 受控 checkpoint 阶段

允许的阶段固定为：

```text
accepted -> planned -> before_tool -> after_tool -> waiting | terminal
```

- `accepted`：请求已接受且初始状态已落库；
- `planned`：本轮第一次正式工具调用前，计划已形成；
- `before_tool`：每次注册工具调用前；
- `after_tool`：每次工具返回或抛错后；
- `waiting`：等待用户，唯一被会话摘要标记为可继续的阶段；
- `terminal`：本轮成功或失败结束。

checkpoint 使用严格、带版本的 JSON codec：

- 只允许白名单基本类型、日期、路径和 LangChain message；
- 拒绝 NaN、Infinity、循环引用和任意未知 Python 对象；
- NumPy 大数组不能直接进入 checkpoint，必须写为 Artifact；
- 单个 checkpoint 硬上限为 8 MiB；
- runtime 外部路径必须先映射为持久化 `artifact_id`。

### 7.2 它不是 LangGraph 精确断点续跑

生产工作流通过 `workflow.compile()` 编译，并以 `stream(stream_mode="values")` 消费每次完整节点输出。每完成一个节点，Web 层就把最新 `MultiAgentState` 深拷贝和 `ConversationMemory` 快照保存为唯一恢复快照。某节点异常时，turn 回滚到最近成功节点：terminal checkpoint、进程缓存和失败 turn 快照全部使用同一恢复 state，失败节点的未完成 Memory 写入被回滚；已独立持久化的 run/artifact 不删除、不自动重跑。`stream` 显式传入 `recursion_limit=GRAPH_RECURSION_LIMIT(64)`，覆盖 2 × 最大任务实例数 + 编排余量，合法长计划不会触发 `GraphRecursionError`。测试注入的 invoke-only 工作流保留兼容适配，生产 `CompiledStateGraph` 必须走 stream 快照路径。

accepted、工具回调（planned/before_tool/after_tool）、waiting 和 terminal checkpoint 全程携带 `expected_revision`，用线程安全的 `RevisionTracker` 串行更新并拒绝陈旧写入。waiting 恢复同时校验 `checkpoint.stage == "waiting"` 且 `waiting_for_user=True`；terminal checkpoint 即使残留等待字段也不得恢复为 follow-up。

因此：

- waiting 追问可以可靠恢复；
- planned/before_tool/after_tool 主要用于审计和故障诊断，并受 revision 单调递增保护，失败保存不会覆盖 accepted 混合状态；
- 服务重启时，状态仍为 `accepted/running` 的 turn 和运行中的 run 会被标记为 `interrupted`；
- 系统不会自动重新启动或猜测续跑外部商业求解器。

每条 user/assistant/system 消息带稳定且持久化的 `message_id`：新消息写入时生成，旧消息加载时按原始顺序和既有元数据生成确定性 legacy ID（不改变原文）。该 ID 同时用于幂等写入、滚动摘要覆盖范围和重启恢复。

### 7.3 工具执行上下文

专家不能直接在任意环境下调用工程函数，必须通过 `invoke_registered_tool(component, tool, payload, state=...)`：

1. 从当前 `ContextVar` 取得正式 `ToolRegistry` 和 `ExecutionContext`；
2. 使用工具的 Pydantic 输入模型校验 payload；
3. 在工具前后保存 checkpoint；
4. 将标准 `TaskResult` 转换为专家兼容结果；
5. 验证并收集本轮产生的 `run_id`；
6. 通过 Artifact store 持久化大型结果和可视化文件。

`ExecutionContext` 中绑定了 `session_id / turn_id / execution_id`、配置、Artifact store、进度回调、取消令牌、仓储和组件操作。这样可以避免工具依赖、凭据或制品路径从一个请求泄漏到另一个请求。

## 8. 并发和隔离边界

当前 Web 层使用一个进程级 `RLock`，并以非阻塞方式获取。它不是“每个 session 一把锁”，所以同一进程内即使是不同 session，也只能同时执行一个 `/api/chat` 工程请求；其他请求得到 409 busy。

这使当前共享状态模型较容易保持一致，但也意味着：

- session 在数据上隔离，不代表工程请求可以并行；
- 真正的并发主要发生在 `Simulation Expert` 内部的多方案求解线程；
- 仿真线程显式复制 `ContextVar` 上下文，确保仍然使用正确的 session、turn、工具注册表和 Artifact store。

此外，`session_id` 是会话标识和存储键，不应直接等同于完整的用户身份/租户鉴权机制。若未来做多用户服务部署，还需在 Web 边界叠加认证、授权和配额隔离。

## 9. 当前实现的优点与注意事项

### 9.1 优点

- 任务实例而非任务类型作为调度单位，能够保留重复 CFD/结构/优化步骤。
- 任务子句、subtype、condition、parameters 分离，显著降低多任务参数串扰。
- 正常新轮采用白名单状态继承，waiting 采用完整状态恢复，兼顾防污染与可续对话。
- 设计方案使用不可变版本和 Artifact 引用，下游明确消费 `task/scheme/version`。
- LLM 只负责语义理解、抽取、改写和自然语言回答；范围、白名单、条件证据、版本和工具输入由确定性代码校验。
- 工具调用前后 checkpoint，且 memory/turn/checkpoint 关键提交使用事务。
- 前端展示事件可恢复但不进入 LLM，避免模型把系统自己的“正在分析”当成用户事实。

### 9.2 注意事项

1. **Agent 不是彼此聊天。** 当前协作载体是共享 state 和 Coordinator；`agent_messages` 尚未形成实际消息总线。
2. **领域专家不读完整历史。** 复杂跨轮语义依赖 Coordinator 正确规划和改写；如果未来希望专家理解长期自然语言约束，应明确启用并设计 `DOMAIN_EXPERT` 投影，而不是直接灌入完整历史。
3. **恢复粒度有限。** waiting 可恢复，但 mid-tool checkpoint 不等于外部求解器自动续算。
4. **共享状态依赖顺序执行。** 节点广泛原地修改字典/列表；若未来引入 LangGraph 并行分支，需要为每个字段定义清晰 reducer 或改为不可变返回。
5. **`pending_agent` 与 `pending_interaction` 双字段。** 结构化交互字段承载 follow-up 语义，`pending_agent` 保留为兼容投影；`clear_followup_state()` 会同时清除两套字段，避免分叉。
6. **进程级锁限制吞吐。** 它简化了一致性，但多用户并发服务需要进一步拆分执行隔离和资源调度。
7. **LLM 回退仍是启发式。** 任务切换、意图分类和关键词 fallback 对极度含糊的回复仍可能误判，因此昂贵或不可逆动作应继续保留结构化确认门。
8. **checkpoint 有尺寸限制。** 新增大数组、网格或场数据时必须保存为 Artifact，只在 state 中记录引用。

## 10. 相关测试证据

本次分析使用 `turbo-agent` conda 环境执行了以下不含外部求解器的测试：

```text
tests/contract/test_agent_routing.py
tests/unit/test_context_builder.py
tests/unit/test_planner_context_projection.py
tests/unit/test_chat_turn_state.py
tests/unit/test_checkpoint_codec.py
tests/unit/test_sqlite_session_repository.py
tests/integration/test_agent_registry_execution.py
```

结果：`47 passed in 9.04s`。

这些测试分别验证了：

- waiting/error/target 的路由优先级；
- 当前轮和 `agent_update` 不进入历史 Prompt；
- Planner 上下文保留近期对话但压缩设计向量；
- 正常新轮只继承长期投影、waiting 恢复保留待办；
- checkpoint 类型、路径和 8 MiB 边界；
- SQLite 事务、checkpoint revision、重启后的 waiting 恢复；
- 正式工具注册表、请求级 ExecutionContext 和 `planned/before_tool/after_tool/terminal` 生命周期。

未运行 `tests/external/`，也未启动 NUMECA、CFX 或任何商业求解器。

## 11. 源码索引

| 主题 | 文件 |
|---|---|
| LangGraph 构建与路由 | [`agents/workflow.py`](../src/engine_agent/agents/workflow.py) |
| 状态字段和 Agent 名称 | [`agents/state.py`](../src/engine_agent/agents/state.py) |
| Web 请求、accepted/waiting/terminal | [`web/blueprints/chat.py`](../src/engine_agent/web/blueprints/chat.py) |
| 会话恢复接口 | [`web/blueprints/sessions.py`](../src/engine_agent/web/blueprints/sessions.py) |
| Coordinator | [`agents/compressor/coordinator.py`](../src/engine_agent/agents/compressor/coordinator.py) |
| 任务规划、反问、条件与续调度 | [`agents/compressor/planning.py`](../src/engine_agent/agents/compressor/planning.py) |
| Design Expert | [`agents/compressor/design.py`](../src/engine_agent/agents/compressor/design.py) |
| Evaluation Expert | [`agents/compressor/evaluation.py`](../src/engine_agent/agents/compressor/evaluation.py) |
| Optimization Expert | [`agents/compressor/optimization.py`](../src/engine_agent/agents/compressor/optimization.py) |
| Visualization Expert | [`agents/compressor/visualization.py`](../src/engine_agent/agents/compressor/visualization.py) |
| Simulation Expert | [`agents/compressor/simulation.py`](../src/engine_agent/agents/compressor/simulation.py) |
| Chat / Error Agent | [`agents/shared/chat.py`](../src/engine_agent/agents/shared/chat.py)、[`agents/shared/error.py`](../src/engine_agent/agents/shared/error.py) |
| ConversationMemory | [`agents/session/model.py`](../src/engine_agent/agents/session/model.py) |
| 上下文预算与裁剪 | [`agents/session/context_builder.py`](../src/engine_agent/agents/session/context_builder.py) |
| Memory/State 到 Prompt 的投影 | [`agents/session/context_projection.py`](../src/engine_agent/agents/session/context_projection.py) |
| SessionRegistry 与 ContextVar | [`agents/session/registry.py`](../src/engine_agent/agents/session/registry.py)、[`agents/session/context.py`](../src/engine_agent/agents/session/context.py) |
| SQLite 会话与 checkpoint | [`agents/session/repository.py`](../src/engine_agent/agents/session/repository.py) |
| checkpoint 编解码 | [`agents/session/codec.py`](../src/engine_agent/agents/session/codec.py) |
| 工具执行桥与 checkpoint 回调 | [`agents/tool_execution.py`](../src/engine_agent/agents/tool_execution.py) |
| 应用装配与 ExecutionContext | [`bootstrap.py`](../src/engine_agent/bootstrap.py) |
