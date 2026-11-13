// ==================== 自动检测API状态 ====================
let latestRuntimeApiStatus = null;

function renderConfiguredStatus() {
    const readyText = typeof t === 'function' ? t('system_ready') : 'LLM 已就绪，可以开始对话';
    statusText.textContent = readyText;
    statusIndicator.className = 'status-indicator ready';

    const configHint = document.getElementById('configHint');
    if (configHint) {
        const hintText = typeof t === 'function'
            ? t('ready_hint')
            : '✅ LLM 已就绪；工程能力状态请见配置面板。';
        configHint.innerHTML = `<strong style="color: #28a745;">${hintText}</strong>`;
    }
}

function renderEnvApiReadyPanel(data) {
    const configPanel = document.querySelector('.config-panel');
    if (!configPanel) return;

    const apiReadyText = typeof t === 'function' ? t('api_ready') : '✅ LLM 已就绪';
    const modelLabel = typeof t === 'function' ? t('model_label') : '模型';
    const configSource = typeof t === 'function' ? t('config_source') : '配置来源: .env';
    const isEn = typeof I18N !== 'undefined' && I18N.currentLang === 'en';
    const capabilityLabels = isEn
        ? { llm: 'LLM', design: 'Design', quick_visualization: 'Quick visualization', geometry: 'Geometry', cfd: 'CFD', structural: 'Structural', characteristic: 'Characteristic' }
        : { llm: 'LLM', design: '设计', quick_visualization: '快速可视化', geometry: '几何', cfd: 'CFD', structural: '结构', characteristic: '特性线' };
    const capabilities = data.capabilities || {};
    const capabilityRows = Object.entries(capabilityLabels).map(([key, label]) => {
        const item = capabilities[key] || { ready: false, missing_configuration: [] };
        const stateText = item.ready ? (isEn ? 'Ready' : '就绪') : (isEn ? 'Unavailable' : '未就绪');
        const stateColor = item.ready ? '#155724' : '#856404';
        const missing = Array.isArray(item.missing_configuration) && item.missing_configuration.length
            ? `<div style="grid-column:1 / -1;font-size:10px;color:#856404;word-break:break-all;">${isEn ? 'Missing' : '缺少配置'}: ${item.missing_configuration.map(escapeHtml).join(', ')}</div>`
            : '';
        return `<div style="display:grid;grid-template-columns:1fr auto;gap:4px;text-align:left;padding:5px 0;border-top:1px solid rgba(21,87,36,.12);"><span>${escapeHtml(label)}</span><strong style="color:${stateColor};">${stateText}</strong>${missing}</div>`;
    }).join('');
    configPanel.innerHTML = `
        <div style="padding: 15px; background: linear-gradient(135deg, #d4edda 0%, #c3e6cb 100%); border-radius: 10px; color: #155724; text-align: center;">
            <div style="font-size: 18px; margin-bottom: 8px;">${apiReadyText}</div>
            <div style="font-size: 13px; opacity: 0.85;">${escapeHtml(modelLabel)}: ${escapeHtml(data.model || 'unknown')}</div>
            <div style="font-size:12px;margin-top:10px;">${capabilityRows}</div>
            <div style="font-size: 12px; margin-top: 8px; opacity: 0.7;">${configSource}</div>
        </div>
    `;
}

async function checkApiStatus() {
    try {
        const response = await fetch('/api/status');
        const data = await response.json();
        latestRuntimeApiStatus = data;

        if (data.initialized) {
            // API已从.env初始化，直接启用对话
            isConfigured = true;
            renderEnvApiReadyPanel(data);
            renderConfiguredStatus();

            console.log('[前端] ✅ API已从.env初始化，可以直接对话');

            // API就绪后恢复共享对话与最近使用的部件工作区。
            const restored = await tryRestoreSession();
            if (!restored) {
                renderComponentWelcome();
                updateComponentWorkspace({showDefault: true});
            }
        }
    } catch (error) {
        console.log('[前端] API状态检查失败，需要手动配置:', error);
    }
}

// ==================== 会话边界与跨会话恢复 ====================
let sessionViewEpoch = 0;
let sessionRestoreRequest = 0;

function isCurrentSessionView(expectedSessionId, expectedEpoch) {
    return sessionId === expectedSessionId && sessionViewEpoch === expectedEpoch;
}

