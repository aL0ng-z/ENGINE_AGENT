// 后台任务独立刷新；不会关闭主对话的事件流或占用发送按钮。
const backgroundTaskCards = new Map();
let backgroundTaskSession = null;
let backgroundTaskCursor = '';
let backgroundTaskPollBusy = false;
let backgroundTaskRefreshRequested = false;
let backgroundTaskPollTimer = null;
let backgroundTaskRequestVersion = 0;
let backgroundArtifactDirty = false;
let backgroundArtifactRetries = 0;
let backgroundTaskRefreshError = null;
let backgroundTaskOpenedAt = Date.now();
let backgroundSimulationSignature = '';
const backgroundTaskNotifications = [];
const backgroundChatImages = new Map();
let backgroundWorkspaceNeedsRender = false;
let backgroundSolutionsDirty = false;
let backgroundAgentNeedsRender = false;

function invalidateBackgroundAgentDisplay() {
    backgroundAgentNeedsRender = true;
}

function hasActiveBackgroundTasks() {
    return backgroundTaskSession === sessionId && [...backgroundTaskCards.values()]
        .some(card => ['queued', 'running', 'waiting', 'stopping'].includes(card.status));
}

function hasBackgroundTaskHistory() {
    return backgroundTaskSession === sessionId && backgroundTaskCards.size > 0;
}

function backgroundTaskLabel(status) {
    const en = typeof getCurrentLang === 'function' && getCurrentLang() === 'en';
    const labels = {
        queued: ['排队中', 'Queued'], running: ['执行中', 'Running'],
        waiting: ['等待回答', 'Needs input'], completed: ['已完成', 'Completed'],
        partial: ['部分完成', 'Partially completed'], failed: ['失败', 'Failed'],
        stopping: ['正在取消后续步骤', 'Cancelling next steps'], stopped: ['已取消', 'Cancelled'],
        interrupted: ['执行已中断，请重新提交', 'Interrupted; submit again']
    };
    return labels[status]?.[en ? 1 : 0] || status;
}

function createBackgroundTaskCard(task, ownerSession) {
    const card = document.createElement('details');
    card.className = 'background-task';
    card.dataset.taskId = task.task_id;
    const summary = document.createElement('summary');
    const goal = document.createElement('p');
    goal.className = 'background-task-goal';
    const progress = document.createElement('p');
    progress.className = 'background-task-progress';
    const result = document.createElement('div');
    result.className = 'background-task-result';
    const actions = document.createElement('div');
    actions.className = 'background-task-actions';
    const input = document.createElement('textarea');
    input.rows = 2;
    input.placeholder = '回复这项任务（求解确认请明确输入“确认”或“取消”）';
    input.setAttribute('aria-label', `回复任务 ${task.task_id}`);
    const reply = document.createElement('button');
    reply.type = 'button';
    reply.textContent = '发送任务答复';
    const cancel = document.createElement('button');
    cancel.type = 'button';
    cancel.textContent = '取消后续步骤';
    cancel.title = '已运行的求解器请使用仿真面板中的停止按钮';
    const error = document.createElement('span');
    error.className = 'background-task-error';
    error.setAttribute('role', 'status');

    async function action(name) {
        if (ownerSession !== sessionId || (name === 'reply' && !input.value.trim())) return;
        reply.disabled = cancel.disabled = true;
        error.textContent = '';
        try {
            const response = await fetch(`/api/tasks/${encodeURIComponent(task.task_id)}/${name}`, {
                method: 'POST', headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({session_id: ownerSession, message: input.value})
            });
            const data = await response.json();
            if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
            if (name === 'reply') input.value = '';
            await pollBackgroundTasks();
        } catch (failure) {
            error.textContent = failure.message;
        } finally {
            reply.disabled = cancel.disabled = false;
        }
    }
    reply.addEventListener('click', () => action('reply'));
    cancel.addEventListener('click', () => action('cancel'));
    actions.append(input, reply, cancel, error);
    card.append(summary, progress, actions, result, goal);
    document.getElementById('backgroundTaskList').appendChild(card);
    return {card, summary, goal, progress, result, input, reply, cancel, revision: null, status: null};
}

