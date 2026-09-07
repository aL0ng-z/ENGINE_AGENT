"""LangGraph 多智能体状态与通信协议（PLAN.md Phase 7 迁移位置）。

实际 ``MultiAgentState`` 定义；``agents/state.py`` 为兼容 facade re-export
同一类型。定义原样移动，未改变字段合同。
"""

from typing import TypedDict, Literal, Optional, Dict, List, Any, Annotated
from langgraph.graph.message import add_messages
from langchain_core.messages import BaseMessage
from engine_agent.engineering.compressor.contracts.blade import (
    BLADE_22D_PARAM_NAMES,
    BLADE_22D_PARAMETER_SPECS,
    BladeParameterSpec,
    validate_params_22d,
)

PLANNING_MODES = frozenset({"deep", "fast"})
DEFAULT_PLANNING_MODE = "deep"


def normalize_planning_mode(value: object) -> str:
    """Return the canonical session-wide planning strategy."""

    normalized = str(value or DEFAULT_PLANNING_MODE).strip().lower()
    if normalized not in PLANNING_MODES:
        raise ValueError("planning_mode must be deep or fast")
    return normalized


# ==================== 状态定义 ====================

CHARACTERISTIC_CONFIG_DEFAULTS: Dict[str, Any] = {
    "mode": "line",
    "speed_fractions": [1.0],
    "design_speed_rpm": 61000.0,
    # None 表示会话尚未显式覆盖；执行时再从已发布 CFD 工况恢复。
    "initial_back_pressure": None,
    "pressure_step": 5000,
    "min_choke_pressure": 100000,
    "max_stall_pressure": 250000,
    "max_iterations": 50,
    "binary_search_tolerance": 500,
    "generate_plots": True,
}


# 22D 离心参数唯一合同：Agent 投影与工程实现共用 engineering 的单一数据源，
# 不再维护第二份硬编码行（Phase 8）。tests/unit/test_blade_domain.py 锁定
# 两侧复用同一对象；旧公开名保留为别名，导入合同不变。
AgentBladeParameterSpec = BladeParameterSpec
validate_agent_params_22d = validate_params_22d


