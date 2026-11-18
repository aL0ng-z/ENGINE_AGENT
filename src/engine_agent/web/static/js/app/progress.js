// ==================== 重新设计的进度条系统 ====================

let progressResetTimer = null;

// 进度条重置函数 - 确保每次都从干净状态开始
function resetProgress() {
    if (progressResetTimer !== null) {
        window.clearTimeout(progressResetTimer);
        progressResetTimer = null;
    }
    console.log('[进度条] 重置进度条');
    const progressBar = document.getElementById('progressBar');
    const progressPercentage = document.getElementById('progressPercentage');
    const progressStage = document.getElementById('progressStage');
    const progressMessage = document.getElementById('progressMessage');

    if (progressBar) progressBar.style.width = '0%';
    if (progressPercentage) progressPercentage.textContent = '0%';
    if (progressStage) progressStage.textContent = '';
    if (progressMessage) progressMessage.textContent = '';
}

function characteristicFiniteNumber(value, fallback = 0) {
    const numeric = Number(value);
    return Number.isFinite(numeric) ? numeric : fallback;
}

function characteristicNonNegativeNumber(value) {
    return Math.max(0, characteristicFiniteNumber(value, 0));
}

function characteristicProgressPercent(completed, total, fallback = 0) {
    const safeFallback = Math.min(
        100,
        Math.max(0, characteristicFiniteNumber(fallback, 0))
    );
    const safeTotal = characteristicFiniteNumber(total, 0);
    if (safeTotal <= 0) {
        return Math.round(safeFallback);
    }
    const ratio = characteristicNonNegativeNumber(completed) / safeTotal;
    return Math.round(Math.min(1, ratio) * 100);
}

function characteristicSpeedCount(data = {}) {
    const declared = Math.floor(characteristicNonNegativeNumber(data.total_speeds));
    if (declared > 0) {
        return declared;
    }
    return Array.isArray(data.planned_speeds) ? data.planned_speeds.length : 0;
}

function characteristicSpeedLabel(value) {
    const fraction = characteristicFiniteNumber(value, 1.0);
    return `${formatEngineeringNumber(fraction * 100)}%`;
}

function characteristicDirectionLabel(value) {
    const labels = {
        initial: '初始点',
        seed: '收敛种子',
        stall: '失速端',
        choke: '堵塞端',
        bisection: '失速二分'
    };
    const direction = value == null ? '' : String(value);
    return labels[direction] || direction || '工况';
}

// 显示进度条
function showProgress() {
    console.log('[进度条] 显示进度条');
    const container = document.getElementById('progressContainer');
    if (container) {
        // 先重置，再显示
        resetProgress();
        container.classList.add('active');
        // 设置初始状态
        updateProgress(0, '准备中', '正在启动叶片设计任务...');
    } else {
        console.error('[进度条] 找不到progressContainer元素');
    }
}

// 隐藏进度条
function hideProgress() {
    console.log('[进度条] 隐藏进度条');
    const container = document.getElementById('progressContainer');
    if (container) {
        container.classList.remove('active');
        // 隐藏后重置状态，为下次使用做准备
        if (progressResetTimer !== null) window.clearTimeout(progressResetTimer);
        progressResetTimer = window.setTimeout(() => {
            progressResetTimer = null;
            resetProgress();
        }, 500);
    }
}

// ==================== Agent 执行动态聊天分组 ====================

let activeAgentUpdateGroup = null;

// ==================== 阶段结果渐进展示 ====================

const TASK_RESULT_REVEAL_DELAY_MS = 260;
const TASK_RESULT_CARD_GAP_MS = 320;
const TASK_RESULT_TABLE_ROW_BATCH_SIZE = 4;
const ENGINEERING_WORKSPACE_STAGES = new Set([
    'visualization_start',
    'visualization_image',
    'visualization_interactive',
    'visualization_unavailable',
    'simulation_start',
    'simulation_plan',
    'simulation_step',
    'solver_monitor_ready',
    'simulation_solve_start',
    'simulation_solve_end',
    'characteristic_progress',
    'simulation_complete',
    'simulation_error'
]);
let taskResultRevealQueue = [];
let activeTaskResultReveal = null;
let taskResultRevealTimer = null;
let taskResultRevealGeneration = 0;
let taskResultRevealIdleResolvers = [];

function isMarkdownTableSeparator(line) {
    const normalized = String(line || '').trim().replace(/^\|/, '').replace(/\|$/, '');
    const cells = normalized.split('|').map(cell => cell.trim());
    return cells.length >= 2 && cells.every(cell => /^:?-{3,}:?$/.test(cell));
}

function appendTaskResultRevealFrame(frames, current, fragment, separator = '\n\n') {
    const text = String(fragment || '').trimEnd();
    if (!text) return current;
    const next = current ? `${current}${separator}${text}` : text;
    if (frames[frames.length - 1] !== next) frames.push(next);
    return next;
}

// 工程结果按段落、代码块和 Markdown 表格拆分；表格按行批次增长，避免逐字渲染破坏结构。
function buildTaskResultRevealFrames(markdown) {
    const source = String(markdown || '').replace(/\r\n?/g, '\n').trim();
    if (!source) return [''];

    const lines = source.split('\n');
    const frames = [];
    let current = '';
    let index = 0;

    while (index < lines.length) {
        while (index < lines.length && !lines[index].trim()) index += 1;
        if (index >= lines.length) break;

        const line = lines[index];
        if (/^\s*```/.test(line)) {
            const codeLines = [line];
            index += 1;
            while (index < lines.length) {
                codeLines.push(lines[index]);
                const closesFence = /^\s*```\s*$/.test(lines[index]);
                index += 1;
                if (closesFence) break;
            }
            current = appendTaskResultRevealFrame(frames, current, codeLines.join('\n'));
            continue;
        }

        const startsTable = (
            index + 1 < lines.length
            && line.includes('|')
            && isMarkdownTableSeparator(lines[index + 1])
        );
        if (startsTable) {
            const tableHeader = [line, lines[index + 1]];
            index += 2;
            const tableRows = [];
            while (index < lines.length && lines[index].trim() && lines[index].includes('|')) {
                tableRows.push(lines[index]);
                index += 1;
            }

            const firstRows = tableRows.slice(0, TASK_RESULT_TABLE_ROW_BATCH_SIZE);
            current = appendTaskResultRevealFrame(
                frames,
                current,
                [...tableHeader, ...firstRows].join('\n')
            );
            for (
                let rowIndex = TASK_RESULT_TABLE_ROW_BATCH_SIZE;
                rowIndex < tableRows.length;
                rowIndex += TASK_RESULT_TABLE_ROW_BATCH_SIZE
            ) {
                current = appendTaskResultRevealFrame(
                    frames,
                    current,
                    tableRows
                        .slice(rowIndex, rowIndex + TASK_RESULT_TABLE_ROW_BATCH_SIZE)
                        .join('\n'),
                    '\n'
                );
            }
            continue;
        }

        const blockLines = [];
        while (index < lines.length && lines[index].trim()) {
            blockLines.push(lines[index]);
            index += 1;
        }
        current = appendTaskResultRevealFrame(frames, current, blockLines.join('\n'));
    }

    return frames.length ? frames : [source];
}

function revealAgentPlanMessage(textElement, message) {
    const frames = buildTaskResultRevealFrames(message);
    textElement.innerHTML = renderMarkdownSafe(frames[0]);
    frames.slice(1).forEach((frame, index) => {
        setTimeout(() => {
            textElement.innerHTML = renderMarkdownSafe(frame);
            chatContainer.scrollTop = chatContainer.scrollHeight;
        }, TASK_RESULT_REVEAL_DELAY_MS * (index + 1));
    });
}

function currentTaskResultRevealSession() {
    return typeof sessionId === 'undefined' ? '' : String(sessionId || '');
}

function taskResultRevealBelongsToCurrentSession(job) {
    return !job.sessionId || job.sessionId === currentTaskResultRevealSession();
}

function resolveTaskResultRevealIdle() {
    if (activeTaskResultReveal || taskResultRevealQueue.length || taskResultRevealTimer !== null) {
        return;
    }
    const resolvers = taskResultRevealIdleResolvers;
    taskResultRevealIdleResolvers = [];
    resolvers.forEach(resolve => resolve());
}

function renderTaskResultRevealFrame(job, frame, isFinal) {
    if (!job.messageElement) {
        job.messageElement = addMessage('assistant', frame);
        if (job.messageElement) {
            job.messageElement.dataset.turnId = job.turnId || '';
            job.messageElement.dataset.presentation = 'task-result';
        }
    } else {
        const contentElement = job.messageElement.querySelector('.message-content');
        if (contentElement) {
            contentElement.innerHTML = renderMarkdownSafe(frame);
            if (contentElement.querySelector('table')) {
                contentElement.classList.add('has-data-table');
            } else {
                contentElement.classList.remove('has-data-table');
            }
        }
    }

    if (job.messageElement) {
        if (isFinal) {
            job.messageElement.classList.remove('task-result-revealing');
        } else {
            job.messageElement.classList.add('task-result-revealing');
        }
    }
    chatContainer.scrollTop = chatContainer.scrollHeight;
}