function resetWorkspaceBoundView(options = {}) {
    const preserveLiveProgress = options.preserveLiveProgress === true;
    sessionViewEpoch += 1;
    if (!preserveLiveProgress) {
        if (typeof closeProgressStream === 'function') closeProgressStream();
        if (typeof cancelTaskResultReveals === 'function') cancelTaskResultReveals();
        activeProgressTurnId = null;
        document.getElementById('progressContainer')?.classList.remove('active');
        if (typeof resetProgress === 'function') resetProgress();
        if (typeof finalizeAgentUpdateGroup === 'function') finalizeAgentUpdateGroup();
        if (typeof resetAgentUpdateGroup === 'function') resetAgentUpdateGroup();
        if (typeof endLLMStream === 'function' && typeof isStreaming !== 'undefined' && isStreaming) {
            endLLMStream();
        }
    }

    if (typeof resetVisualizationState === 'function') {
        resetVisualizationState();
    }
    if (typeof SolutionPreview !== 'undefined') SolutionPreview.reset();

    if (!preserveLiveProgress) {
        if (typeof resetAgentStatus === 'function') resetAgentStatus();
        const currentTaskDisplay = document.getElementById('currentTaskDisplay');
        if (currentTaskDisplay) currentTaskDisplay.style.display = 'none';
        const taskQueueDisplay = document.getElementById('taskQueueDisplay');
        if (taskQueueDisplay) taskQueueDisplay.style.display = 'none';
        const timeline = document.getElementById('collaborationTimeline');
        if (timeline) {
            const isEn = typeof I18N !== 'undefined' && I18N.currentLang === 'en';
            const waitText = isEn ? 'Waiting for task to start' : '等待任务开始';
            timeline.innerHTML = `<div style="text-align:center;color:var(--text-muted);padding:20px;font-size:11px;">${waitText}</div>`;
        }
    }
    return sessionViewEpoch;
}

function resetSessionBoundView() {
    const epoch = resetWorkspaceBoundView();
    liveComponentWorkspaceCache.clear();
    workspaceSelectionPinned = false;
    const chatArea = document.getElementById('chatContainer');
    if (chatArea) chatArea.replaceChildren();
    lastTokenUsage = null;
    document.getElementById('tokenBadge')?.classList.remove('visible');
    document.getElementById('tokenDetailPopup')?.classList.remove('show');
    return epoch;
}

async function persistedSessionExists(savedSessionId) {
    try {
        const response = await fetch('/api/sessions?include_archived=true');
        if (!response.ok) throw new Error(`HTTP ${response.status}`);

        const data = await response.json();
        if (data.status !== 'success' || !Array.isArray(data.sessions)) {
            throw new Error(data.message || 'Invalid session list response');
        }

        return data.sessions.some(item => String(item.session_id || '') === savedSessionId);
    } catch (error) {
        console.log('[Session] Saved-session lookup failed:', error);
        return false;
    }
}

function restoreConversationMessages(messages) {
    if (typeof cancelTaskResultReveals === 'function') cancelTaskResultReveals();
    if (typeof resetAgentUpdateGroup === 'function') resetAgentUpdateGroup();
    if (typeof endLLMStream === 'function') endLLMStream();
    chatContainer.replaceChildren();
    let restoredCount = 0;
    const restoredAgentUpdateTurns = new Set();
    for (const msg of messages || []) {
        if (msg.role === 'user' || msg.role === 'assistant') {
            addMessage(msg.role, msg.content);
            restoredCount++;
        } else if (msg.role === 'system' && typeof restoreAgentUpdateEvent === 'function' && restoreAgentUpdateEvent(msg)) {
            const key = String(msg.turn_id || msg.timestamp || 'legacy');
            if (!restoredAgentUpdateTurns.has(key)) {
                restoredAgentUpdateTurns.add(key);
                restoredCount++;
            }
        }
    }
    if (typeof finalizeAgentUpdateGroup === 'function') finalizeAgentUpdateGroup();
    return restoredCount;
}

