// ==================== 图片展示相关变量 ====================
let galleryImages = [];  // 图片列表 [{path: '', label: '', type: '', jsonPath: ''}]
let currentImageIndex = 0;
let currentTaskType = '';  // 'design' 或 'visualization'

// ==================== Three.js 3D交互相关变量 ====================
let threeScene = null;
let threeCamera = null;
let threeRenderer = null;
let threeControls = null;
let threeModelGroup = null;
let threeAnimationId = null;
let is3DMode = false;  // 当前是否为3D模式
let current3DJsonPath = null;  // 当前3D数据路径
let visualizationViewGeneration = 0;
const reportedMissingGalleryDom = new Set();

function isCurrentVisualizationView(requestedSessionId, requestedGeneration) {
    return (
        sessionId === requestedSessionId
        && visualizationViewGeneration === requestedGeneration
    );
}

function requiredGalleryDom(ids) {
    const result = {};
    const missing = [];
    for (const id of ids) {
        const element = document.getElementById(id);
        if (element) result[id] = element;
        else missing.push(id);
    }
    if (missing.length > 0) {
        const signature = missing.sort().join(',');
        if (!reportedMissingGalleryDom.has(signature)) {
            reportedMissingGalleryDom.add(signature);
            console.error(`[Gallery] 缺少必需 DOM 元素: ${signature}`);
        }
        return null;
    }
    return result;
}

// ==================== 图片展示相关函数 ====================

// 清空当前显示（新任务开始时调用，但保留历史）
function clearGallery() {
    galleryImages = [];
    currentImageIndex = 0;
    currentTaskType = '';
    updateGalleryDisplay();
    // 注意：allHistoryImages 不清空，保留完整历史
}

// 所有历史图片（不会被清空，只追加）
let allHistoryImages = [];
let seenGalleryArtifactIds = new Set();
let seenGalleryEventIds = new Set();
let activeVisualizationGenerationId = '';
let visualizationGenerationsWithImages = new Set();

const allowedGalleryTypes = new Set([
    'design', 'optimization', 'visualization', 'simulation',
    'characteristic', 'flowfield_interactive'
]);
const artifactResourcePathPattern = /^\/api\/artifacts\/a_[0-9a-f]{16}$/;

