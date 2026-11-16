// 工程配置独立于 LLM 状态卡片；语言和状态刷新均保留编辑草稿。
(function initRuntimeConfig() {
    const panel = document.getElementById('runtimeConfigPanel');
    const text = {
        common: ['CFX 通用默认值', 'CFX defaults'],
        commonHint: ['压气机与涡轮共用；任务明确指定的参数优先。', 'Shared by compressor and turbine. Explicit task parameters take priority.'],
        compressor: ['压气机 CFD 模型', 'Compressor CFD model'],
        fluent: ['Fluent 默认配置', 'Fluent defaults'],
        overall: ['总体生成参数', 'Overall generation'],
        turbine: ['涡轮生成参数', 'Turbine generation'],
        design: ['压气机生成参数', 'Compressor generation'],
        scopeHint: ['这里只设置求解器与生成算法的默认参数。设计目标和边界条件随具体方案、工况及任务确定；任务明确指定的参数优先。', 'Set solver and generation defaults here. Design targets and boundary conditions belong to each design and operating point; explicit task parameters take priority.'],
        readonly: ['其他生效配置（只读）', 'Other active settings (read only)'],
        hint: ['保存到 .env，并用于后续任务；当前工程任务串行执行，对话、任务运行或排队时请稍后保存。', 'Save to .env for subsequent tasks. Engineering tasks run serially; wait until conversations and tasks are idle.'],
        save: ['保存并生效', 'Save and apply'],
        loading: ['正在读取配置…', 'Loading settings…'],
        saving: ['正在保存…', 'Saving…'],
        saved: ['已保存，后续任务将使用新默认值。', 'Saved. Subsequent tasks will use the new defaults.'],
        loadError: ['读取失败，请重新展开配置面板重试。', 'Could not load settings. Reopen this panel to retry.'],
        saveError: ['保存失败，输入已保留，请重试。', 'Save failed. Your edits are preserved; please retry.'],
        pending: ['有未保存的修改', 'Unsaved changes'],
        enabled: ['开启', 'Enabled'],
        disabled: ['关闭', 'Disabled'],
        unlimited: ['不限时', 'No timeout'],
    };
    const groups = [
        ['common', [
            ['cfx_solve_partitions', '单任务并行核数', 'Cores per task', 1, 256],
            ['cfx_min_iterations', '默认最小迭代次数', 'Default minimum iterations', 1, 1000000],
            ['cfx_max_iterations', '默认最大迭代次数', 'Default maximum iterations', 1, 1000000],
        ]],
        ['compressor', [
            ['cfx_turbulence_model', '湍流模型', 'Turbulence model'],
        ]],
        ['fluent', [
            ['fluent_solve_cores', '单任务并行核数', 'Cores per task', 1, 256],
            ['fluent_iterations', '默认迭代次数', 'Default iterations', 1, 10000],
            ['fluent_solve_timeout_seconds', '求解超时 (s)', 'Solve timeout (s)', 0.001, null, 'any'],
        ]],
        ['overall', [
            ['overall_design_candidate_count', '默认候选方案数', 'Default candidate count', 1, 100],
            ['overall_design_top_k', '排序保留数量（不超过候选数）', 'Ranking top K (capped by candidate count)', 1, 20],
            ['overall_design_batch_size', '生成批量', 'Generation batch size', 1, 10000],
            ['overall_design_sampling_steps', '采样步数', 'Sampling steps', 1, 10000],
            ['overall_design_seed', '起始随机种子（再次生成时递增）', 'Initial seed (increments on regeneration)', 0],
        ]],
        ['design', [
            ['design_top_k', '默认方案数', 'Default candidate count', 1, 20],
            ['design_batch_size', '生成批量', 'Generation batch size', 10, 500],
            ['design_timesteps', '采样步数', 'Sampling steps', 10, 500],
        ]],
        ['turbine', [
            ['turbine_design_candidate_count', '默认候选方案数', 'Default candidate count', 1, 100],
            ['turbine_design_batch_size', '生成批量', 'Generation batch size', 1, 10000],
            ['turbine_design_sampling_steps', '采样步数', 'Sampling steps', 1, 10000],
            ['turbine_design_seed', '随机种子', 'Random seed', 0],
        ]],
    ];
    const readOnly = [
        ['fluent_probe_timeout_seconds', 'Fluent 探测超时 (s)', 'Fluent probe timeout (s)'],
        ['context_window_tokens', 'LLM 上下文窗口 (tokens)', 'LLM context window (tokens)'],
        ['cfx_solve_timeout_seconds', 'CFX 求解超时 (s)', 'CFX solve timeout (s)'],
        ['cfx_convergence_rms_limit', 'RMS 收敛阈值', 'RMS convergence threshold'],
        ['cfx_convergence_max_limit', 'Max 收敛阈值', 'Max convergence threshold'],
        ['cfx_convergence_gate', '压气机收敛门控', 'Compressor convergence gate'],
        ['cfd_dry_run', '压气机 CFD 模拟运行', 'Compressor CFD dry run'],
        ['demo_performance_projection', '性能演示投影', 'Demo performance projection'],
    ];
    let baseline = null;
    let dirty = false;
    let saving = false;
    let requestVersion = 0;
    let statusKey = 'loading';
    let errorText = '';
    const languageIndex = () => typeof I18N !== 'undefined' && I18N.currentLang === 'en' ? 1 : 0;
    const label = key => text[key][languageIndex()];
    const inputs = new Map();
    panel.innerHTML = `
        <p class="runtime-config-hint" data-runtime-text="scopeHint"></p>
        <form id="runtimeConfigForm">
            <fieldset id="runtimeConfigFields" disabled></fieldset>
            <p class="runtime-config-hint" data-runtime-text="hint"></p>
            <button type="submit" id="saveRuntimeConfig" disabled data-runtime-text="save"></button>
        </form>
        <details class="runtime-config-group" id="runtimeReadOnly">
            <summary data-runtime-text="readonly"></summary><dl></dl>
        </details>
        <p class="runtime-config-message" id="runtimeConfigMessage" role="status" aria-live="polite"></p>
    `;
    const form = document.getElementById('runtimeConfigForm');
    const fieldset = document.getElementById('runtimeConfigFields');
    const saveButton = document.getElementById('saveRuntimeConfig');
    const message = document.getElementById('runtimeConfigMessage');
    for (const [group, fields] of groups) {
        const section = document.createElement(group === 'common' ? 'section' : 'details');
        section.className = 'runtime-config-group';
        const heading = document.createElement(group === 'common' ? 'h4' : 'summary');
        heading.dataset.runtimeText = group;
        section.appendChild(heading);
        if (group === 'common') {
            const hint = document.createElement('p');
            hint.className = 'runtime-config-hint';
            hint.dataset.runtimeText = 'commonHint';
            section.appendChild(hint);
        }
        for (const [name, zh, en, min, max, step] of fields) {
            text[name] = [zh, en];
            const row = document.createElement('div');
            row.className = 'form-group';
            const caption = document.createElement('label');
            caption.htmlFor = `setting-${name}`;
            caption.dataset.runtimeText = name;
            const input = document.createElement('input');
            input.id = caption.htmlFor;
            input.name = name;
            input.type = min === undefined ? 'text' : 'number';
            input.required = true;
            if (min !== undefined) {
                input.min = min;
                input.step = step || 1;
                if (max != null) input.max = max;
            } else {
                input.maxLength = 128;
            }
            inputs.set(name, input);
            row.append(caption, input);
            section.appendChild(row);
        }
        fieldset.appendChild(section);
    }
    const readOnlyList = panel.querySelector('#runtimeReadOnly dl');
    for (const [name, zh, en] of readOnly) {
        text[name] = [zh, en];
        const caption = document.createElement('dt');
        caption.dataset.runtimeText = name;
        const value = document.createElement('dd');
        value.dataset.runtimeValue = name;
        value.textContent = '—';
        readOnlyList.append(caption, value);
    }

    function renderText() {
        panel.querySelectorAll('[data-runtime-text]').forEach(element => {
            element.textContent = label(element.dataset.runtimeText);
        });
        panel.querySelectorAll('[data-runtime-value]').forEach(element => {
            const name = element.dataset.runtimeValue;
            const value = baseline?.read_only[name];
            element.textContent = value == null ? '—' : typeof value === 'boolean'
                ? label(value ? 'enabled' : 'disabled')
                : name === 'cfx_solve_timeout_seconds' && value === 0 ? label('unlimited') : String(value);
        });
        message.textContent = errorText || (statusKey ? label(statusKey) : '');
        message.classList.toggle('error', Boolean(errorText) || statusKey.endsWith('Error'));
    }

    function changedValues() {
        return Object.fromEntries([...inputs].map(([name, input]) => [
            name, input.type === 'number' ? input.valueAsNumber : input.value.trim()
        ]).filter(([name, value]) => value !== baseline?.values[name]));
    }

    function applySnapshot(data) {
        baseline = data;
        for (const [name, input] of inputs) input.value = data.values[name];
        dirty = false;
        fieldset.disabled = false;
        saveButton.disabled = true;
    }

    async function load() {
        if (dirty || saving) return;
        const version = ++requestVersion;
        try {
            const response = await fetch('/api/config/runtime');
            if (!response.ok) throw new Error();
            const data = await response.json();
            if (version !== requestVersion || dirty || saving) return;
            applySnapshot(data);
            statusKey = '';
            errorText = '';
        } catch (_) {
            if (version !== requestVersion || dirty || saving) return;
            statusKey = 'loadError';
        }
        renderText();
    }

    form.addEventListener('input', () => {
        dirty = Object.keys(changedValues()).length > 0;
        saveButton.disabled = !dirty || saving;
        errorText = '';
        statusKey = dirty ? 'pending' : '';
        renderText();
    });
    form.addEventListener('submit', async event => {
        event.preventDefault();
        if (!baseline || saving || !dirty || !form.reportValidity()) return;
        const values = changedValues();
        ++requestVersion;
        saving = true;
        fieldset.disabled = true;
        saveButton.disabled = true;
        errorText = '';
        statusKey = 'saving';
        renderText();
        try {
            const response = await fetch('/api/config/runtime', {
                method: 'PATCH', headers: {'Content-Type': 'application/json'},
                body: JSON.stringify({values}),
            });
            const data = await response.json();
            if (!response.ok || !data.success) {
                errorText = data.error || label('saveError');
            } else {
                applySnapshot(data);
                statusKey = 'saved';
            }
        } catch (_) {
            statusKey = 'saveError';
        } finally {
            saving = false;
            fieldset.disabled = false;
            saveButton.disabled = !dirty;
            renderText();
        }
    });
    document.getElementById('configDetails').addEventListener('toggle', event => {
        if (event.target.open) load();
    });
    document.addEventListener('languageChanged', renderText);
    renderText();
    load();
})();