async function tryRestoreSession(requestedSessionId = null, options = {}) {
    const savedSessionId = requestedSessionId
        || sessionStorage.getItem(componentSessionStorageKey())
        || sessionStorage.getItem('blade_session_id');
    if (!SESSION_ID_PATTERN.test(savedSessionId || '')) return false;
    const restoreRequest = ++sessionRestoreRequest;

    const exists = options.skipExistenceCheck === true
        ? true
        : await persistedSessionExists(savedSessionId);
    if (restoreRequest !== sessionRestoreRequest) return false;
    if (!exists) {
        console.log('[Session] No persisted session to restore:', savedSessionId);
        return false;
    }

    try {
        const requestedComponent = String(options.componentId || '').trim().toLowerCase();
        const componentQuery = Object.hasOwn(COMPONENT_CONFIG, requestedComponent)
            ? `?component_id=${encodeURIComponent(requestedComponent)}`
            : '';
        const response = await fetch(
            `/api/sessions/${encodeURIComponent(savedSessionId)}/restore${componentQuery}`,
            { method: 'POST' }
        );
        const data = await response.json();
        if (!response.ok || data.status !== 'success') {
            throw new Error(data.message || `HTTP ${response.status}`);
        }
        if (restoreRequest !== sessionRestoreRequest) return false;

        if (data.status === 'success') {
            const restoredComponent = String(data.component_id || '').trim().toLowerCase();
            if (Object.hasOwn(COMPONENT_CONFIG, restoredComponent)) {
                activeComponentId = restoredComponent;
                sessionStorage.setItem('engine_agent_active_component', activeComponentId);
            }
            const restoreConversation = options.restoreConversation !== false;
            if (restoreConversation) resetSessionBoundView();
            else if (options.workspaceAlreadyReset !== true) {
                resetWorkspaceBoundView({
                    preserveLiveProgress: options.preserveLiveProgress === true
                });
            }
            sessionId = savedSessionId;
            if (typeof pollBackgroundTasks === 'function') pollBackgroundTasks();
            const restoredEpoch = sessionViewEpoch;
            persistActiveSession();
            const restoredPlanningMode = String(data.planning_mode || '').trim().toLowerCase();
            setPlanningMode(
                PLANNING_MODES.includes(restoredPlanningMode)
                    ? restoredPlanningMode
                    : sessionStorage.getItem(planningModeStorageKey()) || 'deep'
            );
            await setFullAccessMode(Boolean(data.full_access_mode), {persist: false});
            updateComponentWorkspace();
            console.log('[Session] Restore:', savedSessionId, 'msgs:', (data.conversation_history || []).length);

            // 恢复对话记录到界面
            const restoredCount = restoreConversation ? restoreConversationMessages(data.conversation_history || []) : 0;
            if (restoreConversation && typeof ensureCollaborationStatusFromResponse === 'function') {
                const terminalStatus = data.last_turn_status === 'succeeded'
                    ? 'completed' : data.last_turn_status;
                ensureCollaborationStatusFromResponse(data.collaboration_log || [], data.workflow_status || terminalStatus, data.issues || []);
            }
            if (typeof finalizeAgentUpdateGroup === 'function') finalizeAgentUpdateGroup();

            // 恢复仅在聊天区展示的流场云图；这些图片不进入几何图库。
            for (const image of (restoreConversation ? (data.chat_images || []) : [])) {
                const artifactId = String(image?.artifact_id || '');
                if (/^a_[0-9a-f]{16}$/.test(artifactId) && typeof addImage === 'function') {
                    addImage(artifactId, image.label || '二维流场云图');
                }
            }

            // 恢复图库图片
            if (data.gallery_images && data.gallery_images.length > 0) {
                // 清空当前图库
                galleryImages = [];
                allHistoryImages = [];
                if (typeof resetGalleryDedupState === 'function') resetGalleryDedupState();
                for (const img of data.gallery_images) {
                    const restoredType = String(img.type || 'visualization');
                    const restoredPath = artifactUrlFromPayload(
                        img,
                        ['artifact_id'],
                        ['path']
                    );
                    if (['cfd', 'structural'].includes(restoredType)) continue;
                    if (restoredPath) {
                        const restoredJson = artifactUrlFromPayload(
                            img,
                            ['json_artifact_id'],
                            ['jsonPath']
                        ) || null;
                        addImageToGallery(restoredPath, img.label || '', restoredType, restoredJson);
                    }
                }
                console.log('[Session] Gallery restored:', data.gallery_images.length, 'images');
            }

            // 恢复方案预览
            if (
                activeComponentId === 'compressor'
                && data.has_design
                && typeof SolutionPreview !== 'undefined'
            ) {
                await SolutionPreview.loadCurrentSession();
                if (!isCurrentSessionView(savedSessionId, restoredEpoch)) return false;
                SolutionPreview.render();
                renderInheritedRequirementPreview(
                    data.component_state || {},
                    { append: true }
                );
            } else if (
                data.design_params
                || data.component_state?.overall_design_requirements
                || data.component_state?.overall_interface_conditions
                || data.component_state?.overall_simulation_boundaries
            ) {
                renderComponentDesignPreview(data.design_params, data.component_state || {});
            }

            // 优先恢复 run_id 维度的 CFD / 结构双卡片状态。
            if (typeof restoreSimulationRuns === 'function') {
                restoreSimulationRuns(
                    Array.isArray(data.simulation_runs) ? data.simulation_runs : []
                );
            }
            if (Array.isArray(data.simulation_runs) && data.simulation_runs.length > 0) {
                console.log('[Session] Simulation runs restored:', data.simulation_runs.length);
            } else if (data.interactive_visualizations && data.interactive_visualizations.length > 0) {
                const lastViz = data.interactive_visualizations[data.interactive_visualizations.length - 1];
                const vizUrl = visualizationUrlForArtifact(lastViz);
                if (!vizUrl) {
                    console.warn('[Session] Interactive visualization Artifact is unavailable');
                } else {
                    window.flowfieldInteractiveHtml = vizUrl;
                    window.flowfieldInteractiveArtifactId = lastViz.artifact_id;
                    window.flowfieldVizType = lastViz.viz_type || 'cfd';
                    window.flowfieldSchemeIndex = lastViz.scheme_index || 1;
                    if (typeof showInteractiveVisualizationUI === 'function') {
                        showInteractiveVisualizationUI(vizUrl, lastViz.scheme_index || 1, lastViz.viz_type || 'cfd');
                    }
                    console.log('[Session] Interactive visualization restored:', lastViz.viz_type, lastViz.artifact_id);
                }
            }

            // 显示恢复提示
            if (restoreConversation && restoredCount > 0) {
                const isEn = typeof I18N !== 'undefined' && I18N.currentLang === 'en';
                const imgCount = (data.gallery_images || []).length;
                const vizCount = (data.simulation_runs || data.interactive_visualizations || []).length;
                const imgHint = imgCount > 0
                    ? (isEn ? `, ${imgCount} images` : `，${imgCount} 张图片`)
                    : '';
                const vizHint = vizCount > 0
                    ? (isEn ? `, ${vizCount} sim results` : `，${vizCount} 个仿真结果`)
                    : '';
                const hint = isEn
                    ? `📂 Previous session restored (${restoredCount} messages${imgHint}${vizHint}). You can continue working.`
                    : `📂 已恢复上次会话（${restoredCount} 条消息${imgHint}${vizHint}），可以继续工作。`;
                addMessage('assistant', hint);
            }
            return true;
        }
    } catch (error) {
        console.log('[Session] Restore failed:', error);
        return false;
    }
}