function normalizeSameOriginResource(value, extensionPattern) {
    const rawValue = value == null ? '' : String(value).trim();
    if (!rawValue) return null;

    try {
        const normalized = rawValue.replace(/\\/g, '/');
        const hasScheme = /^[a-z][a-z0-9+.-]*:/i.test(normalized);
        const candidate = hasScheme
            ? normalized
            : (normalized.startsWith('/') ? normalized : '/' + normalized.replace(/^\.\//, ''));
        const parsed = new URL(candidate, window.location.origin);
        const isArtifactResource = artifactResourcePathPattern.test(parsed.pathname);
        if (
            parsed.origin !== window.location.origin
            || (!isArtifactResource && !extensionPattern.test(parsed.pathname))
        ) {
            return null;
        }
        return parsed.pathname + parsed.search + parsed.hash;
    } catch (error) {
        return null;
    }
}

function normalizeGalleryEntry(rawEntry, fallbackType = 'visualization') {
    if (!rawEntry || typeof rawEntry !== 'object') return null;

    const requestedType = String(rawEntry.type || fallbackType);
    const type = allowedGalleryTypes.has(requestedType) ? requestedType : 'visualization';
    const pathPattern = type === 'flowfield_interactive'
        ? /\.html$/i
        : /\.(?:png|jpe?g|webp|gif)$/i;
    const path = normalizeSameOriginResource(rawEntry.path, pathPattern);
    if (!path) return null;

    const rawJsonPath = rawEntry.jsonPath ?? rawEntry.json_path;
    const jsonPath = rawJsonPath
        ? normalizeSameOriginResource(rawJsonPath, /\.json$/i)
        : null;
    const artifactMatch = path.match(/\/api\/artifacts\/(a_[0-9a-f]{16})/);
    return {
        path,
        artifactId: String(rawEntry.artifact_id || rawEntry.artifactId || artifactMatch?.[1] || ''),
        eventId: String(rawEntry.event_id || rawEntry.eventId || ''),
        generationId: String(rawEntry.generation_id || rawEntry.generationId || ''),
        label: String(rawEntry.label || ''),
        type,
        jsonPath,
        timestamp: rawEntry.timestamp ? String(rawEntry.timestamp) : ''
    };
}

// 添加图片到图库（不再清空历史，只追加）
function addImageToGallery(imagePath, label, taskType, jsonPath = null, metadata = {}) {
    const timestamp = new Date().toLocaleTimeString();
    const entry = normalizeGalleryEntry({
        path: imagePath,
        label: label,
        type: taskType,
        jsonPath: jsonPath,
        timestamp: timestamp,
        ...metadata
    }, taskType);
    if (!entry) {
        console.warn('[Gallery] 忽略无效或非同源的资源路径:', imagePath);
        return false;
    }
    if (
        (entry.artifactId && seenGalleryArtifactIds.has(entry.artifactId))
        || (entry.eventId && seenGalleryEventIds.has(entry.eventId))
    ) {
        return false;
    }
    if (entry.artifactId) seenGalleryArtifactIds.add(entry.artifactId);
    if (entry.eventId) seenGalleryEventIds.add(entry.eventId);

    // 追加到历史（永久保留）
    allHistoryImages.push(entry);

    // 更新当前显示列表
    currentTaskType = taskType;
    galleryImages.push(entry);

    // 自动跳转到最新图片
    currentImageIndex = galleryImages.length - 1;
    updateGalleryDisplay();
    return true;
}

// 设置完整图片列表（批量设置，也追加到历史）
function setGalleryImages(images, taskType) {
    const timestamp = new Date().toLocaleTimeString();
    const normalizedImages = (Array.isArray(images) ? images : [])
        .map(img => normalizeGalleryEntry(img, taskType))
        .filter(Boolean);
    for (const image of normalizedImages) {
        if (image.generationId) {
            activeVisualizationGenerationId = image.generationId;
            visualizationGenerationsWithImages.add(image.generationId);
        }
    }
    const uniqueImages = normalizedImages.filter(img => {
        if (
            (img.artifactId && seenGalleryArtifactIds.has(img.artifactId))
            || (img.eventId && seenGalleryEventIds.has(img.eventId))
        ) {
            return false;
        }
        if (img.artifactId) seenGalleryArtifactIds.add(img.artifactId);
        if (img.eventId) seenGalleryEventIds.add(img.eventId);
        return true;
    });
    uniqueImages.forEach(img => {
        img.timestamp = img.timestamp || timestamp;
        allHistoryImages.push(img);
    });
    if (uniqueImages.length === 0 && normalizedImages.length > 0) {
        galleryImages = normalizedImages;
    } else {
        galleryImages = uniqueImages;
    }
    currentImageIndex = 0;
    currentTaskType = taskType;
    updateGalleryDisplay();
}

function resetGalleryDedupState() {
    seenGalleryArtifactIds = new Set();
    seenGalleryEventIds = new Set();
    activeVisualizationGenerationId = '';
    visualizationGenerationsWithImages = new Set();
}

function renderDefaultGalleryPlaceholder() {
    const placeholder = document.getElementById('galleryPlaceholder');
    if (!placeholder) return;
    const isEn = typeof I18N !== 'undefined' && I18N.currentLang === 'en';
    const icon = document.createElement('span');
    icon.style.fontSize = '40px';
    icon.style.opacity = '0.4';
    icon.textContent = '📊';
    const title = document.createElement('p');
    title.style.marginTop = '8px';
    title.textContent = isEn ? 'No results yet' : '暂无结果';
    const hint = document.createElement('p');
    hint.style.fontSize = '11px';
    hint.style.marginTop = '4px';
    hint.textContent = isEn ? 'Results appear here after a task runs' : '执行任务后在此显示';
    placeholder.replaceChildren(icon, title, hint);
}

// 查看所有历史图片（不筛选）
function showAllHistory() {
    galleryImages = [...allHistoryImages];
    currentImageIndex = galleryImages.length - 1;
    currentTaskType = 'all';
    updateGalleryDisplay();
}

// 按类型筛选历史图片
function filterHistoryByType(type) {
    if (type === 'all') {
        galleryImages = [...allHistoryImages];
    } else {
        galleryImages = allHistoryImages.filter(img => img.type === type);
    }
    currentImageIndex = Math.max(0, galleryImages.length - 1);
    currentTaskType = type;
    updateGalleryDisplay();
}

// 导出当前图片
function exportCurrentImage() {
    if (galleryImages.length === 0 || currentImageIndex >= galleryImages.length) return;
    const img = galleryImages[currentImageIndex];
    if (!img.path) return;

    const link = document.createElement('a');
    link.href = img.path.startsWith('/') ? img.path : '/' + img.path;
    link.download = (img.label || 'result').replace(/[^a-zA-Z0-9_\-\u4e00-\u9fff]/g, '_') + '.png';
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
}

// 更新图库显示
function updateGalleryDisplay() {
    const dom = requiredGalleryDom([
        'galleryPlaceholder', 'galleryImage', 'interactiveFrame', 'imageLabel',
        'taskTypeLabel', 'galleryNav', 'galleryCounter', 'galleryBadge',
        'imageTaskInfo', 'galleryTitle', 'viewToggleContainer', 'threejsCanvas'
    ]);
    if (!dom) return;
    const placeholder = dom.galleryPlaceholder;
    const image = dom.galleryImage;
    const iframe = dom.interactiveFrame;
    const imageLabel = dom.imageLabel;
    const taskTypeLabel = dom.taskTypeLabel;
    const nav = dom.galleryNav;
    const counter = dom.galleryCounter;
    const badge = dom.galleryBadge;
    const taskInfo = dom.imageTaskInfo;
    const galleryTitle = dom.galleryTitle;
    const viewToggleContainer = dom.viewToggleContainer;
    const canvas = dom.threejsCanvas;

    // 隐藏所有显示元素的辅助函数
    function hideAll() {
        placeholder.style.display = 'none';
        image.style.display = 'none';
        iframe.style.display = 'none';
        canvas.style.display = 'none';
    }

    if (galleryImages.length === 0) {
        // 无图片
        hideAll();
        placeholder.style.display = 'block';
        imageLabel.style.display = 'none';
        taskTypeLabel.style.display = 'none';
        nav.style.display = 'none';
        badge.style.display = 'none';
        viewToggleContainer.style.display = 'none';
        const waitingText = (typeof I18N !== 'undefined' && I18N.currentLang === 'en') ? 'Awaiting task execution...' : '等待任务执行...';
        const previewText = (typeof I18N !== 'undefined' && I18N.currentLang === 'en') ? 'Results Preview' : '结果预览';
        taskInfo.textContent = waitingText;
        galleryTitle.textContent = previewText;
        // 退出3D模式
        exit3DMode();
    } else {
        // 有图片/内容
        const currentImg = galleryImages[currentImageIndex];
        hideAll();

        // 保存之前的jsonPath，用于检测是否需要重新加载3D
        const previousJsonPath = current3DJsonPath;

        // 根据类型显示不同内容
        if (currentImg.type === 'flowfield_interactive') {
            // 交互式3D HTML：显示 iframe
            iframe.src = currentImg.path;
            iframe.style.display = 'block';
            viewToggleContainer.style.display = 'none';
            console.log('[Gallery] 显示交互式3D HTML:', currentImg.path);
        } else if (is3DMode && currentImg.jsonPath) {
            // Three.js 3D 模式
            canvas.style.display = 'block';

            // 🔧 关键修复：如果jsonPath变化了，重新加载3D模型
            if (previousJsonPath !== currentImg.jsonPath) {
                current3DJsonPath = currentImg.jsonPath;
                console.log('[3D] 检测到图片切换，重新加载3D模型:', currentImg.jsonPath);
                reload3DModel(currentImg.jsonPath);
            }
        } else {
            // 普通图片
            image.style.display = 'block';
            image.src = currentImg.path;
            console.log('[Gallery] 显示图片:', currentImg.path);
        }

        // 检查是否有3D数据，显示切换按钮（不适用于交互式HTML）
        if (currentImg.jsonPath && currentImg.type === 'visualization') {
            viewToggleContainer.style.display = 'block';
            current3DJsonPath = currentImg.jsonPath;
            update3DToggleButton();
        } else {
            viewToggleContainer.style.display = 'none';
            current3DJsonPath = null;
            // 如果当前是3D模式但新图片没有3D数据，退出3D模式
            if (is3DMode && currentImg.type !== 'flowfield_interactive') {
                exit3DMode();
            }
        }

        // 显示标签
        imageLabel.style.display = 'block';
        imageLabel.textContent = currentImg.label;

        taskTypeLabel.style.display = 'block';
        const isEnLabel = (typeof I18N !== 'undefined' && I18N.currentLang === 'en');
        if (currentImg.type === 'design') {
            taskTypeLabel.textContent = isEnLabel ? 'Design Generation' : '设计生成';
        } else if (currentImg.type === 'optimization') {
            taskTypeLabel.textContent = isEnLabel ? 'Optimization' : '优化迭代';
        } else {
            taskTypeLabel.textContent = isEnLabel ? 'Visualization' : '可视化';
        }

        // 更新任务信息（支持 i18n）
        const isEnLang = (typeof I18N !== 'undefined' && I18N.currentLang === 'en');
        if (currentImg.type === 'design') {
            taskInfo.textContent = isEnLang ? 'Diffusion generation intermediate result' : '扩散生成过程中间结果';
            galleryTitle.textContent = isEnLang ? 'Design Generation' : '设计生成进度';
        } else if (currentImg.type === 'optimization') {
            taskInfo.textContent = isEnLang ? 'Optimization iteration intermediate result' : '优化迭代过程中间结果';
            galleryTitle.textContent = isEnLang ? 'Optimization Progress' : '优化迭代进度';
        } else {
            taskInfo.textContent = isEnLang ? 'Blade 3D visualization result' : '叶片3D可视化结果';
            galleryTitle.textContent = isEnLang ? 'Visualization Results' : '可视化结果';
        }

        // 导航控制
        badge.style.display = 'inline-block';
        badge.textContent = galleryImages.length + (allHistoryImages.length > galleryImages.length ? ' / ' + allHistoryImages.length : '');

        // 显示筛选器和导出按钮
        const historyFilter = document.getElementById('historyFilter');
        const exportBtn = document.getElementById('exportBtn');
        if (historyFilter) historyFilter.style.display = allHistoryImages.length > 1 ? 'inline-block' : 'none';
        if (exportBtn) exportBtn.style.display = 'inline-block';

        if (galleryImages.length > 1) {
            nav.style.display = 'flex';
            counter.textContent = (currentImageIndex + 1) + ' / ' + galleryImages.length;
            document.getElementById('prevBtn').disabled = currentImageIndex === 0;
            document.getElementById('nextBtn').disabled = currentImageIndex === galleryImages.length - 1;
        } else {
            nav.style.display = 'none';
        }
    }
}

// 上一张图片
function prevImage() {
    if (currentImageIndex > 0) {
        currentImageIndex--;
        updateGalleryDisplay();
    }
}

// ==================== 仿真进度相关函数 ====================

// 当前仿真步骤
let currentSimulationStep = null;
let currentSimulationTargetTask = null;

// 显示仿真进度（根据 target_task 动态显示步骤）
function showSimulationProgress(targetTask) {
    const container = document.getElementById('simulationProgressContainer');
    container.classList.add('active');

    // 根据 targetTask 确定步骤序列
    let allSteps;
    if (targetTask === 'characteristic_line') {
        allSteps = ['characteristic_line'];
    } else if (targetTask === 'structural_visualization' || targetTask === 'structural_solve') {
        allSteps = ['geometry', 'structural_solve', 'structural_visualization'];
    } else {
        allSteps = ['geometry', 'mesh_pre', 'solve', 'post', 'cfd_visualization'];
    }
    const targetIndex = allSteps.indexOf(targetTask || 'cfd_visualization');
    const visibleSteps = targetIndex >= 0 ? allSteps.slice(0, targetIndex + 1) : allSteps;

    // 隐藏所有可能的步骤元素
    const allPossibleSteps = ['geometry', 'mesh_pre', 'solve', 'post', 'cfd_visualization',
                               'structural_solve', 'structural_visualization', 'characteristic_line'];
    allPossibleSteps.forEach(step => {
        const el = document.getElementById('simStep_' + step);
        if (el) {
            el.style.display = 'none';
            el.classList.remove('current', 'completed');
            let arrow = el.nextElementSibling;
            if (arrow && arrow.classList && arrow.classList.contains('simulation-step-arrow')) {
                arrow.style.display = 'none';
            }
        }
    });

    // 显示当前流程的步骤
    allSteps.forEach((step, idx) => {
        const el = document.getElementById('simStep_' + step);
        let currentEl = el;
        if (!currentEl) {
            // 动态创建步骤元素（如特性线）
            if (step === 'characteristic_line') {
                const stepsContainer = document.getElementById('simulationSteps');
                if (stepsContainer) {
                    const stepEl = document.createElement('div');
                    stepEl.className = 'simulation-step current';
                    stepEl.id = 'simStep_characteristic_line';
                    stepEl.style.display = '';
                    stepEl.innerHTML = '<div class="step-icon">📈</div><div class="step-label">特性线计算</div>';
                    stepsContainer.appendChild(stepEl);
                }
            }
            return;
        }

        if (idx <= targetIndex) {
            currentEl.style.display = '';
            if (idx === targetIndex) {
                currentEl.classList.add('current');
            }
            let arrow = currentEl.nextElementSibling;
            if (arrow && arrow.classList && arrow.classList.contains('simulation-step-arrow')) {
                arrow.style.display = (idx < targetIndex) ? '' : 'none';
            }
        }
    });

    console.log('[Simulation] 显示步骤:', visibleSteps.join(' → '));
}

// 隐藏仿真进度
function hideSimulationProgress() {
    const container = document.getElementById('simulationProgressContainer');
    if (container) container.classList.remove('active');
    currentSimulationStep = null;
}

function resetSimulationProgressState() {
    hideSimulationProgress();
    currentSimulationTargetTask = null;
    const title = document.getElementById('simulationProgressTitle');
    if (title) {
        title.textContent = (
            typeof I18N !== 'undefined' && I18N.currentLang === 'en'
        ) ? 'CFD simulation in progress...' : 'CFD仿真进行中...';
    }
    document.querySelectorAll('.simulation-step').forEach(step => {
        step.classList.remove('current', 'completed');
    });
    document.getElementById('simStep_characteristic_line')?.remove();
}

function resetVisualizationState() {
    visualizationViewGeneration += 1;
    galleryImages = [];
    allHistoryImages = [];
    currentImageIndex = 0;
    currentTaskType = '';
    resetGalleryDedupState();
    simulationRunsById = {};
    window.simulationRunsById = simulationRunsById;
    runningSolves = {};
    simulationStopPolls.clear();
    resetSimulationProgressState();
    exit3DMode();
    current3DJsonPath = null;
    window.flowfieldInteractiveHtml = null;
    window.flowfieldInteractiveArtifactId = null;
    window.flowfieldInteractiveByScheme = {};
    window.flowfieldVizType = null;
    window.flowfieldSchemeIndex = null;

    const image = document.getElementById('galleryImage');
    if (image) image.removeAttribute('src');
    const iframe = document.getElementById('interactiveFrame');
    if (iframe) iframe.removeAttribute('src');
    renderDefaultGalleryPlaceholder();
    updateGalleryDisplay();
    updateSimulationPauseButton();
}

// 更新仿真步骤
function updateSimulationStep(message, progress) {
    const stepMap = {
        '几何生成': 'geometry',
        '网格前处理': 'mesh_pre',
        'NUMECA': 'mesh_pre',
        'CFX-Pre': 'mesh_pre',
        'CFD求解': 'solve',
        '求解': 'solve',
        '后处理': 'post',
        '仿真可视化': 'cfd_visualization',
        '流场可视化': 'cfd_visualization',
        '结构强度求解': 'structural_solve',
        '强度可视化': 'structural_visualization',
        '特性线': 'characteristic_line'
    };

    // 从消息中检测当前步骤
    let detectedStep = null;
    for (const [keyword, step] of Object.entries(stepMap)) {
        if (message.includes(keyword)) {
            detectedStep = step;
            break;
        }
    }

    if (detectedStep) {
        // 根据检测到的步骤确定步骤序列
        let steps;
        if (detectedStep === 'characteristic_line') {
            steps = ['characteristic_line'];
        } else if (detectedStep === 'structural_solve' || detectedStep === 'structural_visualization') {
            steps = ['geometry', 'structural_solve', 'structural_visualization'];
        } else {
            steps = ['geometry', 'mesh_pre', 'solve', 'post', 'cfd_visualization'];
        }
        const currentIndex = steps.indexOf(detectedStep);

        steps.forEach((step, idx) => {
            const el = document.getElementById('simStep_' + step);
            if (el) {
                el.classList.remove('current', 'completed');
                if (idx < currentIndex) {
                    el.classList.add('completed');
                } else if (idx === currentIndex) {
                    el.classList.add('current');
                }
            }
        });

        currentSimulationStep = detectedStep;
    }

    // 更新标题
    document.getElementById('simulationProgressTitle').textContent = message;
}

// 仿真状态以 run_id 为唯一键；同一方案的 CFD 与结构分析互不覆盖。
let simulationRunsById = {};
window.simulationRunsById = simulationRunsById;

function simulationRunKey(data = {}, analysisFallback = 'cfd') {
    const persistentRunId = String(data.run_id || data.runId || '').trim();
    if (/^r_[0-9a-f]{16}$/.test(persistentRunId)) return persistentRunId;
    const monitorId = String(data.monitor_id || data.monitorId || persistentRunId).trim();
    if (/^cfx-[0-9a-f]{20}$/.test(monitorId)) return `monitor:${monitorId}`;
    const analysisType = String(data.analysis_type || data.viz_type || analysisFallback);
    const schemeIndex = Number(data.scheme_index || data.schemeIndex || 1);
    return `legacy:${analysisType}:${Number.isInteger(schemeIndex) ? schemeIndex : 1}`;
}

function finiteSimulationPerformanceMetric(value) {
    if (
        (typeof value !== 'number' && typeof value !== 'string')
        || (typeof value === 'string' && !value.trim())
    ) {
        return null;
    }
    const number = Number(value);
    return Number.isFinite(number) ? number : null;
}

function normalizeSimulationPerformance(value) {
    if (!value || typeof value !== 'object' || Array.isArray(value)) return {};
    const normalized = {};
    for (const key of ['flow_rate', 'efficiency', 'pressure_ratio']) {
        const metric = finiteSimulationPerformanceMetric(value[key]);
        if (metric !== null) normalized[key] = metric;
    }
    return normalized;
}

function simulationPerformanceText(value) {
    const performance = normalizeSimulationPerformance(value);
    const parts = [];
    if (performance.flow_rate !== undefined) {
        parts.push(`流量 ${performance.flow_rate.toFixed(4)} kg/s`);
    }
    if (performance.efficiency !== undefined) {
        parts.push(`效率 ${performance.efficiency.toFixed(4)}`);
    }
    if (performance.pressure_ratio !== undefined) {
        parts.push(`压比 ${performance.pressure_ratio.toFixed(4)}`);
    }
    return parts.join(' · ');
}

function upsertSimulationRun(data = {}, patch = {}) {
    const requestedKey = simulationRunKey(data, patch.analysisType || 'cfd');
    const suppliedRunId = String(data.run_id || data.runId || '').trim();
    const suppliedMonitorId = String(
        data.monitor_id
        || data.monitorId
        || (/^cfx-[0-9a-f]{20}$/.test(suppliedRunId) ? suppliedRunId : '')
    ).trim();
    const suppliedAnalysisType = String(
        data.analysis_type || data.viz_type || patch.analysisType || 'cfd'
    );
    const suppliedSchemeIndex = Number(data.scheme_index || data.schemeIndex || 1);
    const hasPersistentRunId = /^r_[0-9a-f]{16}$/.test(suppliedRunId);
    const aliasKey = Object.keys(simulationRunsById).find(candidateKey => {
        const candidate = simulationRunsById[candidateKey];
        if (
            hasPersistentRunId
            && candidate.persistentRunId === suppliedRunId
        ) {
            return true;
        }
        return (
            /^cfx-[0-9a-f]{20}$/.test(suppliedMonitorId)
            && candidate.monitorId === suppliedMonitorId
            && (
                !candidate.persistentRunId
                || (
                    !hasPersistentRunId
                    && candidate.analysisType === suppliedAnalysisType
                    && candidate.schemeIndex === suppliedSchemeIndex
                )
            )
        );
    });
    const key = (
        !hasPersistentRunId
        && aliasKey
        && simulationRunsById[aliasKey]?.persistentRunId
    )
        ? aliasKey
        : requestedKey;
    const existingKey = Object.prototype.hasOwnProperty.call(simulationRunsById, key)
        ? key
        : aliasKey || '';
    const existing = existingKey ? simulationRunsById[existingKey] : {};
    const performanceSource = Object.prototype.hasOwnProperty.call(patch, 'performance')
        ? patch.performance
        : Object.prototype.hasOwnProperty.call(data, 'performance')
            ? data.performance
            : existing.performance;
    const performance = normalizeSimulationPerformance(performanceSource);
    const schemeIndex = Number(data.scheme_index || data.schemeIndex || existing.schemeIndex || 1);
    const version = Number(data.version || data.design_version || existing.version || 1);
    const analysisType = String(
        data.analysis_type || data.viz_type || patch.analysisType || existing.analysisType || 'cfd'
    );
    if (existingKey && existingKey !== key) {
        delete simulationRunsById[existingKey];
        if (Object.prototype.hasOwnProperty.call(runningSolves, existingKey)) {
            runningSolves[key] = {
                ...runningSolves[existingKey],
                runId: key,
                persistentRunId: suppliedRunId
            };
            delete runningSolves[existingKey];
        }
    }
    simulationRunsById[key] = {
        ...existing,
        ...patch,
        runId: key,
        persistentRunId: /^r_[0-9a-f]{16}$/.test(suppliedRunId)
            ? suppliedRunId
            : existing.persistentRunId || '',
        monitorId: /^cfx-[0-9a-f]{20}$/.test(suppliedMonitorId)
            ? suppliedMonitorId
            : /^cfx-[0-9a-f]{20}$/.test(suppliedRunId)
                ? suppliedRunId
                : existing.monitorId || '',
        analysisType,
        schemeIndex: Number.isInteger(schemeIndex) && schemeIndex > 0 ? schemeIndex : 1,
        version: Number.isInteger(version) && version > 0 ? version : 1,
        performance,
        targetTask: String(data.target_task || patch.targetTask || existing.targetTask || `${analysisType}_visualization`)
    };
    window.simulationRunsById = simulationRunsById;
    return simulationRunsById[key];
}

function safeExternalHttpUrl(value) {
    try {
        const parsed = new URL(String(value || ''), window.location.origin);
        return ['http:', 'https:'].includes(parsed.protocol) ? parsed.href : '';
    } catch (_) {
        return '';
    }
}

function safeMonitorActivationPath(value) {
    try {
        const parsed = new URL(String(value || ''), window.location.origin);
        const pattern = /^\/api\/sessions\/[A-Za-z0-9][A-Za-z0-9_-]{0,127}\/simulation-runs\/r_[0-9a-f]{16}\/monitor\/activate$/;
        if (
            parsed.origin !== window.location.origin
            || parsed.search
            || parsed.hash
            || !pattern.test(parsed.pathname)
        ) {
            return '';
        }
        return parsed.pathname;
    } catch (_) {
        return '';
    }
}

async function activateSimulationMonitor(runId) {
    const run = simulationRunsById[runId];
    const activateUrl = safeMonitorActivationPath(run?.monitorActivateUrl);
    if (!run || !activateUrl) return;
    const requestedSessionId = sessionId;
    const requestedGeneration = visualizationViewGeneration;
    const monitorWindow = window.open('about:blank', '_blank');
    if (monitorWindow) monitorWindow.opener = null;
    run.monitorStatus = 'activating';
    renderSimulationRunCards();
    try {
        const response = await fetch(activateUrl, {method: 'POST'});
        const payload = await response.json();
        if (!isCurrentVisualizationView(requestedSessionId, requestedGeneration)) {
            if (monitorWindow) monitorWindow.close();
            return;
        }
        const monitorUrl = safeExternalHttpUrl(payload.web_monitor_url);
        if (!response.ok || !monitorUrl) {
            throw new Error(payload.message || 'CFX 监控恢复失败');
        }
        run.monitorStatus = 'ready';
        run.monitorUrl = monitorUrl;
        run.monitorPort = payload.web_monitor_port || null;
        run.monitorId = String(payload.monitor_id || run.monitorId || '');
        run.monitorReplayAvailable = true;
        run.monitorMessage = '';
        if (monitorWindow) {
            monitorWindow.opener = null;
            monitorWindow.location.replace(monitorUrl);
        } else {
            const opened = window.open(monitorUrl, '_blank', 'noopener,noreferrer');
            if (opened) opened.opener = null;
        }
    } catch (error) {
        if (monitorWindow) monitorWindow.close();
        if (!isCurrentVisualizationView(requestedSessionId, requestedGeneration)) return;
        run.monitorStatus = 'replay_available';
        run.monitorMessage = error.message;
    }
    if (isCurrentVisualizationView(requestedSessionId, requestedGeneration)) {
        renderSimulationRunCards();
    }
}

async function activateSimulationPresentation(runId) {
    const run = simulationRunsById[runId];
    if (!run?.artifactId) return;
    const requestedSessionId = sessionId;
    const requestedGeneration = visualizationViewGeneration;
    run.viewerStatus = 'activating';
    renderSimulationRunCards();
    try {
        const response = await fetch(`/api/visualization/${encodeURIComponent(run.artifactId)}/activate`, {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({session_id: sessionId})
        });
        const payload = await response.json();
        if (!isCurrentVisualizationView(requestedSessionId, requestedGeneration)) return;
        const presentation = payload.presentation || {};
        run.viewerStatus = presentation.viewer_status || (response.ok ? 'ready' : 'unavailable');
        run.visualizationUrl = safeExternalHttpUrl(presentation.visualization_url) || run.visualizationUrl;
        run.retryable = !response.ok || Boolean(presentation.retryable);
        run.presentationMessage = payload.message || '';
    } catch (error) {
        if (!isCurrentVisualizationView(requestedSessionId, requestedGeneration)) return;
        run.viewerStatus = 'unavailable';
        run.retryable = true;
        run.presentationMessage = error.message;
    }
    if (isCurrentVisualizationView(requestedSessionId, requestedGeneration)) {
        renderSimulationRunCards();
    }
}

function restoreSimulationRuns(items) {
    simulationRunsById = {};
    runningSolves = {};
    const stopTargetsToResume = [];
    for (const item of Array.isArray(items) ? items : []) {
        const key = simulationRunKey(item);
        const existing = simulationRunsById[key] || null;
        const restoredMonitorUrl = safeExternalHttpUrl(item.monitor?.url);
        const restoredArtifactId = item.presentation?.artifact_id || '';
        const restoredVisualizationUrl = safeExternalHttpUrl(
            item.presentation?.visualization_url
        );
        const mergedItem = existing
            ? {...item, analysis_type: existing.analysisType}
            : item;
        const run = upsertSimulationRun(mergedItem, {
            computationStatus: existing?.computationStatus
                || item.computation?.status
                || 'unknown',
            monitorStatus: existing?.monitorUrl
                ? existing.monitorStatus
                : item.monitor?.status || 'stopped',
            monitorUrl: existing?.monitorUrl || restoredMonitorUrl,
            monitorPort: existing?.monitorPort || item.monitor?.port || null,
            monitorActivateUrl: safeMonitorActivationPath(
                item.monitor?.activate_url
            ),
            monitorReplayAvailable: Boolean(item.monitor?.replay_available),
            monitorMessage: '',
            viewerStatus: existing?.artifactId
                ? existing.viewerStatus
                : item.presentation?.status || 'none',
            artifactId: existing?.artifactId || restoredArtifactId,
            visualizationUrl: existing?.visualizationUrl || restoredVisualizationUrl,
            retryable: existing?.artifactId
                ? existing.retryable
                : Boolean(item.presentation?.retryable),
            presentationMessage: existing?.presentationMessage
                || item.presentation?.message
                || '',
            stopStatus: item.stop?.status || '',
            stopState: item.stop?.state || '',
            stopMessage: item.stop?.message || '',
            stopMode: item.stop?.mode || '',
            stopUsable: item.stop?.usable,
            resultFileValid: item.stop?.result_file_valid,
            stopConfirmTimeoutSeconds: Number(
                item.stop?.stop_confirm_timeout_seconds || 60
            )
        });
        const computationIsTerminal = SIMULATION_TERMINAL_STATUSES.has(
            run.computationStatus
        );
        const stopNeedsPolling = (
            ['stopping', 'failed'].includes(run.stopStatus)
            && !computationIsTerminal
        );
        const solverIsActive = (
            run.computationStatus === 'running'
            && run.stopStatus !== 'confirmed'
        );
        if (
            (solverIsActive || stopNeedsPolling)
            && ['cfd', 'characteristic'].includes(run.analysisType)
        ) {
            runningSolves[run.runId] = {
                runId: run.runId,
                persistentRunId: run.persistentRunId,
                monitorId: run.monitorId,
                analysisType: run.analysisType,
                schemeIndex: run.schemeIndex,
                port: run.monitorPort,
                monitorUrl: run.monitorUrl,
                stopping: stopNeedsPolling,
                stopConfirmTimeoutSeconds: run.stopConfirmTimeoutSeconds
            };
            if (stopNeedsPolling) {
                stopTargetsToResume.push({
                    key: run.runId,
                    persistentRunId: run.persistentRunId,
                    monitorId: run.monitorId,
                    schemeIndex: run.schemeIndex,
                    analysisType: run.analysisType,
                    resolved: false
                });
            }
        }
    }
    window.simulationRunsById = simulationRunsById;
    updateSimulationPauseButton();
    renderSimulationRunCards();
    for (const target of stopTargetsToResume) {
        ensureSimulationStopPolling(
            target,
            `方案${target.schemeIndex}`,
            sessionId,
            visualizationViewGeneration
        );
    }
}

function simulationStopOutcomeText(run) {
    const mode = String(run?.stopMode || '');
    const usable = run?.stopUsable === true;
    const resultFileValid = run?.resultFileValid === true;
    const timeout = Number(run?.stopConfirmTimeoutSeconds || 60);
    if (mode === 'normal') {
        return '停止请求生效前，CFX 已自然完成';
    }
    if (mode === 'forced') {
        return usable
            ? `CFX 超过 ${timeout} 秒后已自动强制终止，已保留完成的可用工况`
            : `CFX 超过 ${timeout} 秒后已自动强制终止，结果不可用`;
    }
    if (mode === 'graceful') {
        return usable && resultFileValid
            ? 'CFX 已安全停止，结果有效'
            : 'CFX 已安全停止，但结果不可用';
    }
    if (mode === 'error' || run?.stopStatus === 'failed') {
        return run?.stopMessage || '强制终止失败，无法确认 CFX 已退出';
    }
    return run?.stopMessage || '';
}

function renderSimulationRunCards() {
    const placeholder = document.getElementById('galleryPlaceholder');
    if (!placeholder) return;
    const runs = Object.values(simulationRunsById);
    if (runs.length === 0) {
        if (galleryImages.length === 0) {
            renderDefaultGalleryPlaceholder();
            updateGalleryDisplay();
        }
        return;
    }
    for (const id of ['galleryImage', 'interactiveFrame', 'threejsCanvas']) {
        const element = document.getElementById(id);
        if (element) element.style.display = 'none';
    }
    for (const id of ['galleryNav', 'galleryBadge', 'viewToggleContainer', 'imageLabel', 'taskTypeLabel']) {
        const element = document.getElementById(id);
        if (element) element.style.display = 'none';
    }
    placeholder.replaceChildren();
    placeholder.style.display = 'flex';
    placeholder.style.flexDirection = 'column';
    placeholder.style.gap = '10px';
    placeholder.style.alignItems = 'stretch';
    placeholder.style.justifyContent = 'center';

    const ordered = runs.sort((left, right) => (
        left.analysisType === right.analysisType ? 0 : left.analysisType === 'cfd' ? -1 : 1
    ));
    for (const run of ordered) {
        const card = document.createElement('section');
        card.className = 'simulation-monitor-card';
        card.dataset.runId = run.runId;
        card.style.width = 'min(94%, 520px)';
        card.style.margin = '0 auto';

        const title = document.createElement('p');
        title.className = 'simulation-monitor-title';
        const unifiedMonitor = run.runId.startsWith('monitor:cfx-');
        const analysisLabel = unifiedMonitor
            ? '🌪️ CFX 统一监控'
            : run.analysisType === 'structural'
                ? '🔧 结构强度'
                : run.analysisType === 'characteristic'
                    ? '📈 压气机特性'
                    : '🌪️ CFD';
        title.textContent = `${analysisLabel} · 方案${run.schemeIndex} v${run.version}`;
        card.appendChild(title);

        const status = document.createElement('p');
        status.className = 'simulation-monitor-hint';
        const computeLabel = run.stopStatus === 'stopping'
            ? (
                `正在安全停止 CFX；若 ${Number(
                    run.stopConfirmTimeoutSeconds || 60
                )} 秒内未退出，将自动强制终止`
            )
            : run.stopStatus === 'confirmed'
                ? simulationStopOutcomeText(run)
            : run.stopStatus === 'unconfirmed'
                ? '提前结束尚未确认'
                : run.stopStatus === 'failed'
                    ? simulationStopOutcomeText(run)
                : {
                    running: '计算中',
                    completed: '计算完成',
                    partial: '提前结束，结果可用',
                    failed: '计算失败',
                    cancelled: '提前结束，结果不可用',
                    interrupted: '已中断'
                }[run.computationStatus] || '等待状态';
        const viewerLabel = {
            ready: 'Viewer 已就绪',
            unavailable: 'Viewer 暂不可用',
            activating: '正在启动 Viewer',
            pending: '等待结果发布'
        }[run.viewerStatus] || '尚无 Viewer';
        status.textContent = `${computeLabel} · ${viewerLabel}`;
        card.appendChild(status);

        const performanceText = run.analysisType === 'cfd'
            ? simulationPerformanceText(run.performance)
            : '';
        if (performanceText) {
            const performance = document.createElement('p');
            performance.className = 'simulation-monitor-hint simulation-monitor-performance';
            performance.textContent = performanceText;
            card.appendChild(performance);
        }

        const actions = document.createElement('div');
        actions.className = 'simulation-monitor-actions';
        if (['running', 'ready'].includes(run.monitorStatus)) {
            const monitorUrl = safeExternalHttpUrl(run.monitorUrl);
            if (monitorUrl) {
                const monitorButton = document.createElement('button');
                monitorButton.type = 'button';
                monitorButton.className = 'simulation-monitor-open-btn';
                monitorButton.textContent = '查看 CFX 迭代进度';
                monitorButton.addEventListener('click', () => {
                    const opened = window.open(monitorUrl, '_blank', 'noopener,noreferrer');
                    if (opened) opened.opener = null;
                });
                actions.appendChild(monitorButton);
            }
        } else if (
            run.monitorStatus === 'activating'
            || (
                run.monitorReplayAvailable
                && safeMonitorActivationPath(run.monitorActivateUrl)
            )
        ) {
            const replayButton = document.createElement('button');
            replayButton.type = 'button';
            replayButton.className = 'simulation-monitor-open-btn';
            replayButton.textContent = run.monitorStatus === 'activating'
                ? '正在恢复 CFX 监控…'
                : '恢复并查看 CFX 迭代';
            replayButton.disabled = run.monitorStatus === 'activating';
            replayButton.addEventListener('click', () => {
                void activateSimulationMonitor(run.runId);
            });
            actions.appendChild(replayButton);
        }
        const visualizationUrl = safeExternalHttpUrl(run.visualizationUrl);
        if (run.viewerStatus === 'ready' && visualizationUrl) {
            const viewerButton = document.createElement('button');
            viewerButton.type = 'button';
            viewerButton.className = 'simulation-monitor-open-btn';
            viewerButton.textContent = run.analysisType === 'structural' ? '打开应力 Viewer' : '打开流场 Viewer';
            viewerButton.addEventListener('click', () => {
                const opened = window.open(visualizationUrl, '_blank', 'noopener,noreferrer');
                if (opened) opened.opener = null;
            });
            actions.appendChild(viewerButton);
        } else if (run.retryable && run.artifactId) {
            const retryButton = document.createElement('button');
            retryButton.type = 'button';
            retryButton.className = 'simulation-monitor-open-btn';
            retryButton.textContent = run.viewerStatus === 'activating' ? '正在重试…' : '重试 Viewer';
            retryButton.disabled = run.viewerStatus === 'activating';
            retryButton.addEventListener('click', () => activateSimulationPresentation(run.runId));
            actions.appendChild(retryButton);
        }
        card.appendChild(actions);
        placeholder.appendChild(card);
    }
    const taskInfo = document.getElementById('imageTaskInfo');
    const galleryTitle = document.getElementById('galleryTitle');
    if (taskInfo) taskInfo.textContent = 'CFD / 结构仿真独立状态';
    if (galleryTitle) galleryTitle.textContent = '仿真监控与 Viewer';
}

// 正在运行的求解跟踪 {run_id: {runId, schemeIndex, port, monitorUrl}}
let runningSolves = {};
const SIMULATION_STOP_POLL_INTERVAL_MS = 2000;
// 仅限制单次状态查询；停止截止时间和自动强杀完全由后端决定。
const SIMULATION_STATUS_REQUEST_TIMEOUT_MS = 15000;
const SIMULATION_TERMINAL_STATUSES = new Set([
    'cancelled',
    'failed',
    'completed',
    'partial',
    'interrupted'
]);
const simulationStopPolls = new Map();

function hasRunningSimulationSolves() {
    return Object.values(runningSolves).some(info => (
        ['cfd', 'characteristic'].includes(String(info.analysisType || 'cfd'))
    ));
}

function isSimulationSolveRunning(runIdOrScheme) {
    const rawKey = String(runIdOrScheme || '').trim();
    const key = /^cfx-[0-9a-f]{20}$/.test(rawKey) ? `monitor:${rawKey}` : rawKey;
    if (Object.prototype.hasOwnProperty.call(runningSolves, key)) return true;
    if (
        /^cfx-[0-9a-f]{20}$/.test(rawKey)
        && Object.values(runningSolves).some(info => info.monitorId === rawKey)
    ) {
        return true;
    }
    const parsedScheme = Number(runIdOrScheme);
    return Number.isInteger(parsedScheme) && parsedScheme > 0
        && Object.values(runningSolves).some(info => info.schemeIndex === parsedScheme);
}

function updateSimulationPauseButton() {
    const pauseBtn = document.getElementById('simulationPauseBtn');
    if (!pauseBtn) return;
    pauseBtn.classList.add('active');
    const runningEntries = Object.values(runningSolves).filter(info => (
        ['cfd', 'characteristic'].includes(String(info.analysisType || 'cfd'))
    ));
    if (runningEntries.length === 0) {
        pauseBtn.disabled = false;
        pauseBtn.classList.remove('active');
        pauseBtn.innerHTML = '<span>⏹️</span><span>提前结束</span>';
        pauseBtn.onclick = () => pauseSimulation(null);
        return;
    }
    const stoppableEntries = runningEntries.filter(info => !info.stopping);
    if (stoppableEntries.length === 0) {
        pauseBtn.disabled = true;
        pauseBtn.innerHTML = (
            `<span>⏳</span><span>正在提前结束 (${runningEntries.length}个任务)</span>`
        );
    } else if (stoppableEntries.length > 1) {
        pauseBtn.disabled = false;
        pauseBtn.innerHTML = `<span>⏹️</span><span>提前结束 (${stoppableEntries.length}个任务)</span>`;
        pauseBtn.onclick = () => showPauseOptions();
    } else {
        pauseBtn.disabled = false;
        const current = stoppableEntries[0] || {};
        const safeSchemeIndex = Number(current.schemeIndex);
        const sLabel = Number.isInteger(safeSchemeIndex) ? `方案${safeSchemeIndex}` : '';
        pauseBtn.innerHTML = `<span>⏹️</span><span>提前结束${sLabel}</span>`;
        pauseBtn.onclick = () => pauseSimulation(safeSchemeIndex, current.runId);
    }
    console.log('[Simulation] 提前结束按钮已激活，运行中 run:', Object.keys(runningSolves));
}

function renderSimulationMonitorUI() {
    renderSimulationRunCards();
}

// 显示求解 UI（提前结束按钮和 Web 监控）
function showSimulationSolveUI(
    webMonitorPort,
    schemeIndex,
    suppliedMonitorUrl = '',
    runId = '',
    version = 1,
    analysisType = 'cfd',
    persistentRunId = ''
) {
    console.log('[Simulation] showSimulationSolveUI called, port:', webMonitorPort, 'scheme:', schemeIndex);

    const parsedPort = Number(webMonitorPort);
    const safePort = Number.isInteger(parsedPort) && parsedPort >= 1 && parsedPort <= 65535
        ? parsedPort
        : null;
    const parsedScheme = Number(schemeIndex);
    const safeSchemeIndex = Number.isInteger(parsedScheme) && parsedScheme > 0 ? parsedScheme : 1;

    let monitorUrl = safePort ? `http://127.0.0.1:${safePort}` : '';
    try {
        const candidate = new URL(String(suppliedMonitorUrl || ''));
        if (['http:', 'https:'].includes(candidate.protocol)) monitorUrl = candidate.href;
    } catch (_) {
        // 使用回环默认地址；端口也不可用时会显示明确提示。
    }

    const run = upsertSimulationRun(
        {
            run_id: persistentRunId || runId,
            monitor_id: /^cfx-[0-9a-f]{20}$/.test(String(runId || '').trim())
                ? runId
                : '',
            analysis_type: analysisType,
            scheme_index: safeSchemeIndex,
            version
        },
        {
            computationStatus: 'running',
            monitorStatus: 'running',
            monitorPort: safePort,
            monitorUrl,
            stopConfirmTimeoutSeconds: 60
        }
    );
    if (['cfd', 'characteristic'].includes(run.analysisType)) {
        runningSolves[run.runId] = {
            runId: run.runId,
            persistentRunId: run.persistentRunId,
            monitorId: run.monitorId,
            analysisType: run.analysisType,
            schemeIndex: safeSchemeIndex,
            port: safePort,
            monitorUrl,
            stopping: false,
            stopConfirmTimeoutSeconds: 60
        };
        updateSimulationPauseButton();
    }
    renderSimulationMonitorUI();
}

// 显示按方案的提前结束选项
function showPauseOptions() {
    const runningEntries = Object.values(runningSolves).filter(info => (
        !info.stopping
        && ['cfd', 'characteristic'].includes(String(info.analysisType || 'cfd'))
    ));
    if (runningEntries.length === 0) return;

    // 在提前结束按钮附近显示
    const pauseBtn = document.getElementById('simulationPauseBtn');
    const existing = document.getElementById('pauseOptionsPopup');
    if (existing) existing.remove();

    const popup = document.createElement('div');
    popup.id = 'pauseOptionsPopup';
    popup.style.cssText = 'position:absolute; bottom:100px; right:12px; background:white; border-radius:10px; padding:12px; box-shadow:0 4px 20px rgba(0,0,0,0.15); z-index:200; min-width:180px;';

    const title = document.createElement('p');
    title.style.cssText = 'font-size:13px; color:#333; margin:0 0 8px; font-weight:600;';
    title.textContent = '选择要提前结束的方案：';
    popup.appendChild(title);

    const addOption = (label, schemeIndex, runId, style) => {
        const button = document.createElement('button');
        button.type = 'button';
        button.style.cssText = style;
        button.textContent = label;
        button.addEventListener('click', () => {
            popup.remove();
            if (schemeIndex !== undefined) pauseSimulation(schemeIndex, runId);
        });
        popup.appendChild(button);
    };

    const schemeStyle = 'display:block; width:100%; padding:8px 16px; margin:4px 0; border:1px solid #ef4444; border-radius:6px; background:white; color:#ef4444; cursor:pointer; font-size:14px;';
    runningEntries.forEach(info => addOption(
        `⏹️ 提前结束方案${info.schemeIndex} CFD`,
        info.schemeIndex,
        info.runId,
        schemeStyle
    ));
    addOption(
        '⏹️ 全部提前结束',
        null,
        null,
        'display:block; width:100%; padding:8px 16px; margin:4px 0; border:2px solid #dc2626; border-radius:6px; background:#dc2626; color:white; cursor:pointer; font-size:14px; font-weight:600;'
    );
    addOption(
        '取消',
        undefined,
        undefined,
        'display:block; width:100%; padding:6px 16px; margin:4px 0; border:1px solid #ccc; border-radius:6px; background:white; color:#666; cursor:pointer; font-size:13px;'
    );
    pauseBtn.parentElement.appendChild(popup);
}

// 隐藏求解UI
function hideSimulationSolveUI(
    runIdOrScheme = null,
    resetWorkspace = true,
    retainMonitor = false
) {
    const pauseBtn = document.getElementById('simulationPauseBtn');
    const placeholder = document.getElementById('galleryPlaceholder');

    const rawKey = String(runIdOrScheme || '').trim();
    const exactKey = /^cfx-[0-9a-f]{20}$/.test(rawKey) ? `monitor:${rawKey}` : rawKey;
    const parsedScheme = Number(runIdOrScheme);
    if (Object.prototype.hasOwnProperty.call(runningSolves, exactKey)) {
        delete runningSolves[exactKey];
        if (simulationRunsById[exactKey]) {
            simulationRunsById[exactKey].monitorStatus = retainMonitor ? 'ready' : 'stopped';
        }
    } else if (/^cfx-[0-9a-f]{20}$/.test(rawKey)) {
        for (const [key, info] of Object.entries(runningSolves)) {
            if (info.monitorId === rawKey) {
                delete runningSolves[key];
                if (simulationRunsById[key]) {
                    simulationRunsById[key].monitorStatus = retainMonitor ? 'ready' : 'stopped';
                }
            }
        }
    } else if (Number.isInteger(parsedScheme) && parsedScheme > 0) {
        for (const [key, info] of Object.entries(runningSolves)) {
            if (info.schemeIndex === parsedScheme) {
                delete runningSolves[key];
                if (simulationRunsById[key]) {
                    simulationRunsById[key].monitorStatus = retainMonitor ? 'ready' : 'stopped';
                }
            }
        }
    } else if (runIdOrScheme === null || runIdOrScheme === undefined || exactKey === '') {
        runningSolves = {};
        for (const run of Object.values(simulationRunsById)) {
            run.monitorStatus = retainMonitor ? 'ready' : 'stopped';
        }
    }

    if (hasRunningSimulationSolves()) {
        updateSimulationPauseButton();
        renderSimulationMonitorUI();
        return;
    }

    pauseBtn.classList.remove('active');
    pauseBtn.innerHTML = '<span>⏹️</span><span>提前结束</span>';
    pauseBtn.onclick = () => pauseSimulation(null);
    // 移除弹窗
    const popup = document.getElementById('pauseOptionsPopup');
    if (popup) popup.remove();

    if (resetWorkspace) {
        // 正常结束时恢复默认占位；错误事件紧随 solve_end 时保留明确错误。
        placeholder.innerHTML = `
            <span>📷</span>
            <p>可视化结果将在这里显示</p>
        `;
    }
    if (Object.keys(simulationRunsById).length > 0) renderSimulationRunCards();
}

// 显示交互式可视化界面（带按钮）
// vizType: 'cfd' (流场可视化) 或 'structural' (结构强度可视化)
function showInteractiveVisualizationUI(visualizationUrl, schemeIndex, vizType = 'cfd') {
    const placeholder = document.getElementById('galleryPlaceholder');
    const galleryImage = document.getElementById('galleryImage');
    const iframe = document.getElementById('interactiveFrame');
    const canvas = document.getElementById('threejsCanvas');
    const nav = document.getElementById('galleryNav');
    const badge = document.getElementById('galleryBadge');

    // 隐藏其他元素
    galleryImage.style.display = 'none';
    iframe.style.display = 'none';
    canvas.style.display = 'none';
    nav.style.display = 'none';
    badge.style.display = 'none';

    // 仅允许 HTTP(S) 或同源相对地址，拒绝 javascript:/data: 等协议。
    let fullUrl;
    try {
        const parsedUrl = new URL(String(visualizationUrl || ''), window.location.origin);
        if (!['http:', 'https:'].includes(parsedUrl.protocol)) {
            throw new Error('Unsupported visualization URL protocol');
        }
        fullUrl = parsedUrl.href;
    } catch (error) {
        console.error('[UI] 无效的可视化URL:', error);
        placeholder.textContent = '可视化链接无效';
        placeholder.style.display = 'flex';
        return;
    }

    // 根据可视化类型设置不同的文本和样式（使用 i18n）
    const isStructural = vizType === 'structural';
    const vizTitle = isStructural 
        ? (typeof t === 'function' ? t('structural_ready') : '结构强度可视化服务已就绪')
        : (typeof t === 'function' ? t('flowfield_ready') : '流场可视化服务已就绪');
    const buttonText = isStructural 
        ? (typeof t === 'function' ? t('open_stress') : '打开应力可视化')
        : (typeof t === 'function' ? t('open_flowfield') : '打开流场可视化');
    const helpTextZh = isStructural
        ? '支持：🖱️ 拖拽旋转 | 滚轮缩放 | 应力分布查看'
        : '支持：🖱️ 拖拽旋转 | 滚轮缩放 | 激波/泄漏流检测';
    const helpTextEn = isStructural
        ? 'Supports: 🖱️ Drag to rotate | Scroll to zoom | Stress distribution view'
        : 'Supports: 🖱️ Drag to rotate | Scroll to zoom | Shock/leakage flow detection';
    const helpText = (typeof I18N !== 'undefined' && I18N.currentLang === 'en') ? helpTextEn : helpTextZh;
    const schemeLabel = typeof t === 'function' ? t('scheme_n', {n: schemeIndex}) : `方案 ${schemeIndex}`;
    const clickHintZh = '点击按钮将在新窗口中打开完整可视化界面';
    const clickHintEn = 'Click button to open full visualization in new window';
    const clickHint = (typeof I18N !== 'undefined' && I18N.currentLang === 'en') ? clickHintEn : clickHintZh;
    const clickOpenZh = '点击按钮打开完整可视化界面';
    const clickOpenEn = 'Click button to open full visualization';
    const clickOpen = (typeof I18N !== 'undefined' && I18N.currentLang === 'en') ? clickOpenEn : clickOpenZh;
    const emoji = isStructural ? '🔧' : '🎯';
    const gradientColors = isStructural
        ? 'linear-gradient(135deg, #f093fb 0%, #f5576c 100%)'
        : 'linear-gradient(135deg, #667eea 0%, #764ba2 100%)';
    const shadowColor = isStructural
        ? 'rgba(240, 147, 251, 0.4)'
        : 'rgba(102, 126, 234, 0.4)';
    const shadowColorHover = isStructural
        ? 'rgba(240, 147, 251, 0.5)'
        : 'rgba(102, 126, 234, 0.5)';

    // 显示交互式可视化界面
    placeholder.innerHTML = `
        <div style="text-align: center; padding: 20px;">
            <span style="font-size: 64px; display: block; margin-bottom: 16px;">${emoji}</span>
            <p style="font-weight: 600; color: #1565c0; font-size: 18px; margin-bottom: 8px;">
                ${escapeHtml(vizTitle)}
            </p>
            <p style="font-size: 13px; color: #666; margin-bottom: 20px;">
                ${escapeHtml(schemeLabel)} - ${escapeHtml(clickOpen)}
            </p>
            <button id="openInteractiveVisualization" type="button"
                    style="background: ${gradientColors};
                           color: white;
                           border: none;
                           padding: 14px 32px;
                           font-size: 16px;
                           font-weight: 600;
                           border-radius: 12px;
                           cursor: pointer;
                           box-shadow: 0 4px 15px ${shadowColor};
                           transition: all 0.3s ease;
                           display: inline-flex;
                           align-items: center;
                           gap: 8px;"
                    >
                <span style="font-size: 20px;">🖱️</span>
                ${escapeHtml(buttonText)}
            </button>
            <p style="font-size: 11px; color: #999; margin-top: 16px;">
                ${escapeHtml(clickHint)}<br>
                ${escapeHtml(helpText)}
            </p>
        </div>
    `;
    placeholder.style.display = 'flex';
    placeholder.style.alignItems = 'center';
    placeholder.style.justifyContent = 'center';

    const openButton = document.getElementById('openInteractiveVisualization');
    if (openButton) {
        openButton.addEventListener('mouseenter', () => {
            openButton.style.transform = 'translateY(-2px)';
            openButton.style.boxShadow = `0 6px 20px ${shadowColorHover}`;
        });
        openButton.addEventListener('mouseleave', () => {
            openButton.style.transform = 'translateY(0)';
            openButton.style.boxShadow = `0 4px 15px ${shadowColor}`;
        });
        openButton.addEventListener('click', () => {
            const opened = window.open(fullUrl, '_blank', 'noopener,noreferrer');
            if (opened) opened.opener = null;
        });
    }

    // 更新标题
    const taskTitleZh = isStructural ? '结构强度分析完成' : '仿真可视化完成';
    const taskTitleEn = isStructural ? 'Structural Analysis Complete' : 'Simulation Visualization Complete';
    const taskTitle = (typeof I18N !== 'undefined' && I18N.currentLang === 'en') ? taskTitleEn : taskTitleZh;
    const galleryTitleZh = isStructural ? '应力3D可视化' : '流场3D可视化';
    const galleryTitleEn = isStructural ? 'Stress 3D Visualization' : 'Flow Field 3D Visualization';
    const galleryTitleText = (typeof I18N !== 'undefined' && I18N.currentLang === 'en') ? galleryTitleEn : galleryTitleZh;
    document.getElementById('imageTaskInfo').textContent = taskTitle;
    document.getElementById('galleryTitle').textContent = galleryTitleText;

    console.log('[UI] 显示交互式可视化按钮，类型:', vizType, '，URL:', fullUrl);
}

function showSimulationTerminalState(iconText, titleText, detailText, galleryTitleText) {
    const placeholder = document.getElementById('galleryPlaceholder');
    const galleryImage = document.getElementById('galleryImage');
    const iframe = document.getElementById('interactiveFrame');

    galleryImage.style.display = 'none';
    iframe.style.display = 'none';
    placeholder.replaceChildren();

    const icon = document.createElement('span');
    icon.style.fontSize = '48px';
    icon.textContent = iconText;
    placeholder.appendChild(icon);

    const title = document.createElement('p');
    title.style.fontWeight = '600';
    title.style.color = iconText === '⚠️' ? '#b45309' : '#2e7d32';
    title.textContent = titleText;
    placeholder.appendChild(title);

    const detail = document.createElement('p');
    detail.style.cssText = 'font-size:12px;color:#666;max-width:320px;text-align:center;';
    detail.textContent = detailText;
    placeholder.appendChild(detail);
    placeholder.style.display = 'flex';
    document.getElementById('imageTaskInfo').textContent = titleText;
    document.getElementById('galleryTitle').textContent = galleryTitleText;
}

// 根据实际目标和 Viewer 就绪事件显示仿真终态，禁止伪造“正在生成中”。
function showSimulationCompletionUI(targetTask, schemeIndex) {
    const isVisualizationTarget = ['cfd_visualization', 'structural_visualization'].includes(targetTask);
    const parsedScheme = Number(schemeIndex);
    const safeScheme = Number.isInteger(parsedScheme) && parsedScheme > 0 ? parsedScheme : 1;
    const interactiveByScheme = window.flowfieldInteractiveByScheme || {};
    const interactive = interactiveByScheme[safeScheme];
    const fallbackMatchesScheme = Number(window.flowfieldSchemeIndex || 1) === safeScheme;
    const interactiveUrl = interactive?.visualizationUrl || (
        fallbackMatchesScheme ? window.flowfieldInteractiveHtml : null
    );
    if (isVisualizationTarget && interactiveUrl) {
        const vizType = interactive?.vizType || window.flowfieldVizType || (
            targetTask === 'structural_visualization' ? 'structural' : 'cfd'
        );
        showInteractiveVisualizationUI(interactiveUrl, safeScheme, vizType);
        return;
    }

    if (targetTask === 'post') {
        showSimulationTerminalState(
            '✅',
            'CFD后处理完成',
            '性能与流场数据已导出；本次任务未请求交互式流场可视化。',
            'CFD后处理结果'
        );
    } else if (targetTask === 'solve') {
        showSimulationTerminalState(
            '✅',
            'CFD求解完成',
            '本次任务尚未执行后处理与流场可视化。',
            'CFD求解结果'
        );
    } else if (isVisualizationTarget) {
        showSimulationTerminalState(
            '⚠️',
            '交互式可视化不可用',
            '仿真流程已结束，但未收到当前任务的 Viewer 就绪地址。',
            '可视化服务状态'
        );
    } else {
        showSimulationTerminalState(
            '✅',
            '仿真阶段完成',
            `本次流程已执行到 ${targetTask || '指定阶段'}。`,
            '仿真结果'
        );
    }
}

function showSimulationFailureState(message) {
    showSimulationTerminalState(
        '⚠️',
        '仿真流程未完成',
        message || '请查看任务日志了解详细原因。',
        '仿真错误'
    );
}

function collectSimulationStopTargets(schemeIndex, runId) {
    const requestedKey = String(runId || '').trim();
    let entries = Object.entries(runningSolves).filter(([, info]) => (
        ['cfd', 'characteristic'].includes(String(info.analysisType || 'cfd'))
    ));
    if (requestedKey && Object.prototype.hasOwnProperty.call(runningSolves, requestedKey)) {
        entries = [[requestedKey, runningSolves[requestedKey]]];
    } else if (/^r_[0-9a-f]{16}$/.test(requestedKey)) {
        entries = entries.filter(([, info]) => info.persistentRunId === requestedKey);
    } else if (schemeIndex) {
        entries = entries.filter(([, info]) => info.schemeIndex === schemeIndex);
    }
    const targets = entries.map(([key, info]) => ({
        key,
        persistentRunId: /^r_[0-9a-f]{16}$/.test(String(info.persistentRunId || ''))
            ? info.persistentRunId
            : /^r_[0-9a-f]{16}$/.test(String(info.runId || ''))
                ? info.runId
                : '',
        monitorId: String(
            info.monitorId
            || (/^monitor:cfx-[0-9a-f]{20}$/.test(key) ? key.slice('monitor:'.length) : '')
        ),
        schemeIndex: Number(info.schemeIndex) || schemeIndex || null,
        analysisType: String(info.analysisType || ''),
        stopConfirmTimeoutSeconds: Number(info.stopConfirmTimeoutSeconds || 60),
        resolved: false
    }));
    if (targets.length === 0) {
        targets.push({
            key: '',
            persistentRunId: /^r_[0-9a-f]{16}$/.test(requestedKey) ? requestedKey : '',
            monitorId: /^monitor:cfx-[0-9a-f]{20}$/.test(requestedKey)
                ? requestedKey.slice('monitor:'.length)
                : '',
            schemeIndex: schemeIndex || null,
            analysisType: '',
            stopConfirmTimeoutSeconds: 60,
            resolved: false
        });
    }
    return targets;
}

function markSimulationStopTargets(targets, stopStatus) {
    for (const target of targets) {
        const tracked = target.key ? runningSolves[target.key] : null;
        if (tracked) {
            tracked.stopping = stopStatus === 'stopping';
        }
        const run = target.key ? simulationRunsById[target.key] : null;
        if (run) {
            run.stopStatus = stopStatus;
            run.stopConfirmTimeoutSeconds = Number(
                target.stopConfirmTimeoutSeconds
                || run.stopConfirmTimeoutSeconds
                || 60
            );
        }
    }
    if (hasRunningSimulationSolves()) updateSimulationPauseButton();
    renderSimulationMonitorUI();
}

function simulationRunsMatchingStopTarget(items, target) {
    let runs = Array.isArray(items) ? items : [];
    if (target.persistentRunId) {
        return runs.filter(item => String(item.run_id || '') === target.persistentRunId);
    }
    if (target.monitorId) {
        runs = runs.filter(item => String(item.monitor_id || '') === target.monitorId);
    }
    return runs.filter(item => {
        const itemScheme = Number(item.scheme_index);
        if (target.schemeIndex && itemScheme !== target.schemeIndex) return false;
        const analysisType = String(item.analysis_type || '');
        if (target.analysisType && analysisType !== target.analysisType) return false;
        return ['cfd', 'characteristic'].includes(analysisType);
    });
}

function bindSimulationStopTargetToProjection(target, item) {
    const persistentRunId = String(item?.run_id || '').trim();
    if (!/^r_[0-9a-f]{16}$/.test(persistentRunId)) return null;
    const run = upsertSimulationRun(
        {
            ...item,
            run_id: persistentRunId,
            monitor_id: item.monitor_id || target.monitorId,
            analysis_type: item.analysis_type || target.analysisType,
            scheme_index: item.scheme_index || target.schemeIndex
        },
        {}
    );
    target.key = run.runId;
    target.persistentRunId = persistentRunId;
    target.monitorId = run.monitorId;
    target.schemeIndex = run.schemeIndex;
    target.analysisType = run.analysisType;
    return run;
}

function projectPersistedSimulationStop(target, item) {
    const boundRun = bindSimulationStopTargetToProjection(target, item);
    const run = boundRun || (target.key ? simulationRunsById[target.key] : null);
    if (!run) return null;
    const persistedStopStatus = String(item.stop?.status || '');
    const stopStatus = (
        persistedStopStatus === 'idle'
        && run.stopStatus === 'stopping'
    )
        ? run.stopStatus
        : persistedStopStatus;
    run.computationStatus = String(item.computation?.status || run.computationStatus || '');
    run.monitorStatus = String(item.monitor?.status || run.monitorStatus || 'stopped');
    run.monitorUrl = safeExternalHttpUrl(item.monitor?.url);
    run.monitorPort = item.monitor?.port || null;
    run.monitorActivateUrl = safeMonitorActivationPath(item.monitor?.activate_url);
    run.monitorReplayAvailable = Boolean(item.monitor?.replay_available);
    run.stopStatus = stopStatus;
    run.stopState = String(item.stop?.state || '');
    run.stopMessage = String(item.stop?.message || '');
    run.stopMode = String(item.stop?.mode || '');
    run.stopUsable = item.stop?.usable;
    run.resultFileValid = item.stop?.result_file_valid;
    run.stopConfirmTimeoutSeconds = Number(
        item.stop?.stop_confirm_timeout_seconds
        || run.stopConfirmTimeoutSeconds
        || 60
    );
    target.stopConfirmTimeoutSeconds = run.stopConfirmTimeoutSeconds;
    run.viewerStatus = String(item.presentation?.status || run.viewerStatus || 'none');
    run.artifactId = String(item.presentation?.artifact_id || run.artifactId || '');
    run.visualizationUrl = safeExternalHttpUrl(item.presentation?.visualization_url)
        || run.visualizationUrl;
    run.retryable = Boolean(item.presentation?.retryable);
    run.presentationMessage = String(
        item.presentation?.message || run.presentationMessage || ''
    );

    const tracked = runningSolves[run.runId];
    if (tracked) {
        if (
            stopStatus === 'confirmed'
            || SIMULATION_TERMINAL_STATUSES.has(run.computationStatus)
        ) {
            delete runningSolves[run.runId];
        } else {
            tracked.stopping = ['stopping', 'failed'].includes(stopStatus);
            tracked.persistentRunId = run.persistentRunId;
            tracked.monitorId = run.monitorId;
            tracked.stopConfirmTimeoutSeconds = run.stopConfirmTimeoutSeconds;
        }
    }
    return run;
}

function finishConfirmedSimulationStop(target, matches) {
    const latest = matches[0] || {};
    const terminalStatus = String(latest.computation?.status || '');
    const run = projectPersistedSimulationStop(target, latest);
    if (target.key && Object.prototype.hasOwnProperty.call(runningSolves, target.key)) {
        // 始终按快照中的精确 key 删除，不能按方案误删仍在运行的其他项。
        if (terminalStatus === 'partial') {
            hideSimulationSolveUI(target.key, false, true);
        } else {
            hideSimulationSolveUI(target.key, false);
        }
    }
    target.outcomeMessage = simulationStopOutcomeText(run);
    target.resolved = true;
    renderSimulationRunCards();
}

function restoreSimulationStopRetry(targets, stopStatus = 'unconfirmed') {
    const unresolved = targets.filter(target => !target.resolved);
    markSimulationStopTargets(unresolved, stopStatus);
    const pauseBtn = document.getElementById('simulationPauseBtn');
    if (!hasRunningSimulationSolves() && pauseBtn) {
        pauseBtn.disabled = false;
        pauseBtn.classList.remove('active');
        pauseBtn.innerHTML = '<span>⏹️</span><span>提前结束</span>';
        pauseBtn.onclick = () => pauseSimulation(null);
    }
}

function waitForSimulationStopPoll(delayMs = SIMULATION_STOP_POLL_INTERVAL_MS) {
    return new Promise(resolve => window.setTimeout(resolve, delayMs));
}

async function fetchPersistedSimulationRuns(requestedSessionId) {
    const controller = new AbortController();
    const abortTimer = window.setTimeout(
        () => controller.abort(),
        SIMULATION_STATUS_REQUEST_TIMEOUT_MS
    );
    try {
        const response = await fetch(
            `/api/sessions/${encodeURIComponent(requestedSessionId)}/simulation-runs`,
            {
                headers: {'Accept': 'application/json'},
                signal: controller.signal
            }
        );
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const payload = await response.json();
        return Array.isArray(payload.simulation_runs) ? payload.simulation_runs : [];
    } finally {
        window.clearTimeout(abortTimer);
    }
}

async function hydrateSimulationStopTargets(targets, requestedSessionId) {
    if (targets.every(target => target.persistentRunId)) return;
    const items = await fetchPersistedSimulationRuns(requestedSessionId);
    for (const target of targets.filter(item => !item.persistentRunId)) {
        const matches = simulationRunsMatchingStopTarget(items, target);
        const activeMatches = matches.filter(item => (
            item.computation?.status === 'running'
            || String(item.stop?.status || '') === 'stopping'
        ));
        const candidates = activeMatches.length > 0 ? activeMatches : matches;
        if (candidates.length === 1) {
            bindSimulationStopTargetToProjection(target, candidates[0]);
        }
    }
}

async function waitForAcceptedSimulationStops(
    targets,
    label,
    requestedSessionId,
    requestedGeneration
) {
    while (targets.some(target => !target.resolved)) {
        await waitForSimulationStopPoll();
        if (!isCurrentVisualizationView(requestedSessionId, requestedGeneration)) return;
        try {
            const items = await fetchPersistedSimulationRuns(requestedSessionId);
            if (!isCurrentVisualizationView(requestedSessionId, requestedGeneration)) return;
            for (const target of targets.filter(item => !item.resolved)) {
                const matches = simulationRunsMatchingStopTarget(
                    items,
                    target
                );
                if (matches.length !== 1) continue;
                const latest = matches[0];
                projectPersistedSimulationStop(target, latest);
                if (SIMULATION_TERMINAL_STATUSES.has(
                    String(latest.computation?.status || '')
                )) {
                    finishConfirmedSimulationStop(target, matches);
                }
            }
            if (targets.some(target => !target.resolved)) {
                updateSimulationPauseButton();
                renderSimulationRunCards();
            }
        } catch (error) {
            console.warn('[Simulation] 查询提前结束状态失败，将继续等待:', error);
        }
    }

    const outcomes = [...new Set(
        targets.map(target => target.outcomeMessage).filter(Boolean)
    )];
    addMessage(
        'assistant',
        `${outcomes.some(message => message.includes('失败')) ? '❌' : '✅'} `
        + `${label}：${outcomes.join('；') || '已进入最终状态'}。`
    );
}

function ensureSimulationStopPolling(
    target,
    label,
    requestedSessionId,
    requestedGeneration = visualizationViewGeneration
) {
    const pollKey = String(target.persistentRunId || target.key || '').trim();
    if (!pollKey || simulationStopPolls.has(pollKey)) return;
    const promise = waitForAcceptedSimulationStops(
        [target],
        label,
        requestedSessionId,
        requestedGeneration
    );
    simulationStopPolls.set(pollKey, promise);
    void promise.finally(() => {
        if (simulationStopPolls.get(pollKey) === promise) {
            simulationStopPolls.delete(pollKey);
        }
    });
}

// 提前结束仿真求解（支持按方案或显式批量操作）
async function pauseSimulation(schemeIndex, runId = null) {
    const parsedScheme = Number(schemeIndex);
    const safeSchemeIndex = Number.isInteger(parsedScheme) && parsedScheme > 0 ? parsedScheme : null;
    const label = safeSchemeIndex ? `方案${safeSchemeIndex}` : '全部';
    const requestedSessionId = sessionId;
    const requestedGeneration = visualizationViewGeneration;
    const stopTargets = collectSimulationStopTargets(safeSchemeIndex, runId);
    console.log(`[Simulation] 用户请求提前结束: ${label}`);

    const pauseBtn = document.getElementById('simulationPauseBtn');
    const placeholder = document.getElementById('galleryPlaceholder');
    pauseBtn.disabled = true;
    pauseBtn.innerHTML = `<span>⏳</span><span>正在提前结束${label}...</span>`;

    // 更新提示信息
    placeholder.innerHTML = `
        <span style="font-size: 48px;">⏳</span>
        <p style="font-weight: 600; color: #ff9800;">正在提前结束${label} CFD...</p>
        <p style="font-size: 13px; color: #666; max-width: 280px; text-align: center;">
            正在请求求解器安全保存当前结果<br>
            请耐心等待，不要关闭窗口
        </p>
    `;

    try {
        await hydrateSimulationStopTargets(stopTargets, requestedSessionId);
        if (!isCurrentVisualizationView(requestedSessionId, requestedGeneration)) return;
        if (
            stopTargets.length === 1
            && (runId || safeSchemeIndex)
            && !stopTargets[0].persistentRunId
        ) {
            throw new Error('无法唯一确认目标运行，未发送提前结束请求');
        }
        const body = {session_id: requestedSessionId};
        if (safeSchemeIndex) body.scheme_index = safeSchemeIndex;
        const persistentRunId = stopTargets.length === 1
            ? stopTargets[0].persistentRunId
            : '';
        if (persistentRunId) body.run_id = persistentRunId;
        const response = await fetch('/api/simulation/stop', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body)
        });

        const result = await response.json();
        if (!isCurrentVisualizationView(requestedSessionId, requestedGeneration)) return;
        console.log('[Simulation] 提前结束响应:', result);

        if (
            response.status === 202
            && result.status === 'accepted'
            && Number(result.matched_stop_handles) > 0
        ) {
            const stopConfirmTimeoutSeconds = Number(
                result.stop_confirm_timeout_seconds || 60
            );
            for (const target of stopTargets) {
                target.stopConfirmTimeoutSeconds = stopConfirmTimeoutSeconds;
            }
            markSimulationStopTargets(stopTargets, 'stopping');
            addMessage(
                'assistant',
                `⏳ 正在安全停止 CFX；若 ${stopConfirmTimeoutSeconds} 秒内未退出，`
                + '将自动强制终止。'
            );
            for (const target of stopTargets) {
                ensureSimulationStopPolling(
                    target,
                    safeSchemeIndex ? label : `方案${target.schemeIndex || ''}`,
                    requestedSessionId,
                    requestedGeneration
                );
            }
        } else {
            restoreSimulationStopRetry(stopTargets, '');
            const prefix = response.status === 409 && result.status === 'idle'
                ? '当前没有匹配的活动求解'
                : '提前结束请求发送失败';
            addMessage('assistant', `⚠️ ${prefix}：${result.message || '未知错误'}`);
        }
    } catch (e) {
        if (!isCurrentVisualizationView(requestedSessionId, requestedGeneration)) return;
        console.error('[Simulation] 提前结束失败:', e);
        restoreSimulationStopRetry(stopTargets, '');
        addMessage('assistant', '❌ 提前结束请求发送失败：' + e.message);
    }
}