function applyBackgroundTaskResult(task) {
    const result = task.result || {};
    const views = [...(result._visualization_all_schemes || [])];
    for (const [component, workspace] of Object.entries(result.component_workspaces || {})) {
        for (const view of workspace._visualization_all_schemes || []) {
            views.push({...view, component_id: view.component_id || component});
        }
    }
    for (const view of views) {
        const component = view.component_id || result.workspace_component_id;
        const path = artifactUrlFromPayload(view, ['image_artifact_id', 'artifact_id'], ['image_path', 'image_url']);
        if (!path) continue;
        const chatOnly = view.display_target === 'chat_only'
            || ['b2b_contour', 'chat_only'].includes(view.type);
        if (chatOnly || view.display_target === 'chat_and_gallery') {
            const artifactId = path.match(/^\/api\/artifacts\/(a_[0-9a-f]{16})$/)?.[1];
            if (artifactId) backgroundChatImages.set(artifactId, view.label || '二维流场云图');
        }
        if (!chatOnly && component) {
            rememberLiveComponentGalleryItem(component, {
                artifact_id: view.image_artifact_id || view.artifact_id,
                path, label: view.label || '任务结果', type: view.type || 'visualization',
                jsonPath: artifactUrlFromPayload(view, ['json_artifact_id'], ['json_path', 'json_url'])
            });
            backgroundWorkspaceNeedsRender = true;
        }
    }
}

function flushBackgroundTaskPresentation() {
    if (isProcessing || backgroundTaskSession !== sessionId) return;
    if (backgroundWorkspaceNeedsRender) {
        const rendered = renderLiveComponentWorkspace();
        if (typeof SolutionPreview !== 'undefined' && activeComponentId === 'compressor'
            && SolutionPreview.solutions.length) {
            SolutionPreview.render();
        }
        if (rendered !== false) backgroundWorkspaceNeedsRender = false;
    }
    if (typeof addImage === 'function') {
        for (const [artifactId, label] of backgroundChatImages) addImage(artifactId, label);
        backgroundChatImages.clear();
    }
}

function showBackgroundTaskRefreshError(message) {
    if (!backgroundTaskRefreshError) {
        backgroundTaskRefreshError = document.createElement('p');
        backgroundTaskRefreshError.className = 'background-task-error';
        backgroundTaskRefreshError.setAttribute('role', 'status');
        document.getElementById('backgroundTasks').appendChild(backgroundTaskRefreshError);
    }
    backgroundTaskRefreshError.textContent = message;
    backgroundTaskRefreshError.hidden = !message;
    if (message) document.getElementById('backgroundTasks').hidden = false;
}