// ==================== 新建会话 ====================
async function startNewSession(options = {}) {
    const isEn = typeof I18N !== 'undefined' && I18N.currentLang === 'en';
    if (isProcessing) {
        alert(isEn ? 'Wait for the current task to finish before switching sessions.' : '请等待当前任务结束后再切换会话。');
        return;
    }
    const confirmMsg = isEn
        ? 'Start a new session? Current session is auto-saved and can be restored later.'
        : '开始新会话？当前会话已自动保存，可随时从历史会话恢复。';
    if (!options.skipConfirmation && !confirm(confirmMsg)) return;

    // 会话在每个持久化阶段自动保存。新建会话只切换浏览器身份，
    // 不再调用后端清空或手动保存旧会话。
    sessionRestoreRequest += 1;
    resetSessionBoundView();
    activeComponentId = 'performance';
    sessionStorage.setItem('engine_agent_active_component', activeComponentId);
    userInput.value = '';
    sessionId = createSessionId();
    if (typeof pollBackgroundTasks === 'function') pollBackgroundTasks();
    persistActiveSession();
    setPlanningMode('deep');
    await setFullAccessMode(false, {persist: false});
    renderComponentWelcome();
    updateComponentWorkspace({showDefault: true});

    console.log('[Session] New session:', sessionId);
}

let sessionHistorySessions = [];
let sessionHistoryActiveTab = 'history';

function sessionHistoryIsEnglish() {
    return typeof I18N !== 'undefined' && I18N.currentLang === 'en';
}

function formatSessionBytes(value) {
    const bytes = Math.max(0, Number(value) || 0);
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    if (bytes < 1024 * 1024 * 1024) return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
    return `${(bytes / 1024 / 1024 / 1024).toFixed(2)} GB`;
}

function currentSessionHistoryRows() {
    return sessionHistorySessions.filter(item => {
        const isTrashed = String(item?.status || '').toLowerCase() === 'trashed';
        return sessionHistoryActiveTab === 'trash' ? isTrashed : !isTrashed;
    });
}

