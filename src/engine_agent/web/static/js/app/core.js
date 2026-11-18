const chatContainer = document.getElementById('chatContainer');
const userInput = document.getElementById('userInput');
const sendButton = document.getElementById('sendButton');
const statusIndicator = document.getElementById('statusIndicator');
const statusText = document.getElementById('statusText');
const collaborationLog = document.getElementById('collaborationLog');
const configForm = document.getElementById('configForm');

let isProcessing = false;
// 每个标签页使用一个共享对话会话；右侧工程工作区按部件独立保存。
const SESSION_ID_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$/;
const ARTIFACT_ID_PATTERN = /^a_[0-9a-f]{16}$/;

function artifactDownloadUrl(artifactId) {
    const normalizedId = String(artifactId || '').trim();
    return ARTIFACT_ID_PATTERN.test(normalizedId)
        ? `/api/artifacts/${normalizedId}`
        : '';
}

function artifactUrlFromPayload(payload, idKeys = [], urlKeys = []) {
    const source = payload && typeof payload === 'object' ? payload : {};
    for (const key of idKeys) {
        const url = artifactDownloadUrl(source[key]);
        if (url) return url;
    }

    // 兼容仍使用 *_path 字段名的事件，但值必须已经是统一 Artifact API URL。
    for (const key of urlKeys) {
        const candidate = String(source[key] || '').trim();
        const match = candidate.match(/^\/api\/artifacts\/(a_[0-9a-f]{16})$/);
        if (match) return artifactDownloadUrl(match[1]);
    }
    return '';
}

function visualizationUrlForArtifact(payload) {
    const source = payload && typeof payload === 'object' ? payload : {};
    const artifactId = String(source.artifact_id || '').trim();
    if (!ARTIFACT_ID_PATTERN.test(artifactId)) return '';

    try {
        const parsed = new URL(String(source.visualization_url || ''), window.location.origin);
        if (!['http:', 'https:'].includes(parsed.protocol)) return '';
        if (parsed.searchParams.get('artifact_id') !== artifactId) return '';
        return parsed.href;
    } catch (_error) {
        return '';
    }
}

function createSessionId() {
    const suffix = globalThis.crypto?.randomUUID
        ? globalThis.crypto.randomUUID().replace(/-/g, '')
        : `${Date.now()}_${Math.random().toString(16).slice(2)}`;
    return `session_${suffix}`;
}
function createProgressTurnId() {
    const suffix = globalThis.crypto?.randomUUID
        ? globalThis.crypto.randomUUID().replace(/-/g, '')
        : `${Date.now()}_${Math.random().toString(16).slice(2)}`;
    return `turn_${suffix}`;
}
const COMPONENT_CONFIG = Object.freeze({
    performance: {
        labelZh: '总体', labelEn: 'Overall Engine',
        placeholderZh: '例如：高度 10000 m、马赫数 0.8、燃料 RP3、目标推力 413.11 N、压气机进口实际流量 0.88 kg/s',
        placeholderEn: 'Altitude 10000 m, Mach 0.8, fuel RP3, target thrust 413.11 N, compressor inlet actual flow 0.88 kg/s'
    },
    compressor: {
        labelZh: '压气机', labelEn: 'Compressor',
        placeholderZh: '输入离心压气机流量、总压比、等熵效率目标…',
        placeholderEn: 'Enter compressor mass flow, total pressure ratio and efficiency targets…'
    },
    combustion: {
        labelZh: '燃烧室', labelEn: 'Combustor',
        placeholderZh: '输入燃烧效率、总压损失、温升和空气流量目标…',
        placeholderEn: 'Enter combustor efficiency, pressure loss, temperature rise and air-flow targets…'
    },
    turbine: {
        labelZh: '涡轮', labelEn: 'Turbine',
        placeholderZh: '输入涡轮流量、总压膨胀比和等熵效率目标…',
        placeholderEn: 'Enter turbine mass flow, expansion ratio and efficiency targets…'
    }
});
const storedComponentId = sessionStorage.getItem('engine_agent_active_component');
let activeComponentId = Object.hasOwn(COMPONENT_CONFIG, storedComponentId || '')
    ? storedComponentId
    : 'performance';
// 工作区是用户可自由浏览的视图，不能反向控制或中断正在运行的智能体。
let workspaceSelectionPinned = false;
let currentExecutionComponentId = '';
const liveComponentWorkspaceCache = new Map();

function rememberLiveComponentWorkspace(componentId, update = {}) {
    const normalized = String(componentId || '').trim().toLowerCase();
    if (!Object.hasOwn(COMPONENT_CONFIG, normalized) || !update || typeof update !== 'object') {
        return null;
    }
    const previous = liveComponentWorkspaceCache.get(normalized) || {};
    const merged = {
        ...previous,
        ...update,
        component_id: normalized,
        component_state: update.component_state || previous.component_state || {},
        design_params: update.design_params || previous.design_params || null,
        gallery_items: Array.isArray(previous.gallery_items) ? [...previous.gallery_items] : []
    };
    liveComponentWorkspaceCache.set(normalized, merged);
    return merged;
}

function replaceLiveComponentWorkspaces(workspaces) {
    const changed = [];
    const components = new Set([...liveComponentWorkspaceCache.keys(), ...Object.keys(workspaces)]);
    for (const component of components) {
        if (!Object.hasOwn(COMPONENT_CONFIG, component)) continue;
        const previous = liveComponentWorkspaceCache.get(component) || {};
        const {gallery_items: galleryItems, ...engineeringState} = previous;
        const workspace = workspaces[component] || {};
        const replacement = {
            ...workspace,
            component_id: component,
            component_state: workspace.component_state || {},
            design_params: workspace.design_params || null
        };
        if (JSON.stringify(engineeringState) === JSON.stringify(replacement)) continue;
        liveComponentWorkspaceCache.set(component, {
            ...replacement,
            gallery_items: Array.isArray(galleryItems) ? galleryItems : []
        });
        changed.push(component);
    }
    return changed;
}

function rememberLiveComponentGalleryItem(componentId, item, options = {}) {
    const cached = rememberLiveComponentWorkspace(componentId, {});
    if (!cached || !item || typeof item !== 'object' || !item.path) return false;
    const items = options.replace === true ? [] : [...cached.gallery_items];
    const identity = String(item.artifact_id || item.path);
    const existingIndex = items.findIndex(entry =>
        String(entry.artifact_id || entry.path) === identity
    );
    if (existingIndex >= 0) items[existingIndex] = {...items[existingIndex], ...item};
    else items.push({...item});
    cached.gallery_items = items;
    liveComponentWorkspaceCache.set(cached.component_id, cached);
    return true;
}

function clearLiveComponentGallery(componentId) {
    const cached = rememberLiveComponentWorkspace(componentId, {});
    if (!cached) return false;
    cached.gallery_items = [];
    liveComponentWorkspaceCache.set(cached.component_id, cached);
    return true;
}

function eventTargetsActiveWorkspace(payload = {}) {
    const componentId = String(
        payload.component_id || currentExecutionComponentId || ''
    ).trim().toLowerCase();
    return !componentId || componentId === activeComponentId;
}

function rememberExecutionComponent(componentId) {
    const normalized = String(componentId || '').trim().toLowerCase();
    if (!Object.hasOwn(COMPONENT_CONFIG, normalized)) return false;
    currentExecutionComponentId = normalized;
    return true;
}

function renderLiveComponentWorkspace(componentId = activeComponentId) {
    const normalized = String(componentId || '').trim().toLowerCase();
    if (normalized !== activeComponentId) return false;
    const cached = liveComponentWorkspaceCache.get(normalized);
    if (!cached) return false;
    renderComponentDesignPreview(
        cached.design_params,
        cached.component_state || {},
        {allowCompressorTable: true}
    );
    if (
        Array.isArray(cached.gallery_items)
        && cached.gallery_items.length > 0
        && typeof setGalleryImages === 'function'
    ) {
        setGalleryImages(cached.gallery_items, cached.gallery_items[0].type || 'visualization');
    }
    return true;
}

function componentSessionStorageKey(_componentId = activeComponentId) {
    return 'engine_agent_session_shared';
}

function persistActiveSession() {
    sessionStorage.setItem(componentSessionStorageKey(), sessionId);
    sessionStorage.setItem('blade_session_id', sessionId);
}

const storedSessionId = sessionStorage.getItem(componentSessionStorageKey())
    || sessionStorage.getItem(`engine_agent_session_${activeComponentId}`)
    || sessionStorage.getItem('blade_session_id');
let sessionId = SESSION_ID_PATTERN.test(storedSessionId || '')
    ? storedSessionId
    : createSessionId();