function processTaskResultRevealQueue() {
    taskResultRevealTimer = null;
    if (!activeTaskResultReveal) {
        activeTaskResultReveal = taskResultRevealQueue.shift() || null;
    }
    const job = activeTaskResultReveal;
    if (!job) {
        resolveTaskResultRevealIdle();
        return;
    }
    if (
        job.generation !== taskResultRevealGeneration
        || !taskResultRevealBelongsToCurrentSession(job)
    ) {
        activeTaskResultReveal = null;
        processTaskResultRevealQueue();
        return;
    }

    const frame = job.frames[job.frameIndex];
    const isFinal = job.frameIndex >= job.frames.length - 1;
    renderTaskResultRevealFrame(job, frame, isFinal);
    job.frameIndex += 1;

    if (isFinal) activeTaskResultReveal = null;
    taskResultRevealTimer = setTimeout(
        processTaskResultRevealQueue,
        isFinal ? TASK_RESULT_CARD_GAP_MS : TASK_RESULT_REVEAL_DELAY_MS
    );
}

function enqueueTaskResultReveal(markdown, options = {}) {
    const frames = buildTaskResultRevealFrames(markdown);
    taskResultRevealQueue.push({
        frames,
        frameIndex: 0,
        messageElement: null,
        sessionId: currentTaskResultRevealSession(),
        turnId: String(options.turnId || activeProgressTurnId || ''),
        generation: taskResultRevealGeneration
    });
    if (!activeTaskResultReveal && taskResultRevealTimer === null) {
        processTaskResultRevealQueue();
    }
}

function waitForTaskResultReveals() {
    if (!activeTaskResultReveal && !taskResultRevealQueue.length && taskResultRevealTimer === null) {
        return Promise.resolve();
    }
    return new Promise(resolve => taskResultRevealIdleResolvers.push(resolve));
}

function flushTaskResultReveals() {
    if (taskResultRevealTimer !== null) {
        clearTimeout(taskResultRevealTimer);
        taskResultRevealTimer = null;
    }
    const jobs = [activeTaskResultReveal, ...taskResultRevealQueue].filter(Boolean);
    activeTaskResultReveal = null;
    taskResultRevealQueue = [];
    jobs.forEach(job => {
        if (!taskResultRevealBelongsToCurrentSession(job)) return;
        renderTaskResultRevealFrame(job, job.frames[job.frames.length - 1], true);
    });
    resolveTaskResultRevealIdle();
}

function cancelTaskResultReveals() {
    if (taskResultRevealTimer !== null) {
        clearTimeout(taskResultRevealTimer);
        taskResultRevealTimer = null;
    }
    taskResultRevealGeneration += 1;
    if (activeTaskResultReveal?.messageElement) {
        activeTaskResultReveal.messageElement.classList.remove('task-result-revealing');
    }
    activeTaskResultReveal = null;
    taskResultRevealQueue = [];
    resolveTaskResultRevealIdle();
}

function resetAgentUpdateGroup() {
    activeAgentUpdateGroup = null;
}

function finalizeAgentUpdateGroup() {
    if (activeAgentUpdateGroup?.messageElement) {
        activeAgentUpdateGroup.messageElement.classList.add('finalized');
    }
    activeAgentUpdateGroup = null;
}

function createAgentUpdateGroup(turnId, timestamp = null) {
    const isEn = typeof I18N !== 'undefined' && I18N.currentLang === 'en';
    const messageElement = document.createElement('div');
    messageElement.className = 'message assistant agent-update-message';
    if (turnId) messageElement.dataset.turnId = turnId;

    const contentElement = document.createElement('div');
    contentElement.className = 'message-content agent-update-content';
    const headerElement = document.createElement('div');
    headerElement.className = 'agent-update-header';
    headerElement.textContent = isEn ? 'Agent execution updates' : '任务规划 / Agent 执行动态';
    const itemsElement = document.createElement('div');
    itemsElement.className = 'agent-update-items';
    contentElement.append(headerElement, itemsElement);

    const metaElement = document.createElement('div');
    metaElement.className = 'message-meta';
    const parsedTimestamp = timestamp ? new Date(timestamp) : new Date();
    const liveDisplayTime = typeof workflowDisplayTimeString === 'function'
        ? workflowDisplayTimeString()
        : new Date().toLocaleTimeString('zh-CN');
    metaElement.textContent = Number.isNaN(parsedTimestamp.getTime())
        ? liveDisplayTime
        : (timestamp ? parsedTimestamp.toLocaleTimeString('zh-CN') : liveDisplayTime);

    messageElement.append(contentElement, metaElement);
    chatContainer.appendChild(messageElement);
    chatContainer.scrollTop = chatContainer.scrollHeight;
    return {turnId, messageElement, itemsElement};
}

function showAgentUpdateMessage(message, thinkingType = 'info', options = {}) {
    const icons = {
        'info': '💭',
        'success': '✅',
        'warning': '⚠️',
        'dispatch': '🚀',
        'plan': '📋'
    };
    const safeType = Object.prototype.hasOwnProperty.call(icons, thinkingType) ? thinkingType : 'info';
    const turnId = String(options.turnId || activeProgressTurnId || '');
    if (!activeAgentUpdateGroup || activeAgentUpdateGroup.turnId !== turnId) {
        activeAgentUpdateGroup = createAgentUpdateGroup(turnId, options.timestamp);
    }

    const messageEl = document.createElement('div');
    messageEl.className = `agent-update-item ${safeType}`;

    const iconEl = document.createElement('span');
    iconEl.className = 'agent-update-icon';
    iconEl.textContent = icons[safeType];

    const textEl = document.createElement('span');
    textEl.className = 'agent-update-text';
    if (safeType === 'plan') {
        revealAgentPlanMessage(textEl, message);
    } else {
        textEl.textContent = message == null ? '' : String(message);
    }

    messageEl.appendChild(iconEl);
    messageEl.appendChild(textEl);
    activeAgentUpdateGroup.itemsElement.appendChild(messageEl);
    chatContainer.scrollTop = chatContainer.scrollHeight;
    console.log('[AgentUpdate] 显示:', message, '类型:', safeType);
}

function restoreAgentUpdateEvent(message) {
    if (!message || message.event_type !== 'agent_update') return false;
    showAgentUpdateMessage(
        message.content,
        message.presentation_type || 'info',
        {
            turnId: message.turn_id || '',
            timestamp: message.timestamp || null
        }
    );
    return true;
}

// 更新进度
function updateProgress(progress, stage, message) {
    const progressBar = document.getElementById('progressBar');
    const progressPercentage = document.getElementById('progressPercentage');
    const progressStage = document.getElementById('progressStage');
    const progressMessage = document.getElementById('progressMessage');

    if (progressBar) progressBar.style.width = progress + '%';
    if (progressPercentage) progressPercentage.textContent = Math.round(progress) + '%';
    if (progressStage) progressStage.textContent = stage;
    if (progressMessage) progressMessage.textContent = message;

    console.log(`[进度条] 更新: ${Math.round(progress)}% - ${stage} - ${message}`);
}

let progressRecovery = null;
let restoredProgressTurnId = null;

function createProgressRecovery(turnId) {
    return {sessionId, turnId, sequence: 0, attempt: 0, timer: null, needsSnapshot: false, needsFinalHistory: false, skipTokens: false, recovering: false, requestInterrupted: false};
}

function isCurrentProgressRecovery(recovery) {
    return recovery === progressRecovery && recovery.sessionId === sessionId
        && recovery.turnId === activeProgressTurnId;
}

function scheduleProgressReconnect(recovery, needsSnapshot = false) {
    if (!isCurrentProgressRecovery(recovery)) return;
    recovery.needsSnapshot ||= needsSnapshot;
    if (progressEventSource) progressEventSource.close();
    progressEventSource = null;
    if (recovery.timer !== null) return;
    const delay = Math.min(1000 * (2 ** Math.min(recovery.attempt++, 5)), 30000);
    recovery.timer = setTimeout(() => {
        recovery.timer = null;
        if (!isCurrentProgressRecovery(recovery)) return;
        if (recovery.needsSnapshot) recoverProgressSnapshot(recovery);
        else connectProgressStream(recovery.turnId, true);
    }, delay);
}