function createSessionHistoryModal() {
    const isEn = sessionHistoryIsEnglish();
    const modal = document.createElement('div');
    modal.id = 'sessionHistoryModal';
    modal.style.cssText = 'position:fixed;inset:0;background:rgba(0,0,0,0.5);display:flex;align-items:center;justify-content:center;z-index:10000;';

    const dialog = document.createElement('div');
    dialog.setAttribute('role', 'dialog');
    dialog.setAttribute('aria-modal', 'true');
    dialog.style.cssText = 'background:white;border-radius:12px;padding:24px;max-width:560px;width:90%;box-shadow:0 20px 60px rgba(0,0,0,0.3);';

    const title = document.createElement('h3');
    title.id = 'sessionHistoryTitle';
    title.style.margin = '0 0 12px 0';
    title.textContent = isEn ? '📂 Sessions' : '📂 会话管理';

    const tabs = document.createElement('div');
    tabs.style.cssText = 'display:flex;gap:8px;margin-bottom:10px;border-bottom:1px solid #ddd;padding-bottom:8px;';
    for (const [tab, zh, en] of [
        ['history', '历史会话', 'History'],
        ['trash', '回收站', 'Trash']
    ]) {
        const button = document.createElement('button');
        button.type = 'button';
        button.dataset.sessionTab = tab;
        button.style.cssText = 'padding:7px 12px;border:1px solid #ccc;border-radius:6px;background:white;cursor:pointer;';
        button.textContent = isEn ? en : zh;
        button.addEventListener('click', () => {
            sessionHistoryActiveTab = tab;
            renderSessionHistoryModal({scrollTop: 0});
        });
        tabs.appendChild(button);
    }

    const summary = document.createElement('div');
    summary.id = 'sessionHistorySummary';
    summary.style.cssText = 'font-size:12px;color:#666;margin-bottom:6px;';
    const list = document.createElement('div');
    list.id = 'sessionHistoryList';
    list.style.cssText = 'max-height:400px;overflow-y:auto;';

    const actions = document.createElement('div');
    actions.style.cssText = 'display:flex;justify-content:space-between;gap:8px;margin-top:16px;';
    const emptyTrashButton = document.createElement('button');
    emptyTrashButton.id = 'emptySessionTrashButton';
    emptyTrashButton.type = 'button';
    emptyTrashButton.style.cssText = 'padding:8px 12px;border:none;border-radius:6px;background:#b42318;color:white;cursor:pointer;';
    emptyTrashButton.addEventListener('click', showEmptyTrashConfirmation);
    const closeButton = document.createElement('button');
    closeButton.type = 'button';
    closeButton.style.cssText = 'padding:8px 20px;border:none;border-radius:6px;background:#6c757d;color:white;cursor:pointer;margin-left:auto;';
    closeButton.textContent = isEn ? 'Close' : '关闭';
    closeButton.addEventListener('click', () => modal.remove());
    actions.append(emptyTrashButton, closeButton);

    dialog.append(title, tabs, summary, list, actions);
    modal.appendChild(dialog);
    document.body.appendChild(modal);
    modal.addEventListener('click', event => {
        if (event.target === modal) modal.remove();
    });
    return modal;
}

function createSessionActionButton(label, action, sid, color) {
    const button = document.createElement('button');
    button.type = 'button';
    button.dataset.sessionAction = action;
    button.dataset.sessionId = sid;
    button.textContent = label;
    button.style.cssText = `padding:5px 9px;border:none;border-radius:5px;background:${color};color:white;cursor:pointer;font-size:11px;`;
    button.addEventListener('click', async event => {
        event.preventDefault();
        event.stopPropagation();
        const list = document.getElementById('sessionHistoryList');
        const row = button.closest('[data-session-row]');
        const rows = list ? Array.from(list.querySelectorAll('[data-session-row]')) : [];
        const viewState = {
            scrollTop: list?.scrollTop || 0,
            focusIndex: Math.max(0, rows.indexOf(row))
        };
        button.disabled = true;
        await updateSessionLifecycle(sid, action, viewState);
        if (button.isConnected) button.disabled = false;
    });
    return button;
}