class MultiAgentState(TypedDict, total=False):
    """
    多智能体系统的全局状态（增强版）

    与单智能体的区别：
    - 增加了 agent 间通信字段
    - 增加了用户交互字段（等待用户输入）
    - 增加了协作历史
    - 【新增】多任务编排能力
    - 【新增】结果存储与传递
    - 【新增】智能意图判断
    """

    # 工程对象；当前工作流缺省为 compressor，未来对象可复用共享状态。
    component_id: str
    component_state: Optional[Dict[str, Any]]
    # 一个浏览器会话共用一段对话；这里分别保存四个右侧工程工作区。
    component_workspaces: Dict[str, Dict[str, Any]]
    workspace_component_id: str
    _component_requirement_query: bool
    _unified_chat_query: bool
    _forced_component_action: str
    _suppress_component_plan: bool
    _organize_structured_answer: bool
    session_id: str
    turn_id: str
    execution_id: str
    run_id: Optional[str]

    # 用户交互
    messages: Annotated[List[BaseMessage], add_messages]  # 完整对话历史
    user_input: str  # 当前用户输入

    # 语言设置（国际化）
    language: str  # 'zh' 或 'en'，用于控制输出语言
    planning_mode: Literal["deep", "fast"]  # 会话级任务规划策略
    full_access_mode: bool  # 自动批准压气机、涡轮和燃烧室的工程求解启动

    # 用户交互控制（反问功能）
    waiting_for_user: bool  # 是否等待用户输入
    user_question: Optional[str]  # 要问用户的问题
    pending_agent: Optional[str]  # 等待用户回答后应该恢复哪个Agent
    # 结构化的用户交互记录（follow-up 语义）。waiting checkpoint 恢复时从旧字段
    # 自动推导；``pending_agent`` 保留为兼容投影。
    pending_interaction: Optional[Dict[str, Any]]

    # Agent 协作
    current_agent: str  # 当前执行的Agent
    target_agent: Optional[str]  # 目标Agent（用于路由）
    agent_messages: List[Dict[str, Any]]  # Agent间的消息队列

    # 意图与参数
    intent: Literal[
        "design", "evaluate", "visualize", "optimize", "simulate", "chat", "unknown"
    ]  # 新增simulate
    performance_targets: Optional[Dict[str, float]]  # {MassOut, IsEff2, PressRatio}
    design_params: Optional[Dict[str, Any]]  # 22维设计参数
    partial_blade_params: Optional[Dict[str, float]]  # 用户逐步提供的22维参数（累积）
    active_design_ref: Optional[Dict[str, Any]]  # 当前活动 task/scheme/version 制品引用
    selected_scheme_indices: List[int]  # 最近一次明确选择的方案
    performance_by_scheme: Dict[str, Dict[str, float]]  # 最近评估结果（字符串化真实方案编号）

    # 执行结果
    evaluation_results: Optional[Dict[str, Any]]
    visualization_path: Optional[str]
    visualization_json_path: Optional[str]  # 3D数据JSON路径（用于前端Three.js交互）
    geometry_provenance: Optional[Dict[str, Any]]
    geometry_readiness: Optional[Dict[str, Any]]

    # 优化相关
    optimization_history: List[Dict[str, Any]]
    iteration_count: int
    max_iterations: int

    # 协作历史
    collaboration_log: List[Dict[str, Any]]  # 记录Agent间的协作

    # 错误与流程控制
    error_message: Optional[str]
    next_action: Optional[str]
    final_result: Optional[str]

    # ==================== 新增：多任务编排 ====================
    task_mode: Literal["single", "sequential"]  # 任务模式：单任务 | 顺序执行
    task_queue: List[str]  # 任务队列：["design", "evaluate", "visualize"]
    current_task_index: int  # 当前执行到第几个任务
    original_user_input: Optional[str]  # 原始用户输入，用于多任务序列中后续任务提取参数
    task_contexts: Optional[Dict[str, str]]  # 【新增】各任务对应的参数子句，避免参数混淆
    task_subtypes: Dict[str, str]  # 任务实例子类型，如 simulate -> cfd
    task_conditions: Dict[str, str]  # 任务实例的显式执行条件；无条件实例不写入
    task_parameters: Dict[str, Dict[str, Any]]  # 任务实例的结构化参数快照

    # ==================== 新增：结果存储与传递 ====================
    task_results: Dict[str, Any]  # 存储各任务结果：{"design": {...}, "evaluate": {...}}
    last_task: Optional[str]  # 上次完成的任务类型
    last_task_time: Optional[float]  # 上次任务完成的时间戳

    # ==================== 新增：意图细化 ====================
    intent_type: Literal["new", "continue", "use_existing", "sequence"]
    # new: 全新任务 | continue: 继续提供参数 | use_existing: 使用已有结果 | sequence: 多任务序列
    use_existing_result: Optional[bool]  # 是否使用已有结果（None表示需询问）
    awaiting_confirmation: bool  # 是否正在等待用户确认使用已有结果

    # ==================== 新增：多任务中间结果累积 ====================
    accumulated_results: Optional[List[Dict[str, Any]]]  # 累积的中间结果列表
    # 单轮多阶段任务的用户可见阶段结果。Web 在工作流结束后将其写入会话，
    # 使实时 SSE 卡片在刷新/恢复会话后仍能逐阶段显示。
    _component_intermediate_results: List[Dict[str, Any]]

    # ==================== 新增：优化智能体专用字段 ====================
    optimization_config: Optional[Dict[str, Any]]  # 优化配置（目标、约束等）
    optimization_result: Optional[Dict[str, Any]]  # 优化结果
    selected_optimization_output: Optional[Dict[str, Any]]  # 下游显式采用的优化版本
    optimization_in_progress: bool  # 优化是否正在进行中

    # ==================== 新增：反问回答状态标记 ====================
    _is_followup_response: bool  # 是否是对反问的回答（由Coordinator设置）
    _followup_agent: Optional[str]  # 哪个专家发起的反问

    # ==================== 新增：跨节点上下文保持 ====================
    _sweep_context: Optional[Dict[str, Any]]  # 参数扫描配置（设计专家）
    _sim_followup_context: Optional[Dict[str, Any]]  # 仿真后续动作上下文（仿真专家）
    _characteristic_followup_context: Optional[Dict[str, Any]]  # 特性图转速补充上下文
    # 每个特性任务按 task/scheme/version 冻结的完整运行快照；不得反灌为下轮显式参数。
    characteristic_config_by_scheme: Dict[str, Dict[str, Dict[str, Any]]]

    # ==================== 新增：CFD仿真专家专用字段 ====================
    simulation_scheme_index: Optional[int]  # 当前仿真的方案索引
    simulation_target_task: Optional[str]  # 仿真目标任务（mesh_pre/solve/post/cfd_visualization）
    simulation_task_plan: Optional[List[str]]  # 仿真任务执行计划（自动规划的步骤）
    simulation_current_step: Optional[int]  # 当前执行到第几步
    simulation_status: Optional[Dict[str, Any]]  # 仿真状态信息
    simulation_solve_in_progress: bool  # 求解是否正在进行中
    simulation_stop_requested: bool  # 是否请求停止求解
    simulation_web_monitor_port: Optional[int]  # Web监控服务器端口

    # 节点间的短生命周期编排字段。状态由多个专家渐进构建，因此该
    # TypedDict 使用 total=False；节点读取可选字段时必须提供默认值。
    has_conditional_logic: bool
    pending_action: Optional[Dict[str, Any]]
    pending_cfd_acceptance: Optional[Dict[str, Any]]
    cfd_acceptance_by_scheme: Dict[str, Dict[str, Any]]
    pending_condition: Optional[Dict[str, Any]]
    pending_task_decision: Optional[Dict[str, Any]]
    _task_dispatches: List[Dict[str, Any]]
    _turn_run_ids: List[str]
    pending_follow_up_tasks: List[str]
    modified_schemes: List[int]
    _selected_schemes: List[int]
    _optimization_schemes: List[int]
    _visualization_all_schemes: List[Dict[str, Any]]
    _component_requirement_query: bool
    _pending_material_config: Dict[str, Any]
    simulation_scheme_indices: List[int]
    simulation_analysis_types: List[str]
    simulation_target_tasks: Dict[str, str]