// 下一张图片
function nextImage() {
    if (currentImageIndex < galleryImages.length - 1) {
        currentImageIndex++;
        updateGalleryDisplay();
    }
}

// 键盘左右键切换图片
document.addEventListener('keydown', function(e) {
    if (galleryImages.length > 1) {
        if (e.key === 'ArrowLeft') {
            prevImage();
        } else if (e.key === 'ArrowRight') {
            nextImage();
        }
    }
});

// ==================== Three.js 3D交互相关函数 ====================

// 更新3D切换按钮状态
function update3DToggleButton() {
    const btn = document.getElementById('viewToggleBtn');
    const icon = document.getElementById('viewToggleIcon');
    const text = document.getElementById('viewToggleText');

    if (is3DMode) {
        btn.classList.add('active');
        icon.textContent = '🖼️';
        text.textContent = '2D图片';
    } else {
        btn.classList.remove('active');
        icon.textContent = '🎲';
        const isEn3D = (typeof I18N !== 'undefined' && I18N.currentLang === 'en');
        text.textContent = isEn3D ? '3D Interactive' : '3D交互';
    }
}

// 切换2D/3D视图
function toggleView() {
    if (is3DMode) {
        exit3DMode();
    } else {
        enter3DMode();
    }
    updateGalleryDisplay();
}