function renderSessionHistoryModal(options = {}) {
    const modal = document.getElementById('sessionHistoryModal') || createSessionHistoryModal();
    const isEn = sessionHistoryIsEnglish();
    const rows = currentSessionHistoryRows();
    const list = modal.querySelector('#sessionHistoryList');
    const preservedScroll = Number(options.scrollTop ?? list.scrollTop ?? 0);
    list.replaceChildren();

    modal.querySelectorAll('[data-session-tab]').forEach(button => {
        const active = button.dataset.sessionTab === sessionHistoryActiveTab;
        button.style.background = active ? '#e7f6f1' : 'white';
        button.style.borderColor = active ? '#10a37f' : '#ccc';
        button.setAttribute('aria-selected', active ? 'true' : 'false');
    });

    if (rows.length === 0) {
        const empty = document.createElement('div');
        empty.style.cssText = 'text-align:center;color:#777;padding:36px 12px;';
        empty.textContent = sessionHistoryActiveTab === 'trash'
            ? (isEn ? 'Trash is empty.' : '回收站为空。')
            : (isEn ? 'No saved sessions.' : '暂无历史会话。');
        list.appendChild(empty);
    }

    for (const rawSession of rows) {
        const s = rawSession && typeof rawSession === 'object' ? rawSession : {};
        const sid = String(s.session_id || '');
        if (!sid) continue;
        const isCurrent = sid === sessionId;
        const sessionStatus = String(s.status || 'active').toLowerCase();
        const isTrashed = sessionStatus === 'trashed';
        const row = document.createElement('div');
        row.dataset.sessionRow = sid;
        row.tabIndex = isTrashed ? -1 : 0;
        row.style.cssText = `padding:10px;margin:5px 0;border:1px solid ${isCurrent ? '#10a37f' : '#ddd'};border-radius:8px;cursor:${isTrashed ? 'default' : 'pointer'};transition:background 0.2s;${isCurrent ? 'background:#f0fff8;' : ''}`;
        if (!isTrashed) row.addEventListener('click', () => restoreSessionById(sid));
        row.addEventListener('keydown', event => {
            if (!isTrashed && (event.key === 'Enter' || event.key === ' ')) {
                event.preventDefault();
                restoreSessionById(sid);
            }
        });

        const idLine = document.createElement('div');
        idLine.style.cssText = 'font-size:11px;color:#777;font-family:monospace;';
        idLine.append(document.createTextNode(sid));
        if (isCurrent) {
            const badge = document.createElement('span');
            badge.style.cssText = 'background:#10a37f;color:white;font-size:10px;padding:1px 6px;border-radius:4px;margin-left:6px;';
            badge.textContent = isEn ? 'current' : '当前';
            idLine.appendChild(badge);
        }
        if (sessionStatus === 'archived') {
            const legacyBadge = document.createElement('span');
            legacyBadge.style.cssText = 'background:#6c757d;color:white;font-size:10px;padding:1px 6px;border-radius:4px;margin-left:6px;';
            legacyBadge.textContent = isEn ? 'legacy archived' : '历史归档';
            idLine.appendChild(legacyBadge);
        }

        const timestamp = s.updated_at || s.save_time;
        const time = timestamp ? new Date(timestamp).toLocaleString() : 'N/A';
        const designInfo = Number(s.design_count) > 0
            ? ` | ${isEn ? 'Designs' : '设计'}: ${Number(s.design_count)}`
            : '';
        const artifactSize = formatSessionBytes(s.total_artifact_bytes);
        const metaLine = document.createElement('div');
        metaLine.style.cssText = 'font-size:13px;color:#666;margin-top:2px;';
        metaLine.textContent = `${time}${designInfo} | ${Number(s.conversation_count) || 0} ${isEn ? 'msgs' : '条消息'} | ${artifactSize}`;

        const summaryLine = document.createElement('div');
        summaryLine.style.cssText = 'font-size:14px;margin-top:4px;color:#333;';
        summaryLine.textContent = String(s.last_message || (isEn ? '(no messages)' : '（无消息）'));

        const rowActions = document.createElement('div');
        rowActions.style.cssText = 'display:flex;gap:6px;justify-content:flex-end;margin-top:8px;';
        rowActions.appendChild(
            isTrashed
                ? createSessionActionButton(
                    isEn ? 'Restore from trash' : '从回收站恢复',
                    'untrash',
                    sid,
                    '#198754'
                )
                : createSessionActionButton(
                    isEn ? 'Move to trash' : '移入回收站',
                    'trash',
                    sid,
                    '#dc3545'
                )
        );
        row.append(idLine, metaLine, summaryLine, rowActions);
        list.appendChild(row);
    }

    const trashRows = sessionHistorySessions.filter(
        item => String(item?.status || '').toLowerCase() === 'trashed'
    );
    const trashBytes = trashRows.reduce(
        (total, item) => total + Math.max(0, Number(item.total_artifact_bytes) || 0),
        0
    );
    const summary = modal.querySelector('#sessionHistorySummary');
    summary.textContent = sessionHistoryActiveTab === 'trash'
        ? (
            isEn
                ? `${trashRows.length} sessions · ${formatSessionBytes(trashBytes)}`
                : `${trashRows.length} 个会话 · ${formatSessionBytes(trashBytes)}`
        )
        : (
            isEn
                ? `${rows.length} saved sessions`
                : `${rows.length} 个历史会话`
        );
    const emptyButton = modal.querySelector('#emptySessionTrashButton');
    emptyButton.textContent = isEn ? 'Empty trash' : '清空回收站';
    emptyButton.style.display = sessionHistoryActiveTab === 'trash' ? 'block' : 'none';
    emptyButton.disabled = trashRows.length === 0;
    emptyButton.style.opacity = trashRows.length === 0 ? '0.5' : '1';

    list.scrollTop = preservedScroll;
    if (Number.isInteger(options.focusIndex) && rows.length > 0) {
        const renderedRows = list.querySelectorAll('[data-session-row]');
        const target = renderedRows[Math.min(options.focusIndex, renderedRows.length - 1)];
        (target?.querySelector('button') || target)?.focus();
    }
}

async function refreshSessionHistory(options = {}) {
    const response = await fetch('/api/sessions?include_archived=true&include_trashed=true');
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const data = await response.json();
    if (data.status !== 'success' || !Array.isArray(data.sessions)) {
        throw new Error(data.message || 'Invalid session list response');
    }
    sessionHistorySessions = data.sessions;
    renderSessionHistoryModal(options);
}