async function pollBackgroundTasks({restart = true} = {}) {
    if (!sessionId) return;
    if (restart) {
        backgroundTaskRequestVersion++;
        backgroundArtifactRetries = 0;
        backgroundTaskCursor = '';
    }
    if (backgroundTaskPollBusy) {
        backgroundTaskRefreshRequested = true;
        return;
    }
    window.clearTimeout(backgroundTaskPollTimer);
    backgroundTaskPollTimer = null;
    let needsRefresh = backgroundTaskSession === sessionId && [...backgroundTaskCards.values()]
        .some(card => ['queued', 'running', 'stopping'].includes(card.status));
    let retryDelay = null;
    const ownerSession = sessionId;
    const requestVersion = backgroundTaskRequestVersion;
    const current = () => ownerSession === sessionId && requestVersion === backgroundTaskRequestVersion;
    if (backgroundTaskSession !== ownerSession) {
        backgroundTaskSession = ownerSession;
        backgroundTaskCursor = '';
        backgroundTaskOpenedAt = Date.now();
        backgroundTaskCards.clear();
        backgroundTaskNotifications.length = 0;
        backgroundChatImages.clear();
        backgroundWorkspaceNeedsRender = false;
        backgroundSimulationSignature = '';
        backgroundSolutionsDirty = false;
        backgroundAgentNeedsRender = false;
        backgroundArtifactDirty = false;
        backgroundArtifactRetries = 0;
        showBackgroundTaskRefreshError('');
        document.getElementById('backgroundTaskList').replaceChildren();
        document.getElementById('backgroundTasks').hidden = true;
    }
    backgroundTaskPollBusy = true;
    try {
        // 手动刷新和协作区补绘需要完整历史。普通轮询只读取变化和在途任务。
        const incremental = !restart && !backgroundAgentNeedsRender && !isProcessing && backgroundTaskCursor;
        const since = incremental ? `&since=${encodeURIComponent(backgroundTaskCursor)}` : '';
        const response = await fetch(`/api/tasks?session_id=${encodeURIComponent(ownerSession)}${since}`);
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const data = await response.json();
        if (!current()) return;
        const changedWorkspaces = replaceLiveComponentWorkspaces(data.component_workspaces);
        if (changedWorkspaces.length) backgroundWorkspaceNeedsRender = true;
        if (changedWorkspaces.includes('compressor')) backgroundSolutionsDirty = true;
        needsRefresh = data.tasks.some(task => ['queued', 'running', 'stopping'].includes(task.status));
        let changed = false;
        document.getElementById('backgroundTasks').hidden = !(data.tasks.length || (incremental && backgroundTaskCards.size));
        for (const task of data.tasks.slice().reverse()) {
            let elements = backgroundTaskCards.get(task.task_id);
            if (!elements) {
                elements = createBackgroundTaskCard(task, ownerSession);
                backgroundTaskCards.set(task.task_id, elements);
            }
            const rawGoal = String(task.display_title || task.goal || '');
            const goal = typeof hideTechnicalDetails === 'function' ? hideTechnicalDetails(rawGoal) : rawGoal;
            const title = Array.from(goal.replace(/\s+/g, ' ').trim());
            const awaitingModel = task.status === 'running' && task.agent_event?.phase === 'tool_end';
            const en = typeof getCurrentLang === 'function' && getCurrentLang() === 'en';
            const statusLabel = awaitingModel
                ? (en ? 'Tool returned; waiting for agent' : '工具已返回，等待智能体继续处理')
                : backgroundTaskLabel(task.status);
            elements.summary.textContent = `${statusLabel} · ${title.length > 80 ? title.slice(0, 79).join('') + '…' : title.join('')}`;
            elements.goal.textContent = goal;
            elements.progress.textContent = typeof nativeStageDescription === 'function'
                ? nativeStageDescription(task.agent_event || {}, en) : statusLabel;
            if (!isProcessing && typeof renderBackgroundTaskEvents === 'function') renderBackgroundTaskEvents(task);
            if (!isProcessing && task.agent_event?.sequence
                && (backgroundAgentNeedsRender || elements.agentSequence !== task.agent_event.sequence
                    || elements.agentStatus !== task.status)
                && typeof handleNativeAgentStatus === 'function') {
                handleNativeAgentStatus(task.agent_event, {
                    recordTimeline: !task.agent_events?.length && elements.agentSequence !== task.agent_event.sequence
                });
                elements.agentSequence = task.agent_event.sequence;
                elements.agentStatus = task.status;
                if (['completed', 'partial', 'failed', 'stopped'].includes(task.status)) {
                    finalizeAgentWorkflowStatus(task.status, task.result?.issues || []);
                }
            }
            const waiting = task.status === 'waiting';
            elements.input.hidden = elements.reply.hidden = !waiting;
            elements.cancel.hidden = !['queued', 'running', 'waiting', 'stopping'].includes(task.status);
            const revision = task.revision ?? task.updated_at;
            if (elements.revision !== revision) {
                changed = true;
                const messages = task.messages?.length ? task.messages : [{role:'assistant',
                    content: task.message || '任务已提交，可以继续在主窗口对话。',
                    technical_details_requested: task.technical_details_requested}];
                elements.result.innerHTML = messages.map(item => renderMarkdownSafe(
                    `${item.role === 'user' ? '任务答复' : '任务反馈'}：\n${item.content}`,
                    {formatProse: item.role !== 'user', technicalDetailsRequested: item.technical_details_requested === true,
                        exactNumbers: waiting || item.technical_details_requested === true}
                )).join('');
                if (waiting) elements.card.open = true;
                if (task.message && !['queued', 'running', 'stopping'].includes(task.status)
                    && (elements.revision || Date.parse(task.updated_at) >= backgroundTaskOpenedAt)) {
                    const key = task.notification_id || `${task.task_id}:${task.status}:${task.message}`;
                    if (elements.notificationKey !== key) {
                        backgroundTaskNotifications.push({text:`任务结果（${backgroundTaskLabel(task.status)}）：\n${task.message}`,
                            messageId:key, technicalDetailsRequested:task.technical_details_requested === true,
                            exactNumbers: waiting || task.technical_details_requested === true});
                        elements.notificationKey = key;
                    }
                }
                elements.revision = revision;
                elements.status = task.status;
                applyBackgroundTaskResult(task);
            }
        }
        if (!isProcessing) backgroundAgentNeedsRender = false;
        if (backgroundSolutionsDirty && typeof SolutionPreview !== 'undefined') {
            const refreshed = await SolutionPreview.loadCurrentSession({force: true});
            if (!current()) return;
            if (!refreshed) throw new Error('方案预览刷新失败');
            backgroundSolutionsDirty = false;
            backgroundWorkspaceNeedsRender = true;
        }
        if (!isProcessing) {
            while (backgroundTaskNotifications.length) {
                const notice = backgroundTaskNotifications.shift();
                addMessage('assistant', notice.text, notice);
            }
            flushBackgroundTaskPresentation();
        }
        backgroundArtifactDirty = backgroundArtifactDirty || changed;
        if (backgroundTaskCards.size && (needsRefresh || backgroundArtifactDirty) && typeof fetchPersistedSimulationRuns === 'function') {
            const runs = await fetchPersistedSimulationRuns(ownerSession);
            if (!current()) return;
            const signature = JSON.stringify(runs);
            if (signature !== backgroundSimulationSignature) {
                backgroundSimulationSignature = signature;
                restoreSimulationRuns(runs);
            }
            backgroundArtifactDirty = false;
            backgroundArtifactRetries = 0;
            showBackgroundTaskRefreshError('');
        }
        for (const task of data.tasks) {
            if (task.updated_at > backgroundTaskCursor) backgroundTaskCursor = task.updated_at;
        }
    } catch (error) {
        if (!current()) return;
        backgroundArtifactDirty = true;
        if (needsRefresh) {
            retryDelay = 2000;
        } else if (backgroundArtifactRetries < 3) {
            retryDelay = [2000, 4000, 8000][backgroundArtifactRetries++];
        } else {
            showBackgroundTaskRefreshError('任务结果刷新失败；切回此窗口或再次操作任务可重试。');
        }
        console.warn('[后台任务] 刷新失败', error);
    } finally {
        backgroundTaskPollBusy = false;
        if (!current() || backgroundTaskRefreshRequested) {
            backgroundTaskRefreshRequested = false;
            backgroundTaskPollTimer = window.setTimeout(() => pollBackgroundTasks({restart: false}), 0);
        } else if (retryDelay !== null) {
            backgroundTaskPollTimer = window.setTimeout(() => pollBackgroundTasks({restart: false}), retryDelay);
        } else if (needsRefresh) {
            backgroundTaskPollTimer = window.setTimeout(() => pollBackgroundTasks({restart: false}), 2000);
        }
    }
}

window.addEventListener('load', () => {
    pollBackgroundTasks();
});
window.addEventListener('focus', pollBackgroundTasks);