function validateBlade3DData(data) {
    if (!data || typeof data !== 'object' || Array.isArray(data)) {
        throw new Error('3D 数据必须是对象');
    }
    if (data.format === 'advanced') {
        if (!Array.isArray(data.blades) || data.blades.length === 0) {
            throw new Error('高级 3D 数据缺少 blades');
        }
    } else if (data.blade_surface !== undefined) {
        if (!data.blade_surface || !Array.isArray(data.blade_surface.x)) {
            throw new Error('3D 数据中的 blade_surface 无效');
        }
    } else if (
        !data.upper_surface
        || !data.lower_surface
        || !Array.isArray(data.upper_surface.x)
        || !Array.isArray(data.lower_surface.x)
    ) {
        throw new Error('3D 数据缺少有效叶片曲面');
    }
}

function disposeThreeObject(root) {
    if (!root) return;
    root.traverse?.((child) => {
        child.geometry?.dispose?.();
        const materials = Array.isArray(child.material) ? child.material : [child.material];
        for (const material of materials.filter(Boolean)) {
            for (const value of Object.values(material)) {
                if (value?.isTexture) value.dispose();
            }
            material.dispose?.();
        }
    });
}

function stopThreeRuntime() {
    if (threeAnimationId !== null) {
        cancelAnimationFrame(threeAnimationId);
        threeAnimationId = null;
    }
    window.removeEventListener('resize', onWindowResize3D);
}

