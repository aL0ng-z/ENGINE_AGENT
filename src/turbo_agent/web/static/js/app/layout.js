// ==================== 面板拖动调整大小功能 ====================
(function initResizers() {
    const mainPanel = document.getElementById('mainPanel');
    const imagePanel = document.getElementById('imagePanel');
    const sidePanel = document.getElementById('sidePanel');
    const resizer1 = document.getElementById('resizer1');
    const resizer2 = document.getElementById('resizer2');

    let isResizing = false;
    let currentResizer = null;
    let startX = 0;
    let startWidthLeft = 0;
    let startWidthRight = 0;

    // 最小宽度限制
    const MIN_MAIN_WIDTH = 500;
    const MIN_IMAGE_WIDTH = 300;
    const MIN_SIDE_WIDTH = 250;

    // 分隔条1：主面板 ↔ 图片面板
    resizer1.addEventListener('mousedown', function(e) {
        isResizing = true;
        currentResizer = 'resizer1';
        startX = e.clientX;
        startWidthLeft = mainPanel.offsetWidth;
        startWidthRight = imagePanel.offsetWidth;
        resizer1.classList.add('resizing');
        document.body.style.cursor = 'col-resize';
        document.body.style.userSelect = 'none';
        e.preventDefault();
    });

    // 分隔条2：图片面板 ↔ 侧边栏
    resizer2.addEventListener('mousedown', function(e) {
        isResizing = true;
        currentResizer = 'resizer2';
        startX = e.clientX;
        startWidthLeft = imagePanel.offsetWidth;
        startWidthRight = sidePanel.offsetWidth;
        resizer2.classList.add('resizing');
        document.body.style.cursor = 'col-resize';
        document.body.style.userSelect = 'none';
        e.preventDefault();
    });

    // 鼠标移动事件
    document.addEventListener('mousemove', function(e) {
        if (!isResizing) return;

        const deltaX = e.clientX - startX;
        let panelResized = false;

        if (currentResizer === 'resizer1') {
            // 调整主面板和图片面板
            const newMainWidth = startWidthLeft + deltaX;
            const newImageWidth = startWidthRight - deltaX;

            if (newMainWidth >= MIN_MAIN_WIDTH && newImageWidth >= MIN_IMAGE_WIDTH) {
                mainPanel.style.width = newMainWidth + 'px';
                imagePanel.style.width = newImageWidth + 'px';
                panelResized = true;
            }
        } else if (currentResizer === 'resizer2') {
            // 调整图片面板和侧边栏
            const newImageWidth = startWidthLeft + deltaX;
            const newSideWidth = startWidthRight - deltaX;

            if (newImageWidth >= MIN_IMAGE_WIDTH && newSideWidth >= MIN_SIDE_WIDTH) {
                imagePanel.style.width = newImageWidth + 'px';
                sidePanel.style.width = newSideWidth + 'px';
                panelResized = true;
            }
        }

        // 如果面板大小改变了，实时更新3D渲染器（使用节流避免性能问题）
        if (panelResized && typeof onWindowResize3D === 'function') {
            // 使用requestAnimationFrame确保平滑更新
            if (!this.resizeAnimationFrame) {
                this.resizeAnimationFrame = requestAnimationFrame(() => {
                    onWindowResize3D();
                    this.resizeAnimationFrame = null;
                });
            }
        }
    });

    // 鼠标释放事件
    document.addEventListener('mouseup', function() {
        if (isResizing) {
            isResizing = false;
            currentResizer = null;
            resizer1.classList.remove('resizing');
            resizer2.classList.remove('resizing');
            document.body.style.cursor = '';
            document.body.style.userSelect = '';

            // 触发3D渲染器尺寸更新
            if (typeof onWindowResize3D === 'function') {
                onWindowResize3D();
            }
        }
    });
})();
