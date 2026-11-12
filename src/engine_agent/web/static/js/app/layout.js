// 三栏保存比例；最小宽度由 CSS 管理，窗口变窄时不覆盖用户比例。
(function initResizers() {
    const panels = ['mainPanel', 'imagePanel', 'sidePanel'].map(id => document.getElementById(id));
    const resizers = ['resizer1', 'resizer2'].map(id => document.getElementById(id));
    const storageKey = 'engine_agent_panel_ratios';
    const defaults = [3, 2, 1];
    let ratios = defaults.slice();
    let drag = null;
    let resizeFrame = null;

    try {
        const saved = JSON.parse(localStorage.getItem(storageKey));
        if (Array.isArray(saved) && saved.length === 3
            && saved.every(value => typeof value === 'number' && Number.isFinite(value) && value > 0)
            && Number.isFinite(saved.reduce((sum, value) => sum + value, 0))) {
            ratios = saved;
        }
    } catch (_) { /* 存储不可用时仍支持当前页面内拖拽。 */ }

    function applyRatios() {
        const total = ratios.reduce((sum, value) => sum + value, 0);
        panels.forEach((panel, index) => panel.style.setProperty('--panel-ratio', ratios[index] / total * 6));
    }

    function resizeViewer() {
        if (resizeFrame !== null) return;
        resizeFrame = requestAnimationFrame(() => {
            resizeFrame = null;
            if (typeof onWindowResize3D === 'function') onWindowResize3D();
        });
    }

    function finishDrag() {
        if (!drag) return;
        const changed = drag.changed;
        drag = null;
        resizers.forEach(resizer => resizer.classList.remove('resizing'));
        document.body.style.cursor = '';
        document.body.style.userSelect = '';
        if (changed) {
            try { localStorage.setItem(storageKey, JSON.stringify(ratios)); } catch (_) {}
        }
        resizeViewer();
    }

    resizers.forEach((resizer, index) => {
        resizer.addEventListener('mousedown', event => {
            if (event.button !== 0 || window.matchMedia('(max-width: 760px)').matches) return;
            drag = {
                index,
                x: event.clientX,
                widths: panels.map(panel => panel.getBoundingClientRect().width),
                minimums: panels.map(panel => parseFloat(getComputedStyle(panel).minWidth) || 0),
                changed: false,
            };
            resizer.classList.add('resizing');
            document.body.style.cursor = 'col-resize';
            document.body.style.userSelect = 'none';
            event.preventDefault();
        });
    });

    document.addEventListener('mousemove', event => {
        if (!drag) return;
        const {index, widths, minimums} = drag;
        const pairWidth = widths[index] + widths[index + 1];
        const leftWidth = Math.max(minimums[index], Math.min(
            pairWidth - minimums[index + 1], widths[index] + event.clientX - drag.x
        ));
        const next = widths.slice();
        next[index] = leftWidth;
        next[index + 1] = pairWidth - leftWidth;
        // flex-basis 为 0；边框不参与 flex 增长权重。
        ratios = next.map((width, i) => {
            const style = getComputedStyle(panels[i]);
            return width - (parseFloat(style.borderLeftWidth) || 0) - (parseFloat(style.borderRightWidth) || 0);
        });
        drag.changed = true;
        applyRatios();
        resizeViewer();
    });
    document.addEventListener('mouseup', finishDrag);
    window.addEventListener('blur', finishDrag);
    window.addEventListener('resize', () => { finishDrag(); resizeViewer(); });
    document.getElementById('resetPanelLayout').addEventListener('click', () => {
        finishDrag();
        ratios = defaults.slice();
        try { localStorage.removeItem(storageKey); } catch (_) {}
        applyRatios();
        resizeViewer();
    });

    applyRatios();
    new ResizeObserver(resizeViewer).observe(panels[1]);
})();