// 进入3D模式
async function enter3DMode() {
    if (!current3DJsonPath) return;

    const requestedSessionId = sessionId;
    const requestedGeneration = visualizationViewGeneration;
    const requestedJsonPath = current3DJsonPath;
    is3DMode = true;
    const canvas = document.getElementById('threejsCanvas');
    const hint = document.getElementById('threejsHint');

    try {
        // 加载3D数据
        const response = await fetch(requestedJsonPath);
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const data = await response.json();
        if (!isCurrentVisualizationView(requestedSessionId, requestedGeneration)) return;
        validateBlade3DData(data);

        // 初始化Three.js场景
        initThreeJS(canvas, data);

        // 显示操作提示
        hint.classList.add('show');
        setTimeout(() => hint.classList.remove('show'), 3000);

        console.log('[3D] 进入3D交互模式');
    } catch (error) {
        if (!isCurrentVisualizationView(requestedSessionId, requestedGeneration)) return;
        console.error('[3D] 加载3D数据失败:', error);
        is3DMode = false;
        const canvas = document.getElementById('threejsCanvas');
        if (canvas) canvas.style.display = 'none';
        updateGalleryDisplay();
        alert('加载3D数据失败，请重试');
    }
}

// 退出3D模式
function exit3DMode() {
    is3DMode = false;
    stopThreeRuntime();

    // 清理Three.js资源
    if (threeControls) {
        threeControls.dispose();
        threeControls = null;
    }
    disposeThreeObject(threeScene);
    if (threeRenderer) {
        threeRenderer.renderLists?.dispose?.();
        threeRenderer.dispose();
        threeRenderer = null;
    }
    threeModelGroup = null;
    threeScene = null;
    threeCamera = null;

    const canvas = document.getElementById('threejsCanvas');
    if (canvas) canvas.style.display = 'none';

    console.log('[3D] 退出3D交互模式');
}

