// ==================== Agent 协作展示相关 ====================
// 使用 i18n 模块获取 agentInfo（支持中英文切换）
// 注意：agentInfo 现在是动态获取的，需要调用函数
function getLocalAgentInfo() {
    // 优先使用 i18n.js 提供的函数
    if (typeof getAgentInfoMap === 'function') {
        return getAgentInfoMap();
    }
    // 后备：硬编码映射（在i18n.js加载失败时）
    return {
        'coordinator': { icon: '🎯', name: '任务规划', nodeId: 'node-coordinator' },
        'design_expert': { icon: '🔧', name: '生成式设计', nodeId: 'node-design' },
        'evaluation_expert': { icon: '📊', name: '性能评估', nodeId: 'node-evaluate' },
        'optimization_expert': { icon: '⚡', name: '优化', nodeId: 'node-optimize' },
        'simulation_expert': { icon: '🔬', name: '物理验证', nodeId: 'node-simulate' },
        'visualization_expert': { icon: '🎨', name: '可视化', nodeId: 'node-visualize' },
        'chat_expert': { icon: '💬', name: '知识综合', nodeId: 'node-chat' },
        'user_interface': { icon: '👤', name: '用户', nodeId: null }
    };
}

// 兼容性：保留 agentInfo 变量供旧代码使用
let agentInfo = getLocalAgentInfo();

function componentAwareAgentInfo(agentId, componentId) {
    const role = String(agentId || '').split('.')[0];
    const specialty = String(agentId || '').split('.')[1];
    if (['chief', 'compressor', 'combustion', 'turbine'].includes(role)) {
        const name = componentDisplayName(role);
        const expert = specialty && nativeExpertInfo(specialty);
        return expert ? {...expert, name: `${name} · ${expert.name}`} : {
            icon: '◉', name, nodeId: role === 'chief' ? 'node-chief-agent' : `node-component-${role}`
        };
    }
    const base = agentInfo[agentId] || { icon: '🤖', name: agentId, nodeId: null };
    const componentName = componentDisplayName(componentId);
    if (!componentName || agentId === 'user_interface') return base;
    const lang = typeof getCurrentLang === 'function' ? getCurrentLang() : 'zh';
    const componentAgentName = lang === 'en'
        ? `${componentName} Agent`
        : `${componentName}智能体`;
    return {...base, name: `${componentAgentName} · ${base.name || agentId}`};
}

// 监听语言变化事件，更新 agentInfo
document.addEventListener('languageChanged', function(e) {
    agentInfo = getLocalAgentInfo();
    console.log('[i18n] agentInfo updated for language:', e.detail.lang);
});

// 任务名称映射（支持 i18n）
function getTaskNames() {
    const lang = typeof getCurrentLang === 'function' ? getCurrentLang() : 'zh';
    if (lang === 'en') {
        return {
            'design': 'Generative Design',
            'evaluate': 'Evaluation',
            'optimize': 'Optimization',
            'visualize': 'Geometry Visualization',
            'simulate': 'Physics Validation',
            'chat': 'Chat'
        };
    }
    return {
        'design': '生成式设计',
        'evaluate': '性能评估',
        'optimize': '优化迭代',
        'visualize': '几何可视化',
        'simulate': '物理验证',
        'chat': '对话交流'
    };
}
let taskNames = getTaskNames();

function taskDisplayName(taskId, taskSubtypes = {}) {
    const normalizedTaskId = String(taskId || '');
    const baseTask = normalizedTaskId.replace(/_\d+$/, '');
    const subtype = String(taskSubtypes?.[normalizedTaskId] || '');
    const lang = typeof getCurrentLang === 'function' ? getCurrentLang() : 'zh';
    if (baseTask === 'simulate') {
        const simulationNames = lang === 'en'
            ? {
                cfd: 'CFD Simulation',
                structural: 'Structural Check',
                characteristic: 'Characteristic Map',
                weak_coupling: 'Whole-engine 0-D Weak Coupling',
                postprocess: 'CFD Post-processing',
                integrated: 'Coupled Workflow',
                status: 'Run Status',
                stop: 'Stop Run'
            }
            : {
                cfd: 'CFD仿真',
                structural: '结构强度校核',
                characteristic: '特性线计算',
                weak_coupling: '总体0D弱耦合',
                postprocess: 'CFD后处理',
                integrated: '整机流程',
                status: '运行状态查询',
                stop: '停止运行'
        };
        if (simulationNames[subtype]) return simulationNames[subtype];
        if (normalizedTaskId !== 'simulate') return normalizedTaskId;
    }
    if (baseTask === 'evaluate' && subtype === 'report') {
        return lang === 'en' ? 'Read Saved Results' : '读取已有结果';
    }
    return taskNames[baseTask] || normalizedTaskId;
}