async function recoverProgressSnapshot(recovery) {
    if (!isCurrentProgressRecovery(recovery) || recovery.recovering) return;
    recovery.recovering = true;
    try {
        const response = await fetch(`/api/progress/${encodeURIComponent(recovery.sessionId)}/snapshot?turn_id=${encodeURIComponent(recovery.turnId)}`);
        if (!isCurrentProgressRecovery(recovery)) return;
        if (response.status === 404) {
            closeProgressStream();
            activeProgressTurnId = null;
            hideProgress();
            if (recovery.requestInterrupted) {
                isProcessing = false;
                sendButton.disabled = typeof isFullAccessModeSaving === 'function' && isFullAccessModeSaving();
                sendButton.textContent = typeof t === 'function' ? t('btn_send') : '发送';
                statusIndicator.className = 'status-indicator ready';
                statusText.textContent = '尚未确认该轮请求已接收；请查看历史后决定是否重新提交。';
            }
            return;
        }
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const snapshot = await response.json();
        if (!isCurrentProgressRecovery(recovery)) return;
        recovery.sequence = Number(snapshot.cursor) || 0;
        recovery.needsSnapshot = false;
        recovery.needsFinalHistory = true;
        recovery.skipTokens = true;
        if (typeof restoreConversationMessages === 'function') {
            restoreConversationMessages(snapshot.conversation_history || []);
        }
        for (const [component, workspace] of Object.entries(snapshot.component_workspaces || {})) {
            const update = {component_id: component, ...workspace};
            if (typeof rememberLiveComponentWorkspace === 'function') rememberLiveComponentWorkspace(component, update);
            if (typeof activeComponentId !== 'undefined' && component === activeComponentId
                && typeof renderComponentDesignPreview === 'function') {
                renderComponentDesignPreview(workspace.design_params, workspace.component_state || {});
            }
        }
        if (typeof restoreSimulationRuns === 'function') restoreSimulationRuns(snapshot.simulation_runs || []);
        const terminal = ['succeeded', 'partial', 'failed', 'stopped', 'cancelled', 'interrupted', 'waiting'].includes(snapshot.turn_status);
        if (terminal) {
            restoredProgressTurnId = recovery.turnId;
            if (typeof streamOutputCompleted !== 'undefined') streamOutputCompleted = true;
            if (typeof finalizeAgentWorkflowStatus === 'function'
                        && !(typeof hasBackgroundTaskHistory === 'function' && hasBackgroundTaskHistory())) {
                const outcome = {succeeded: 'completed', waiting: 'waiting_for_user', partial: 'partial',
                    stopped: 'stopped', cancelled: 'stopped'}[snapshot.turn_status] || 'failed';
                finalizeAgentWorkflowStatus(outcome, snapshot.issues || []);
            }
            closeProgressStream();
            activeProgressTurnId = null;
            hideProgress();
            if (recovery.requestInterrupted) {
                isProcessing = false;
                sendButton.disabled = typeof isFullAccessModeSaving === 'function' && isFullAccessModeSaving();
                sendButton.textContent = typeof t === 'function' ? t('btn_send') : '发送';
                statusText.textContent = snapshot.turn_status === 'waiting' ? '等待您的回答...' : '任务状态已恢复，可以继续提问';
                statusIndicator.className = snapshot.turn_status === 'waiting' ? 'status-indicator waiting' : 'status-indicator ready';
            }
            if (typeof flushBackgroundTaskPresentation === 'function') flushBackgroundTaskPresentation();
            if (typeof pollBackgroundTasks === 'function') pollBackgroundTasks();
        } else {
            if (typeof streamOutputCompleted !== 'undefined') streamOutputCompleted = false;
            if (typeof showAgentUpdateMessage === 'function') {
                showAgentUpdateMessage('连接已恢复；缺失的实时片段不作为完整答复，任务结束后将恢复完整记录。', 'info', {turnId: recovery.turnId});
            }
            connectProgressStream(recovery.turnId, true);
        }
    } catch (error) {
        if (isCurrentProgressRecovery(recovery)) scheduleProgressReconnect(recovery, true);
    } finally {
        recovery.recovering = false;
    }
}

// 完全关闭 SSE，并使旧会话的重连/快照请求失效。
function closeProgressStream(preserveRecovery = false) {
    if (progressRecovery?.timer !== null && progressRecovery?.timer !== undefined) {
        clearTimeout(progressRecovery.timer);
        progressRecovery.timer = null;
    }
    if (!preserveRecovery) progressRecovery = null;
    console.log('[SSE] 关闭连接');
    if (progressEventSource) {
        try {
            progressEventSource.close();
        } catch (e) {
            console.error('[SSE] 关闭连接失败:', e);
        }
        progressEventSource = null;
    }
}