// 🔧 重新加载3D模型（在3D模式下切换图片时调用）
async function reload3DModel(jsonPath) {
    if (!threeScene) {
        console.log('[3D] 场景未初始化，调用enter3DMode');
        current3DJsonPath = jsonPath;
        await enter3DMode();
        return;
    }

    let candidateGroup = null;
    const requestedSessionId = sessionId;
    const requestedGeneration = visualizationViewGeneration;
    const activeScene = threeScene;
    const cameraPosition = threeCamera?.position.clone();
    const controlsTarget = threeControls?.target.clone();
    try {
        console.log('[3D] 开始重新加载3D模型:', jsonPath);
        const response = await fetch(jsonPath);
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const data = await response.json();
        if (!isCurrentVisualizationView(requestedSessionId, requestedGeneration)) return;
        validateBlade3DData(data);

        // 先在临时模型组中完整构建，成功后才替换当前模型。
        candidateGroup = new THREE.Group();
        threeScene = candidateGroup;
        createBladeGeometry(data);
        threeScene = activeScene;
        if (threeModelGroup) {
            activeScene.remove(threeModelGroup);
            disposeThreeObject(threeModelGroup);
        }
        threeModelGroup = candidateGroup;
        activeScene.add(candidateGroup);
        candidateGroup = null;

        // 显示加载提示
        const hint = document.getElementById('threejsHint');
        if (hint) {
            hint.textContent = '✅ 已切换到新方案';
            hint.classList.add('show');
            setTimeout(() => {
                hint.textContent = '🖱️ 拖拽旋转 | 滚轮缩放 | 右键平移';
                hint.classList.remove('show');
            }, 1500);
        }

        console.log('[3D] 3D模型重新加载完成');
    } catch (error) {
        if (!isCurrentVisualizationView(requestedSessionId, requestedGeneration)) {
            disposeThreeObject(candidateGroup);
            return;
        }
        threeScene = activeScene;
        disposeThreeObject(candidateGroup);
        if (cameraPosition && threeCamera) threeCamera.position.copy(cameraPosition);
        if (controlsTarget && threeControls) {
            threeControls.target.copy(controlsTarget);
            threeControls.update();
        }
        console.error('[3D] 重新加载3D模型失败:', error);
    }
}