// 语言切换时更新 taskNames
document.addEventListener('languageChanged', function(e) {
    taskNames = getTaskNames();
    console.log('[i18n] taskNames updated for language:', e.detail.lang);
});

// 详细任务描述映射（用于显示具体任务内容）
// 详细任务描述映射（使用 i18n 模块获取翻译）
function getActionDescriptions() {
    const lang = typeof getCurrentLang === 'function' ? getCurrentLang() : 'zh';
    if (lang === 'en') {
        return {
            // Coordinator actions
            '分析用户意图': 'Parsing your requirements...',
            '分派设计任务': 'Task → Generative Design',
            '分派评估任务': 'Task → Performance Evaluation',
            '分派优化任务': 'Task → Design Optimization',
            '分派可视化任务': 'Task → Geometry Visualization',
            '分派仿真任务': 'Task → Physics Validation',
            '分派CFD仿真任务': 'Task → CFD Simulation',
            '分派对话任务': 'Task → Q&A',
            '分派知识询问/闲聊任务': 'Task → Chat',
            // Design expert actions
            '执行设计': 'Running: Generating design schemes...',
            '返回设计结果': '✓ Design Complete',
            '需要用户补充信息': '⏸ Waiting for parameters',
            // Evaluation expert actions
            '执行评估': 'Running: Evaluating performance...',
            '返回评估结果': '✓ Evaluation Complete',
            // Optimization expert actions
            '执行优化': 'Running: LLM-driven optimization...',
            '返回优化结果': '✓ Optimization Complete',
            // Visualization expert actions
            '执行可视化': 'Running: Generating geometry visualization...',
            '返回可视化结果': '✓ Visualization Complete',
            // Simulation expert actions
            '执行仿真': 'Running: CFD simulation...',
            '返回仿真结果': '✓ Simulation Complete',
            // Chat expert actions
            '处理对话': 'Running: Processing chat request...',
            '返回回答': '✓ Response Complete',
            '返回上下文感知回答': '✓ Response Complete',
            '修改仿真配置': 'Running: Modifying simulation config...',
            // Generic actions
            '用户交互': 'Waiting for user input...',
            // Multi-task actions (already in English from backend i18n)
            'Starting multi-task sequence': 'Starting multi-task sequence',
            'Dispatching task': 'Dispatching task',
        };
    }
    // 默认中文
    return {
        // 协调者动作
        '分析用户意图': '正在解析您的需求...',
        '分派设计任务': '任务分配 → 生成式设计',
        '分派评估任务': '任务分配 → 性能评估',
        '分派优化任务': '任务分配 → 优化迭代',
        '分派可视化任务': '任务分配 → 几何可视化',
        '分派仿真任务': '任务分配 → 物理验证',
        '分派CFD仿真任务': '任务分配 → CFD仿真分析',
        '分派对话任务': '任务分配 → 知识问答',
        '分派知识询问/闲聊任务': '任务分配 → 对话交流',
        // 设计专家动作
        '执行设计': '执行中：生成设计方案...',
        '返回设计结果': '✓ 设计完成',
        '需要用户补充信息': '⏸ 等待参数补充',
        // 评估专家动作
        '执行评估': '执行中：评估叶片性能...',
        '返回评估结果': '✓ 评估完成',
        // 优化专家动作
        '执行优化': '执行中：LLM驱动优化迭代...',
        '返回优化结果': '✓ 优化完成',
        // 可视化专家动作
        '执行可视化': '执行中：生成几何可视化...',
        '返回可视化结果': '✓ 可视化完成',
        // 仿真专家动作
        '执行仿真': '执行中：CFD仿真计算...',
        '返回仿真结果': '✓ 仿真完成',
        // 对话专家动作
        '处理对话': '执行中：处理对话请求...',
        '返回回答': '✓ 回答完成',
        '返回上下文感知回答': '✓ 回答完成',
        '修改仿真配置': '执行中：修改仿真参数...',
        // 通用动作
        '用户交互': '等待用户输入...',
    };
}