// 建立SSE连接
function connectProgressStream(turnId = null, resume = false) {
    // 先完全关闭之前的连接
    closeProgressStream(resume);
    activeProgressTurnId = turnId;
    if (!resume || !progressRecovery || progressRecovery.sessionId !== sessionId || progressRecovery.turnId !== turnId) {
        progressRecovery = createProgressRecovery(turnId);
    }
    const recovery = progressRecovery;

    const turnQuery = turnId ? `?turn_id=${encodeURIComponent(turnId)}` : '';
    const progressUrl = `/api/progress/${encodeURIComponent(sessionId)}${turnQuery}${turnQuery ? '&' : '?'}after=${recovery.sequence}`;
    console.log('[SSE] 建立新连接:', progressUrl);

    try {
        // 建立新的SSE连接
        const streamSessionId = sessionId;
        const streamTurnId = turnId;
        const eventSource = new EventSource(progressUrl);
        progressEventSource = eventSource;

        eventSource.onopen = () => {
            console.log('[SSE] ✅ 连接成功建立');
        };

        eventSource.onmessage = (event) => {
            try {
                if (
                    progressEventSource !== eventSource
                    || sessionId !== streamSessionId
                    || activeProgressTurnId !== streamTurnId
                ) {
                    return;
                }
                const data = JSON.parse(event.data);
                if (data.type === 'resync_required') {
                    scheduleProgressReconnect(recovery, true);
                    return;
                }
                if (data.type === 'transport_error') {
                    scheduleProgressReconnect(recovery);
                    return;
                }
                if (Number.isSafeInteger(data.sequence)) {
                    if (data.sequence <= recovery.sequence) return;
                    if (data.sequence !== recovery.sequence + 1) {
                        scheduleProgressReconnect(recovery, true);
                        return;
                    }
                    recovery.sequence = data.sequence;
                }
                recovery.attempt = 0;
                if (recovery.needsFinalHistory && ['complete', 'error'].includes(data.type)) {
                    scheduleProgressReconnect(recovery, true);
                    return;
                }
                if (data.stage === 'llm_stream_start') recovery.skipTokens = false;
                if (recovery.skipTokens && ['llm_stream', 'llm_stream_end'].includes(data.stage)) return;
                if (data.stage !== 'llm_stream' && data.type !== 'heartbeat') {
                    console.log('[SSE] 事件:', data.stage || data.type, 'progress:', data.progress);
                }

                // 忽略空消息和心跳
                if (!data || Object.keys(data).length === 0 || data.type === 'heartbeat') {
                    return;
                }

                // 同一对话框由后端识别当前部件；任务开始前同步右侧工作区。
                if (
                    data.stage === 'init'
                    && data.component_id
                    && typeof syncRoutedComponent === 'function'
                ) {
                    syncRoutedComponent(data.component_id);
                }

                // 整机长任务会在同一 SSE 中依次切换部件。工程事件到达时先同步
                // 执行部件，再判断右侧工作区，避免涡轮等后续部件的实时监控事件
                // 因仍停留在上一部件而被丢弃。用户主动固定工作区时仍尊重其选择。
                if (
                    data.component_id
                    && ENGINEERING_WORKSPACE_STAGES.has(data.stage)
                ) {
                    if (typeof rememberExecutionComponent === 'function') {
                        rememberExecutionComponent(data.component_id);
                    }
                    if (typeof syncRoutedComponent === 'function') {
                        syncRoutedComponent(data.component_id);
                    }
                }

                // ✅ 处理Agent协作状态更新
                if (data.stage === 'agent_status') {
                    console.log('[SSE] ✅ Agent状态更新:', data.from_agent, '→', data.to_agent, data.action);
                    handleAgentStatus(data);
                }

                // ✅ 处理思考过程消息
                if (data.stage === 'thinking') {
                    console.log('[SSE] ✅ 思考过程:', data.message);
                    showAgentUpdateMessage(
                        data.message,
                        data.thinking_type || 'info',
                        {turnId: streamTurnId}
                    );
                }

                // ✅ 处理LLM流式输出
                if (data.stage === 'llm_stream_start') {
                    console.log('[SSE] ✅ LLM流式输出开始');
                    startLLMStream();
                }

                if (data.stage === 'llm_stream' && data.token) {
                    appendLLMToken(data.token);
                }

                if (data.stage === 'llm_stream_end') {
                    console.log('[SSE] ✅ LLM流式输出结束');
                    endLLMStream();
                }

                // ✅ 交互式可视化只接受 Artifact 身份与后端生成的 Viewer URL。
                if (data.stage === 'visualization_interactive' && eventTargetsActiveWorkspace(data)) {
                    const visualizationUrl = visualizationUrlForArtifact(data);
                    if (!visualizationUrl) {
                        console.warn('[SSE] 忽略缺少有效 Artifact 身份的交互式可视化事件');
                    } else {
                        console.log('[SSE] ✅ 收到交互式可视化:', data.artifact_id, '类型:', data.viz_type || 'cfd');
                        upsertSimulationRun(data, {
                            analysisType: data.viz_type || data.analysis_type || 'cfd',
                            computationStatus: 'completed',
                            viewerStatus: 'ready',
                            artifactId: data.artifact_id,
                            visualizationUrl,
                            retryable: false,
                            presentationMessage: data.message || ''
                        });
                        renderSimulationRunCards();
                    }
                }

                // ✅ 处理可视化开始信号（清空图库准备接收新图片）
                if (
                    data.stage === 'visualization_start'
                    && data.component_id
                    && typeof clearLiveComponentGallery === 'function'
                ) {
                    clearLiveComponentGallery(data.component_id);
                }
                if (data.stage === 'visualization_start' && eventTargetsActiveWorkspace(data)) {
                    if (['cfd', 'structural'].includes(data.analysis_type)) {
                        upsertSimulationRun(data, {
                            analysisType: data.analysis_type,
                            viewerStatus: 'pending'
                        });
                        renderSimulationRunCards();
                    } else {
                        console.log('[SSE] ✅ 可视化任务开始，清空图库');
                        const generationId = String(data.generation_id || '');
                        if (
                            !generationId
                            || !visualizationGenerationsWithImages.has(generationId)
                        ) {
                            if (!generationId || generationId !== activeVisualizationGenerationId) {
                                clearGallery();
                            }
                            activeVisualizationGenerationId = generationId;
                        }
                        currentTaskType = 'visualization';
                    }
                }

                if (data.stage === 'visualization_unavailable' && eventTargetsActiveWorkspace(data)) {
                    upsertSimulationRun(data, {
                        analysisType: data.viz_type || data.analysis_type || 'cfd',
                        viewerStatus: 'unavailable',
                        artifactId: data.artifact_id || '',
                        visualizationUrl: '',
                        retryable: Boolean(data.retryable),
                        presentationMessage: data.message || ''
                    });
                    filterHistoryByType('flowfield_interactive');
                }

                // ✅ 处理可视化图片（多方案/单方案均通过此事件接收）
                if (data.stage === 'visualization_image') {
                    const imagePath = artifactUrlFromPayload(
                        data,
                        ['image_artifact_id', 'artifact_id'],
                        ['image_url', 'image_path']
                    );
                    const label = data.label || '可视化结果';
                    const jsonPath = artifactUrlFromPayload(
                        data,
                        ['json_artifact_id'],
                        ['json_url', 'json_path']
                    ) || null;

                    console.log('[SSE] ✅ 收到可视化图片:', label, imagePath);

                    if (imagePath) {
                        const chatOnly = data.display_target === 'chat_only';
                        if (chatOnly && typeof addImage === 'function') {
                            const artifactMatch = imagePath.match(
                                /^\/api\/artifacts\/(a_[0-9a-f]{16})$/
                            );
                            if (artifactMatch) addImage(artifactMatch[1], label);
                        }
                        const generationId = String(data.generation_id || '');
                        const imageItem = {
                            path: imagePath,
                            label,
                            type: 'visualization',
                            jsonPath,
                            artifact_id: data.artifact_id || data.image_artifact_id || '',
                            event_id: data.event_id || '',
                            generation_id: generationId
                        };
                        if (!chatOnly && data.component_id && typeof rememberLiveComponentGalleryItem === 'function') {
                            rememberLiveComponentGalleryItem(data.component_id, imageItem);
                        }
                        if (!chatOnly && generationId) {
                            activeVisualizationGenerationId = generationId;
                            visualizationGenerationsWithImages.add(generationId);
                        }
                        const added = !chatOnly && eventTargetsActiveWorkspace(data) && addImageToGallery(
                            imagePath,
                            label,
                            'visualization',
                            jsonPath,
                            {
                                artifact_id: data.artifact_id || data.image_artifact_id || '',
                                event_id: data.event_id || '',
                                generation_id: generationId
                            }
                        );
                        console.log(
                            added ? '[SSE] ✅ 图片已添加到图库' : '[SSE] ⚠️ 图片已去重',
                            imagePath
                        );
                        if (
                            data.display_target === 'chat_and_gallery'
                            && typeof addImage === 'function'
                        ) {
                            const artifactMatch = imagePath.match(
                                /^\/api\/artifacts\/(a_[0-9a-f]{16})$/
                            );
                            if (artifactMatch) addImage(artifactMatch[1], label);
                        }
                    }
                }

                // 仿真流程卡属于统一聊天区，不应受右侧当前工作区筛选影响。
                // 运行卡与 Viewer 仍只投影到事件所属的活动部件工作区。
                if (data.stage === 'simulation_start') {
                    console.log('[SSE] ✅ CFD仿真开始, target:', data.target_task);
                    currentSimulationTargetTask = data.target_task || 'cfd_visualization';
                    showSimulationProgress(currentSimulationTargetTask);
                    if (eventTargetsActiveWorkspace(data)) {
                        upsertSimulationRun(data, {
                            analysisType: data.analysis_type || (
                                String(data.target_task || '').startsWith('structural_') ? 'structural' : 'cfd'
                            ),
                            computationStatus: 'running',
                            viewerStatus: 'pending',
                            artifactId: '',
                            visualizationUrl: ''
                        });
                        filterHistoryByType('flowfield_interactive');
                    }
                }

                // ✅ 处理仿真步骤更新
                if (data.stage === 'simulation_step') {
                    console.log('[SSE] ✅ 仿真步骤:', data.message);
                    updateSimulationStep(data.message, data.progress);
                }

                // 统一 CFX 监控按 monitor_id 复用；设计点和后续特性工况更新同一卡片。
                if (data.stage === 'solver_monitor_ready' && eventTargetsActiveWorkspace(data)) {
                    showSimulationSolveUI(
                        data.web_monitor_port,
                        data.scheme_index,
                        data.web_monitor_url,
                        data.monitor_id || data.run_id,
                        data.version,
                        data.analysis_type || 'cfd',
                        data.run_id || ''
                    );
                }

                // ✅ 处理仿真求解开始（显示暂停按钮和Web监控，支持按方案区分）
                if (data.stage === 'simulation_solve_start' && eventTargetsActiveWorkspace(data)) {
                    console.log('[SSE] ✅ CFD求解开始，方案:', data.scheme_index, '端口:', data.web_monitor_port);
                    showSimulationSolveUI(
                        data.web_monitor_port,
                        data.scheme_index,
                        data.web_monitor_url,
                        data.monitor_id || data.run_id,
                        data.version,
                        data.analysis_type || 'cfd',
                        data.run_id || ''
                    );
                }

                // 求解结束后移除停止按钮；统一 Dashboard 入口在 TTL 内继续保留。
                if (data.stage === 'simulation_solve_end' && eventTargetsActiveWorkspace(data)) {
                    console.log('[SSE] ✅ CFD求解结束，方案:', data.scheme_index, '状态:', data.solve_status);
                    const solveSucceeded = data.solve_status === 'success';
                    const solveUsable = solveSucceeded || data.solve_status === 'partial';
                    const monitorKey = data.monitor_id || data.run_id || data.scheme_index;
                    const solveWasTracked = isSimulationSolveRunning(monitorKey);
                    hideSimulationSolveUI(
                        monitorKey,
                        solveUsable,
                        Boolean(data.monitor_id)
                    );
                    if (data.solve_status === 'partial') {
                        addMessage(
                            'assistant',
                            `⚠️ ${data.message || `方案${data.scheme_index || ''}已提前结束，结果可用，正在继续后处理`}`
                        );
                    } else if (!solveUsable) {
                        if (hasRunningSimulationSolves()) {
                            if (solveWasTracked) {
                                addMessage('assistant', `⚠️ ${data.message || `方案${data.scheme_index || ''}求解未成功`}`);
                            }
                        } else {
                            showSimulationFailureState(data.message || 'CFD求解未成功');
                        }
                    }
                }

                // ✅ 处理特性线计算进度
                if (data.stage === 'characteristic_progress') {
                    console.log('[SSE] ✅ 特性线进度:', data.event, '方案:', data.scheme_index);
                    const charEvent = data.event;
                    const charScheme = data.scheme_index || 1;
                    const totalSpeeds = characteristicSpeedCount(data);
                    const speedIndex = Math.floor(characteristicNonNegativeNumber(data.speed_index));
                    const maxCaseBudget = characteristicNonNegativeNumber(data.max_case_budget);
                    const completedCases = characteristicNonNegativeNumber(data.completed_cases);
                    const actualPoints = characteristicNonNegativeNumber(data.actual_points);
                    const cacheHits = characteristicNonNegativeNumber(data.cache_hits);
                    const speedPct = characteristicSpeedLabel(data.speed_fraction);
                    const speedProgress = characteristicProgressPercent(
                        Math.max(0, speedIndex - 1),
                        totalSpeeds,
                        0
                    );

                    if (charEvent === 'plan_ready') {
                        const plannedLabels = Array.isArray(data.planned_speeds)
                            ? data.planned_speeds.map(characteristicSpeedLabel).join('、')
                            : '';
                        const speedSummary = totalSpeeds > 0
                            ? `${totalSpeeds} 根转速线${plannedLabels ? `（${plannedLabels}）` : ''}`
                            : '转速线数量待定';
                        const budgetSummary = maxCaseBudget > 0
                            ? `，最大工况预算 ${Math.floor(maxCaseBudget)}`
                            : '';
                        updateSimulationStep(
                            `方案${charScheme} 特性计算计划：${speedSummary}${budgetSummary}`,
                            0
                        );
                    } else if (charEvent === 'speed_start') {
                        updateSimulationStep(
                            `方案${charScheme} 特性线计算：${speedPct}转速 (${speedIndex}/${totalSpeeds || '?'})`,
                            speedProgress
                        );
                    } else if (charEvent === 'point_complete') {
                        const progressPct = characteristicProgressPercent(
                            completedCases || actualPoints,
                            maxCaseBudget,
                            speedProgress
                        );
                        const caseSummary = maxCaseBudget > 0
                            ? `工况 ${Math.floor(completedCases || actualPoints)}/${Math.floor(maxCaseBudget)}`
                            : `已完成 ${Math.floor(completedCases || actualPoints)} 个工况`;
                        const cacheSummary = cacheHits > 0
                            ? `，缓存命中 ${Math.floor(cacheHits)}`
                            : '';
                        updateSimulationStep(
                            `方案${charScheme} ${speedPct}转速 ${characteristicDirectionLabel(data.direction)}：背压 ${formatEngineeringNumber(characteristicFiniteNumber(data.pressure, NaN))} Pa，${caseSummary}，有效点 ${Math.floor(actualPoints)}${cacheSummary}`,
                            progressPct
                        );
                    } else if (charEvent === 'speed_complete') {
                        const progressPct = characteristicProgressPercent(
                            speedIndex,
                            totalSpeeds,
                            speedProgress
                        );
                        const stopSummary = data.stop_reason
                            ? `，终止原因：${data.stop_reason}`
                            : '';
                        updateSimulationStep(
                            `方案${charScheme} ${speedPct}转速完成（${Math.floor(characteristicNonNegativeNumber(data.num_points))} 个工况点${stopSummary}）`,
                            progressPct
                        );
                    } else if (charEvent === 'speed_failed') {
                        const progressPct = characteristicProgressPercent(
                            speedIndex,
                            totalSpeeds,
                            speedProgress
                        );
                        const reason = data.stop_reason ? `：${data.stop_reason}` : '';
                        updateSimulationStep(
                            `方案${charScheme} ${speedPct}转速线失败${reason}`,
                            progressPct
                        );
                    } else if (charEvent === 'stopped') {
                        const progressPct = characteristicProgressPercent(
                            completedCases || actualPoints,
                            maxCaseBudget,
                            speedProgress
                        );
                        updateSimulationStep(
                            `方案${charScheme} 特性线计算已停止，已完成 ${Math.floor(completedCases)} 个工况`,
                            progressPct
                        );
                    } else if (charEvent === 'completed') {
                        const successfulLines = Math.floor(
                            characteristicNonNegativeNumber(data.successful_lines)
                        );
                        const failedLines = Math.floor(
                            characteristicNonNegativeNumber(data.failed_lines)
                        );
                        const partialLines = Math.floor(
                            characteristicNonNegativeNumber(data.partial_lines)
                        );
                        const cancelledLines = Math.floor(
                            characteristicNonNegativeNumber(data.cancelled_lines)
                        );
                        const characteristicStatus = data.status == null
                            ? ''
                            : String(data.status).toLowerCase();
                        const completionLabel = characteristicStatus === 'cancelled'
                            ? '已取消'
                            : characteristicStatus === 'partial' || partialLines > 0
                                ? '部分完成'
                                : successfulLines > 0 && failedLines > 0
                            ? '部分完成'
                            : failedLines > 0
                                ? '计算结束'
                                : '计算完成';
                        const cacheSummary = cacheHits > 0
                            ? `，缓存命中 ${Math.floor(cacheHits)}`
                            : '';
                        updateSimulationStep(
                            `方案${charScheme} 特性图${completionLabel}：完整 ${successfulLines} 根，部分 ${partialLines} 根，取消 ${cancelledLines} 根，失败 ${failedLines} 根，有效工况点 ${Math.floor(actualPoints)}${cacheSummary}`,
                            100
                        );
                        if (eventTargetsActiveWorkspace(data)) {
                            hideSimulationSolveUI(
                                data.monitor_id || data.run_id || charScheme,
                                false,
                                Boolean(data.monitor_id)
                            );
                        }
                    }
                }

                // ✅ 处理仿真执行计划
                if (data.stage === 'simulation_plan') {
                    console.log('[SSE] ✅ 仿真执行计划:', data.message);
                    document.getElementById('simulationProgressTitle').textContent = data.message;
                }

                // ✅ 处理仿真完成
                if (data.stage === 'simulation_complete') {
                    console.log('[SSE] ✅ CFD仿真完成');
                    hideSimulationProgress();
                    if (eventTargetsActiveWorkspace(data)) {
                        hideSimulationSolveUI(data.run_id || data.scheme_index);
                        const resultImageUrl = artifactUrlFromPayload(
                            data,
                            ['image_artifact_id'],
                            ['result_image_path', 'image_path']
                        );
                        const computationStatus = {
                            partial: 'partial',
                            stopped: 'cancelled'
                        }[data.status] || 'completed';
                        upsertSimulationRun(data, {
                            analysisType: data.analysis_type || 'cfd',
                            computationStatus,
                            resultImageUrl,
                            resultImageLabel: data.label || (
                                data.analysis_type === 'characteristic'
                                    ? '特性图'
                                    : 'CFD 结果图'
                            )
                        });
                        renderSimulationRunCards();

                        // 🆕 仿真完成后，刷新方案预览（可能生成了新版本）
                        if (activeComponentId === 'compressor') {
                            console.log('[SolutionPreview] 检测到仿真完成，重新加载方案预览');
                            SolutionPreview.loadCurrentSession();
                        }
                    }
                }

                // ✅ 处理仿真错误
                if (data.stage === 'simulation_error') {
                    console.log('[SSE] ❌ CFD仿真错误:', data.message);
                    hideSimulationProgress();
                    if (eventTargetsActiveWorkspace(data)) {
                        if (data.run_id || data.scheme_index) {
                            hideSimulationSolveUI(data.run_id || data.scheme_index, false);
                        }
                        upsertSimulationRun(data, {
                            analysisType: data.analysis_type || 'cfd',
                            computationStatus: 'failed',
                            presentationMessage: data.message || ''
                        });
                        if (hasRunningSimulationSolves()) {
                            renderSimulationMonitorUI();
                        } else {
                            renderSimulationRunCards();
                        }
                    }
                    addMessage('assistant', `⚠️ ${data.message || '部分仿真任务失败，其余方案继续运行'}`);
                }

                // ✅ 只处理扩散采样阶段 (stage === 'sampling')
                if (data.stage === 'sampling' && data.progress !== undefined) {
                    console.log('[SSE] ✅ 检测到扩散采样消息，显示进度条');
                    const container = document.getElementById('progressContainer');

                    // 扩散开始：显示进度条
                    if (!container.classList.contains('active')) {
                        showProgress();
                        // 新的设计任务开始，清空之前的图片
                        clearGallery();
                    }

                    // 后端扩散进度范围是35-85，映射到0-100显示
                    let displayProgress = Math.round((data.progress - 35) / 50 * 100);
                    displayProgress = Math.max(0, Math.min(100, displayProgress));

                    // 更新进度
                    updateProgress(displayProgress, '扩散采样', data.message || '');
                }

                // ✅ 处理优化进度重置 (多方案优化时每个方案开始前重置)
                if (data.stage === 'optimization_reset') {
                    console.log('[SSE] ✅ 检测到优化重置信号，重置进度条');
                    const container = document.getElementById('progressContainer');

                    // 显示进度条（如果未显示）
                    if (!container.classList.contains('active')) {
                        showProgress();
                    }

                    // 重置进度条到0%
                    updateProgress(0, 'LLM优化迭代', data.message || '');

                    // 如果有多方案信息，显示当前方案进度
                    if (data.current_scheme && data.total_schemes) {
                        const progressStage = document.getElementById('progressStage');
                        if (progressStage) {
                            progressStage.textContent = `方案 ${data.current_scheme}/${data.total_schemes}`;
                        }
                    }
                }

                // ✅ 处理单个方案优化完成 (多方案优化时)
                if (data.stage === 'optimization_scheme_complete') {
                    console.log('[SSE] ✅ 方案优化完成:', data.scheme_index, '(', data.current_scheme, '/', data.total_schemes, ')');
                    console.log('[SSE] 📊 plot artifact:', data.plot_artifact_id || data.artifact_id || 'none');
                    console.log('[SSE] 📦 完整数据:', JSON.stringify(data).substring(0, 500));

                    // 构建方案优化结果消息
                    let resultMessage = data.result || data.message || (
                        `方案${data.scheme_index} v${data.version} 已提交`
                    );

                    // 如果还有后续方案，添加过渡提示
                    if (data.current_scheme < data.total_schemes) {
                        resultMessage += `\n\n🔄 *正在进入下一个方案的优化...*`;
                    }

                    // 显示结果到聊天窗口
                    enqueueTaskResultReveal(resultMessage, {turnId: streamTurnId});

                    // 优化收敛曲线属于优化结果，写入对应部件工作区。
                    const plotUrl = artifactUrlFromPayload(
                        data,
                        ['plot_artifact_id', 'artifact_id'],
                        ['plot_url', 'plot_path']
                    );
                    if (plotUrl) {
                        const optimizationItem = {
                            path: plotUrl,
                            label: data.label || '优化收敛曲线',
                            type: 'optimization',
                            artifact_id: data.plot_artifact_id || data.artifact_id || ''
                        };
                        const optimizationComponent = data.component_id || activeComponentId;
                        if (typeof rememberLiveComponentGalleryItem === 'function') {
                            rememberLiveComponentGalleryItem(
                                optimizationComponent,
                                optimizationItem,
                                {replace: false}
                            );
                        }
                        if (eventTargetsActiveWorkspace({...data, component_id: optimizationComponent})) {
                            addImageToGallery(
                                plotUrl,
                                optimizationItem.label,
                                'optimization',
                                null,
                                {artifact_id: optimizationItem.artifact_id}
                            );
                        }
                    }

                    // 🆕 单个方案优化完成，更新方案预览
                    if (data.task_id && data.scheme_index && data.version) {
                        console.log('[SolutionPreview] 单个方案优化完成，更新预览');
                        SolutionPreview.onOptimizationComplete(data.task_id, data.scheme_index, data.version);
                    }

                    // 隐藏进度条（方案间短暂隐藏，下一个方案开始时会重新显示）
                    if (data.current_scheme >= data.total_schemes) {
                        hideProgress();
                    }

                    // 滚动到底部
                    chatContainer.scrollTop = chatContainer.scrollHeight;
                }

                if (data.stage === 'optimization_batch_selected') {
                    const taskId = data.task_id || null;
                    const schemeIndex = data.scheme_index || null;
                    const version = data.version || null;
                    if (taskId && schemeIndex && version) {
                        void SolutionPreview.onOptimizationComplete(
                            taskId,
                            schemeIndex,
                            version
                        );
                    } else {
                        void SolutionPreview.loadCurrentSession({force: true}).then(
                            () => SolutionPreview.render()
                        );
                    }
                }

                // ✅ 处理优化进度 (stage === 'optimization' 或 'optimization_start')
                if ((data.stage === 'optimization' || data.stage === 'optimization_start') && data.progress !== undefined) {
                    console.log('[SSE] ✅ 检测到优化进度消息，显示进度条');
                    const container = document.getElementById('progressContainer');

                    // 优化开始：显示进度条
                    if (!container.classList.contains('active')) {
                        showProgress();
                        // 新的优化任务开始，清空之前的图片
                        clearGallery();
                    }

                    // 从消息中提取算法类型，动态显示进度标题
                    let progressTitle = '优化迭代';
                    const msg = data.message || '';
                    if (msg.includes('GA')) {
                        progressTitle = 'GA遗传算法优化';
                    } else if (msg.includes('PSO')) {
                        progressTitle = 'PSO粒子群优化';
                    } else if (msg.includes('LLM')) {
                        progressTitle = 'LLM智能优化';
                    }

                    // 更新进度
                    updateProgress(data.progress, progressTitle, msg);
                }

                // ✅ 子任务完成（设计/优化）：只隐藏进度条，不关闭 SSE
                if (data.stage === 'design_complete' || data.stage === 'optimization_complete') {
                    console.log('[SSE] ✅ 子任务完成，隐藏进度条（保持SSE连接）');
                    hideProgress();

                    // 🆕 设计或优化完成时，重新加载方案预览
                    if (data.stage === 'design_complete') {
                        console.log('[SolutionPreview] 检测到设计完成，重新加载方案预览');
                        void SolutionPreview.loadCurrentSession({force: true}).then(refreshed => {
                            if (refreshed) SolutionPreview.render();
                        });
                    } else if (data.stage === 'optimization_complete') {
                        console.log('[SolutionPreview] 优化服务阶段完成，等待版本提交事件');
                    }
                    // 不关闭 SSE，后续任务可能还需要
                }

                // ✅ 【新增】处理多任务中间结果（实时输出每个任务的结果）
                if (data.stage === 'task_result') {
                    console.log('[SSE] ✅ 收到任务中间结果:', data.task, data.task_index, '/', data.total_tasks);

                    // 构建任务结果消息（支持 i18n）
                    const isEn = typeof I18N !== 'undefined' && I18N.currentLang === 'en';
                    const taskNamesZh = {
                        'design': '📐 设计任务',
                        'evaluate': '📊 评估任务',
                        'visualize': '🎨 可视化任务',
                        'optimize': '🔧 优化任务',
                        'simulate': '🔬 仿真任务',
                        'structural': '🧱 结构强度校核',
                        'report': '📄 设计报告',
                        'chat': '💬 知识问答'
                    };
                    const taskNamesEn = {
                        'design': '📐 Design Task',
                        'evaluate': '📊 Evaluation Task',
                        'visualize': '🎨 Visualization Task',
                        'optimize': '🔧 Optimization Task',
                        'simulate': '🔬 Simulation Task',
                        'structural': '🧱 Structural Check',
                        'report': '📄 Design Report',
                        'chat': '💬 Q&A'
                    };
                    const taskNames = isEn ? taskNamesEn : taskNamesZh;
                    const taskLabelBase = taskNames[data.task] || data.task;
                    const componentNames = isEn
                        ? {
                            performance: 'Overall',
                            compressor: 'Compressor',
                            turbine: 'Turbine',
                            combustion: 'Combustor'
                        }
                        : {
                            performance: '总体',
                            compressor: '压气机',
                            turbine: '涡轮',
                            combustion: '燃烧室'
                        };
                    const componentLabel = componentNames[data.component_id] || '';
                    const taskLabel = componentLabel
                        ? `${componentLabel} · ${taskLabelBase}`
                        : taskLabelBase;

                    const workspaceUpdate = data.workspace_update;
                    if (workspaceUpdate && typeof workspaceUpdate === 'object') {
                        const routedComponent = String(
                            workspaceUpdate.component_id || data.component_id || ''
                        ).trim().toLowerCase();
                        if (routedComponent && typeof rememberLiveComponentWorkspace === 'function') {
                            rememberLiveComponentWorkspace(routedComponent, workspaceUpdate);
                        }
                        if (routedComponent && typeof syncRoutedComponent === 'function') {
                            syncRoutedComponent(routedComponent);
                        }
                        const liveState = workspaceUpdate.component_state;
                        const liveDesignParams = workspaceUpdate.design_params;
                        if (routedComponent !== activeComponentId) {
                            console.log('[Workspace] 结果已缓存，保留用户当前查看的工作区:', activeComponentId);
                        } else if (activeComponentId === 'compressor') {
                            renderComponentDesignPreview(
                                liveDesignParams,
                                liveState || {},
                                {allowCompressorTable: true}
                            );
                        } else {
                            renderComponentDesignPreview(liveDesignParams, liveState || {});
                        }
                    }

                    // 显示中间结果到聊天窗口
                    const taskPhase = String(data.phase || 'completed').toLowerCase();
                    const phaseLabelsZh = {
                        started: '已启动',
                        completed: '完成',
                        partial: '提前结束，结果可用',
                        waiting: '等待用户选择',
                        skipped: '已跳过',
                        cancelled: '已取消',
                        failed: '失败'
                    };
                    const phaseLabelsEn = {
                        started: 'Started',
                        completed: 'Complete',
                        partial: 'Ended early, results available',
                        waiting: 'Waiting for user choice',
                        skipped: 'Skipped',
                        cancelled: 'Cancelled',
                        failed: 'Failed'
                    };
                    const phaseLabels = isEn ? phaseLabelsEn : phaseLabelsZh;
                    const phaseText = taskPhase === 'partial' && data.component_id === 'turbine'
                        ? (isEn ? 'Partially complete' : '部分完成')
                        : phaseLabels[taskPhase] || phaseLabels.failed;
                    const isCompletedPhase = taskPhase === 'completed';
                    let resultMessage = `**${taskLabel}** (${data.task_index}/${data.total_tasks}) ${phaseText}\n\n`;
                    resultMessage += data.result;

                    // 如果还有后续任务，添加过渡提示
                    if (isCompletedPhase && data.task_index < data.total_tasks) {
                        const nextTaskHint = isEn ? 'Moving to next task...' : '正在进入下一个任务...';
                        resultMessage += `\n\n🔄 *${nextTaskHint}*`;
                    }

                    if (typeof advanceWorkflowDisplayTimeForCharacteristic === 'function') {
                        advanceWorkflowDisplayTimeForCharacteristic(data);
                    }
                    enqueueTaskResultReveal(resultMessage, {turnId: streamTurnId});

                    // 🆕 如果是设计任务完成，刷新方案预览
                    if (
                        isCompletedPhase
                        && data.task === 'design'
                        && data.component_id === 'compressor'
                        && activeComponentId === 'compressor'
                    ) {
                        console.log('[SolutionPreview] 检测到设计任务完成，重新加载方案预览');
                        void SolutionPreview.loadCurrentSession({force: true}).then(refreshed => {
                            if (refreshed) SolutionPreview.render();
                        });
                    }

                    // 如果有图片，添加到图库
                    // 注意：对于可视化任务，如果图库中已经有多方案图片（通过 visualization_image 事件添加的），
                    // 就不要覆盖，因为 task_result 只包含第一张图片的路径
                    const taskImageUrl = artifactUrlFromPayload(
                        data,
                        ['image_artifact_id', 'artifact_id'],
                        ['image_url', 'image_path']
                    );
                    const isCharacteristic = String(data.subtype || '').toLowerCase() === 'characteristic';
                    const simulationTaskImage = ['simulate', 'structural'].includes(data.task)
                        && !isCharacteristic;
                    if (taskImageUrl && !simulationTaskImage) {
                        const isVisualization = data.task === 'visualize';
                        const isOptimization = data.task === 'optimize';
                        const taskImageItem = {
                            path: taskImageUrl,
                            label: taskLabel,
                            type: isVisualization
                                ? 'visualization'
                                : (isOptimization
                                    ? 'optimization'
                                    : (isCharacteristic ? 'characteristic' : data.task)),
                            jsonPath: artifactUrlFromPayload(
                                data,
                                ['json_artifact_id'],
                                ['json_url', 'json_path']
                            ) || null,
                            artifact_id: data.artifact_id || data.image_artifact_id || ''
                        };
                        if (data.component_id && typeof rememberLiveComponentGalleryItem === 'function') {
                            rememberLiveComponentGalleryItem(
                                data.component_id,
                                taskImageItem,
                                {replace: !isVisualization && !isOptimization && !isCharacteristic}
                            );
                        }
                        const hasMultipleVisualizationImages = isVisualization &&
                            galleryImages.length > 1 &&
                            currentTaskType === 'visualization';
                        const generationHasVisualizationImages = Boolean(
                            isVisualization
                            && activeVisualizationGenerationId
                            && visualizationGenerationsWithImages.has(
                                activeVisualizationGenerationId
                            )
                            && allHistoryImages.some(image => (
                                image.generationId === activeVisualizationGenerationId
                            ))
                        );

                        if (!eventTargetsActiveWorkspace(data)) {
                            console.log('[Workspace] 图片结果已缓存到对应部件工作区');
                        } else if (
                            hasMultipleVisualizationImages
                            || generationHasVisualizationImages
                        ) {
                            // 多方案可视化：图库已通过 visualization_image 事件填充，跳过覆盖
                            console.log('[SSE] 跳过图库覆盖，已有', galleryImages.length, '张多方案图片');
                        } else {
                            // 其他情况：正常设置图库
                            setGalleryImages(
                                [taskImageItem],
                                isVisualization
                                    ? 'visualization'
                                    : (isOptimization
                                        ? 'optimization'
                                        : (isCharacteristic ? 'characteristic' : data.task))
                            );
                        }
                    }

                    // 滚动到底部
                    chatContainer.scrollTop = chatContainer.scrollHeight;
                }

                // ✅ 整体请求完成：隐藏进度条、思考过程并关闭 SSE
                if (data.stage === 'all_complete' || data.type === 'complete') {
                    console.log('[SSE] ✅ 整体任务完成，固定执行动态并关闭SSE');
                    if (typeof finalizeAgentWorkflowStatus === 'function'
                        && !(typeof hasBackgroundTaskHistory === 'function' && hasBackgroundTaskHistory())) {
                        finalizeAgentWorkflowStatus(data.stage === 'waiting_for_user' ? 'waiting_for_user' : (data.workflow_status || 'completed'), data.issues || []);
                    }
                    hideProgress();
                    finalizeAgentUpdateGroup();
                    closeProgressStream();
                    activeProgressTurnId = null;

                    // 🪙 显示Token消耗
                    if (data.token_usage) {
                        console.log('[SSE] Token消耗:', data.token_usage);
                        updateTokenDisplay(data.token_usage);
                    }
                }
                if (data.stage === 'error' || data.type === 'error') {
                    console.error('[SSE] 工程任务失败:', data.message);
                    if (typeof finalizeAgentWorkflowStatus === 'function'
                        && !(typeof hasBackgroundTaskHistory === 'function' && hasBackgroundTaskHistory())) {
                        finalizeAgentWorkflowStatus('failed');
                    }
                    hideProgress();
                    finalizeAgentUpdateGroup();
                    closeProgressStream();
                    activeProgressTurnId = null;
                }
            } catch (e) {
                console.error('[SSE] 解析错误:', e);
            }
        };

    eventSource.onerror = (error) => {
        if (progressEventSource !== eventSource || sessionId !== streamSessionId) return;
        console.error('[SSE] ❌ 连接错误:', error);
        scheduleProgressReconnect(recovery);
    };

    } catch (e) {
        console.error('[SSE] 创建连接失败:', e);
        scheduleProgressReconnect(recovery);
    }
}