# ==================== Agent 类型定义 ====================


class AgentNames:
    """Agent 名称常量"""

    COORDINATOR = "coordinator"  # 协调者
    DESIGN_EXPERT = "design_expert"  # 设计专家
    EVALUATION_EXPERT = "evaluation_expert"  # 评估专家
    VISUALIZATION_EXPERT = "visualization_expert"  # 可视化专家
    OPTIMIZATION_EXPERT = "optimization_expert"  # 优化专家
    SIMULATION_EXPERT = "simulation_expert"  # 新增：CFD仿真专家
    CHAT_EXPERT = "chat_expert"  # 闲聊专家
    USER_INTERFACE = "user_interface"  # 用户交互接口


# ==================== 消息类型定义 ====================


class MessageType:
    """Agent间消息类型"""

    TASK_REQUEST = "task_request"  # 任务请求
    TASK_RESULT = "task_result"  # 任务结果
    QUESTION = "question"  # 提问
    ANSWER = "answer"  # 回答
    FEEDBACK = "feedback"  # 反馈
    ERROR = "error"  # 错误


# ==================== 边条件定义 ====================


class EdgeConditions:
    """边条件枚举"""

    # Agent 路由
    TO_COORDINATOR = "to_coordinator"
    TO_DESIGN = "to_design"
    TO_EVALUATION = "to_evaluation"
    TO_VISUALIZATION = "to_visualization"
    TO_OPTIMIZATION = "to_optimization"  # 优化专家
    TO_SIMULATION = "to_simulation"  # 新增：CFD仿真专家
    TO_CHAT = "to_chat"  # 闲聊专家

    # 用户交互
    TO_USER = "to_user"  # 需要用户输入
    FROM_USER = "from_user"  # 收到用户输入

    # 流程控制
    TO_END = "to_end"
    TO_ERROR = "to_error"
    CONTINUE = "continue"

    # 优化循环
    CONTINUE_OPTIMIZATION = "continue_optimization"
    FINISH_OPTIMIZATION = "finish_optimization"

    # 仿真控制
    SIMULATION_STOP = "simulation_stop"  # 停止仿真求解