// 保持向后兼容的变量，动态获取
let actionDescriptions = getActionDescriptions();

// 监听语言变化事件，更新动作描述映射
document.addEventListener('languageChanged', function(e) {
    actionDescriptions = getActionDescriptions();
    console.log('[i18n] actionDescriptions updated for language:', e.detail.lang);
});

let completedAgents = new Set();  // 已完成的Agent
let addedTimelineKeys = new Set();  // 已添加的时间线项key（用于去重）
const collaborationTaskGroups = new Map();

function resetCollaborationHistory() {
    resetAgentStatus();
    addedTimelineKeys.clear();
    collaborationTaskGroups.clear();
    document.getElementById('collaborationTimeline').replaceChildren();
}

function collaborationTaskGroup(task) {
    if (!collaborationTaskGroups.has(task.task_id)) {
        const group = document.createElement('section');
        group.className = 'collaboration-task';
        const title = document.createElement('div');
        title.className = 'session-divider';
        const label = task.display_title || task.goal || '工程任务';
        title.textContent = compactCollaborationText(typeof hideTechnicalDetails === 'function' ? hideTechnicalDetails(label) : label);
        group.appendChild(title);
        const timeline = document.getElementById('collaborationTimeline');
        timeline.insertBefore(group, timeline.firstChild);
        collaborationTaskGroups.set(task.task_id, group);
    }
    return collaborationTaskGroups.get(task.task_id);
}

function renderBackgroundTaskEvents(task) {
    const events = task.agent_events || [];
    if (!events.length) return;
    const timeline = collaborationTaskGroup(task);
    for (const event of events) {
        const key = `${task.task_id}:${event.event_id}`;
        if (addedTimelineKeys.has(key)) continue;
        handleNativeAgentStatus(event, {timeline, eventId: key, timestamp: event.timestamp});
    }
}

// 重置Agent状态（新任务开始时调用）- 保留历史记录
function resetAgentStatus() {
    if (typeof invalidateBackgroundAgentDisplay === 'function') invalidateBackgroundAgentDisplay();
    completedAgents.clear();

    // 重置所有Agent节点的状态（但保留历史时间线）
    document.querySelectorAll('.agent-node').forEach(node => {
        node.classList.remove('active', 'completed');
    });
    document.querySelectorAll('.component-agent-node').forEach(node => {
        node.classList.remove('active');
    });
    document.getElementById('currentTaskDisplay').style.display = 'none';
    document.getElementById('taskQueueDisplay').style.display = 'none';

    // 不清空历史记录，而是添加新会话分隔符
    // 会话分隔符在 addSessionDivider() 中添加
}

function finalizeAgentWorkflowStatus(outcome = 'completed', issues = []) {
    const display = document.getElementById('currentTaskDisplay');
    if (!display || display.style.display === 'none') return;
    const status = display.querySelector('.current-task-status');
    const action = document.getElementById('currentTaskAction');
    const lang = typeof getCurrentLang === 'function' ? getCurrentLang() : 'zh';
    const completed = outcome === 'completed';
    const partial = outcome === 'partial';
    const waiting = outcome === 'waiting_for_user';
    const cancelled = outcome === 'stopped' || outcome === 'cancelled';
    if (status) status.textContent = completed
        ? (lang === 'en' ? 'Completed' : '已完成')
        : partial ? (lang === 'en' ? 'Partially completed' : '部分完成')
        : waiting ? (lang === 'en' ? 'Waiting for your answer' : '等待您的回答')
        : cancelled ? (lang === 'en' ? 'Cancelled' : '已取消')
        : (lang === 'en' ? 'Failed' : '失败');
    if (action) action.textContent = completed
        ? (lang === 'en' ? 'All planned stages are complete' : '全部计划阶段已完成')
        : partial ? (lang === 'en'
            ? 'Some requirements remain unmet. See the conversation or task card.'
            : '部分要求未完成，详情见主对话或任务卡片。')
        : waiting ? (lang === 'en' ? 'Please answer the pending question' : '请回答待确认的问题')
        : cancelled ? (lang === 'en' ? 'The workflow was cancelled' : '任务已取消')
        : (lang === 'en' ? 'The workflow ended with an error' : '任务因错误结束');
    document.querySelectorAll('.task-queue-item').forEach(item => {
        item.classList.remove('active');
        if (completed) item.classList.add('completed');
    });
    document.querySelectorAll('.agent-node.active').forEach(node => {
        node.classList.remove('active');
        if (completed) node.classList.add('completed');
    });
}