async function sendMessage() {
    if (!isConfigured) {
        alert('请先配置API设置');
        return;
    }

    const message = userInput.value.trim();
    if (!message || isProcessing
        || (typeof isFullAccessModeSaving === 'function' && isFullAccessModeSaving())) return;
    let keepWaitingStatus = false;
    let recoveringRequest = false;
    let responseBodyInterrupted = false;

    // 上一轮仍在渐进展示时先补全，确保新一轮消息不会插入旧结果中间。
    flushTaskResultReveals();

    // 显示用户消息
    addMessage('user', message);
    userInput.value = '';

    // 设置处理状态
    isProcessing = true;
    workspaceSelectionPinned = false;
    streamOutputCompleted = false;  // 重置流式输出完成标志
    sendButton.disabled = true;
    sendButton.textContent = typeof t === 'function' ? t('processing') : '处理中...';
    statusIndicator.className = 'status-indicator waiting';
    statusText.textContent = '🔄 ' + (typeof t === 'function' ? t('status_active') : 'Agent 正在协作处理...');

    finalizeAgentUpdateGroup();

    // 工程协作历史属于会话；普通对话不清空或插入工程分隔符。

    // ✅ 每次发送消息都建立SSE连接，准备接收可能的进度更新
    const turnId = createProgressTurnId();
    const requestSessionId = sessionId;
    closeProgressStream();
    connectProgressStream(turnId);

    try {
        // 获取当前语言设置
        const currentLanguage = typeof getCurrentLang === 'function' ? getCurrentLang() : 'zh';

        const response = await fetch('/api/conversation', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                message: message,
                session_id: sessionId,
                turn_id: turnId,
                language: currentLanguage,
                component_id: activeComponentId,
                planning_mode: planningMode
            })
        });

        const data = await response.json().catch(error => {
            if (response.ok) {
                responseBodyInterrupted = true;
                throw error;
            }
            return {};
        });
        if (sessionId !== requestSessionId || (activeProgressTurnId && activeProgressTurnId !== turnId)) return;
        if (typeof ensureCollaborationStatusFromResponse === 'function'
            && !(typeof hasBackgroundTaskHistory === 'function' && hasBackgroundTaskHistory())) {
            ensureCollaborationStatusFromResponse(
                data.collaboration_log,
                data.workflow_status,
                data.issues || []
            );
        }
        if (data.planning_mode) setPlanningMode(data.planning_mode);
        if (data.component_id && typeof syncRoutedComponent === 'function') {
            syncRoutedComponent(data.component_id);
        }
        if (!response.ok) {
            finalizeAgentUpdateGroup();
            closeProgressStream();
            activeProgressTurnId = null;
            const detail = data.error || data.message || `HTTP ${response.status}`;
            const isEnErr = typeof I18N !== 'undefined' && I18N.currentLang === 'en';
            addMessage('assistant', '❌ ' + (isEnErr ? 'Error: ' : '错误：') + detail);
            statusText.textContent = isEnErr ? 'LLM ready, you can continue asking' : 'LLM 已就绪，可以继续提问';
            return;
        }

        if (data.error) {
            const isEnErr = typeof I18N !== 'undefined' && I18N.currentLang === 'en';
            addMessage('assistant', '❌ ' + (isEnErr ? 'Error: ' : '错误：') + data.error);
            statusText.textContent = isEnErr ? 'LLM ready, you can continue asking' : 'LLM 已就绪，可以继续提问';
        } else {
            // API 最终答复必须排在所有 SSE 阶段结果之后，避免总结抢到阶段卡片前面。
            await waitForTaskResultReveals();
            // 判断消息类型
            if (data.requires_user_input) {
                // 反问用户
                if (restoredProgressTurnId !== turnId) addMessage('question', data.message, {exactNumbers: true});
                const isEnWait = typeof I18N !== 'undefined' && I18N.currentLang === 'en';
                statusText.textContent = isEnWait ? '💬 Waiting for your response...' : '💬 等待您的回答...';
                statusIndicator.className = 'status-indicator waiting';
                keepWaitingStatus = true;

                console.log('[前端] Agent正在等待用户输入，会话状态已保存');
            } else {
                // 正常响应
                // 检查是否已通过LLM流式输出显示（避免重复显示）
                if (streamOutputCompleted) {
                    // 已通过流式输出显示完成，跳过
                    console.log('[前端] 响应已通过流式输出显示，跳过重复显示');
                } else if (isStreaming) {
                    // 正在流式输出中，确保结束
                    endLLMStream();
                    console.log('[前端] 流式输出被强制结束');
                } else {
                    // 未流式输出，使用打字机效果显示
                    await addMessageWithTypingEffect('assistant', data.message, 15,
                        {messageId:data.message_id, technicalDetailsRequested:data.technical_details_requested === true});
                }

                // 显示可视化图片（同时添加到图库）
                // 注意：如果SSE已经发送过可视化图片，图库中应该已经有了，此处只做补充
                if (data.visualization_all_schemes && data.visualization_all_schemes.length > 0) {
                    const isChatOnlyContourResult = data.visualization_all_schemes.every(
                        scheme => (
                            scheme.type === 'b2b_contour'
                            || scheme.type === 'chat_only'
                            || scheme.display_target === 'chat_only'
                        )
                    );
                    if (isChatOnlyContourResult) {
                        for (const scheme of data.visualization_all_schemes) {
                            const imageUrl = artifactUrlFromPayload(
                                scheme,
                                ['image_artifact_id', 'artifact_id'],
                                ['image_url', 'image_path']
                            );
                            const artifactMatch = imageUrl?.match(
                                /^\/api\/artifacts\/(a_[0-9a-f]{16})$/
                            );
                            if (artifactMatch && typeof addImage === 'function') {
                                addImage(artifactMatch[1], scheme.label || '二维叶高流场云图');
                            }
                        }
                    } else {
                    // 多方案可视化：检查图库是否已经有这些图片（通过SSE添加的）
                    const galleryTaskType = data.visualization_all_schemes.every(
                        scheme => scheme.type === 'characteristic'
                    ) ? 'characteristic' : 'visualization';
                    const hasVisualizationImages = galleryImages.length > 0 && currentTaskType === galleryTaskType;
                    console.log('[前端] 收到多方案可视化API响应:', data.visualization_all_schemes.length, '个方案');
                    console.log('[前端] 当前图库状态: ', galleryImages.length, '张图片, 类型:', currentTaskType);

                    if (!hasVisualizationImages) {
                        // SSE没发送过，使用API数据
                        clearGallery();
                        const galleryItems = data.visualization_all_schemes.map(scheme => ({
                            path: artifactUrlFromPayload(
                                scheme,
                                ['image_artifact_id', 'artifact_id'],
                                ['image_url', 'image_path']
                            ),
                            label: scheme.label || `方案${scheme.scheme}`,
                            type: scheme.type || galleryTaskType,
                            generation_id: scheme.generation_id || '',
                            jsonPath: artifactUrlFromPayload(
                                scheme,
                                ['json_artifact_id'],
                                ['json_url', 'json_path']
                            ) || null
                        })).filter(item => item.path);
                        setGalleryImages(galleryItems, galleryTaskType);
                    }
                    }
                    // 不在聊天区显示图片，只在图片展示框显示
                } else {
                    // 单方案可视化
                    const responseTask = String(data.last_task || data.task || '');
                    const responseGalleryType = responseTask === 'optimize'
                        ? 'optimization'
                        : (['simulate', 'cfd', 'structural'].includes(responseTask)
                            ? 'simulation'
                            : 'visualization');
                    const hasVisualizationImages = galleryImages.length > 0 && currentTaskType === responseGalleryType;
                    const visualizationUrl = artifactUrlFromPayload(
                        data,
                        ['visualization_artifact_id', 'plot_artifact_id', 'artifact_id'],
                        ['visualization_url', 'visualization_path', 'plot_url', 'plot_path']
                    );

                    const chatOnlyResponseImage = responseTask === 'postprocess';
                    if (chatOnlyResponseImage && visualizationUrl && typeof addImage === 'function') {
                        const artifactMatch = visualizationUrl.match(
                            /^\/api\/artifacts\/(a_[0-9a-f]{16})$/
                        );
                        if (artifactMatch) addImage(artifactMatch[1], '流场云图');
                    } else if (!hasVisualizationImages && visualizationUrl) {
                        // SSE没发送过，使用API数据
                        setGalleryImages([{
                            path: visualizationUrl,
                            label: responseGalleryType === 'optimization' ? '优化收敛曲线' : '可视化结果',
                            type: responseGalleryType,
                            jsonPath: artifactUrlFromPayload(
                                data,
                                ['visualization_json_artifact_id', 'json_artifact_id'],
                                ['visualization_json_url', 'visualization_json_path']
                            ) || null
                        }], responseGalleryType);
                    }
                    // 不在聊天区显示图片，只在图片展示框显示
                }

                const isEnStatus = typeof I18N !== 'undefined' && I18N.currentLang === 'en';
                statusText.textContent = data.submitted_tasks?.length
                    ? (isEnStatus ? 'Task submitted; you can continue chatting' : '任务已提交，可以继续对话')
                    : data.workflow_status === 'partial'
                    ? (isEnStatus ? 'Task partially completed, continue asking' : '任务部分完成，可以继续提问')
                    : (isEnStatus ? 'Task completed, continue asking' : '任务完成，可以继续提问');
                statusIndicator.className = 'status-indicator ready';

                // 🪙 Token消耗（API响应兜底）
                if (data.token_usage) {
                    updateTokenDisplay(data.token_usage);
                }

                // 🆕 更新方案预览：如果返回了设计参数
                if (data.design_params) {
                    console.log('[SolutionPreview] 检测到设计完成，更新方案预览');
                    if (activeComponentId === 'compressor') {
                        SolutionPreview.onDesignComplete(data.design_params);
                        renderInheritedRequirementPreview(
                            data.component_state || {},
                            { append: true }
                        );
                    } else {
                        renderComponentDesignPreview(
                            data.design_params,
                            data.component_state || {}
                        );
                    }
                } else if (
                    data.component_state?.overall_design_requirements
                    || data.component_state?.overall_interface_conditions
                    || data.component_state?.overall_simulation_boundaries
                ) {
                    renderComponentDesignPreview(null, data.component_state || {});
                }
            }

            // 协作日志已通过SSE实时推送，API响应中的日志不再重复添加
            // 避免重复显示（SSE已经实时添加过了）
            // if (data.collaboration_log && data.collaboration_log.length > 0) {
            //     updateCollaborationLog(data.collaboration_log);
            // }
        }
    } catch (error) {
        if (sessionId !== requestSessionId || (activeProgressTurnId && activeProgressTurnId !== turnId)) return;
        const rawError = String(error?.message || error || '');
        const connectionInterrupted = responseBodyInterrupted || /failed to fetch|networkerror|load failed|terminated/i.test(rawError);
        if (connectionInterrupted && !userInput.value.trim()) {
            userInput.value = message;
        }
        if (connectionInterrupted) {
            recoveringRequest = true;
            if (!progressRecovery || progressRecovery.turnId !== turnId) progressRecovery = createProgressRecovery(turnId);
            activeProgressTurnId = turnId;
            progressRecovery.requestInterrupted = true;
            statusText.textContent = '连接中断，正在查询已提交任务状态；不会自动重复执行。';
            scheduleProgressReconnect(progressRecovery, true);
            return;
        }
        addMessage('assistant', '❌ ' + `网络错误：${rawError}`);
        console.error('[网络错误]', error);
        // 网络错误时关闭连接并隐藏进度条
        finalizeAgentUpdateGroup();
        closeProgressStream();
        activeProgressTurnId = null;
        hideProgress();
    } finally {
        if (!recoveringRequest && sessionId === requestSessionId
            && (!activeProgressTurnId || activeProgressTurnId === turnId)) {
            isProcessing = false;
            sendButton.disabled = typeof isFullAccessModeSaving === 'function' && isFullAccessModeSaving();
            sendButton.textContent = typeof t === 'function' ? t('btn_send') : '发送';
            if (!keepWaitingStatus) statusIndicator.className = 'status-indicator ready';
            if (typeof flushBackgroundTaskPresentation === 'function') flushBackgroundTaskPresentation();
            if (typeof pollBackgroundTasks === 'function') pollBackgroundTasks();
        }
        // 注意：不在这里隐藏进度条，因为进度条由SSE的complete信号控制
    }
}

