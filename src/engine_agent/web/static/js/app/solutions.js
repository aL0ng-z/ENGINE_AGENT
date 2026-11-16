// ==================== 方案预览管理对象 ====================

const SolutionPreview = {
    // 存储当前会话的所有方案
    solutions: [],
    totalBaseSchemes: 0,
    totalVersions: 0,
    // 刷新采用节流窗口末尾补刷；任何一次提交事件都不会被直接丢弃。
    lastRefreshTime: 0,
    minRefreshInterval: 800,
    refreshTimer: null,
    refreshInFlight: null,
    refreshWaiters: [],
    forceAfterFlight: false,
    generation: 0,

    reset() {
        this.generation += 1;
        if (this.refreshTimer !== null) {
            window.clearTimeout(this.refreshTimer);
            this.refreshTimer = null;
        }
        this.refreshWaiters.splice(0).forEach(resolve => resolve(false));
        this.refreshInFlight = null;
        this.forceAfterFlight = false;
        this.solutions = [];
        this.totalBaseSchemes = 0;
        this.totalVersions = 0;
        this.lastRefreshTime = 0;
        this.updateCount();
        this.render();
    },

    // 初始化（页面加载时调用）
    async init() {
        console.log('[SolutionPreview] 初始化方案预览');
        await this.loadCurrentSession();
        this.render();
    },

    async performRefresh() {
        if (this.refreshInFlight !== null) return this.refreshInFlight;
        const waiters = this.refreshWaiters.splice(0);
        const requestedSessionId = sessionId;
        const requestedGeneration = this.generation;
        this.lastRefreshTime = Date.now();
        const flight = (async () => {
            let refreshed = false;
            try {
                const params = new URLSearchParams({ session_id: requestedSessionId });
                const response = await fetch('/api/solutions/current_session?' + params.toString());
                const data = await response.json();
                if (
                    data.status === 'success'
                    && this.generation === requestedGeneration
                    && sessionId === requestedSessionId
                ) {
                    this.solutions = Array.isArray(data.solutions) ? data.solutions : [];
                    this.totalBaseSchemes = Number.isInteger(data.total_base_schemes)
                        ? data.total_base_schemes
                        : this.solutions.reduce(
                            (sum, task) => sum + this.getTaskSchemeCount(task),
                            0
                        );
                    this.totalVersions = Number.isInteger(data.total_versions)
                        ? data.total_versions
                        : this.solutions.reduce(
                            (sum, task) => sum + this.getTaskVersionCount(task),
                            0
                        );
                    this.updateCount();
                    console.log(
                        '[SolutionPreview] 加载了',
                        data.total_tasks,
                        '个任务，',
                        this.totalBaseSchemes,
                        '个基础方案，',
                        this.totalVersions,
                        '个版本'
                    );
                    refreshed = true;
                }
            } catch (error) {
                console.error('[SolutionPreview] 加载失败:', error);
            }
            return refreshed;
        })();
        this.refreshInFlight = flight;
        try {
            const refreshed = await flight;
            waiters.forEach(resolve => resolve(refreshed));
            return refreshed;
        } finally {
            if (this.refreshInFlight === flight) {
                this.refreshInFlight = null;
                if (this.refreshWaiters.length > 0) {
                    this.scheduleRefresh(this.forceAfterFlight);
                }
                this.forceAfterFlight = false;
            }
        }
    },

    scheduleRefresh(force = false) {
        if (this.refreshInFlight !== null) {
            this.forceAfterFlight = this.forceAfterFlight || force;
            return;
        }
        if (this.refreshTimer !== null) {
            window.clearTimeout(this.refreshTimer);
            this.refreshTimer = null;
        }
        const elapsed = Date.now() - this.lastRefreshTime;
        const delay = force ? 0 : Math.max(0, this.minRefreshInterval - elapsed);
        this.refreshTimer = window.setTimeout(() => {
            this.refreshTimer = null;
            void this.performRefresh();
        }, delay);
    },

    // force 绕过 800 ms 窗口；普通突发调用会在窗口尾部合并为一次补刷。
    loadCurrentSession(options = {}) {
        const force = options === true || Boolean(options && options.force);
        return new Promise(resolve => {
            this.refreshWaiters.push(resolve);
            this.scheduleRefresh(force);
        });
    },

    // SSE实时更新：新设计完成
    async onDesignComplete(designParams) {
        console.log('[SolutionPreview] 设计完成，重新加载数据...');
        const requestedSessionId = sessionId;
        const requestedGeneration = this.generation;
        // 延迟一小段时间，确保CSV文件已写入
        await new Promise(resolve => setTimeout(resolve, 500));

        // 直接从后端重新加载数据（后端会从CSV读取）
        const refreshed = await this.loadCurrentSession({force: true});
        if (
            !refreshed
            || this.generation !== requestedGeneration
            || sessionId !== requestedSessionId
        ) {
            return;
        }

        // 标记新生成的方案为高亮
        if (designParams && designParams.task_id) {
            const task = this.solutions.find(t => t.task_id === designParams.task_id);
            if (task) {
                task.schemes.forEach(scheme => {
                    scheme.versions.forEach(ver => {
                        if (ver.version === 1) {
                            ver.isNew = true;
                        }
                    });
                });
            }
        }

        this.render();
        this.highlightNew();
    },

    // SSE实时更新：优化完成
    async onOptimizationComplete(taskId, schemeIndex, version) {
        console.log('[SolutionPreview] 优化完成，重新加载数据...', taskId, schemeIndex, version);
        const requestedSessionId = sessionId;
        const requestedGeneration = this.generation;
        // 延迟一小段时间，确保CSV文件已写入
        await new Promise(resolve => setTimeout(resolve, 500));

        // 直接从后端重新加载数据（后端会从CSV读取）
        const refreshed = await this.loadCurrentSession({force: true});
        if (
            !refreshed
            || this.generation !== requestedGeneration
            || sessionId !== requestedSessionId
        ) {
            return;
        }

        // 标记新优化的版本为高亮
        const task = this.solutions.find(t => t.task_id === taskId);
        if (task) {
            const scheme = task.schemes.find(s => s.scheme_index === schemeIndex);
            if (scheme) {
                const ver = scheme.versions.find(v => v.version === version);
                if (ver) {
                    ver.isNew = true;
                }
            }
        }

        this.render();
        this.highlightNew();
    },


    // 渲染表格
    render() {
        const container = document.getElementById('solutionPreviewContent');
        if (!container) return;

        if (this.solutions.length === 0) {
            const noSchemes = typeof t === 'function' ? t('no_schemes') : '暂无方案';
            const schemesHint = typeof t === 'function' ? t('schemes_hint') : '生成设计后将在此显示';
            container.innerHTML = `
                <div style="text-align: center; padding: 20px; color: var(--text-muted);">
                    <p style="font-size: 12px;">${noSchemes}</p>
                    <p style="font-size: 11px; margin-top: 4px;">${schemesHint}</p>
                </div>
            `;
            return;
        }

        let html = '';

        // 遍历所有任务（已按时间戳倒序）
        this.solutions.forEach((task, index) => {
            const taskId = String(task.task_id || 'unknown');
            const date = new Date(task.timestamp);
            const taskTime = Number.isNaN(date.getTime()) ? '' : date.toLocaleString('zh-CN', {
                month: '2-digit', day: '2-digit',
                hour: '2-digit', minute: '2-digit', second: '2-digit'
            });
            const taskIdShort = `设计批次 ${this.solutions.length - index}`;

            html += `
                <div class="task-group" data-task-id="${escapeHtml(taskId)}">
                    <div class="task-group-header" data-toggle-task-id="${escapeHtml(taskId)}">
                        <span class="task-toggle-icon">▼</span>
                        <span>📋</span>
                        <span class="task-id-short">${escapeHtml(taskIdShort)}</span>
                        <span class="task-time">${escapeHtml(taskTime)}</span>
                        <span class="task-scheme-count">${escapeHtml(this.formatCounts(
                            this.getTaskSchemeCount(task),
                            this.getTaskVersionCount(task)
                        ))}</span>
                    </div>
                    <div class="task-content">
                        ${this.renderTaskTable(task)}
                    </div>
                </div>
            `;
        });

        container.innerHTML = html;
        container.querySelectorAll('[data-toggle-task-id]').forEach(header => {
            header.addEventListener('click', () => this.toggleTask(header.dataset.toggleTaskId || ''));
        });
        this.updateCount();
    },

    // 渲染单个任务的表格
    renderTaskTable(task) {
        // 使用 i18n 获取表头翻译
        const schemeHeader = typeof t === 'function' ? t('table_scheme') : '方案';
        const versionHeader = typeof t === 'function' ? t('table_version') : '版本';

        let html = `
            <div class="solution-table-wrapper">
                <table class="solution-table">
                    <thead>
                        <tr>
                            <th class="sticky-col sticky-col-1">${schemeHeader}</th>
                            <th class="sticky-col sticky-col-2">${versionHeader}</th>
                            ${this.renderTableHeaders()}
                        </tr>
                    </thead>
                    <tbody>
        `;

        // 遍历方案（同一方案的所有版本分组显示）
        task.schemes.forEach(scheme => {
            // 版本按version号倒序（最新版本在上）
            const sortedVersions = [...scheme.versions].sort((a, b) => b.version - a.version);
            sortedVersions.forEach(ver => {
                const isNew = ver.isNew || false;
                // 使用 i18n 获取方案标签
                const schemeLabel = typeof t === 'function' ? t('scheme_n', {n: scheme.scheme_index}) : `方案${scheme.scheme_index}`;
                html += `
                    <tr class="${isNew ? 'new-scheme-row' : ''}"
                        data-task="${escapeHtml(String(task.task_id || ''))}"
                        data-scheme="${escapeHtml(String(scheme.scheme_index))}"
                        data-version="${escapeHtml(String(ver.version))}">
                        <td class="sticky-col sticky-col-1">${escapeHtml(schemeLabel)}</td>
                        <td class="sticky-col sticky-col-2">
                            <span>v${escapeHtml(String(ver.version))}</span>
                            ${this.renderVersionLabels(ver)}
                        </td>
                        ${this.renderParamCells(ver.params_22d)}
                    </tr>
                `;
            });
        });

        html += `
                    </tbody>
                </table>
            </div>
        `;

        return html;
    },

    // 渲染表头（22维参数缩写）
    renderTableHeaders() {
        const headers = [
            ['S0.Ain', 'span=0.angle_in_metal'],
            ['S0.Aout', 'span=0.angle_out_metal'],
            ['S0.Y', 'span=0.stack_offset_y'],
            ['S0.Tmax', 'span=0.thickness.max_thickness'],
            ['S0.Xt', 'span=0.thickness.max_thick_pos'],
            ['S0.rLE', 'span=0.thickness.rcir_LE'],
            ['S0.rTE', 'span=0.thickness.rcir_TE'],
            ['S0.C1', 'span=0.camber.coefficient[1]'],
            ['S0.C2', 'span=0.camber.coefficient[2]'],
            ['S0.C3', 'span=0.camber.coefficient[3]'],
            ['S0.C4', 'span=0.camber.coefficient[4]'],
            ['S1.Ain', 'span=1.angle_in_metal'],
            ['S1.Aout', 'span=1.angle_out_metal'],
            ['S1.Y', 'span=1.stack_offset_y'],
            ['S1.Tmax', 'span=1.thickness.max_thickness'],
            ['S1.Xt', 'span=1.thickness.max_thick_pos'],
            ['S1.rLE', 'span=1.thickness.rcir_LE'],
            ['S1.rTE', 'span=1.thickness.rcir_TE'],
            ['S1.C1', 'span=1.camber.coefficient[1]'],
            ['S1.C2', 'span=1.camber.coefficient[2]'],
            ['S1.C3', 'span=1.camber.coefficient[3]'],
            ['S1.C4', 'span=1.camber.coefficient[4]']
        ];

        return headers.map(([short, full]) =>
            `<th class="param-col" title="${full}">${short}</th>`
        ).join('');
    },

    // 渲染参数单元格
    renderParamCells(params) {
        if (!params || params.length !== 22) {
            const errorMsg = typeof t === 'function' ? t('param_error') : '参数错误';
            return `<td colspan="22" style="color: red; font-size: 10px;">${errorMsg}</td>`;
        }

        return params.map(val => {
            const formatted = typeof val === 'number' ? val.toFixed(2) : val;
            return `<td class="param-col">${escapeHtml(formatted)}</td>`;
        }).join('');
    },

    renderVersionLabels(version) {
        const labels = [];
        const algorithm = String(version.algorithm || '').trim();
        if (algorithm) {
            labels.push(
                `<span class="solution-version-label algorithm">${escapeHtml(algorithm.toUpperCase())}</span>`
            );
        }
        const sourceVersion = Number(version.source_version);
        if (Number.isInteger(sourceVersion) && sourceVersion > 0) {
            labels.push(
                `<span class="solution-version-label source">源 v${sourceVersion}</span>`
            );
        }
        if (version.selected === true) {
            labels.push('<span class="solution-version-label selected">综合最优</span>');
        }
        return labels.join('');
    },

    // 折叠/展开任务组
    toggleTask(taskId) {
        const taskGroup = Array.from(document.querySelectorAll('.task-group'))
            .find(group => group.dataset.taskId === String(taskId));
        if (taskGroup) {
            taskGroup.classList.toggle('collapsed');
        }
    },

    // 高亮新生成的行
    highlightNew() {
        setTimeout(() => {
            document.querySelectorAll('.new-scheme-row').forEach(row => {
                // 3秒后移除标记
                setTimeout(() => {
                    row.classList.remove('new-scheme-row');
                    // 移除isNew标记
                    const taskId = row.dataset.task;
                    const schemeIdx = parseInt(row.dataset.scheme);
                    const version = parseInt(row.dataset.version);

                    const task = this.solutions.find(t => t.task_id === taskId);
                    if (task) {
                        const scheme = task.schemes.find(s => s.scheme_index === schemeIdx);
                        if (scheme) {
                            const ver = scheme.versions.find(v => v.version === version);
                            if (ver) {
                                ver.isNew = false;
                            }
                        }
                    }
                }, 3000);
            });
        }, 100);
    },

    // 更新方案计数
    updateCount() {
        const totalBaseSchemes = this.totalBaseSchemes || this.solutions.reduce(
            (sum, task) => sum + this.getTaskSchemeCount(task),
            0
        );
        const totalVersions = this.totalVersions || this.solutions.reduce(
            (sum, task) => sum + this.getTaskVersionCount(task),
            0
        );

        const countEl = document.getElementById('previewCount');
        if (countEl) {
            countEl.removeAttribute('data-i18n');
            countEl.removeAttribute('data-i18n-params');
            countEl.textContent = this.formatCounts(totalBaseSchemes, totalVersions);
        }
    },

    formatCounts(baseSchemes, versions) {
        const isEnglish = (
            typeof I18N !== 'undefined' && I18N.currentLang === 'en'
        );
        return isEnglish
            ? `${baseSchemes} base schemes / ${versions} versions`
            : `${baseSchemes} 个基础方案 / ${versions} 个版本`;
    },

    // 获取任务的独立方案总数；历史版本仍作为表格行展示，但不重复计数。
    getTaskSchemeCount(task) {
        return Array.isArray(task.schemes) ? task.schemes.length : 0;
    },

    getTaskVersionCount(task) {
        return (Array.isArray(task.schemes) ? task.schemes : []).reduce(
            (sum, scheme) => sum + (
                Array.isArray(scheme.versions) ? scheme.versions.length : 0
            ),
            0
        );
    }
};

// 折叠/展开方案预览区域
function toggleSolutionPreview() {
    const section = document.getElementById('solutionPreviewSection');
    if (section) {
        section.classList.toggle('collapsed');
    }
}

document.addEventListener('languageChanged', () => {
    SolutionPreview.updateCount();
    SolutionPreview.render();
});