// 添加新会话分隔符（标记新一轮对话的开始）
function addSessionDivider(userQuery) {
    const timeline = document.getElementById('collaborationTimeline');

    // 如果是第一次（只有默认提示），清空默认提示
    const defaultHint = timeline.querySelector('div[style*="text-align: center"]');
    if (defaultHint) {
        defaultHint.remove();
    }

    // 创建会话分隔符
    const divider = document.createElement('div');
    divider.className = 'session-divider';

    // 截断过长的查询
    const shortQuery = userQuery.length > 30 ? userQuery.substring(0, 30) + '...' : userQuery;

    const queryEl = document.createElement('span');
    queryEl.className = 'session-query';
    queryEl.textContent = `「${shortQuery}」`;
    const timeEl = document.createElement('span');
    timeEl.className = 'session-time';
    timeEl.textContent = typeof workflowDisplayTimeString === 'function'
        ? workflowDisplayTimeString()
        : new Date().toLocaleTimeString('zh-CN');
    divider.append(queryEl, timeEl);

    // 插入到顶部（倒序显示）
    timeline.insertBefore(divider, timeline.firstChild);

}

// 更新Agent节点状态
function updateComponentAgentStatus(activeAgent, componentId = '') {
    document.querySelectorAll('.component-agent-node').forEach(node => {
        node.classList.remove('active');
    });

    const normalizedComponent = String(componentId || '');
    const componentNode = document.getElementById(`node-component-${normalizedComponent}`);
    if (componentNode) {
        componentNode.classList.add('active');
    }

    if (activeAgent === 'coordinator') {
        const chiefNode = document.getElementById('node-chief-agent');
        if (chiefNode) chiefNode.classList.add('active');
    }
}

function updateAgentNodeStatus(activeAgent, componentId = '') {
    // 清除所有active状态
    document.querySelectorAll('.agent-node').forEach(node => {
        node.classList.remove('active');
    });

    // 设置当前活跃的Agent
    const info = componentAwareAgentInfo(activeAgent, componentId);
    if (info && info.nodeId) {
        const activeNode = document.getElementById(info.nodeId);
        if (activeNode) {
            activeNode.classList.add('active');
        }
    }
    updateComponentAgentStatus(activeAgent, componentId);
}

// 标记Agent为已完成
function markAgentCompleted(agentId) {
    completedAgents.add(agentId);
    const info = componentAwareAgentInfo(agentId, '');
    if (info && info.nodeId) {
        const node = document.getElementById(info.nodeId);
        if (node) {
            node.classList.remove('active');
            node.classList.add('completed');
        }
    }
}

// 更新当前任务展示（显示具体任务内容）
function updateCurrentTaskDisplay(agentId, action, componentId = '') {
    const display = document.getElementById('currentTaskDisplay');
    const info = componentAwareAgentInfo(agentId, componentId);

    // 获取更详细的任务描述
    const detailedAction = actionDescriptions[action] || action;

    document.getElementById('currentAgentIcon').textContent = info.icon;
    document.getElementById('currentAgentName').textContent = info.name;
    document.getElementById('currentTaskAction').textContent = compactCollaborationText(detailedAction);

    display.style.display = 'block';
}

// 更新任务队列展示
function updateTaskQueueDisplay(taskQueue, currentIndex, taskSubtypes = {}) {
    if (!taskQueue || taskQueue.length <= 1) {
        document.getElementById('taskQueueDisplay').style.display = 'none';
        return;
    }

    const container = document.getElementById('taskQueueItems');
    container.innerHTML = '';

    taskQueue.forEach((task, idx) => {
        const item = document.createElement('span');
        item.className = 'task-queue-item';
        if (idx < currentIndex) {
            item.classList.add('completed');
        } else if (idx === currentIndex) {
            item.classList.add('current');
        }
        item.textContent = taskDisplayName(task, taskSubtypes);
        container.appendChild(item);
    });

    document.getElementById('taskQueueDisplay').style.display = 'flex';
}