// 初始化Three.js场景
function initThreeJS(canvas, bladeData) {
    const container = document.getElementById('galleryContainer');
    if (!container || !canvas) throw new Error('3D 容器未就绪');
    const width = container.clientWidth - 30;
    const height = container.clientHeight - 30;
    if (width <= 0 || height <= 0) throw new Error('3D 容器尺寸无效');
    validateBlade3DData(bladeData);

    const previous = {
        scene: threeScene,
        camera: threeCamera,
        renderer: threeRenderer,
        controls: threeControls,
        modelGroup: threeModelGroup
    };
    let candidateScene = null;
    let candidateCamera = null;
    let candidateRenderer = null;
    let candidateControls = null;
    let candidateModel = null;
    try {
        candidateScene = new THREE.Scene();
        candidateScene.background = new THREE.Color(0xf5f5f5);
        candidateCamera = new THREE.PerspectiveCamera(45, width / height, 0.01, 100);
        candidateCamera.position.set(0.5, 0.3, 0.6);
        candidateRenderer = new THREE.WebGLRenderer({canvas, antialias: true});
        candidateRenderer.setSize(width, height);
        candidateRenderer.setPixelRatio(window.devicePixelRatio);
        candidateControls = new THREE.OrbitControls(
            candidateCamera,
            candidateRenderer.domElement
        );
        candidateControls.enableDamping = true;
        candidateControls.dampingFactor = 0.05;
        candidateControls.screenSpacePanning = true;
        candidateControls.minDistance = 0.1;
        candidateControls.maxDistance = 3;

        candidateScene.add(new THREE.AmbientLight(0xffffff, 0.6));
        const directionalLight = new THREE.DirectionalLight(0xffffff, 0.8);
        directionalLight.position.set(1, 1, 1);
        candidateScene.add(directionalLight);
        const directionalLight2 = new THREE.DirectionalLight(0xffffff, 0.4);
        directionalLight2.position.set(-1, -1, -1);
        candidateScene.add(directionalLight2);

        // 旧几何构造器读取全局对象；临时绑定到候选事务，异常时完整回滚。
        threeCamera = candidateCamera;
        threeRenderer = candidateRenderer;
        threeControls = candidateControls;
        candidateModel = new THREE.Group();
        threeScene = candidateModel;
        createBladeGeometry(bladeData);
        candidateScene.add(candidateModel);
        const axesHelper = new THREE.AxesHelper(0.3);
        candidateScene.add(axesHelper);
        const gridHelper = new THREE.GridHelper(1, 10, 0xcccccc, 0xeeeeee);
        gridHelper.rotation.x = Math.PI / 2;
        candidateScene.add(gridHelper);
    } catch (error) {
        disposeThreeObject(candidateModel || candidateScene);
        candidateControls?.dispose?.();
        candidateRenderer?.renderLists?.dispose?.();
        candidateRenderer?.dispose?.();
        threeScene = previous.scene;
        threeCamera = previous.camera;
        threeRenderer = previous.renderer;
        threeControls = previous.controls;
        threeModelGroup = previous.modelGroup;
        throw error;
    }

    stopThreeRuntime();
    previous.controls?.dispose?.();
    disposeThreeObject(previous.scene);
    previous.renderer?.renderLists?.dispose?.();
    previous.renderer?.dispose?.();
    threeScene = candidateScene;
    threeCamera = candidateCamera;
    threeRenderer = candidateRenderer;
    threeControls = candidateControls;
    threeModelGroup = candidateModel;
    animate3D();
    window.addEventListener('resize', onWindowResize3D);
}

// 创建叶片几何体（兼容三种数据格式）
function createBladeGeometry(data) {
    // 检测数据格式
    if (data.format === 'advanced') {
        // 高级格式：完整叶片阵列 + 轮毂 + 机匣（来自 Plot_blade.py）
        createAdvancedBladeGeometry(data);
    } else if (data.blade_surface !== undefined) {
        // 旧的 dat 格式：单个叶片曲面
        createBladeGeometryFromDat(data);
    } else {
        // 最初格式：上下表面（来自参数计算）
        createBladeGeometryFromParams(data);
    }
}