sessionStorage.setItem('engine_agent_active_component', activeComponentId);
persistActiveSession();
console.log('[Session] 当前 sessionId:', sessionId);

const CHARACTERISTIC_DISPLAY_DURATION_MS = 10 * 60 * 60 * 1000;

function workflowTimeOffsetStorageKey(targetSessionId = sessionId) {
    return `engine_agent_workflow_time_offset_${targetSessionId}`;
}

function workflowCharacteristicEventsStorageKey(targetSessionId = sessionId) {
    return `engine_agent_characteristic_time_events_${targetSessionId}`;
}

function workflowTimeOffsetMs() {
    const value = Number(sessionStorage.getItem(workflowTimeOffsetStorageKey()) || 0);
    return Number.isFinite(value) && value >= 0 ? value : 0;
}

function workflowDisplayDate(value = null) {
    const source = value == null ? new Date() : new Date(value);
    if (Number.isNaN(source.getTime())) return source;
    return new Date(source.getTime() + workflowTimeOffsetMs());
}

function workflowDisplayTimeString(value = null) {
    const displayDate = workflowDisplayDate(value);
    return Number.isNaN(displayDate.getTime())
        ? ''
        : displayDate.toLocaleTimeString('zh-CN');
}

function advanceWorkflowDisplayTimeForCharacteristic(payload = {}) {
    const subtype = String(payload.subtype || '').trim().toLowerCase();
    const phase = String(payload.phase || '').trim().toLowerCase();
    if (subtype !== 'characteristic' || !['completed', 'partial'].includes(phase)) {
        return false;
    }
    const identity = String(
        payload.event_id
        || payload.run_id
        || `${payload.task_id || 'characteristic'}:${payload.component_id || ''}:${payload.task_index || ''}`
    );
    const eventsKey = workflowCharacteristicEventsStorageKey();
    let seen = [];
    try {
        const stored = JSON.parse(sessionStorage.getItem(eventsKey) || '[]');
        if (Array.isArray(stored)) seen = stored.map(String);
    } catch (_error) {
        seen = [];
    }
    if (seen.includes(identity)) return false;
    seen.push(identity);
    sessionStorage.setItem(eventsKey, JSON.stringify(seen.slice(-200)));
    sessionStorage.setItem(
        workflowTimeOffsetStorageKey(),
        String(workflowTimeOffsetMs() + CHARACTERISTIC_DISPLAY_DURATION_MS)
    );
    return true;
}

const PLANNING_MODES = Object.freeze(['deep', 'fast']);
function planningModeStorageKey(targetSessionId = sessionId) {
    return `engine_agent_planning_mode_${targetSessionId}`;
}
let planningMode = 'fast';

function syncPlanningModeControls() {
    document.querySelectorAll('[data-planning-mode]').forEach(button => {
        const active = button.dataset.planningMode === planningMode;
        button.classList.toggle('active', active);
        button.setAttribute('aria-pressed', active ? 'true' : 'false');
    });
    const hint = document.getElementById('planningModeHint');
    if (hint) {
        const key = planningMode === 'deep'
            ? 'planning_mode_deep_hint'
            : 'planning_mode_fast_hint';
        hint.setAttribute('data-i18n', key);
        hint.textContent = typeof t === 'function'
            ? t(key)
            : planningMode === 'deep'
                ? '开启模型原生思考，逐步调用工具'
                : '关闭模型原生思考，逐步调用工具';
    }
}

function setPlanningMode(mode, options = {}) {
    const normalized = String(mode || '').trim().toLowerCase();
    if (!PLANNING_MODES.includes(normalized)) return false;
    planningMode = normalized;
    if (options.persist !== false) {
        sessionStorage.setItem(planningModeStorageKey(), planningMode);
    }
    syncPlanningModeControls();
    return true;
}

syncPlanningModeControls();
document.addEventListener('languageChanged', syncPlanningModeControls);

function fullAccessModeStorageKey(targetSessionId = sessionId) {
    return `engine_agent_full_access_mode_${targetSessionId}`;
}

let fullAccessMode = sessionStorage.getItem(fullAccessModeStorageKey()) === 'true';
let fullAccessModeUpdateVersion = 0;
let fullAccessModeSave = null;

function isFullAccessModeSaving() {
    return fullAccessModeSave !== null && fullAccessModeSave.sessionId === sessionId;
}

function syncFullAccessModeControl() {
    sendButton.disabled = isProcessing || isFullAccessModeSaving();
    const button = document.getElementById('fullAccessModeButton');
    if (!button) return;
    button.disabled = isFullAccessModeSaving();
    const titleKey = fullAccessMode
        ? 'full_access_mode_on_title'
        : 'full_access_mode_off_title';
    button.classList.toggle('active', fullAccessMode);
    button.setAttribute('aria-pressed', fullAccessMode ? 'true' : 'false');
    button.setAttribute('data-i18n-title', titleKey);
    button.title = typeof t === 'function' ? t(titleKey) : titleKey;
    const icon = document.getElementById('fullAccessModeIcon');
    if (icon) icon.textContent = fullAccessMode ? '🔓' : '🔒';
}

async function setFullAccessMode(enabled, options = {}) {
    const next = Boolean(enabled);
    if (options.persist === false) {
        // 恢复/新建会话的权威状态使所有旧响应失效。
        fullAccessModeUpdateVersion++;
        fullAccessModeSave = null;
        fullAccessMode = next;
        sessionStorage.setItem(fullAccessModeStorageKey(), String(next));
        syncFullAccessModeControl();
        return true;
    }
    if (isFullAccessModeSaving()) return false;
    if (fullAccessMode === next) return true;

    const ownerSession = sessionId;
    const updateVersion = ++fullAccessModeUpdateVersion;
    const current = () => sessionId === ownerSession && fullAccessModeUpdateVersion === updateVersion;
    fullAccessModeSave = {sessionId: ownerSession, updateVersion};
    syncFullAccessModeControl();
    try {
        const response = await fetch('/api/sessions/save', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                session_id: ownerSession,
                full_access_mode: next
            })
        });
        const data = await response.json().catch(() => ({}));
        if (!response.ok || data.status !== 'success') {
            throw new Error(data.message || `HTTP ${response.status}`);
        }
        if (!current()) return false;
        // 只有确认成功的模式能进入下一条工程请求。
        fullAccessMode = Boolean(data.full_access_mode);
        sessionStorage.setItem(fullAccessModeStorageKey(ownerSession), String(fullAccessMode));
        return true;
    } catch (error) {
        if (!current()) return false;
        const isEn = typeof I18N !== 'undefined' && I18N.currentLang === 'en';
        alert(isEn
            ? `Unable to change full-access mode: ${error.message}`
            : `无法切换完全访问模式：${error.message}`);
        return false;
    } finally {
        if (current()) {
            fullAccessModeSave = null;
            syncFullAccessModeControl();
        }
    }
}

async function toggleFullAccessMode() {
    const isEn = typeof I18N !== 'undefined' && I18N.currentLang === 'en';
    if (isProcessing) {
        alert(isEn
            ? 'Wait for the current task to finish before changing full-access mode.'
            : '请等待当前任务结束后再切换完全访问模式。');
        return;
    }
    await setFullAccessMode(!fullAccessMode);
}

syncFullAccessModeControl();
document.addEventListener('languageChanged', syncFullAccessModeControl);

let progressEventSource = null;  // SSE连接
let activeProgressTurnId = null;
let isConfigured = false;

// ==================== 国际化辅助函数 ====================