// 添加时间线项（倒序：新的在上方）- 带去重机制
function addTimelineItem(fromAgent, toAgent, action, isActive = false, componentId = '', options = {}) {
    // 生成唯一key用于去重（同一会话中相同的from-to-action只添加一次）
    const itemKey = options.eventId || `${componentId}-${fromAgent}-${toAgent}-${action}`;
    if (addedTimelineKeys.has(itemKey)) {
        console.log('[Timeline] 跳过重复项:', itemKey);
        return;  // 已经添加过，跳过
    }
    addedTimelineKeys.add(itemKey);

    const timeline = options.timeline || document.getElementById('collaborationTimeline');

    // 如果存在默认提示，移除它
    const defaultHint = timeline.querySelector('div[style*="text-align: center"]');
    if (defaultHint) {
        defaultHint.remove();
    }

    const fromInfo = componentAwareAgentInfo(fromAgent, componentId);
    const toInfo = componentAwareAgentInfo(toAgent, componentId);

    // 获取更详细的任务描述
    const detailedAction = actionDescriptions[action] || action;

    const item = document.createElement('div');
    item.className = 'timeline-item' + (isActive ? ' active' : '');
    item.setAttribute('data-key', itemKey);  // 存储key便于调试
    const agentsEl = document.createElement('div');
    agentsEl.className = 'timeline-agents';
    const fromEl = document.createElement('span');
    fromEl.className = 'timeline-from';
    fromEl.textContent = `${fromInfo.icon || '🤖'} ${fromInfo.name || fromAgent}`;
    const arrowEl = document.createElement('span');
    arrowEl.className = 'timeline-arrow';
    arrowEl.textContent = '→';
    const toEl = document.createElement('span');
    toEl.className = 'timeline-to';
    toEl.textContent = `${toInfo.icon || '🤖'} ${toInfo.name || toAgent}`;
    agentsEl.append(fromEl, arrowEl, toEl);

    const actionEl = document.createElement('div');
    actionEl.className = 'timeline-action';
    actionEl.textContent = compactCollaborationText(detailedAction);
    const timeEl = document.createElement('div');
    timeEl.className = 'timeline-time';
    timeEl.textContent = options.eventId
        ? (options.timestamp ? new Date(options.timestamp).toLocaleTimeString('zh-CN') : '')
        : typeof workflowDisplayTimeString === 'function'
        ? workflowDisplayTimeString()
        : new Date().toLocaleTimeString('zh-CN');
    item.append(agentsEl, actionEl, timeEl);

    // 找到当前会话的分隔符之后插入（如果存在），否则插入到顶部
    const sessionDivider = timeline.querySelector('.session-divider');
    if (sessionDivider) {
        // 在分隔符之后插入（视觉上在分隔符下方，但因为是倒序所以实际是更新的）
        sessionDivider.after(item);
    } else {
        // 插入到顶部
        timeline.insertBefore(item, timeline.firstChild);
    }

    // 滚动到顶部（因为新的在上方）
    const logPanel = document.getElementById('logPanel');
    logPanel.scrollTop = 0;

    // 移除之前的active状态
    timeline.querySelectorAll('.timeline-item.active').forEach((el) => {
        if (el !== item) el.classList.remove('active');
    });
}

// 处理Agent状态更新（从SSE接收）- 增强版
function handleAgentStatus(data) {
    if (data.role) {
        handleNativeAgentStatus(data);
        return;
    }
    const {
        from_agent,
        to_agent,
        action,
        task_queue,
        current_task_index,
        task_subtypes,
        active_agent,
        component_id
    } = data;

    console.log('[AgentStatus] 收到状态更新:', {
        from: from_agent,
        to: to_agent,
        action: action,
        active: active_agent
    });

    // 忽略无效数据
    if (!from_agent || !to_agent || !action) {
        console.log('[AgentStatus] 跳过无效数据');
        return;
    }

    // 确定当前活跃的Agent（优先使用 active_agent，其次是 to_agent）
    const currentActiveAgent = active_agent || to_agent;
    if (component_id && typeof rememberExecutionComponent === 'function') {
        rememberExecutionComponent(component_id);
    }

    // 智能判断：如果是"返回"类动作，活跃的应该是 from_agent（正在处理结果）
    const displayAgent = action.includes('返回') ? from_agent : currentActiveAgent;

    // 更新Agent节点状态
    updateAgentNodeStatus(displayAgent, component_id);

    // 更新当前任务展示（显示详细任务描述）
    updateCurrentTaskDisplay(displayAgent, action, component_id);

    // 更新任务队列展示（多任务序列时显示）
    if (task_queue && task_queue.length > 0) {
        updateTaskQueueDisplay(task_queue, current_task_index, task_subtypes);
    }

    // 添加时间线项（带去重机制和详细描述）
    addTimelineItem(from_agent, to_agent, action, true, component_id);

    // 智能标记Agent完成状态
    if (action) {
        // 返回结果 → 标记 from_agent 完成
        if (action.includes('返回') || action.includes('完成')) {
            markAgentCompleted(from_agent);
        }
        // 分派任务 → 标记 from_agent 完成该阶段
        if (action.includes('分派') && from_agent === 'coordinator') {
            // 协调者分派任务后，协调者这一轮完成
            markAgentCompleted(from_agent);
        }
    }
}