// 高级格式：完整叶片阵列 + 轮毂 + 机匣（与 2D 图片一致）
function createAdvancedBladeGeometry(data) {
    const blades = data.blades;
    const hub = data.hub;
    const shroud = data.shroud;
    const numBlades = blades.length;

    console.log('[3D] 高级格式数据:', {numBlades, hasHub: !!hub, hasShroud: !!shroud});

    // 计算所有数据的范围和中心（用于居中和缩放）
    let minX = Infinity, maxX = -Infinity;
    let minY = Infinity, maxY = -Infinity;
    let minZ = Infinity, maxZ = -Infinity;
    let sumX = 0, sumY = 0, sumZ = 0;
    let pointCount = 0;

    // 遍历所有叶片
    blades.forEach(blade => {
        for (let i = 0; i < blade.x.length; i++) {
            for (let j = 0; j < blade.x[i].length; j++) {
                const x = blade.x[i][j], y = blade.y[i][j], z = blade.z[i][j];
                sumX += x; sumY += y; sumZ += z; pointCount++;
                minX = Math.min(minX, x); maxX = Math.max(maxX, x);
                minY = Math.min(minY, y); maxY = Math.max(maxY, y);
                minZ = Math.min(minZ, z); maxZ = Math.max(maxZ, z);
            }
        }
    });

    // 包括轮毂和机匣的范围
    [hub, shroud].forEach(surface => {
        if (surface) {
            for (let i = 0; i < surface.x.length; i++) {
                for (let j = 0; j < surface.x[i].length; j++) {
                    const x = surface.x[i][j], y = surface.y[i][j], z = surface.z[i][j];
                    minX = Math.min(minX, x); maxX = Math.max(maxX, x);
                    minY = Math.min(minY, y); maxY = Math.max(maxY, y);
                    minZ = Math.min(minZ, z); maxZ = Math.max(maxZ, z);
                }
            }
        }
    });

    const centerX = sumX / pointCount;
    const centerY = sumY / pointCount;
    const centerZ = sumZ / pointCount;

    // 计算缩放因子
    const rangeX = maxX - minX;
    const rangeY = maxY - minY;
    const rangeZ = maxZ - minZ;
    const maxRange = Math.max(rangeX, rangeY, rangeZ);
    const scale = 1.2 / maxRange;  // 稍大一些以便查看

    console.log('[3D] 数据范围:', {rangeX, rangeY, rangeZ, scale});

    // 创建所有叶片
    const bladeMaterial = new THREE.MeshPhongMaterial({
        color: 0xBCC6CC,  // 金属银色
        side: THREE.DoubleSide,
        shininess: 100,
        transparent: true,
        opacity: 0.85,
        specular: 0x666666
    });

    blades.forEach((blade, index) => {
        const bladeGeom = createSurfaceGeometry(blade, centerX, centerY, centerZ, scale);
        const bladeMesh = new THREE.Mesh(bladeGeom, bladeMaterial.clone());
        threeScene.add(bladeMesh);
    });

    // 创建轮毂（如果有）
    if (hub) {
        const hubGeom = createSurfaceGeometry(hub, centerX, centerY, centerZ, scale, true);  // ✅ 圆柱形表面
        const hubMaterial = new THREE.MeshPhongMaterial({
            color: 0x708090,  // 石板灰（与 STYLE_CONFIG 一致）
            side: THREE.DoubleSide,
            shininess: 80,
            transparent: true,
            opacity: 1.0,
            specular: 0x444444
        });
        const hubMesh = new THREE.Mesh(hubGeom, hubMaterial);
        threeScene.add(hubMesh);
    }

    // 创建机匣（如果有）- 使用线框显示
    if (shroud) {
        const shroudGeom = createSurfaceGeometry(shroud, centerX, centerY, centerZ, scale, true);  // ✅ 圆柱形表面
        const shroudMaterial = new THREE.MeshPhongMaterial({
            color: 0x2C3E50,  // 深蓝灰
            side: THREE.DoubleSide,
            shininess: 60,
            transparent: true,
            opacity: 0.15,  // 半透明
            specular: 0x333333
        });
        const shroudMesh = new THREE.Mesh(shroudGeom, shroudMaterial);
        threeScene.add(shroudMesh);

        // 添加线框
        const wireframe = new THREE.LineSegments(
            new THREE.WireframeGeometry(shroudGeom),
            new THREE.LineBasicMaterial({ color: 0x000000, opacity: 0.2, transparent: true })
        );
        threeScene.add(wireframe);
    }

    // 设置相机位置（斜上方视角）
    threeCamera.position.set(1.5, 1.0, 1.5);
    threeControls.target.set(0, 0, 0);
    threeControls.update();
}

// 旧格式：从21维参数计算的上下表面
function createBladeGeometryFromParams(data) {
    const upperSurface = data.upper_surface;
    const lowerSurface = data.lower_surface;

    // 计算中心点用于居中显示
    let centerX = 0, centerY = 0, centerZ = 0;
    let pointCount = 0;

    for (let i = 0; i < upperSurface.x.length; i++) {
        for (let j = 0; j < upperSurface.x[i].length; j++) {
            centerX += upperSurface.x[i][j];
            centerY += upperSurface.y[i][j];
            centerZ += upperSurface.z[i][j];
            pointCount++;
        }
    }

    centerX /= pointCount;
    centerY /= pointCount;
    centerZ /= pointCount;

    // 创建上表面
    const upperGeom = createSurfaceGeometry(upperSurface, centerX, centerY, centerZ, 1.0);
    const upperMaterial = new THREE.MeshPhongMaterial({
        color: 0x4169E1,  // 皇家蓝
        side: THREE.DoubleSide,
        shininess: 80,
        transparent: true,
        opacity: 0.85
    });
    const upperMesh = new THREE.Mesh(upperGeom, upperMaterial);
    threeScene.add(upperMesh);

    // 创建下表面
    const lowerGeom = createSurfaceGeometry(lowerSurface, centerX, centerY, centerZ, 1.0);
    const lowerMaterial = new THREE.MeshPhongMaterial({
        color: 0x32CD32,  // 酸橙绿
        side: THREE.DoubleSide,
        shininess: 80,
        transparent: true,
        opacity: 0.75
    });
    const lowerMesh = new THREE.Mesh(lowerGeom, lowerMaterial);
    threeScene.add(lowerMesh);

    // 添加线框显示边缘
    const upperWireframe = new THREE.LineSegments(
        new THREE.WireframeGeometry(upperGeom),
        new THREE.LineBasicMaterial({ color: 0x1a1a6e, opacity: 0.3, transparent: true })
    );
    threeScene.add(upperWireframe);

    // 设置相机目标点
    threeControls.target.set(0, 0, 0);
    threeControls.update();
}

// 旧的 dat 格式：从 dat 文件读取的单个叶片几何
function createBladeGeometryFromDat(data) {
    const bladeSurface = data.blade_surface;

    // 计算中心点和范围用于居中和缩放
    let minX = Infinity, maxX = -Infinity;
    let minY = Infinity, maxY = -Infinity;
    let minZ = Infinity, maxZ = -Infinity;
    let centerX = 0, centerY = 0, centerZ = 0;
    let pointCount = 0;

    for (let i = 0; i < bladeSurface.x.length; i++) {
        for (let j = 0; j < bladeSurface.x[i].length; j++) {
            const x = bladeSurface.x[i][j];
            const y = bladeSurface.y[i][j];
            const z = bladeSurface.z[i][j];

            centerX += x;
            centerY += y;
            centerZ += z;
            pointCount++;

            minX = Math.min(minX, x);
            maxX = Math.max(maxX, x);
            minY = Math.min(minY, y);
            maxY = Math.max(maxY, y);
            minZ = Math.min(minZ, z);
            maxZ = Math.max(maxZ, z);
        }
    }

    centerX /= pointCount;
    centerY /= pointCount;
    centerZ /= pointCount;

    // 计算缩放因子，使模型适合视图（目标大小约0.5）
    const rangeX = maxX - minX;
    const rangeY = maxY - minY;
    const rangeZ = maxZ - minZ;
    const maxRange = Math.max(rangeX, rangeY, rangeZ);
    const scale = 0.5 / maxRange;

    console.log('[3D] dat文件数据范围:', {rangeX, rangeY, rangeZ, scale});

    // 创建叶片曲面
    const bladeGeom = createSurfaceGeometry(bladeSurface, centerX, centerY, centerZ, scale);
    const bladeMaterial = new THREE.MeshPhongMaterial({
        color: 0xBCC6CC,  // 金属银色（与 Plot_blade.py 一致）
        side: THREE.DoubleSide,
        shininess: 100,
        transparent: true,
        opacity: 0.9,
        specular: 0x444444
    });
    const bladeMesh = new THREE.Mesh(bladeGeom, bladeMaterial);
    threeScene.add(bladeMesh);

    // 添加线框
    const wireframe = new THREE.LineSegments(
        new THREE.WireframeGeometry(bladeGeom),
        new THREE.LineBasicMaterial({ color: 0x333333, opacity: 0.2, transparent: true })
    );
    threeScene.add(wireframe);

    // 设置相机位置和目标
    threeCamera.position.set(0.8, 0.5, 0.8);
    threeControls.target.set(0, 0, 0);
    threeControls.update();
}

// 创建曲面几何体（支持缩放）
function createSurfaceGeometry(surface, cx, cy, cz, scale = 1.0, isCylindrical = false) {
    const rows = surface.x.length;
    const cols = surface.x[0].length;

    const geometry = new THREE.BufferGeometry();
    const vertices = [];
    const indices = [];

    // 创建顶点（居中并缩放）
    for (let i = 0; i < rows; i++) {
        for (let j = 0; j < cols; j++) {
            vertices.push(
                (surface.x[i][j] - cx) * scale,
                (surface.y[i][j] - cy) * scale,
                (surface.z[i][j] - cz) * scale
            );
        }
    }

    // 创建三角形索引
    for (let i = 0; i < rows - 1; i++) {
        for (let j = 0; j < cols - 1; j++) {
            const a = i * cols + j;
            const b = i * cols + j + 1;
            const c = (i + 1) * cols + j;
            const d = (i + 1) * cols + j + 1;

            indices.push(a, b, c);
            indices.push(b, d, c);
        }

        // 如果是圆柱形表面（轮毂/机匣），连接最后一列和第一列以闭合表面
        if (isCylindrical) {
            const j = cols - 1;  // 最后一列
            const a = i * cols + j;
            const b = i * cols + 0;  // 回到第一列
            const c = (i + 1) * cols + j;
            const d = (i + 1) * cols + 0;

            indices.push(a, b, c);
            indices.push(b, d, c);
        }
    }

    geometry.setAttribute('position', new THREE.Float32BufferAttribute(vertices, 3));
    geometry.setIndex(indices);
    geometry.computeVertexNormals();

    return geometry;
}

// 3D动画循环
function animate3D() {
    threeAnimationId = requestAnimationFrame(animate3D);

    if (threeControls) {
        threeControls.update();
    }

    if (threeRenderer && threeScene && threeCamera) {
        threeRenderer.render(threeScene, threeCamera);
    }
}

// 窗口大小变化处理
function onWindowResize3D() {
    if (!threeCamera || !threeRenderer || !is3DMode) return;

    const container = document.getElementById('galleryContainer');
    if (!container) return;
    const width = container.clientWidth - 30;
    const height = container.clientHeight - 30;
    if (width <= 0 || height <= 0) return;

    threeCamera.aspect = width / height;
    threeCamera.updateProjectionMatrix();
    threeRenderer.setSize(width, height);
}

// API 配置预设
const apiConfigs = {
    deepseek: {
        baseUrl: 'https://api.deepseek.com',
        models: [
            { value: 'deepseek-chat', label: 'DeepSeek Chat（推荐）' },
            { value: 'deepseek-coder', label: 'DeepSeek Coder' }
        ]
    },
    openai: {
        baseUrl: 'https://api.openai.com/v1',
        models: [
            { value: 'gpt-4', label: 'GPT-4' },
            { value: 'gpt-4-turbo', label: 'GPT-4 Turbo' },
            { value: 'gpt-3.5-turbo', label: 'GPT-3.5 Turbo' }
        ]
    },
    siliconflow: {
        baseUrl: 'https://api.siliconflow.cn/v1',
        models: [
            { value: 'deepseek-ai/DeepSeek-V2.5', label: 'DeepSeek V2.5' },
            { value: 'Qwen/Qwen2-7B-Instruct', label: 'Qwen2 7B' },
            { value: 'THUDM/glm-4-9b-chat', label: 'GLM-4 9B' }
        ]
    },
    custom: {
        baseUrl: '',
        models: [
            { value: '', label: '请手动输入模型名称' }
        ]
    }
};

// 更新配置选项
function updateApiConfig() {
    const provider = document.getElementById('apiProvider').value;
    const config = apiConfigs[provider];
    const baseUrlInput = document.getElementById('baseUrl');
    const modelSelect = document.getElementById('modelName');

    // 更新 Base URL
    baseUrlInput.value = config.baseUrl;
    if (provider === 'custom') {
        baseUrlInput.readOnly = false;
        baseUrlInput.style.backgroundColor = '#fff';
        baseUrlInput.placeholder = '请输入自定义 Base URL';
    } else {
        baseUrlInput.readOnly = true;
        baseUrlInput.style.backgroundColor = '#f5f5f5';
    }

    // 更新模型列表
    modelSelect.innerHTML = '';
    config.models.forEach(model => {
        const option = document.createElement('option');
        option.value = model.value;
        option.textContent = model.label;
        modelSelect.appendChild(option);
    });

    // 自定义模式下允许输入
    if (provider === 'custom') {
        modelSelect.style.display = 'none';
        let customInput = document.getElementById('customModelInput');
        if (!customInput) {
            customInput = document.createElement('input');
            customInput.id = 'customModelInput';
            customInput.type = 'text';
            customInput.placeholder = '请输入模型名称';
            customInput.style.cssText = 'width: 100%; padding: 8px 12px; border: 1px solid #e9ecef; border-radius: 8px; font-size: 13px;';
            modelSelect.parentNode.appendChild(customInput);
        }
        customInput.style.display = 'block';
    } else {
        modelSelect.style.display = 'block';
        const customInput = document.getElementById('customModelInput');
        if (customInput) {
            customInput.style.display = 'none';
        }
    }
}

// 初始化配置
updateApiConfig();

// 监听提供商变化
document.getElementById('apiProvider').addEventListener('change', updateApiConfig);