function escapeHtml(value) {
    const entities = {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'};
    return String(value == null ? '' : value).replace(/[&<>"']/g, char => entities[char]);
}

function formatEngineeringNumber(value) {
    if (!Number.isFinite(value)) return '—';
    if (Number.isSafeInteger(value)) return String(value);
    const rounded = Number(value.toPrecision(5));
    return Math.abs(rounded) < 1e-4 ? rounded.toExponential() : String(rounded);
}

function normalizeAssistantMarkdown(content, {exactNumbers = false} = {}) {
    // 只处理正文和表格中的独立小数，保留代码、链接目标、路径和原始消息。
    return String(content ?? '').split(/((?:^|\n)(?: {4}|\t)[^\n]*|```[\s\S]*?(?:```|$)|~~~[\s\S]*?(?:~~~|$)|`+[^`\n]*`+|\]\([^\n)]*\)|https?:\/\/[^\s<>，；。]+|[A-Za-z]:[\\/][^\s`<>，；。)）]+|<[^<>\n]+>)/g)
        .map((part, index) => {
            if (index % 2) return part;
            const prose = part
                .replace(/\\n/g, '\n')
                .replace(/^【([^【】\n]{1,50})】[ \t]*/gm, '### $1\n\n')
                .replace(/[；;][ \t]*(?=\d+[)）][ \t]*)/g, '\n')
                .replace(/^(\d+)[)）][ \t]*/gm, '$1. ');
            if (exactNumbers) return prose;
            return prose.replace(
                /(?<![\w./\\+-])(?<!\d:)[+-]?\d*\.\d{6,}(?:e[+-]?\d+)?(?=$|[^\w./\\-]|\.(?:\s|$)|(?:kg|mm|Pa|kPa|MPa|rpm|N|K|m|s)\b)/gi,
                (token, offset) => {
                    // 同一对比较值舍入后可能相等，正文中的边界表达式保留原值。
                    if (/[<>≤≥±]=?\s*$/.test(prose.slice(0, offset))
                        || /^\s*[<>≤≥±]/.test(prose.slice(offset + token.length))) return token;
                    const value = Number(token);
                    if (!Number.isFinite(value)) return token;
                    return (token.startsWith('+') ? '+' : '') + formatEngineeringNumber(value);
                }
            );
        })
        .join('');
}