// HTTP 终态响应是 SSE 的兜底：网络抖动时仍恢复协作时间线和最终状态。
function ensureCollaborationStatusFromResponse(logs, workflowStatus = '', issues = []) {
    const timeline = document.getElementById('collaborationTimeline');
    const hasLiveTimeline = Boolean(timeline?.querySelector('.timeline-item'));
    if (!hasLiveTimeline && Array.isArray(logs)) {
        logs.forEach(log => {
            if (!log || typeof log !== 'object') return;
            if (log.role) {
                handleNativeAgentStatus(log);
                return;
            }
            const componentId = log.component_id || log.details?.component_id || '';
            handleAgentStatus({
                from_agent: log.from,
                to_agent: log.to,
                action: log.action,
                component_id: componentId,
                active_agent: log.to,
                task_queue: log.details?.task_queue || [],
                current_task_index: log.details?.current_task_index || 0,
                task_subtypes: log.details?.task_subtypes || {}
            });
        });
    }
    if (workflowStatus === 'completed') finalizeAgentWorkflowStatus('completed');
    if (workflowStatus === 'failed') finalizeAgentWorkflowStatus('failed');
    if (workflowStatus === 'partial') finalizeAgentWorkflowStatus('partial', issues);
}

// 兼容旧的协作日志更新（用于API响应中的完整日志）- 保留历史记录
function updateCollaborationLog(logs) {
    const timeline = document.getElementById('collaborationTimeline');

    // 不再清空，保留历史记录
    if (!logs || logs.length === 0) {
        return;  // 没有新日志时不做任何处理
    }

    // 倒序添加日志（新的在上方）
    logs.slice().reverse().forEach((log, idx) => {
        if (log.role) {
            handleNativeAgentStatus(log);
            return;
        }
        const componentId = log.component_id || log.details?.component_id || '';
        const fromInfo = componentAwareAgentInfo(log.from, componentId);
        const toInfo = componentAwareAgentInfo(log.to, componentId);
        const detailedAction = actionDescriptions[log.action] || log.action;

        const item = document.createElement('div');
        item.className = 'timeline-item';
        const agentsEl = document.createElement('div');
        agentsEl.className = 'timeline-agents';
        const fromEl = document.createElement('span');
        fromEl.className = 'timeline-from';
        fromEl.textContent = `${fromInfo.icon || '🤖'} ${fromInfo.name || log.from || ''}`;
        const arrowEl = document.createElement('span');
        arrowEl.className = 'timeline-arrow';
        arrowEl.textContent = '→';
        const toEl = document.createElement('span');
        toEl.className = 'timeline-to';
        toEl.textContent = `${toInfo.icon || '🤖'} ${toInfo.name || log.to || ''}`;
        agentsEl.append(fromEl, arrowEl, toEl);

        const actionEl = document.createElement('div');
        actionEl.className = 'timeline-action';
        actionEl.textContent = compactCollaborationText(detailedAction);
        const timeEl = document.createElement('div');
        timeEl.className = 'timeline-time';
        const logTime = new Date(log.timestamp);
        timeEl.textContent = Number.isNaN(logTime.getTime()) ? '' : logTime.toLocaleTimeString('zh-CN');
        item.append(agentsEl, actionEl, timeEl);

        // 找到当前会话分隔符之后插入
        const sessionDivider = timeline.querySelector('.session-divider');
        if (sessionDivider) {
            sessionDivider.after(item);
        } else {
            timeline.insertBefore(item, timeline.firstChild);
        }
    });

    // 滚动到顶部
    const logPanel = document.getElementById('logPanel');
    logPanel.scrollTop = 0;
}

// 自动调整输入框高度
userInput.addEventListener('input', function() {
    this.style.height = 'auto';
    this.style.height = Math.min(this.scrollHeight, 120) + 'px';
});