async function updateSessionLifecycle(sid, action, viewState = {}) {
    const isEn = sessionHistoryIsEnglish();
    if (!SESSION_ID_PATTERN.test(String(sid || ''))) return false;

    let endpoint = `/api/sessions/${encodeURIComponent(sid)}/${action}`;
    const requestOptions = {method: 'POST'};
    if (action === 'trash') {
        const warning = isEn
            ? `Move session ${sid} and all of its artifacts to trash?`
            : `将会话 ${sid} 及其全部产物移入回收站？`;
        if (!confirm(warning)) return false;
        endpoint = `/api/sessions/${encodeURIComponent(sid)}`;
        requestOptions.method = 'DELETE';
        requestOptions.headers = {'Content-Type': 'application/json'};
        requestOptions.body = JSON.stringify({confirm: sid});
    }

    try {
        const response = await fetch(endpoint, requestOptions);
        const data = await response.json().catch(() => ({}));
        if (!response.ok || !['success', 'ok'].includes(String(data.status || ''))) {
            throw new Error(data.message || `HTTP ${response.status}`);
        }
        if (sid === sessionId && action === 'trash') {
            await startNewSession({skipConfirmation: true});
        }
        await refreshSessionHistory(viewState);
        return true;
    } catch (error) {
        console.error(`[Session] ${action} failed:`, error);
        alert(isEn ? `Session operation failed: ${error.message}` : `会话操作失败：${error.message}`);
        return false;
    }
}

function showEmptyTrashConfirmation() {
    const isEn = sessionHistoryIsEnglish();
    const trashRows = sessionHistorySessions.filter(
        item => String(item?.status || '').toLowerCase() === 'trashed'
    );
    if (trashRows.length === 0) return;
    const totalBytes = trashRows.reduce(
        (total, item) => total + Math.max(0, Number(item.total_artifact_bytes) || 0),
        0
    );
    const phrase = isEn ? 'EMPTY TRASH' : '清空回收站';

    document.getElementById('emptyTrashConfirmationModal')?.remove();
    const modal = document.createElement('div');
    modal.id = 'emptyTrashConfirmationModal';
    modal.style.cssText = 'position:fixed;inset:0;background:rgba(0,0,0,.55);display:flex;align-items:center;justify-content:center;z-index:10001;';
    const dialog = document.createElement('div');
    dialog.setAttribute('role', 'alertdialog');
    dialog.style.cssText = 'background:white;border-radius:10px;padding:22px;width:min(430px,90%);box-shadow:0 20px 60px rgba(0,0,0,.35);';
    const title = document.createElement('h3');
    title.textContent = isEn ? 'Permanently empty trash?' : '永久清空回收站？';
    const detail = document.createElement('p');
    detail.style.cssText = 'font-size:13px;color:#555;line-height:1.6;';
    detail.textContent = isEn
        ? `${trashRows.length} sessions (${formatSessionBytes(totalBytes)}) will be permanently deleted.`
        : `${trashRows.length} 个会话（${formatSessionBytes(totalBytes)}）将被永久删除，无法恢复。`;
    const instruction = document.createElement('p');
    instruction.style.cssText = 'font-size:12px;color:#777;';
    instruction.textContent = isEn
        ? `Type ${phrase} to confirm.`
        : `请输入“${phrase}”进行确认。`;
    const input = document.createElement('input');
    input.type = 'text';
    input.autocomplete = 'off';
    input.style.cssText = 'box-sizing:border-box;width:100%;padding:9px;border:1px solid #bbb;border-radius:6px;';
    const actions = document.createElement('div');
    actions.style.cssText = 'display:flex;justify-content:flex-end;gap:8px;margin-top:16px;';
    const cancel = document.createElement('button');
    cancel.type = 'button';
    cancel.textContent = isEn ? 'Cancel' : '取消';
    cancel.style.cssText = 'padding:8px 14px;border:none;border-radius:6px;background:#6c757d;color:white;';
    cancel.addEventListener('click', () => modal.remove());
    const confirmButton = document.createElement('button');
    confirmButton.type = 'button';
    confirmButton.disabled = true;
    confirmButton.textContent = isEn ? 'Permanently delete' : '永久删除';
    confirmButton.style.cssText = 'padding:8px 14px;border:none;border-radius:6px;background:#b42318;color:white;';
    input.addEventListener('input', () => {
        confirmButton.disabled = input.value !== phrase;
        confirmButton.style.opacity = confirmButton.disabled ? '0.5' : '1';
    });
    confirmButton.addEventListener('click', async () => {
        confirmButton.disabled = true;
        await emptySessionTrash();
        modal.remove();
    });
    actions.append(cancel, confirmButton);
    dialog.append(title, detail, instruction, input, actions);
    modal.appendChild(dialog);
    document.body.appendChild(modal);
    input.focus();
}