function hideTechnicalDetails(content) {
    // 仅作用于助手的显示文本；原始消息和工程引用仍留在服务端。
    const lines = String(content ?? '').split('\n');
    const technicalColumn = /^(?:candidate_id|design_id|task_id|design_task_id|run_id|overall_run_id|artifact_id|参数契约)$/i;
    for (let i = 0; i < lines.length - 1; i++) {
        if (!lines[i].trim().startsWith('|') || !/^\s*\|[\s:|\-]+\|\s*$/.test(lines[i + 1])) continue;
        const cells = line => line.trim().replace(/^\||\|$/g, '').split('|');
        const headers = cells(lines[i]);
        const keep = headers.map((cell, index) => technicalColumn.test(cell.replace(/[*`]/g, '').trim()) ? -1 : index).filter(index => index >= 0);
        for (; i < lines.length && lines[i].trim().startsWith('|'); i++) {
            const row = cells(lines[i]);
            lines[i] = keep.length ? '| ' + keep.map(index => row[index]?.trim() || '').join(' | ') + ' |' : '';
        }
        i--;
    }
    const links = [];
    let text = lines.join('\n').replace(/\[([^\]]*)\]\((\/api\/artifacts\/a_[a-f0-9]{16}[^\s)]*)\)|`?\/api\/artifacts\/a_[a-f0-9]{16}`?/g,
        (match, label, url) => {
            const readable = label && !/(?:_id|[artd]_[a-f0-9]{16}|\/api\/)/.test(label) ? label : '查看结果文件';
            links.push(`[${readable}](${url || match.replace(/^`|`$/g, '')})`);
            return `\uE000${links.length - 1}\uE001`;
        });
    text = text.replace(/后台任务\s+task_[\w-]+[：:]/g, '任务结果：')
        .replace(/\b(?:overall_run_id|run_id|design_task_id|task_id|artifact_id|design_id|candidate_id|input_refs|parameter_contract)\s*[:=：]\s*[`*]*[\w.-]+[`*]*/gi, '')
        .replace(/\b(?:task|turn|session|event|r|a|d)_[A-Za-z0-9_-]+\b/g, '记录')
        .replace(/\b[A-Za-z]:[\\/][^\s`<>，；。)）]+|\bvar[\\/]runtime[\\/][^\s`<>，；。)）]+/g, '结果文件')
        .replace(/\[server-path-redacted\]/g, '')
        .replace(/\bscheme_index\b/g, '方案').replace(/\bdesign_version\b/g, '版本')
        .replace(/\btarget_bridge\b/g, '总体派生指标')
        .replace(/[（(][\s,，、;；]*[）)]/g, '');
    return text.replace(/\uE000(\d+)\uE001/g, (_, index) => links[Number(index)]);
}

function renderMarkdownSafe(content, {formatProse = true, technicalDetailsRequested = false, exactNumbers = technicalDetailsRequested} = {}) {
    const source = formatProse
        ? normalizeAssistantMarkdown(content, {exactNumbers})
        : String(content ?? '');
    const text = formatProse && !technicalDetailsRequested ? hideTechnicalDetails(source) : source;
    if (typeof marked === 'undefined' || typeof DOMPurify === 'undefined') {
        return escapeHtml(text).replace(/\n/g, '<br>');
    }

    const parsed = marked.parse(text, { breaks: true, gfm: true });
    return DOMPurify.sanitize(parsed, {
        FORBID_TAGS: ['script', 'style', 'iframe', 'object', 'embed', 'form', 'input', 'button', 'textarea', 'select'],
        FORBID_ATTR: ['style', 'id', 'name'],
        ALLOW_DATA_ATTR: false,
        SANITIZE_NAMED_PROPS: true
    });
}

if (typeof DOMPurify !== 'undefined') {
    DOMPurify.addHook('afterSanitizeAttributes', (node) => {
        if (node.tagName === 'A') {
            node.setAttribute('rel', 'noopener noreferrer');
        }
    });
}

// 每个工作区提供与其正式能力一致的快捷输入。
const hintTexts = Object.freeze({
    performance: {
        design: {
            zh: '设计总体方案：飞行高度 10000 m、马赫数 0.8、燃料 RP3、目标推力 413.11 N、压气机进口实际流量 0.88 kg/s，生成 5 个方案',
            en: 'Generate five overall schemes at 10000 m, Mach 0.8, fuel RP3, target thrust 413.11 N and compressor inlet actual flow 0.88 kg/s'
        },
        evaluate: {
            zh: '按照当前目标生成并评估总体设计点',
            en: 'Generate and evaluate the overall design point for the current target'
        },
        visualize: {
            zh: '在工作区展示航空发动机总体结构图',
            en: 'Show the overall aircraft-engine layout in the workspace'
        }
    },
    compressor: {
        design: {
            zh: '根据当前总体方案派生的压气机设计目标和进出口条件，生成2个离心压气机方案并展示预测性能',
            en: 'Use the current overall scheme\'s compressor targets and interfaces to generate two centrifugal-compressor schemes and show their predicted performance'
        },
        evaluate: {
            zh: '对当前离心压气机设计进行性能评估',
            en: 'Evaluate the current centrifugal-compressor design'
        },
        visualize: {
            zh: '可视化展示完整离心压气机几何结构',
            en: 'Visualize the complete centrifugal-compressor geometry'
        }
    },
    combustion: {
        design: {
            zh: '根据当前总体方案的燃烧室目标和边界，从现有库中选择3个燃烧室方案并展示完整几何',
            en: 'Use the current overall scheme\'s combustor targets and interfaces to select three combustor schemes from the existing library and show their complete geometries'
        },
        evaluate: {
            zh: '对当前燃烧室方案执行固定设计点仿真，使用24核',
            en: 'Run the fixed design-point simulation for the current combustor scheme on 24 cores'
        },
        visualize: {
            zh: '可视化展示当前燃烧室完整几何',
            en: 'Visualize the complete current combustor geometry'
        }
    },
    turbine: {
        design: {
            zh: '根据当前总体方案派生的涡轮设计目标和进出口条件，生成2个涡轮方案并展示预测性能',
            en: 'Use the current overall scheme\'s turbine targets and interfaces to generate two turbine schemes and show their predicted performance'
        },
        evaluate: {
            zh: '对当前涡轮66维设计进行性能评估',
            en: 'Evaluate the current 66-dimensional turbine design'
        },
        visualize: {
            zh: '可视化展示完整两排涡轮全周几何',
            en: 'Visualize the complete full-annulus two-row turbine geometry'
        }
    }
});

const ENGINE_WELCOME_COMPONENTS = Object.freeze([
    {
        id: 'performance',
        step: '01',
        iconClass: 'agent-component-icon--overall',
        titleKey: 'welcome_overall_title',
        descriptionKey: 'welcome_overall_desc',
        recommended: true
    },
    {
        id: 'compressor',
        step: '02',
        iconClass: 'agent-component-icon--compressor',
        titleKey: 'welcome_compressor_title',
        descriptionKey: 'welcome_compressor_desc'
    },
    {
        id: 'combustion',
        step: '03',
        iconClass: 'agent-component-icon--combustion',
        titleKey: 'welcome_combustion_title',
        descriptionKey: 'welcome_combustion_desc'
    },
    {
        id: 'turbine',
        step: '04',
        iconClass: 'agent-component-icon--turbine',
        titleKey: 'welcome_turbine_title',
        descriptionKey: 'welcome_turbine_desc'
    }
]);

// 设置提示文本到输入框
function setHintText(type) {
    const lang = typeof getCurrentLang === 'function' ? getCurrentLang() : 'zh';
    const componentHints = hintTexts[activeComponentId] || hintTexts.compressor;
    const text = componentHints[type] ? componentHints[type][lang] : '';
    document.getElementById('userInput').value = text;
    document.getElementById('userInput').focus();
}

async function setEngineDesignHint(componentId) {
    const next = String(componentId || '').trim().toLowerCase();
    if (!Object.hasOwn(COMPONENT_CONFIG, next) || isProcessing) return;
    if (next !== activeComponentId) await changeActiveComponent(next);
    const lang = typeof getCurrentLang === 'function' ? getCurrentLang() : 'zh';
    const prompt = hintTexts[next]?.design?.[lang] || '';
    userInput.value = prompt;
    userInput.focus();
}

function componentDisplayName(componentId = activeComponentId, language = null) {
    const lang = language || (typeof getCurrentLang === 'function' ? getCurrentLang() : 'zh');
    if (componentId === 'chief') return lang === 'en' ? 'Chief' : '总师';
    const config = COMPONENT_CONFIG[componentId] || COMPONENT_CONFIG.compressor;
    return lang === 'en' ? config.labelEn : config.labelZh;
}

function renderComponentWelcome(options = {}) {
    const chatArea = document.getElementById('chatContainer');
    if (!chatArea) return;
    if (options.preserveWorkspace !== true) {
        activeComponentId = 'performance';
        sessionStorage.setItem('engine_agent_active_component', activeComponentId);
        persistActiveSession();
    }
    const isEn = typeof I18N !== 'undefined' && I18N.currentLang === 'en';
    const translated = (key) => typeof t === 'function' ? t(key) : key;
    const entries = ENGINE_WELCOME_COMPONENTS.map((entry) => {
        const title = translated(entry.titleKey);
        const description = translated(entry.descriptionKey);
        const recommendedClass = entry.recommended ? ' recommended' : '';
        const recommended = entry.recommended
            ? `<span class="engine-design-badge">${escapeHtml(translated('welcome_recommended'))}</span>`
            : '';
        return `
            <button type="button" class="engine-design-entry${recommendedClass}"
                    onclick="setEngineDesignHint('${entry.id}')"
                    aria-label="${escapeHtml(`${title}${isEn ? ': ' : '：'}${description}`)}">
                <span class="engine-design-step">${entry.step}</span>
                <span class="engine-design-icon agent-component-icon ${entry.iconClass}" aria-hidden="true"></span>
                <span class="engine-design-copy">
                    <strong>${escapeHtml(title)}${recommended}</strong>
                    <small>${escapeHtml(description)}</small>
                </span>
            </button>`;
    }).join('');
    const readyHint = !isConfigured
        ? (isEn ? 'Configure the LLM connection to start.' : '请先配置 LLM 连接。')
        : isEn
        ? 'The LLM is ready. Your message is routed to the appropriate component agent automatically.'
        : 'LLM 已就绪，系统会根据对话意图自动切换到对应部件智能体。';
    chatArea.innerHTML = `
        <div class="message assistant welcome-message">
            <div class="message-content">
                <div class="welcome-card welcome-card-engine">
                    <span class="engine-welcome-kicker">${escapeHtml(translated('welcome_kicker'))}</span>
                    <h2>${escapeHtml(translated('welcome'))}</h2>
                    <p>${escapeHtml(translated('welcome_desc'))}</p>
                    <div class="engine-design-path" aria-label="${escapeHtml(translated('welcome_flow_label'))}">${entries}</div>
                    <p class="engine-flow-note"><strong>${escapeHtml(translated('welcome_flow_label'))}</strong> ${escapeHtml(translated('welcome_flow_desc'))}</p>
                    <p style="margin-top:16px;font-size:12px;" id="configHint"><strong style="color:${isConfigured ? '#28a745' : '#856404'};">${isConfigured ? '✅ ' : ''}${readyHint}</strong></p>
                </div>
            </div>
        </div>`;
}

const DESIGN_PARAM_LABELS = Object.freeze({
    altitude_m: '高度 (m)', mach: '马赫数', fuel_type: '燃料牌号', fuel_lower_heating_value_kj_kg: '燃料低热值 (kJ/kg)',
    target_thrust_n: '目标推力 (N)', geometry_id: '几何方案', main_hole_rows: '主燃孔排数',
    compressor_inlet_actual_mass_flow_kg_s: '压气机进口实际流量 (kg/s)',
    burner_exit_total_temperature_k: '燃烧室出口总温 (K)',
    dilution_hole_rows: '掺混孔排数', cooling_hole_diameter_mm: '冷却孔直径 (mm)',
    mass_flow_kg_s: '目标流量 (kg/s)', mass_flow: '目标流量 (kg/s)',
    expansion_ratio: '目标总压膨胀比', isentropic_efficiency: '目标等熵效率',
    efficiency: '目标等熵效率', MassOut: '目标流量 (kg/s)', PressRatio: '目标总压比',
    IsEff2: '目标等熵效率', efficiency_target: '目标燃烧效率',
    pressure_loss_target_pct: '目标总压损失 (%)', temperature_rise_target_k: '目标温升 (K)',
    air_mass_flow_kg_s: '全环目标空气流量 (kg/s)',
    total_temperature_k: '总温 (K)', total_pressure_pa: '总压 (Pa)',
    static_temperature_k: '静温 (K)', static_pressure_pa: '静压 (Pa)',
    corrected_mass_flow_kg_s: '修正流量 (kg/s)', rotation_speed_rpm: '转速 (rpm)',
    inlet_total_temperature_k: '进口总温 (K)', inlet_total_pressure_pa: '进口总压 (Pa)',
    outlet_static_pressure_pa: '出口静压 (Pa)', fuel_mass_flow_kg_s: '燃料质量流量 (kg/s)',
    operating_pressure_pa: '操作压力 (Pa)', fuel_temperature_k: '燃料入口温度 (K)',
    air_temperature_k: '空气入口温度 (K)', fuel_lower_heating_value_j_kg: '燃料低热值 (J/kg)',
    iterations: '最大迭代轮数', cores: '并行核数',
    Intake_mfr_cor_in: '进气道修正流量', Intake_tprc: '进气道总压恢复系数',
    Compressor_pr: '压气机总压比', Compressor_eff: '压气机效率',
    Compressor_bleed_ratio: '压气机引气比例', Burner_tt_ex: '燃烧室出口总温 (K)',
    Burner_eff: '燃烧效率', Burner_tprc: '燃烧室总压恢复系数',
    Turbine_eff: '涡轮效率', Nozzle_tprc: '喷管总压恢复系数',
    Shaft_eff: '轴系效率', Shaft_offtake_ratio: '轴功率提取比例'
});

function formatDesignParamValue(value) {
    if (typeof value === 'number') return formatEngineeringNumber(value);
    if (Array.isArray(value)) return value.map(formatDesignParamValue).join(', ');
    if (value && typeof value === 'object') {
        return Object.entries(value).map(([key, item]) => `${key}=${formatDesignParamValue(item)}`).join(', ');
    }
    return value == null ? '—' : String(value);
}

function formatComponentTargetValue(key, value) {
    const efficiencyKeys = new Set([
        'isentropic_efficiency', 'efficiency', 'IsEff2', 'efficiency_target'
    ]);
    if (!efficiencyKeys.has(key)) return formatDesignParamValue(value);
    const number = Number(value ?? NaN);
    if (value === '' || !Number.isFinite(number)) return '—';
    return `${formatEngineeringNumber(Math.abs(number) <= 1 ? number * 100 : number)}%`;
}

function appendComponentTargetNote(content, target) {
    if (!target || typeof target !== 'object') return;
    const targetNote = document.createElement('div');
    targetNote.className = 'component-design-target';
    targetNote.textContent = `目标：${Object.entries(target).map(([key, value]) => {
        const displayed = formatComponentTargetValue(key, value);
        return `${DESIGN_PARAM_LABELS[key] || key}=${displayed}`;
    }).join('；')}`;
    content.prepend(targetNote);
}

const COMPONENT_SIMULATION_BOUNDARY_FIELDS = Object.freeze({
    compressor: Object.freeze([
        ['inlet_total_temperature_k', '进口总温', 'Inlet total temperature', 'K'],
        ['inlet_total_pressure_pa', '进口总压', 'Inlet total pressure', 'Pa'],
        ['outlet_static_pressure_pa', '出口静压', 'Outlet static pressure', 'Pa'],
        ['rotation_speed_rpm', '转速', 'Rotation speed', 'rpm']
    ]),
    turbine: Object.freeze([
        ['inlet_total_temperature_k', '进口总温', 'Inlet total temperature', 'K'],
        ['inlet_total_pressure_pa', '进口总压', 'Inlet total pressure', 'Pa'],
        ['outlet_static_pressure_pa', '出口静压', 'Outlet static pressure', 'Pa'],
        ['rotation_speed_rpm', '转速', 'Rotation speed', 'rpm']
    ]),
    combustion: Object.freeze([
        ['air_mass_flow_kg_s', '1/5扇区空气质量流量', 'One-fifth-sector air mass flow', 'kg/s'],
        ['fuel_mass_flow_kg_s', '1/5扇区燃料质量流量', 'One-fifth-sector fuel mass flow', 'kg/s'],
        ['operating_pressure_pa', '操作压力', 'Operating pressure', 'Pa'],
        ['fuel_temperature_k', '燃料入口温度', 'Fuel inlet temperature', 'K'],
        ['air_temperature_k', '空气入口温度', 'Air inlet temperature', 'K'],
        ['fuel_lower_heating_value_j_kg', '燃料低热值', 'Fuel lower heating value', 'J/kg']
    ])
});

const COMPONENT_SIMULATION_CONTROL_FIELDS = Object.freeze({
    combustion: Object.freeze([
        ['cores', '并行核数', 'Parallel cores', '']
    ])
});

function projectLegacySimulationRequirements(component, interfaceData, fixedCfd) {
    const boundary = {};
    const controls = {};
    let source = null;
    if ((component === 'compressor' || component === 'turbine')
        && interfaceData && typeof interfaceData === 'object') {
        const inlet = interfaceData.inlet && typeof interfaceData.inlet === 'object'
            ? interfaceData.inlet : {};
        const outlet = interfaceData.outlet && typeof interfaceData.outlet === 'object'
            ? interfaceData.outlet : {};
        Object.assign(boundary, {
            inlet_total_temperature_k: inlet.total_temperature_k,
            inlet_total_pressure_pa: inlet.total_pressure_pa,
            outlet_static_pressure_pa: outlet.static_pressure_pa,
            rotation_speed_rpm: interfaceData.rotation_speed_rpm
        });
        source = 'overall_thermodynamic_design_point';
    } else if (component === 'combustion' && fixedCfd && typeof fixedCfd === 'object') {
        for (const [key] of COMPONENT_SIMULATION_BOUNDARY_FIELDS.combustion) {
            if (fixedCfd[key] != null) boundary[key] = fixedCfd[key];
        }
        for (const [key] of COMPONENT_SIMULATION_CONTROL_FIELDS.combustion) {
            if (fixedCfd[key] != null) controls[key] = fixedCfd[key];
        }
        source = 'fixed_component_design_point_with_overall_fuel_lhv';
    }
    return { boundary, controls, source };
}

function bridgeSimulationRequirements(bridge, component) {
    const interfaces = bridge?.component_interfaces || {};
    const legacy = projectLegacySimulationRequirements(
        component,
        interfaces[component],
        bridge?.combustion_fixed_cfd
    );
    const explicitBoundary = bridge?.component_simulation_boundaries?.[component];
    const explicitControls = bridge?.component_simulation_controls?.[component];
    const explicitSource = bridge?.component_simulation_boundary_sources?.[component];
    return {
        boundary: explicitBoundary && typeof explicitBoundary === 'object'
            ? explicitBoundary : legacy.boundary,
        controls: explicitControls && typeof explicitControls === 'object'
            ? explicitControls : legacy.controls,
        source: explicitSource || legacy.source
    };
}

function componentStateSimulationRequirements(componentState, component) {
    const legacy = projectLegacySimulationRequirements(
        component,
        componentState?.overall_interface_conditions,
        componentState?.overall_fixed_cfd
    );
    const explicitBoundary = componentState?.overall_simulation_boundaries;
    const explicitControls = componentState?.overall_simulation_controls;
    return {
        boundary: explicitBoundary && typeof explicitBoundary === 'object'
            ? explicitBoundary : legacy.boundary,
        controls: explicitControls && typeof explicitControls === 'object'
            ? explicitControls : legacy.controls,
        source: componentState?.overall_simulation_boundary_source || legacy.source
    };
}

function appendSimulationRequirementLines(card, component, requirements, isEn) {
    const boundaryTitle = document.createElement('strong');
    boundaryTitle.textContent = isEn ? 'Simulation boundary conditions' : '仿真边界条件';
    card.appendChild(boundaryTitle);
    const unavailable = isEn ? 'not available from the overall scheme' : '当前总体方案未提供';
    for (const [key, labelZh, labelEn, unit] of COMPONENT_SIMULATION_BOUNDARY_FIELDS[component] || []) {
        const rawValue = requirements.boundary?.[key];
        const line = document.createElement('div');
        const rendered = rawValue == null
            ? unavailable
            : `${formatDesignParamValue(rawValue)}${unit ? ` ${unit}` : ''}`;
        line.textContent = `${isEn ? labelEn : labelZh}：${rendered}`;
        card.appendChild(line);
    }
    const controlFields = COMPONENT_SIMULATION_CONTROL_FIELDS[component] || [];
    if (controlFields.length > 0) {
        const controlTitle = document.createElement('strong');
        controlTitle.textContent = isEn ? 'Solver controls' : '求解运行设置';
        card.appendChild(controlTitle);
        for (const [key, labelZh, labelEn, unit] of controlFields) {
            const rawValue = requirements.controls?.[key];
            const line = document.createElement('div');
            const rendered = rawValue == null
                ? unavailable
                : `${formatDesignParamValue(rawValue)}${unit ? ` ${unit}` : ''}`;
            line.textContent = `${isEn ? labelEn : labelZh}：${rendered}`;
            card.appendChild(line);
        }
    }
    const source = document.createElement('div');
    source.className = 'component-design-target';
    if (requirements.source === 'fixed_component_design_point_with_overall_fuel_lhv') {
        source.textContent = isEn
            ? 'Source: overall full-annulus air flow divided among five equal CFD sectors; fuel LHV comes from the overall scheme.'
            : '来源：总体全环空气流量除以 5 后作为燃烧室扇区 CFD 输入，其中燃料低热值继承总体方案。';
    } else if (requirements.source === 'overall_thermodynamic_design_point') {
        source.textContent = isEn
            ? 'Source: current overall thermodynamic design point.'
            : '来源：当前总体热力设计点。';
    } else {
        source.textContent = isEn
            ? 'Source information is unavailable in this saved scheme.'
            : '该历史方案未保存边界来源信息。';
    }
    card.appendChild(source);
}

function appendOverallDesignDetails(content, componentState, candidates, isEn) {
    const selected = Number(componentState.selected_scheme_index || 1);
    const active = candidates.find(candidate => Number(candidate?.rank) === selected)
        || candidates.find(candidate => Number(candidate?.rank) === 1);
    const params = active?.design_params;
    if (params && typeof params === 'object') {
        const heading = document.createElement('h4');
        heading.className = 'component-detail-heading';
        heading.textContent = isEn
            ? `Current scheme ${selected}: 12 cycle design parameters`
            : `当前方案${selected}：12 项循环设计参数`;
        content.appendChild(heading);
        const table = document.createElement('table');
        table.className = 'component-design-table overall-design-param-table';
        const body = document.createElement('tbody');
        for (const [key, value] of Object.entries(params)) {
            const row = document.createElement('tr');
            const label = document.createElement('th');
            const rendered = document.createElement('td');
            label.textContent = DESIGN_PARAM_LABELS[key] || key;
            rendered.textContent = formatDesignParamValue(value);
            row.append(label, rendered);
            body.appendChild(row);
        }
        table.appendChild(body);
        content.appendChild(table);
    }

    const bridge = componentState.target_bridge;
    if (!bridge || typeof bridge !== 'object') return;
    const heading = document.createElement('h4');
    heading.className = 'component-detail-heading';
    heading.textContent = isEn
        ? 'Derived component targets and simulation input conditions'
        : '总体派生的部件目标与仿真输入条件';
    content.appendChild(heading);
    const summary = document.createElement('div');
    summary.className = 'overall-component-requirements';
    const labels = {
        compressor: isEn ? 'Compressor' : '压气机',
        turbine: isEn ? 'Turbine' : '涡轮',
        combustion: isEn ? 'Combustor' : '燃烧室'
    };
    for (const component of ['compressor', 'turbine', 'combustion']) {
        const target = bridge[component];
        if (!target || typeof target !== 'object') continue;
        const card = document.createElement('section');
        card.className = 'overall-requirement-card';
        const title = document.createElement('strong');
        title.textContent = labels[component];
        const targetLine = document.createElement('div');
        targetLine.textContent = `${isEn ? 'Design target' : '设计需求'}：${Object.entries(target)
            .map(([key, value]) => `${DESIGN_PARAM_LABELS[key] || key}=${formatComponentTargetValue(key, value)}`)
            .join(isEn ? '; ' : '；')}`;
        card.append(title, targetLine);
        appendSimulationRequirementLines(
            card,
            component,
            bridgeSimulationRequirements(bridge, component),
            isEn
        );
        summary.appendChild(card);
    }
    content.appendChild(summary);
}

function renderOverallCandidatePreview(componentState = {}) {
    const candidates = Array.isArray(componentState.candidates)
        ? [...componentState.candidates]
        : [];
    if (candidates.length === 0) return false;

    const content = document.getElementById('solutionPreviewContent');
    const count = document.getElementById('previewCount');
    if (!content) return false;
    const isEn = typeof I18N !== 'undefined' && I18N.currentLang === 'en';
    candidates.sort((left, right) => {
        const leftRank = Number.isInteger(left?.rank) ? left.rank : Number.MAX_SAFE_INTEGER;
        const rightRank = Number.isInteger(right?.rank) ? right.rank : Number.MAX_SAFE_INTEGER;
        if (leftRank !== rightRank) return leftRank - rightRank;
        return Number(left?.candidate_id || 0) - Number(right?.candidate_id || 0);
    });

    content.replaceChildren();
    const wrapper = document.createElement('div');
    wrapper.className = 'solution-table-wrapper overall-solution-table-wrapper';
    const table = document.createElement('table');
    table.className = 'component-design-table overall-candidate-table';
    const head = document.createElement('thead');
    const headerRow = document.createElement('tr');
    const headers = isEn
        ? ['Scheme', 'Status', 'Calculated thrust (N)', 'Thrust error', 'Actual compressor inlet flow (kg/s)', 'Flow error', 'SFC (kg/(h·N))', 'Specific thrust (N·s/kg)', 'Turbine expansion ratio']
        : ['方案', '状态', '设计点计算推力 (N)', '推力偏差', '压气机进口实际流量 (kg/s)', '流量偏差', 'SFC (kg/(h·N))', '单位流量推力 (N·s/kg)', '涡轮膨胀比'];
    for (const label of headers) {
        const cell = document.createElement('th');
        cell.textContent = label;
        headerRow.appendChild(cell);
    }
    head.appendChild(headerRow);
    table.appendChild(head);

    const body = document.createElement('tbody');
    let validCount = 0;
    for (const candidate of candidates) {
        const row = document.createElement('tr');
        const rank = Number.isInteger(candidate?.rank) ? candidate.rank : null;
        if (rank !== null) validCount += 1;
        const performance = candidate?.performance && typeof candidate.performance === 'object'
            ? candidate.performance
            : {};
        const relativeError = Number(candidate?.thrust_error_relative ?? NaN);
        const flowError = Number(candidate?.compressor_mass_flow_error_relative ?? NaN);
        const values = [
            rank === null
                ? (isEn ? 'Invalid candidate' : '未形成有效方案')
                : `${isEn ? 'Scheme' : '方案'}${rank}${rank === 1 ? (isEn ? ' (best)' : '（综合最优）') : ''}${rank === Number(componentState.selected_scheme_index || 1) ? (isEn ? ' (current)' : '（当前）') : ''}`,
            rank === null
                ? String(candidate?.design_status || (isEn ? 'invalid' : '无效'))
                : (isEn ? 'Valid' : '有效'),
            formatDesignParamValue(performance.Actual_Thrust),
            Number.isFinite(relativeError) ? `${formatEngineeringNumber(relativeError * 100)}%` : '—',
            formatDesignParamValue(candidate?.compressor_inlet_actual_mass_flow_kg_s),
            Number.isFinite(flowError) ? `${formatEngineeringNumber(flowError * 100)}%` : '—',
            formatDesignParamValue(performance.SFC),
            formatDesignParamValue(performance.Thrust_Specific),
            formatDesignParamValue(performance.ExpanRatio_Turb)
        ];
        for (const value of values) {
            const cell = document.createElement('td');
            cell.textContent = value == null ? '—' : String(value);
            row.appendChild(cell);
        }
        body.appendChild(row);
    }
    table.appendChild(body);
    wrapper.appendChild(table);
    content.appendChild(wrapper);
    appendComponentTargetNote(content, componentState.target);
    appendOverallDesignDetails(content, componentState, candidates, isEn);
    appendWholeEngineGeometryReadiness(content, componentState.geometry_readiness, isEn);
    if (count) {
        count.textContent = isEn
            ? `${candidates.length} candidates / ${validCount} valid schemes`
            : `${candidates.length} 个候选 / ${validCount} 个有效方案`;
    }
    return true;
}

function appendWholeEngineGeometryReadiness(container, readiness, isEn) {
    if (!readiness || typeof readiness !== 'object') return;
    const section = document.createElement('section');
    section.className = 'overall-requirement-card whole-engine-geometry-readiness';
    const title = document.createElement('strong');
    title.textContent = isEn ? 'Whole-engine geometry readiness' : '整机几何装配准备状态';
    section.appendChild(title);
    const labels = {
        compressor: isEn ? 'Compressor' : '压气机',
        combustion: isEn ? 'Combustor' : '燃烧室',
        turbine: isEn ? 'Turbine' : '涡轮'
    };
    const components = readiness.components && typeof readiness.components === 'object'
        ? readiness.components
        : {};
    for (const componentId of ['compressor', 'combustion', 'turbine']) {
        const status = components[componentId];
        if (!status || typeof status !== 'object') continue;
        const line = document.createElement('div');
        const stateText = status.ready
            ? (isEn ? 'ready' : '已就绪')
            : String(status.reason || (isEn ? 'not ready' : '未就绪'));
        line.textContent = `${status.ready ? '✓' : '○'} ${labels[componentId]}：${stateText}`;
        section.appendChild(line);
    }
    if (readiness.message) {
        const summary = document.createElement('div');
        summary.textContent = String(readiness.message);
        section.appendChild(summary);
    }
    container.appendChild(section);
}

function renderTurbineCandidatePreview(componentState = {}) {
    const candidates = Array.isArray(componentState.candidates)
        ? [...componentState.candidates]
        : [];
    if (candidates.length === 0) return false;
    const content = document.getElementById('solutionPreviewContent');
    const count = document.getElementById('previewCount');
    if (!content) return false;
    const isEn = typeof I18N !== 'undefined' && I18N.currentLang === 'en';
    const selected = Number(componentState.selected_scheme_index || 1);
    candidates.sort((left, right) => Number(left?.rank || 0) - Number(right?.rank || 0));
    content.replaceChildren();
    const wrapper = document.createElement('div');
    wrapper.className = 'solution-table-wrapper';
    const table = document.createElement('table');
    table.className = 'component-design-table turbine-candidate-table';
    const head = document.createElement('thead');
    const header = document.createElement('tr');
    for (const label of (isEn
        ? ['Scheme', 'State', 'Predicted flow (kg/s)', 'Predicted expansion ratio', 'Predicted efficiency']
        : ['方案', '状态', '预测流量 (kg/s)', '预测总压膨胀比', '预测等熵效率'])) {
        const cell = document.createElement('th');
        cell.textContent = label;
        header.appendChild(cell);
    }
    head.appendChild(header);
    table.appendChild(head);
    const body = document.createElement('tbody');
    for (const candidate of candidates) {
        const scheme = Number(candidate?.scheme_index || candidate?.rank || 0);
        const performance = candidate?.performance || candidate?.predicted_performance || {};
        const efficiency = performance.efficiency ?? performance.isEff;
        const row = document.createElement('tr');
        if (scheme === selected) row.classList.add('new-scheme-row');
        row.title = isEn
            ? `Use “select scheme ${scheme}” in the conversation to make it active.`
            : `可在对话中输入“选择方案${scheme}”将其设为当前方案。`;
        const values = [
            `${isEn ? 'Scheme' : '方案'}${scheme}`,
            scheme === selected ? (isEn ? 'Current' : '当前方案') : (candidate?.feasible ? (isEn ? 'Feasible' : '可行') : (isEn ? 'Candidate' : '候选')),
            formatDesignParamValue(performance.mass_flow ?? performance.massflow),
            formatDesignParamValue(performance.expansion_ratio ?? performance.ExpRatio),
            formatComponentTargetValue('efficiency', efficiency)
        ];
        for (const value of values) {
            const cell = document.createElement('td');
            cell.textContent = String(value);
            row.appendChild(cell);
        }
        body.appendChild(row);
    }
    table.appendChild(body);
    wrapper.appendChild(table);
    content.appendChild(wrapper);
    appendComponentTargetNote(content, componentState.target);
    if (count) count.textContent = isEn
        ? `${candidates.length} candidates / scheme ${selected} selected`
        : `${candidates.length} 个候选 / 当前方案${selected}`;
    return true;
}

function formatCombustionHoleRows(rows, isEn) {
    if (!Array.isArray(rows) || rows.length === 0) return '—';
    return rows.map((row, index) => {
        const diameter = formatDesignParamValue(row?.diameter_mm);
        const holeCount = formatDesignParamValue(row?.count);
        const center = Array.isArray(row?.reference_center_xyz_mm)
            ? row.reference_center_xyz_mm.map(formatDesignParamValue).join(', ')
            : '—';
        return isEn
            ? `row ${index + 1}: Φ${diameter} mm × ${holeCount}; center (${center}) mm`
            : `第${index + 1}排：Φ${diameter} mm × ${holeCount}；孔心 (${center}) mm`;
    }).join(isEn ? ' | ' : '；');
}

function renderCombustionCandidatePreview(componentState = {}) {
    const candidates = Array.isArray(componentState.candidates)
        ? [...componentState.candidates]
        : [];
    if (candidates.length === 0) return false;
    const content = document.getElementById('solutionPreviewContent');
    const count = document.getElementById('previewCount');
    if (!content) return false;
    const isEn = typeof I18N !== 'undefined' && I18N.currentLang === 'en';
    const selected = Number(componentState.selected_scheme_index || 1);
    candidates.sort((left, right) => {
        const leftScheme = Number(left?.scheme_index || left?.rank || 0);
        const rightScheme = Number(right?.scheme_index || right?.rank || 0);
        return leftScheme - rightScheme;
    });
    content.replaceChildren();
    const wrapper = document.createElement('div');
    wrapper.className = 'solution-table-wrapper';
    const table = document.createElement('table');
    table.className = 'component-design-table combustion-candidate-table';
    const head = document.createElement('thead');
    const header = document.createElement('tr');
    for (const label of (isEn
        ? ['Scheme', 'Main-hole rows', 'Dilution-hole rows', 'Cooling-hole diameter (mm)']
        : ['方案', '主燃孔参数', '掺混孔参数', '冷却孔直径 (mm)'])) {
        const cell = document.createElement('th');
        cell.textContent = label;
        header.appendChild(cell);
    }
    head.appendChild(header);
    table.appendChild(head);
    const body = document.createElement('tbody');
    for (const candidate of candidates) {
        const scheme = Number(candidate?.scheme_index || candidate?.rank || 0);
        const params = candidate?.design_params && typeof candidate.design_params === 'object'
            ? candidate.design_params
            : {};
        const row = document.createElement('tr');
        if (scheme === selected) row.classList.add('current-scheme');
        const values = [
            `${isEn ? 'Scheme' : '方案'}${scheme}${scheme === selected ? (isEn ? ' (current)' : '（当前）') : ''}`,
            formatCombustionHoleRows(params.main_hole_rows, isEn),
            formatCombustionHoleRows(params.dilution_hole_rows, isEn),
            formatDesignParamValue(params.cooling_hole_diameter_mm)
        ];
        for (const value of values) {
            const cell = document.createElement('td');
            cell.textContent = String(value);
            row.appendChild(cell);
        }
        body.appendChild(row);
    }
    table.appendChild(body);
    wrapper.appendChild(table);
    content.appendChild(wrapper);
    appendComponentTargetNote(content, componentState.target);
    renderInheritedRequirementPreview(componentState, { append: true });
    if (count) count.textContent = isEn
        ? `${candidates.length} candidates / scheme ${selected} selected`
        : `${candidates.length} 个候选 / 当前方案${selected}`;
    return true;
}

function renderInheritedRequirementPreview(componentState = {}, options = {}) {
    const target = componentState.overall_design_requirements;
    const interfaceData = componentState.overall_interface_conditions;
    const explicitBoundary = componentState.overall_simulation_boundaries;
    const fixedCfd = componentState.overall_fixed_cfd;
    if ((!target || typeof target !== 'object')
        && (!interfaceData || typeof interfaceData !== 'object')
        && (!explicitBoundary || typeof explicitBoundary !== 'object')
        && (!fixedCfd || typeof fixedCfd !== 'object')) {
        return false;
    }
    const content = document.getElementById('solutionPreviewContent');
    const count = document.getElementById('previewCount');
    if (!content) return false;
    const isEn = typeof I18N !== 'undefined' && I18N.currentLang === 'en';
    const append = options.append === true;
    if (append) {
        content.querySelectorAll('.inherited-requirement-preview').forEach(node => node.remove());
    } else {
        content.replaceChildren();
    }
    const wrapper = document.createElement('section');
    wrapper.className = 'inherited-requirement-preview';
    const heading = document.createElement('h4');
    heading.className = 'component-detail-heading';
    heading.textContent = isEn
        ? 'Targets and simulation conditions inherited from the current overall scheme'
        : '从当前总体方案继承的设计目标与仿真条件';
    wrapper.appendChild(heading);
    appendComponentTargetNote(wrapper, target);
    if (COMPONENT_SIMULATION_BOUNDARY_FIELDS[activeComponentId]) {
        const card = document.createElement('section');
        card.className = 'overall-requirement-card';
        appendSimulationRequirementLines(
            card,
            activeComponentId,
            componentStateSimulationRequirements(componentState, activeComponentId),
            isEn
        );
        wrapper.appendChild(card);
    }
    const note = document.createElement('div');
    note.className = 'component-design-target';
    if (componentState.upstream_requirements_changed) {
        note.textContent = isEn
            ? 'The overall scheme changed; existing component design or simulation results have not yet been updated for these requirements.'
            : '总体方案已改变；现有部件设计或仿真结果尚未按这组新需求更新。';
    } else {
        note.textContent = isEn
            ? 'These are planned solver inputs, not component CFD validation results; no solver was started.'
            : '以上是计划采用的求解输入，不是部件 CFD 校核结果；当前未启动求解器。';
    }
    wrapper.appendChild(note);
    content.appendChild(wrapper);
    if (count && !append) count.textContent = isEn ? 'Overall requirements loaded' : '已载入总体派生需求';
    return true;
}

function renderComponentDesignPreview(designParams, componentState = {}, options = {}) {
    if (activeComponentId === 'performance' && renderOverallCandidatePreview(componentState)) return;
    if (activeComponentId === 'turbine' && renderTurbineCandidatePreview(componentState)) {
        renderInheritedRequirementPreview(componentState, { append: true });
        return;
    }
    if (activeComponentId === 'combustion' && renderCombustionCandidatePreview(componentState)) return;
    if ((!designParams || typeof designParams !== 'object') && renderInheritedRequirementPreview(componentState)) return;
    if (
        (activeComponentId === 'compressor' && options.allowCompressorTable !== true)
        || !designParams
        || typeof designParams !== 'object'
    ) return;
    const content = document.getElementById('solutionPreviewContent');
    const count = document.getElementById('previewCount');
    if (!content) return;
    content.replaceChildren();

    const table = document.createElement('table');
    table.className = 'component-design-table';
    const body = document.createElement('tbody');
    for (const [key, value] of Object.entries(designParams)) {
        const row = document.createElement('tr');
        const nameCell = document.createElement('th');
        const valueCell = document.createElement('td');
        nameCell.textContent = DESIGN_PARAM_LABELS[key] || key;
        valueCell.textContent = formatDesignParamValue(value);
        row.append(nameCell, valueCell);
        body.append(row);
    }
    table.append(body);
    content.append(table);

    if (!renderInheritedRequirementPreview(componentState, { append: true })) {
        appendComponentTargetNote(content, componentState?.target);
    }
    if (count) count.textContent = `1 个当前方案 / ${Object.keys(designParams).length} 个参数`;
}

function updateComponentWorkspace(options = {}) {
    const config = COMPONENT_CONFIG[activeComponentId] || COMPONENT_CONFIG.compressor;
    const isEn = typeof I18N !== 'undefined' && I18N.currentLang === 'en';
    const name = isEn ? config.labelEn : config.labelZh;
    const selector = document.getElementById('componentSelector');
    if (selector) {
        selector.value = activeComponentId;
        for (const option of selector.options) {
            const optionConfig = COMPONENT_CONFIG[option.value];
            if (optionConfig) option.textContent = isEn ? optionConfig.labelEn : optionConfig.labelZh;
        }
        const selectorLabel = selector.closest('label')?.querySelector('span');
        if (selectorLabel) selectorLabel.textContent = isEn ? 'Component' : '部件';
    }
    const title = document.getElementById('workspaceTitle');
    if (title) title.textContent = isEn ? `${name} Workspace` : `${name}工作区`;
    if (userInput) {
        userInput.removeAttribute('data-i18n-placeholder');
        userInput.placeholder = isEn ? config.placeholderEn : config.placeholderZh;
    }
    const previewTitle = document.querySelector('#solutionPreviewSection .preview-title');
    if (previewTitle) previewTitle.textContent = isEn ? `🔍 ${name} Scheme` : `🔍 ${name}方案预览`;
    const assemblyTitle = document.getElementById('assemblyControlsTitle');
    if (assemblyTitle) assemblyTitle.textContent = activeComponentId === 'turbine' ? '涡轮部件' : '离心压气机部件';

}

async function changeActiveComponent(requestedComponentId) {
    const next = String(requestedComponentId || '').trim().toLowerCase();
    const selector = document.getElementById('componentSelector');
    if (!Object.hasOwn(COMPONENT_CONFIG, next)) {
        if (selector) selector.value = activeComponentId;
        return;
    }
    if (next === activeComponentId) return;

    const preserveLiveProgress = isProcessing
        || (typeof hasActiveBackgroundTasks === 'function' && hasActiveBackgroundTasks());
    if (preserveLiveProgress) workspaceSelectionPinned = true;
    activeComponentId = next;
    sessionStorage.setItem('engine_agent_active_component', activeComponentId);
    persistActiveSession();
    if (typeof resetWorkspaceBoundView === 'function') {
        resetWorkspaceBoundView({preserveLiveProgress: true});
    }
    updateComponentWorkspace();
    renderLiveComponentWorkspace(activeComponentId);
    const restored = typeof tryRestoreSession === 'function'
        ? await tryRestoreSession(sessionId, {
            componentId: activeComponentId,
            restoreConversation: false,
            preserveLiveProgress: true,
            workspaceAlreadyReset: true,
            skipExistenceCheck: true
        })
        : false;
    if (next !== activeComponentId) return;
    if (!restored && !renderLiveComponentWorkspace(activeComponentId)) {
        updateComponentWorkspace({showDefault: true});
    } else {
        // 运行中的 SSE 结果比持久化快照更新，恢复后再覆盖一次实时数据。
        renderLiveComponentWorkspace(activeComponentId);
    }
}

function syncRoutedComponent(requestedComponentId) {
    const next = String(requestedComponentId || '').trim().toLowerCase();
    if (!Object.hasOwn(COMPONENT_CONFIG, next) || next === activeComponentId) return false;
    const preserveLiveProgress = isProcessing
        || (typeof hasActiveBackgroundTasks === 'function' && hasActiveBackgroundTasks());
    if (preserveLiveProgress && workspaceSelectionPinned) return false;
    activeComponentId = next;
    sessionStorage.setItem('engine_agent_active_component', activeComponentId);
    persistActiveSession();
    if (typeof resetWorkspaceBoundView === 'function') {
        resetWorkspaceBoundView({preserveLiveProgress: true});
    }
    updateComponentWorkspace({showDefault: true});
    renderLiveComponentWorkspace(activeComponentId);
    return true;
}

document.addEventListener('DOMContentLoaded', () => {
    updateComponentWorkspace({showDefault: typeof galleryImages === 'undefined' || galleryImages.length === 0});
});

document.addEventListener('languageChanged', () => {
    updateComponentWorkspace();
    const chatArea = document.getElementById('chatContainer');
    if (
        chatArea?.children.length === 1
        && chatArea.firstElementChild?.classList.contains('welcome-message')
    ) {
        renderComponentWelcome({preserveWorkspace: true});
    }
});

// ==================== Token 消耗展示 ====================
let lastTokenUsage = null;

function formatTokenCount(n) {
    const value = Number(n);
    if (!Number.isFinite(value) || value <= 0) return '0';
    if (value >= 1000000) return (value / 1000000).toFixed(1) + 'M';
    if (value >= 1000) return (value / 1000).toFixed(1) + 'K';
    return Math.round(value).toString();
}

function updateTokenDisplay(tokenUsage) {
    if (!tokenUsage || !tokenUsage.total) return;
    lastTokenUsage = tokenUsage;
    const badge = document.getElementById('tokenBadge');
    const badgeText = document.getElementById('tokenBadgeText');
    const total = tokenUsage.total.total || 0;
    badgeText.textContent = formatTokenCount(total) + ' tokens';
    badge.classList.add('visible');
}

function toggleTokenDetail() {
    const popup = document.getElementById('tokenDetailPopup');
    if (popup.classList.contains('show')) {
        popup.classList.remove('show');
        return;
    }
    if (!lastTokenUsage) return;
    const isEn = typeof I18N !== 'undefined' && I18N.currentLang === 'en';
    const lbl = {
        title: isEn ? '🪙 Token Consumption' : '🪙 Token 消耗统计',
        total: isEn ? 'Total' : '总计',
        input: isEn ? 'Input' : '输入',
        output: isEn ? 'Output' : '输出',
        sum: isEn ? 'Total' : '合计',
        calls: isEn ? 'Calls' : '调用次数',
        byAgent: isEn ? 'BY AGENT' : '按智能体',
        byTask: isEn ? 'BY TASK' : '按任务',
    };

    let html = '<h4>' + lbl.title + '</h4>';

    // 总计 - 带列标题
    const t = lastTokenUsage.total || {};
    html += '<table>';
    html += '<tr style="color:var(--text-muted);font-size:11px;">';
    html += '<th></th><th style="text-align:right">' + lbl.input + '</th>';
    html += '<th style="text-align:right">' + lbl.output + '</th>';
    html += '<th style="text-align:right">' + lbl.sum + '</th></tr>';
    html += '<tr class="token-total-row"><th>' + lbl.total + '</th>';
    html += '<td>' + formatTokenCount(t.input || 0) + '</td>';
    html += '<td>' + formatTokenCount(t.output || 0) + '</td>';
    html += '<td>' + formatTokenCount(t.total || 0) + '</td></tr>';
    html += '</table>';

    // 按Agent分类
    const byAgent = lastTokenUsage.by_agent || {};
    if (Object.keys(byAgent).length > 0) {
        html += '<div class="token-section-title">' + lbl.byAgent + '</div>';
        html += '<table>';
        html += '<tr style="color:var(--text-muted);font-size:11px;">';
        html += '<th></th><th style="text-align:right">' + lbl.input + '</th>';
        html += '<th style="text-align:right">' + lbl.output + '</th>';
        html += '<th style="text-align:right">' + lbl.calls + '</th></tr>';
        for (const [agent, info] of Object.entries(byAgent)) {
            html += '<tr><td style="text-align:left;font-weight:500;">' + escapeHtml(agent) + '</td>';
            html += '<td>' + formatTokenCount(info.input || 0) + '</td>';
            html += '<td>' + formatTokenCount(info.output || 0) + '</td>';
            html += '<td>' + (info.calls || 0) + '</td></tr>';
        }
        html += '</table>';
    }

    // 按任务分类
    const byTask = lastTokenUsage.by_task || {};
    if (Object.keys(byTask).length > 0) {
        html += '<div class="token-section-title">' + lbl.byTask + '</div>';
        html += '<table>';
        html += '<tr style="color:var(--text-muted);font-size:11px;">';
        html += '<th></th><th style="text-align:right">' + lbl.input + '</th>';
        html += '<th style="text-align:right">' + lbl.output + '</th>';
        html += '<th style="text-align:right">' + lbl.sum + '</th></tr>';
        for (const [task, info] of Object.entries(byTask)) {
            html += '<tr><td style="text-align:left;font-weight:500;">' + escapeHtml(task) + '</td>';
            html += '<td>' + formatTokenCount(info.input || 0) + '</td>';
            html += '<td>' + formatTokenCount(info.output || 0) + '</td>';
            html += '<td>' + formatTokenCount(info.total || 0) + '</td></tr>';
        }
        html += '</table>';
    }

    popup.innerHTML = html;
    popup.classList.add('show');
}

// 点击外部关闭弹窗
document.addEventListener('click', function(e) {
    const popup = document.getElementById('tokenDetailPopup');
    const badge = document.getElementById('tokenBadge');
    if (popup && popup.classList.contains('show') && !popup.contains(e.target) && !badge.contains(e.target)) {
        popup.classList.remove('show');
    }
});