// 在 sendMessage 定义后绑定发送事件，避免脚本加载顺序导致监听器注册失败。
sendButton.addEventListener('click', sendMessage);
userInput.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey && !e.isComposing) {
        e.preventDefault();
        sendMessage();
    }
});

const displayedMessageIds = new Set();
function resetDisplayedMessages() { displayedMessageIds.clear(); }

function addMessage(type, content, options = {}) {
    if (options.messageId && displayedMessageIds.has(options.messageId)) return null;
    if (options.messageId) displayedMessageIds.add(options.messageId);
    const messageDiv = document.createElement('div');
    const allowedTypes = new Set(['user', 'assistant', 'question']);
    messageDiv.className = `message ${allowedTypes.has(type) ? type : 'assistant'}`;

    const contentDiv = document.createElement('div');
    contentDiv.className = 'message-content';

    contentDiv.innerHTML = renderMarkdownSafe(content, {...options, formatProse: type !== 'user'});
    if (contentDiv.querySelector('table')) {
        contentDiv.classList.add('has-data-table');
    }

    const metaDiv = document.createElement('div');
    metaDiv.className = 'message-meta';
    metaDiv.textContent = typeof workflowDisplayTimeString === 'function'
        ? workflowDisplayTimeString()
        : new Date().toLocaleTimeString('zh-CN');

    messageDiv.appendChild(contentDiv);
    messageDiv.appendChild(metaDiv);
    chatContainer.appendChild(messageDiv);
    chatContainer.scrollTop = chatContainer.scrollHeight;
    return messageDiv;
}