// ==================== 🆕 页面加载时初始化方案预览 ====================
window.addEventListener('load', function() {
    console.log('[Init] 页面加载完成，初始化方案预览');
    SolutionPreview.init();
});


// Native graph events carry role, specialty and phase without inferred routing.
function compactCollaborationText(value) {
    const text = String(value || '').replace(/\s+/g, ' ').trim();
    return Array.from(text).length > 80 ? Array.from(text).slice(0, 79).join('') + '…' : text;
}

function nativeStageDescription(data, en) {
    const labels = {
        decision: ['正在分析下一步', 'Planning the next step'],
        delegation: ['已分派任务', 'Task delegated'],
        tool_start: ['正在执行工程工具', 'Engineering tool running'],
        tool_end: ['工具已返回，等待后续处理', 'Tool returned; awaiting next step'],
        waiting: ['需要补充信息，详见任务卡片', 'Input needed; see the task card'],
        result: ['本阶段已返回结果，详见主对话或任务卡片', 'Stage result available in the conversation or task card']
    };
    return labels[data.phase]?.[en ? 1 : 0] || compactCollaborationText(data.message);
}

function nativeExpertInfo(specialty) {
    const names = {
        design: ['设计', 'Design', 'design'],
        geometry: ['几何', 'Geometry', 'geometry'],
        evaluation: ['评估', 'Evaluation', 'evaluate'],
        optimization: ['优化', 'Optimization', 'optimize'],
        simulation: ['仿真', 'Simulation', 'simulate'],
        visualization: ['展示', 'Visualization', 'visualize']
    };
    const spec = names[specialty];
    if (!spec) return null;
    const en = typeof getCurrentLang === 'function' && getCurrentLang() === 'en';
    return {icon: '◉', name: spec[en ? 1 : 0], nodeId: 'node-' + spec[2]};
}

function handleNativeAgentStatus(data, {recordTimeline = true, timeline, eventId, timestamp} = {}) {
    const role = String(data.role);
    const specialty = String(data.expert || '').split('.').pop();
    const agentId = specialty ? role + '.' + specialty : role;
    document.querySelectorAll('.component-agent-node, .agent-node').forEach(node => {
        node.classList.remove('active');
    });
    const roleNode = document.getElementById(
        role === 'chief' ? 'node-chief-agent' : 'node-component-' + role
    );
    if (roleNode) roleNode.classList.add('active');
    const expert = nativeExpertInfo(specialty);
    if (expert) document.getElementById(expert.nodeId)?.classList.add('active');
    const en = typeof getCurrentLang === 'function' && getCurrentLang() === 'en';
    const phases = {
        decision: ['模型决策', 'Model decision'],
        delegation: ['委派', 'Delegation'],
        tool_start: ['工具执行', 'Tool running'],
        tool_end: ['工具返回', 'Tool result'],
        waiting: ['等待输入', 'Waiting'],
        result: ['结果', 'Result']
    };
    const phase = phases[data.phase] || [data.phase || '', data.phase || ''];
    const description = nativeStageDescription(data, en);
    updateCurrentTaskDisplay(agentId, description, role);
    const status = document.querySelector('#currentTaskDisplay .current-task-status');
    if (status) status.textContent = phase[en ? 1 : 0];
    document.getElementById('taskQueueDisplay').style.display = 'none';
    if (recordTimeline && (data.phase !== 'decision' || data.message)) {
        addTimelineItem(data.from_agent || role, data.to_agent || agentId, description, true, role,
            {timeline, eventId, timestamp});
    }
}

async function cancelAgentGraph() {
    const button = document.getElementById('cancelGraphButton');
    if (button) button.disabled = true;
    try {
        const response = await fetch('/api/chat/cancel', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({session_id: sessionId})
        });
        const data = await response.json();
        if (!response.ok) throw new Error(data.error || 'Cancel failed');
        const en = typeof getCurrentLang === 'function' && getCurrentLang() === 'en';
        showAgentUpdateMessage(data.cancelled
            ? (en ? 'Cancellation requested; no further graph actions will start.' : '已请求取消，图将停止后续动作。')
            : (en ? 'No active or waiting task.' : '当前没有运行或等待中的任务。'));
    } catch (error) {
        showAgentUpdateMessage(error.message, 'error');
    } finally {
        if (button) button.disabled = false;
    }
}