async function emptySessionTrash() {
    const isEn = sessionHistoryIsEnglish();
    const list = document.getElementById('sessionHistoryList');
    try {
        const response = await fetch('/api/sessions/trashed', {
            method: 'DELETE',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({confirm: 'purge_all_trashed_sessions'})
        });
        const data = await response.json().catch(() => ({}));
        if (![200, 207].includes(response.status)) {
            throw new Error(data.message || `HTTP ${response.status}`);
        }
        await refreshSessionHistory({scrollTop: list?.scrollTop || 0, focusIndex: 0});
        if (response.status === 207) {
            const failed = Array.isArray(data.failures) ? data.failures.length : 0;
            const warned = Array.isArray(data.warnings) ? data.warnings.length : 0;
            alert(
                isEn
                    ? `Trash was partially cleared (${failed} failures, ${warned} cleanup warnings).`
                    : `回收站已部分清理（${failed} 项失败，${warned} 项清理警告）。`
            );
        }
        return true;
    } catch (error) {
        console.error('[Session] Empty trash failed:', error);
        alert(isEn ? `Failed to empty trash: ${error.message}` : `清空回收站失败：${error.message}`);
        return false;
    }
}

// ==================== 查看历史会话列表 ====================
async function showSessionHistory() {
    try {
        await refreshSessionHistory();
    } catch (error) {
        console.error('[Session] 获取历史会话失败:', error);
        const isEn = sessionHistoryIsEnglish();
        alert(isEn ? `Failed to load sessions: ${error.message}` : `获取历史会话失败：${error.message}`);
    }
}

async function restoreSessionById(sid) {
    const isEn = typeof I18N !== 'undefined' && I18N.currentLang === 'en';
    if (isProcessing) {
        alert(isEn ? 'Wait for the current task to finish before switching sessions.' : '请等待当前任务结束后再切换会话。');
        return;
    }
    if (!SESSION_ID_PATTERN.test(String(sid || ''))) return;
    if (await tryRestoreSession(String(sid))) {
        document.getElementById('sessionHistoryModal')?.remove();
    }
}

// 页面加载时检查API状态
checkApiStatus();

document.addEventListener('languageChanged', () => {
    if (!isConfigured) return;

    renderConfiguredStatus();
    if (latestRuntimeApiStatus && latestRuntimeApiStatus.initialized) {
        renderEnvApiReadyPanel(latestRuntimeApiStatus);
    }
});

// 配置表单提交（与单智能体逻辑一致）
configForm.addEventListener('submit', async (e) => {
    e.preventDefault();

    const provider = document.getElementById('apiProvider').value;
    const apiKey = document.getElementById('apiKey').value.trim();
    const baseUrl = document.getElementById('baseUrl').value.trim();

    // 获取模型名称（自定义模式下从输入框获取）
    let modelName;
    if (provider === 'custom') {
        const customInput = document.getElementById('customModelInput');
        modelName = customInput ? customInput.value.trim() : '';
    } else {
        modelName = document.getElementById('modelName').value.trim();
    }

    if (!apiKey) {
        alert('请输入API Key');
        return;
    }

    if (!baseUrl) {
        alert('请输入Base URL');
        return;
    }

    if (!modelName) {
        alert('请选择或输入模型名称');
        return;
    }

    // 显示加载状态
    const saveBtn = document.getElementById('saveConfigButton');
    const originalText = saveBtn.textContent;
    saveBtn.textContent = '测试连接中...';
    saveBtn.disabled = true;

    try {
        const response = await fetch('/api/config', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                api_key: apiKey,
                base_url: baseUrl,  // 改为 base_url
                model_name: modelName
            })
        });

        const result = await response.json();

        if (result.success) {
            isConfigured = true;
            document.getElementById('apiKey').value = '';
            addMessage('assistant', '✅ ' + result.message);
            const isEnCfg = typeof I18N !== 'undefined' && I18N.currentLang === 'en';
            renderConfiguredStatus();
            saveBtn.textContent = isEnCfg ? '✓ Configured' : '✓ 配置成功';
            setTimeout(() => {
                saveBtn.textContent = originalText;
            }, 2000);
            // 配置成功后尝试恢复上次会话
            await tryRestoreSession();
        } else {
            alert('配置失败：' + result.error);
            saveBtn.textContent = originalText;
        }
    } catch (error) {
        alert('配置失败：' + error.message);
        saveBtn.textContent = originalText;
    } finally {
        saveBtn.disabled = false;
    }
});