# ==================== Agent 消息与状态推送（Phase 8 拆至 observers） ====================
from engine_agent.orchestration.observers.agent_status import (
    AgentStatusCallback,
    bind_agent_status_callback,
    create_agent_message,
    get_agent_status_callback,
    log_collaboration,
    push_agent_status,
    set_agent_status_callback,
)

# ==================== Agent 配置 ====================

AGENT_CONFIGS = {
    AgentNames.COORDINATOR: {
        "role": "项目协调者",
        "description": "负责理解用户需求、分配任务给专家、整合结果",
        "capabilities": [
            "分析用户需求",
            "识别缺失信息",
            "询问用户补充信息",
            "分配任务给专家",
            "整合各专家结果",
            "生成最终报告",
        ],
        "can_ask_user": True,
    },
    AgentNames.DESIGN_EXPERT: {
        "role": "叶片设计专家",
        "description": "负责生成叶片设计方案",
        "capabilities": [
            "根据性能目标生成设计参数",
            "检查参数完整性",
            "询问缺失的性能目标",
            "调用设计工具",
        ],
        "can_ask_user": True,
    },
    AgentNames.EVALUATION_EXPERT: {
        "role": "性能评估专家",
        "description": "负责评估设计性能",
        "capabilities": ["评估设计参数的性能", "判断是否满足目标", "提供改进建议", "调用评估工具"],
        "can_ask_user": False,
    },
    AgentNames.VISUALIZATION_EXPERT: {
        "role": "可视化专家",
        "description": "负责生成3D可视化图",
        "capabilities": ["生成叶片3D几何图", "调用可视化工具"],
        "can_ask_user": False,
    },
    AgentNames.CHAT_EXPERT: {
        "role": "闲聊专家",
        "description": "处理与叶片设计无关的问题，并引导用户回到主题",
        "capabilities": [
            "识别问题类型（功能询问/普通闲聊）",
            "生成自然的对话回复",
            "介绍系统功能",
            "引导用户回到叶片设计主题",
        ],
        "can_ask_user": False,
    },
    AgentNames.OPTIMIZATION_EXPERT: {
        "role": "优化专家",
        "description": "负责优化叶片设计，提升性能指标",
        "capabilities": [
            "分析现有设计的优化潜力",
            "设置优化目标和约束",
            "执行LLM驱动的进化优化",
            "输出优化后的设计方案",
            "对比优化前后性能变化",
        ],
        "can_ask_user": True,
    },
    AgentNames.SIMULATION_EXPERT: {
        "role": "CFD仿真专家",
        "description": "负责执行CFD仿真流程，包括网格生成、求解、后处理和流场可视化",
        "capabilities": [
            "分析用户仿真需求和目标任务",
            "检测方案的文件状态，智能规划执行路径",
            "执行几何生成（生成geomTurbo文件）",
            "执行网格前处理（生成cgns和def文件）",
            "执行CFD求解（实时监控收敛）",
            "执行后处理（导出流场数据和性能指标）",
            "执行流场可视化（3D交互式展示）",
            "支持求解过程中提前结束（同次求解不可恢复）",
        ],
        "can_ask_user": True,
    },
}

# ==================== 默认值 ====================

DEFAULT_PERFORMANCE_TARGETS = {
    # 原始离心压气机设计点；直接来自原型性能结果，不是训练集均值。
    "MassOut": 0.879786372184753,  # kg/s
    "IsEff2": 0.754687190055847,  # 0-1
    "PressRatio": 4.68271732330322,
}

MAX_ITERATIONS = 5  # 最大优化迭代次数

# 合法长计划（多任务序列、条件分派）所需的统一递归上限。生产 stream 调用显式传入，
# 必须覆盖 2 × 最大任务实例数（20）+ 编排余量。
GRAPH_RECURSION_LIMIT = 64
