// 后台任务独立刷新；不会关闭主对话的事件流或占用发送按钮。
const backgroundTaskCards = new Map();
let backgroundTaskSession = null;
let backgroundTaskPollBusy = false;
let backgroundTaskOpenedAt = Date.now();
let backgroundSimulationSignature = '';
const backgroundTaskNotifications = [];
const backgroundChatImages = new Map();
let backgroundWorkspaceNeedsRender = false;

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
    card.append(summary, progress, result, actions);
    document.getElementById('backgroundTaskList').appendChild(card);
    return {card, summary, progress, result, input, reply, cancel, revision: null, status: null};
}

function applyBackgroundTaskResult(task) {
    const result = task.result || {};
    const views = [...(result._visualization_all_schemes || [])];
    for (const [component, workspace] of Object.entries(result.component_workspaces || {})) {
        rememberLiveComponentWorkspace(component, workspace);
        backgroundWorkspaceNeedsRender = true;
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
    flushBackgroundTaskPresentation();
}

function flushBackgroundTaskPresentation() {
    if (isProcessing || backgroundTaskSession !== sessionId) return;
    if (backgroundWorkspaceNeedsRender) {
        renderLiveComponentWorkspace();
        backgroundWorkspaceNeedsRender = false;
    }
    if (typeof addImage === 'function') {
        for (const [artifactId, label] of backgroundChatImages) addImage(artifactId, label);
        backgroundChatImages.clear();
    }
}

async function pollBackgroundTasks() {
    if (backgroundTaskPollBusy || !sessionId) return;
    const ownerSession = sessionId;
    if (backgroundTaskSession !== ownerSession) {
        backgroundTaskSession = ownerSession;
        backgroundTaskOpenedAt = Date.now();
        backgroundTaskCards.clear();
        backgroundTaskNotifications.length = 0;
        backgroundChatImages.clear();
        backgroundWorkspaceNeedsRender = false;
        backgroundSimulationSignature = '';
        document.getElementById('backgroundTaskList').replaceChildren();
        document.getElementById('backgroundTasks').hidden = true;
    }
    backgroundTaskPollBusy = true;
    try {
        const response = await fetch(`/api/tasks?session_id=${encodeURIComponent(ownerSession)}`);
        if (!response.ok) return;
        const data = await response.json();
        if (sessionId !== ownerSession) return;
        document.getElementById('backgroundTasks').hidden = !data.tasks.length;
        for (const task of data.tasks.slice().reverse()) {
            let elements = backgroundTaskCards.get(task.task_id);
            if (!elements) {
                elements = createBackgroundTaskCard(task, ownerSession);
                backgroundTaskCards.set(task.task_id, elements);
            }
            elements.summary.textContent = `${backgroundTaskLabel(task.status)} · ${task.goal}`;
            elements.progress.textContent = [task.task_id, task.agent_event?.active_agent, task.event?.message].filter(Boolean).join(' · ');
            if (!isProcessing && task.agent_event?.sequence
                && elements.agentSequence !== task.agent_event.sequence
                && typeof handleNativeAgentStatus === 'function') {
                handleNativeAgentStatus(task.agent_event);
                elements.agentSequence = task.agent_event.sequence;
                if (['completed', 'partial', 'failed', 'stopped'].includes(task.status)) {
                    finalizeAgentWorkflowStatus(task.status, task.result?.issues || []);
                }
            }
            const waiting = task.status === 'waiting';
            elements.input.hidden = elements.reply.hidden = !waiting;
            elements.cancel.hidden = !['queued', 'running', 'waiting', 'stopping'].includes(task.status);
            if (elements.revision !== task.updated_at) {
                const text = (task.messages || []).map(item =>
                    `${item.role === 'user' ? '任务答复' : '任务反馈'}：\n${item.content}`
                ).join('\n\n') || task.message || '任务已提交，可以继续在主窗口对话。';
                elements.result.innerHTML = renderMarkdownSafe(text);
                if (waiting) elements.card.open = true;
                if (task.message && !['queued', 'running', 'stopping'].includes(task.status)
                    && (elements.revision || Date.parse(task.updated_at) >= backgroundTaskOpenedAt)) {
                    backgroundTaskNotifications.push(`后台任务 ${task.task_id}（${backgroundTaskLabel(task.status)}）：\n${task.message}`);
                }
                elements.revision = task.updated_at;
                elements.status = task.status;
                applyBackgroundTaskResult(task);
            }
        }
        if (!isProcessing) {
            while (backgroundTaskNotifications.length) addMessage('assistant', backgroundTaskNotifications.shift());
            flushBackgroundTaskPresentation();
        }
        if (data.tasks.length && typeof fetchPersistedSimulationRuns === 'function') {
            const runs = await fetchPersistedSimulationRuns(ownerSession);
            if (sessionId !== ownerSession) return;
            const signature = JSON.stringify(runs);
            if (signature !== backgroundSimulationSignature) {
                backgroundSimulationSignature = signature;
                restoreSimulationRuns(runs);
            }
        }
    } catch (error) {
        console.warn('[后台任务] 暂时无法刷新，将自动重试', error);
    } finally {
        backgroundTaskPollBusy = false;
    }
}

window.addEventListener('load', () => {
    pollBackgroundTasks();
    window.setInterval(pollBackgroundTasks, 2000);
});
