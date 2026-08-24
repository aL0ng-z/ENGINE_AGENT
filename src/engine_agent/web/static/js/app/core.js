const chatContainer = document.getElementById('chatContainer');
const userInput = document.getElementById('userInput');
const sendButton = document.getElementById('sendButton');
const statusIndicator = document.getElementById('statusIndicator');
const statusText = document.getElementById('statusText');
const collaborationLog = document.getElementById('collaborationLog');
const configForm = document.getElementById('configForm');

let isProcessing = false;
// 每个标签页使用独立会话，避免多个 EventSource 竞争同一工程会话。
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
const storedSessionId = sessionStorage.getItem('blade_session_id');
let sessionId = SESSION_ID_PATTERN.test(storedSessionId || '')
    ? storedSessionId
    : createSessionId();
sessionStorage.setItem('blade_session_id', sessionId);
console.log('[Session] 当前 sessionId:', sessionId);

let progressEventSource = null;  // SSE连接
let activeProgressTurnId = null;
let isConfigured = false;

// ==================== 国际化辅助函数 ====================

function escapeHtml(value) {
    const span = document.createElement('span');
    span.textContent = value == null ? '' : String(value);
    return span.innerHTML;
}

function renderMarkdownSafe(content) {
    const text = content == null ? '' : String(content);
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

// 示例提示文本（中英文）
const hintTexts = {
    design: {
        zh: '帮我设计一个流量15kg/s、效率0.85的叶片',
        en: 'Design a blade with flow rate 15kg/s and efficiency 0.85'
    },
    evaluate: {
        zh: '对当前设计进行性能评估',
        en: 'Evaluate performance of current design'
    },
    visualize: {
        zh: '可视化展示叶片几何结构',
        en: 'Visualize blade geometry'
    }
};

// 设置提示文本到输入框
function setHintText(type) {
    const lang = typeof getCurrentLang === 'function' ? getCurrentLang() : 'zh';
    const text = hintTexts[type] ? hintTexts[type][lang] : '';
    document.getElementById('userInput').value = text;
    document.getElementById('userInput').focus();
}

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
