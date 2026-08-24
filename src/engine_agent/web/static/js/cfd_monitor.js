"use strict";

const configElement = document.getElementById("cfd-monitor-config");
const monitorConfig = Object.freeze(JSON.parse(configElement.dataset.config));

let currentCase = "";
let latestSnapshot = null;
let selectedEquations = new Set();
let knownEquations = new Set();
let equationSelectionInitialized = false;
let selectedPerformanceSeries = new Set();
let knownPerformanceSeries = new Set();
let performanceSelectionInitialized = false;
let refreshTimer = null;
let refreshController = null;
let refreshGeneration = 0;
let elapsedTimer = null;
let elapsedCase = null;
const equationColorIndexes = new Map();
const EQUATION_COLORS = Object.freeze([
    "#2563eb", "#d97706", "#059669", "#dc2626", "#7c3aed",
    "#0891b2", "#be185d", "#64748b", "#65a30d", "#ea580c",
]);
const EXPORT_IMAGE_SIZE = Object.freeze({ width: 1400, height: 760 });
let plotResizeObserver = null;
let plotResizeFrame = null;
let performancePlotState = null;

function element(id) {
    return document.getElementById(id);
}

function schedulePlotResize() {
    if (plotResizeFrame !== null) return;
    plotResizeFrame = window.requestAnimationFrame(() => {
        plotResizeFrame = null;
        const plot = element("plot");
        if (!plot || typeof Plotly === "undefined" || !Plotly.Plots) return;
        const graphs = plot.classList.contains("js-plotly-plot")
            ? [plot]
            : Array.from(plot.querySelectorAll(".js-plotly-plot"));
        for (const graph of graphs) Plotly.Plots.resize(graph);
    });
}

function observePlotContainer() {
    const plot = element("plot");
    if (!plot) return;
    if (typeof ResizeObserver === "function") {
        plotResizeObserver = new ResizeObserver(() => schedulePlotResize());
        plotResizeObserver.observe(plot);
        window.addEventListener("beforeunload", () => {
            plotResizeObserver.disconnect();
            plotResizeObserver = null;
        }, { once: true });
        return;
    }
    window.addEventListener("resize", schedulePlotResize);
}

function setStatus(state, text) {
    const badge = element("statusBadge");
    element("statusText").textContent = text;
    badge.className = "status-badge " + state;
}

function finiteNumber(value) {
    if (value === null || value === undefined || value === "") return null;
    const number = Number(value);
    return Number.isFinite(number) ? number : null;
}

function normalizeEquationName(value) {
    return String(value || "").trim().toLowerCase().replace(/[\s_-]+/g, "");
}

function isDisplayEquation(value) {
    return normalizeEquationName(value) !== "wallscale";
}

function scientific(value) {
    const number = finiteNumber(value);
    return number === null ? "--" : number.toExponential(3);
}

function formatElapsed(value) {
    const number = finiteNumber(value);
    if (number === null) return "--:--:--";
    const totalSeconds = Math.max(0, Math.floor(number));
    const hours = Math.floor(totalSeconds / 3600);
    const minutes = Math.floor((totalSeconds % 3600) / 60);
    const seconds = totalSeconds % 60;
    return [hours, minutes, seconds]
        .map((part) => String(part).padStart(2, "0"))
        .join(":");
}

function epochSeconds(value) {
    const numeric = finiteNumber(value);
    if (numeric !== null) return numeric;
    if (typeof value !== "string" || !value.trim()) return null;
    const parsed = Date.parse(value);
    return Number.isFinite(parsed) ? parsed / 1000 : null;
}

function elapsedSecondsFromTimestamps(selected, nowSeconds = Date.now() / 1000) {
    const startedAt = epochSeconds(selected && selected.started_at);
    if (startedAt === null) {
        return finiteNumber(selected && selected.elapsed_seconds);
    }
    const finishedAt = epochSeconds(selected && selected.finished_at);
    const endpoint = finishedAt === null ? nowSeconds : finishedAt;
    return Math.max(0, endpoint - startedAt);
}

function iterationDisplay(selected) {
    const current = Math.max(0, Number(selected.current_iteration || 0));
    const pending = finiteNumber(selected.pending_iteration);
    if (pending !== null && pending > current) {
        return `当前 ${Math.floor(pending)} · 曲线完整到 ${current || "--"}`;
    }
    return current || "--";
}

function updateElapsedClock() {
    if (!elapsedCase) return;
    element("elapsedValue").textContent = formatElapsed(
        elapsedSecondsFromTimestamps(elapsedCase),
    );
}

function startElapsedClock() {
    if (elapsedTimer !== null) return;
    elapsedTimer = window.setInterval(updateElapsedClock, 1000);
    window.addEventListener("beforeunload", () => {
        window.clearInterval(elapsedTimer);
        elapsedTimer = null;
    }, { once: true });
}

function resetEquationSelection() {
    selectedEquations = new Set();
    knownEquations = new Set();
    equationSelectionInitialized = false;
    selectedPerformanceSeries = new Set();
    knownPerformanceSeries = new Set();
    performanceSelectionInitialized = false;
}

function colorIndexForEquation(equation) {
    if (!equationColorIndexes.has(equation)) {
        equationColorIndexes.set(
            equation,
            equationColorIndexes.size % EQUATION_COLORS.length,
        );
    }
    return equationColorIndexes.get(equation);
}

function loadCurrentDir() {
    fetch(monitorConfig.current_dir_url)
        .then((response) => response.json())
        .then((data) => {
            if (data.dir) element("dirInput").value = data.dir;
        })
        .catch(() => {});
}

async function loadDirectory() {
    const dirPath = element("dirInput").value.trim();
    const message = element("dirMsg");
    if (!dirPath) {
        message.className = "dir-msg error";
        message.textContent = "请输入目录路径。";
        return;
    }
    const button = element("loadDirBtn");
    button.disabled = true;
    message.className = "dir-msg";
    message.textContent = "正在加载...";
    cancelRefreshCycle();
    let refreshRestarted = false;
    try {
        const response = await fetch(monitorConfig.change_dir_url, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ dir: dirPath }),
        });
        const result = await response.json();
        if (!response.ok || result.status !== "success") {
            throw new Error(result.message || "目录加载失败");
        }
        message.className = "dir-msg success";
        message.textContent = "已发现 " + result.count + " 个 .out 文件。";
        currentCase = "";
        resetEquationSelection();
        await refreshSnapshot();
        refreshRestarted = true;
    } catch (error) {
        message.className = "dir-msg error";
        message.textContent = error.message;
    } finally {
        button.disabled = false;
        if (!refreshRestarted) refreshSnapshot();
    }
}

function renderSummary(snapshot) {
    const summary = snapshot.summary || {};
    element("statusSummary").textContent = [
        "总计 " + Number(summary.total || 0),
        "运行 " + Number(summary.running || 0),
        "成功 " + Number(summary.success || 0),
        "失败 " + Number(summary.error || 0),
        "缓存 " + Number(summary.cached || 0),
    ].join(" · ");
    if (Number(summary.running || 0) > 0) {
        setStatus("running", "求解中");
    } else if (Number(summary.total || 0) > 0) {
        setStatus("loaded", "已保留");
    } else {
        setStatus("waiting", "等待工况");
    }
}

function caseMetaText(item) {
    const pieces = [];
    if (finiteNumber(item.speed_fraction) !== null) {
        pieces.push((Number(item.speed_fraction) * 100).toFixed(1) + "%N");
    }
    if (finiteNumber(item.rpm) !== null) {
        pieces.push(Number(item.rpm).toFixed(0) + " rpm");
    }
    if (finiteNumber(item.back_pressure) !== null) {
        pieces.push(Number(item.back_pressure).toFixed(0) + " Pa");
    }
    return pieces.join(" · ") || item.stage || "CFX";
}

function preferredCaseId(snapshot) {
    const cases = Array.isArray(snapshot.cases) ? snapshot.cases : [];
    const caseIds = new Set(cases.map((item) => item.case_id));
    if (
        element("followActive").checked &&
        caseIds.has(snapshot.active_case_id)
    ) {
        return snapshot.active_case_id;
    }
    if (caseIds.has(currentCase)) return currentCase;
    return snapshot.selected_case_id || (cases[0] && cases[0].case_id) || "";
}

function commitCurrentCase(caseId) {
    if (caseId === currentCase) return;
    currentCase = caseId;
    resetEquationSelection();
}

function renderCases(snapshot) {
    const cases = Array.isArray(snapshot.cases) ? snapshot.cases : [];
    const select = element("caseSelect");
    const list = element("caseList");

    select.replaceChildren();
    if (cases.length === 0) {
        const option = document.createElement("option");
        option.value = "";
        option.textContent = "尚无工况";
        select.appendChild(option);
    }
    for (const item of cases) {
        const option = document.createElement("option");
        option.value = item.case_id;
        option.textContent = item.label || item.case_id;
        option.selected = item.case_id === currentCase;
        select.appendChild(option);
    }

    list.replaceChildren();
    if (cases.length === 0) {
        const empty = document.createElement("div");
        empty.className = "empty-note";
        empty.textContent = "尚无注册工况";
        list.appendChild(empty);
        return;
    }
    for (const item of cases) {
        const button = document.createElement("button");
        button.type = "button";
        button.className =
            "case-item" + (item.case_id === currentCase ? " selected" : "");
        button.dataset.caseId = item.case_id;

        const title = document.createElement("span");
        title.className = "case-item-title";
        title.textContent = item.label || item.case_id;
        const meta = document.createElement("span");
        meta.className = "case-item-meta";
        meta.textContent = caseMetaText(item);
        const status = document.createElement("span");
        status.className = "case-status " + String(item.status || "pending");
        status.textContent = String(item.status || "pending");
        button.append(title, meta, status);
        button.addEventListener("click", () => {
            currentCase = item.case_id;
            element("followActive").checked = false;
            resetEquationSelection();
            refreshSnapshot();
        });
        list.appendChild(button);
    }
}

function recordsFromSelected(selected) {
    if (Array.isArray(selected && selected.records)) {
        return selected.records;
    }
    const records = [];
    const variables = (selected && selected.variables) || {};
    for (const [equation, data] of Object.entries(variables)) {
        const iterations = data.iterations || [];
        for (let index = 0; index < iterations.length; index += 1) {
            records.push({
                iteration: iterations[index],
                equation,
                rms_res: (data.rms_res || [])[index],
                max_res: (data.max_res || [])[index],
                rate: (data.rate || [])[index],
                cpu_seconds: (data.cpu_seconds || [])[index],
            });
        }
    }
    return records;
}

function updateEquationControls(equations) {
    const controls = element("equationControls");
    element("equationControlsLabel").textContent = "显示方程";
    if (!equationSelectionInitialized) {
        selectedEquations = new Set(equations);
        knownEquations = new Set(equations);
        equationSelectionInitialized = true;
    } else {
        selectedEquations = new Set(
            equations.filter((name) => selectedEquations.has(name)),
        );
        for (const equation of equations) {
            if (!knownEquations.has(equation)) selectedEquations.add(equation);
            knownEquations.add(equation);
        }
    }
    controls.replaceChildren();
    if (equations.length === 0) {
        const empty = document.createElement("span");
        empty.className = "equation-empty";
        empty.textContent = "等待方程数据";
        controls.appendChild(empty);
        return;
    }
    for (const equation of equations) {
        const label = document.createElement("label");
        label.className = "equation-option";
        const checkbox = document.createElement("input");
        checkbox.type = "checkbox";
        checkbox.dataset.equation = equation;
        checkbox.checked = selectedEquations.has(equation);
        const swatch = document.createElement("span");
        swatch.className =
            "equation-swatch equation-color-" + colorIndexForEquation(equation);
        swatch.setAttribute("aria-hidden", "true");
        const name = document.createElement("span");
        name.textContent = equation;
        label.append(checkbox, swatch, name);
        controls.appendChild(label);
    }
}

function updatePerformanceControls(series) {
    const controls = element("equationControls");
    const names = series.map((item) => String(item.header || item.name || ""));
    element("equationControlsLabel").textContent = "显示性能参数";
    if (!performanceSelectionInitialized) {
        selectedPerformanceSeries = new Set(names);
        knownPerformanceSeries = new Set(names);
        performanceSelectionInitialized = true;
    } else {
        selectedPerformanceSeries = new Set(
            names.filter((name) => selectedPerformanceSeries.has(name)),
        );
        for (const name of names) {
            if (!knownPerformanceSeries.has(name)) {
                selectedPerformanceSeries.add(name);
            }
            knownPerformanceSeries.add(name);
        }
    }
    controls.replaceChildren();
    if (series.length === 0) {
        const empty = document.createElement("span");
        empty.className = "equation-empty";
        empty.textContent = "等待性能参数";
        controls.appendChild(empty);
        return;
    }
    series.forEach((item, index) => {
        const name = names[index];
        const label = document.createElement("label");
        label.className = "equation-option";
        const checkbox = document.createElement("input");
        checkbox.type = "checkbox";
        checkbox.dataset.performanceSeries = name;
        checkbox.checked = selectedPerformanceSeries.has(name);
        const swatch = document.createElement("span");
        swatch.className =
            "equation-swatch equation-color-" + (index % EQUATION_COLORS.length);
        swatch.setAttribute("aria-hidden", "true");
        const text = document.createElement("span");
        text.textContent = item.name || item.header || `参数 ${index + 1}`;
        label.append(checkbox, swatch, text);
        controls.appendChild(label);
    });
}

function updateInfo(selected, records) {
    const latestIteration = Number(selected.current_iteration || 0);
    const latest = records.filter(
        (item) => Number(item.iteration) === latestIteration,
    );
    const metric = element("metricSelect").value;
    const worst = latest.reduce((maximum, item) => {
        const value = finiteNumber(item[metric]);
        return value === null ? maximum : Math.max(maximum, value);
    }, Number.NEGATIVE_INFINITY);
    const assessment = selected.assessment || {};
    const verdict = String(assessment.status || "unknown");

    elapsedCase = selected;
    element("iterLabel").textContent = "迭代";
    element("varCountLabel").textContent = "方程";
    element("worstLabel").textContent = "最差残差";
    element("verdictLabel").textContent = "判据";
    element("iterValue").textContent = iterationDisplay(selected);
    updateElapsedClock();
    element("varCount").textContent =
        new Set(records.map((item) => item.equation)).size || "--";
    element("worstValue").textContent =
        worst === Number.NEGATIVE_INFINITY ? "--" : scientific(worst);
    element("verdictValue").className = "value verdict " + verdict;
    element("verdictValue").textContent = {
        converged: "收敛",
        not_converged: "未收敛",
        unknown: "未知",
    }[verdict] || verdict;
    element("updateTime").textContent = new Date().toLocaleTimeString();
}

function performanceStatusText(performance) {
    const status = String(performance.status || "waiting");
    const rows = Number(performance.row_count || 0);
    const sampled = Number(performance.sampled_count || 0);
    const descriptions = {
        disabled: "当前工况未启用性能监控",
        waiting: "等待 CFX 性能监控数据",
        sampling: "正在提取性能参数",
        ready: `已获得 ${rows} 行性能数据`,
        finalizing: "正在完成性能历史归档",
        complete: `性能历史已完成，共 ${rows} 行`,
        stale: `当前显示上一次有效数据，共 ${rows} 行`,
        error: "性能监控不可用",
    };
    const count = rows > sampled && sampled > 0
        ? `（绘制 ${sampled} 点）`
        : "";
    const error = (
        ["waiting", "stale", "error"].includes(status) &&
        performance.error
    ) ? `：${performance.error}` : "";
    return (descriptions[status] || status) + count + error;
}

function updatePerformanceInfo(selected, performance) {
    const series = Array.isArray(performance.series) ? performance.series : [];
    const rowCount = Number(performance.row_count || 0);
    const sampledCount = Number(performance.sampled_count || 0);
    const status = String(performance.status || "waiting");
    elapsedCase = selected;
    element("iterLabel").textContent = "数据行";
    element("varCountLabel").textContent = "性能参数";
    element("worstLabel").textContent = "绘制点";
    element("verdictLabel").textContent = "采样状态";
    element("iterValue").textContent = rowCount || "--";
    updateElapsedClock();
    element("varCount").textContent = series.length || "--";
    element("worstValue").textContent = sampledCount || "--";
    element("verdictValue").className = "value verdict " + (
        ["ready", "complete"].includes(status)
            ? "converged"
            : status === "error"
                ? "not_converged"
                : "unknown"
    );
    element("verdictValue").textContent = {
        disabled: "未启用",
        waiting: "等待",
        sampling: "采样中",
        ready: "实时",
        finalizing: "归档中",
        complete: "完成",
        stale: "旧数据",
        error: "错误",
    }[status] || status;
    const updated = finiteNumber(performance.updated_at);
    element("updateTime").textContent = updated === null
        ? new Date().toLocaleTimeString()
        : new Date(updated * 1000).toLocaleTimeString();
}

function clearPlotContainer(performanceMode) {
    const plot = element("plot");
    if (typeof Plotly !== "undefined" && typeof Plotly.purge === "function") {
        if (plot.classList.contains("js-plotly-plot")) Plotly.purge(plot);
        for (const graph of plot.querySelectorAll(".js-plotly-plot")) {
            Plotly.purge(graph);
        }
    }
    performancePlotState = null;
    plot.replaceChildren();
    plot.className = performanceMode ? "performance-mode" : "";
    return plot;
}

function showPlotWaiting(title, message, performanceMode = false) {
    const plot = clearPlotContainer(performanceMode);
    const waiting = document.createElement("div");
    waiting.className = "waiting";
    waiting.id = "waiting";
    const icon = document.createElement("div");
    icon.className = "waiting-icon";
    const heading = document.createElement("h2");
    heading.textContent = title;
    const detail = document.createElement("p");
    detail.textContent = message;
    waiting.append(icon, heading, detail);
    plot.appendChild(waiting);
}

function formatPerformanceValue(value) {
    const number = finiteNumber(value);
    if (number === null) return "--";
    const magnitude = Math.abs(number);
    if ((magnitude > 0 && magnitude < 1e-3) || magnitude >= 1e5) {
        return number.toExponential(4);
    }
    const formatted = number.toPrecision(6);
    return formatted.includes(".") ? formatted.replace(/\.?0+$/, "") : formatted;
}

function performanceSeriesKey(item) {
    return String(item.header || item.name || "");
}

function performanceMassFlowLabel(item) {
    const source = String(item.name || item.header || "")
        .replace(/\s*\[[^\]]*\]\s*$/, "");
    const variableName = source.split(",").pop().trim().toLowerCase();
    return {
        mass_in: "Mass_in",
        mass_out: "Mass_out",
    }[variableName] || "";
}

function performanceSeriesLabel(item) {
    return performanceMassFlowLabel(item) || String(item.name || item.header || "");
}

function groupPerformanceSeries(series) {
    const groups = [];
    let massFlowGroup = null;
    for (const item of series) {
        if (performanceMassFlowLabel(item)) {
            if (massFlowGroup === null) {
                massFlowGroup = {
                    key: "__mass_in_mass_out__",
                    items: [],
                };
                groups.push(massFlowGroup);
            }
            massFlowGroup.items.push(item);
        } else {
            groups.push({
                key: performanceSeriesKey(item),
                items: [item],
            });
        }
    }
    return groups;
}

function latestPerformanceValue(item) {
    const values = Array.isArray(item.values) ? item.values : [];
    let latest = finiteNumber(item.latest);
    if (latest !== null) return latest;
    for (let index = values.length - 1; index >= 0; index -= 1) {
        latest = finiteNumber(values[index]);
        if (latest !== null) return latest;
    }
    return null;
}

function performanceGroupLatestText(items) {
    const units = Array.from(
        new Set(items.map((item) => String(item.unit || "")).filter(Boolean)),
    );
    const values = items.map((item) => formatPerformanceValue(
        latestPerformanceValue(item),
    ));
    if (units.length === 1) return `${values.join(" / ")} ${units[0]}`;
    return items.map((item, index) =>
        `${values[index]}${item.unit ? " " + item.unit : ""}`,
    ).join(" / ");
}

function replacePerformanceArtifacts(container, references) {
    container.replaceChildren();
    for (const kind of ["csv", "png"]) {
        const reference = String((references || {})[kind] || "");
        if (
            !reference.startsWith("/api/artifacts/") &&
            !reference.startsWith("http://") &&
            !reference.startsWith("https://")
        ) continue;
        const link = document.createElement("a");
        link.href = reference;
        link.target = "_blank";
        link.rel = "noopener";
        link.textContent = kind.toUpperCase();
        container.appendChild(link);
    }
}

function performanceEmptyText(performance, hasAvailableSeries) {
    if (hasAvailableSeries) return "请至少选择一个性能参数";
    const status = String(performance.status || "waiting");
    if (["waiting", "sampling", "finalizing"].includes(status)) {
        return "等待首批性能数据";
    }
    if (status === "disabled") return "当前工况没有性能历史";
    if (status === "error") return "没有可绘制的性能参数";
    return "暂无性能数据";
}

function renderPerformance(selected) {
    const performance = selected.performance || {
        status: "disabled",
        x: { name: "Iteration", unit: "", values: [] },
        series: [],
    };
    const allSeries = Array.isArray(performance.series)
        ? performance.series
        : [];
    updatePerformanceControls(allSeries);
    updatePerformanceInfo(selected, performance);
    if (typeof Plotly === "undefined") {
        showPlotWaiting("Plotly 未加载", "无法绘制性能参数。", true);
        return;
    }

    const visible = allSeries.filter((item) => {
        const key = performanceSeriesKey(item);
        return selectedPerformanceSeries.has(key);
    });
    const plotElement = element("plot");
    const previousScroll = plotElement.scrollTop;
    const visibleKeys = visible.map(performanceSeriesKey);
    const visibleGroups = groupPerformanceSeries(visible);
    const signature = JSON.stringify([String(currentCase || ""), visibleKeys]);
    const canReuse = (
        performancePlotState !== null &&
        performancePlotState.signature === signature &&
        performancePlotState.grid.parentNode === plotElement
    );
    let structureChanged = false;
    if (!canReuse) {
        const plot = clearPlotContainer(true);
        const grid = document.createElement("div");
        const status = document.createElement("div");
        const statusText = document.createElement("span");
        const artifacts = document.createElement("span");
        artifacts.className = "performance-artifacts";
        status.append(statusText, artifacts);
        grid.appendChild(status);

        const cards = new Map();
        visibleGroups.forEach((group) => {
            const key = group.key;
            const card = document.createElement("section");
            card.className = "performance-card";
            const heading = document.createElement("div");
            heading.className = "performance-card-heading";
            const title = document.createElement("span");
            title.className = "performance-card-title";
            const latest = document.createElement("span");
            latest.className = "performance-card-latest";
            heading.append(title, latest);
            const chart = document.createElement("div");
            chart.className = "performance-chart";
            chart.dataset.performanceSeries = key;
            card.append(heading, chart);
            grid.appendChild(card);
            cards.set(key, { card, title, latest, chart });
        });

        let empty = null;
        if (visible.length === 0) {
            empty = document.createElement("div");
            empty.className = "empty-note";
            grid.appendChild(empty);
        }
        plot.appendChild(grid);
        performancePlotState = {
            signature,
            grid,
            status,
            statusText,
            artifacts,
            cards,
            empty,
        };
        structureChanged = true;
    }

    const state = performancePlotState;
    state.grid.className = "performance-grid" + (
        visibleGroups.length > 3 ? " two-columns" : ""
    );
    state.status.className =
        "performance-status " + String(performance.status || "waiting");
    state.statusText.textContent = performanceStatusText(performance);
    replacePerformanceArtifacts(state.artifacts, performance.artifacts);
    if (state.empty !== null) {
        state.empty.textContent = performanceEmptyText(
            performance,
            allSeries.length > 0,
        );
    }
    const x = performance.x || {};
    const xValues = Array.isArray(x.values) ? x.values : [];
    visibleGroups.forEach((group, index) => {
        const items = group.items;
        const key = group.key;
        const nodes = state.cards.get(key);
        nodes.title.textContent = items.length > 1
            ? items.map(performanceSeriesLabel).join(" / ")
            : items[0].header || items[0].name || `性能参数 ${index + 1}`;
        nodes.latest.textContent = performanceGroupLatestText(items);

        const imageName =
            "performance_" +
            String(currentCase || "case").replace(/[^a-zA-Z0-9_-]/g, "_") +
            "_" + String(index + 1);
        const traces = items.map((item) => {
            const colorIndex = allSeries.indexOf(item) % EQUATION_COLORS.length;
            const label = performanceSeriesLabel(item);
            return {
                x: xValues,
                y: Array.isArray(item.values) ? item.values : [],
                name: label,
                mode: "lines",
                connectgaps: false,
                line: { width: 1.8, color: EQUATION_COLORS[colorIndex] },
                hovertemplate:
                    `<b>${label}</b><br>` +
                    `${x.name || "Iteration"} %{x}<br>` +
                    `%{y:.6g}${item.unit ? " " + item.unit : ""}<extra></extra>`,
            };
        });
        const units = Array.from(
            new Set(items.map((item) => String(item.unit || "")).filter(Boolean)),
        );
        Plotly.react(nodes.chart, traces, {
            xaxis: {
                title: `${x.name || "Iteration"}${x.unit ? " [" + x.unit + "]" : ""}`,
                gridcolor: "#edf0f4",
            },
            yaxis: {
                title: units.length === 1
                    ? units[0]
                    : items.map(performanceSeriesLabel).join(" / "),
                type: "linear",
                gridcolor: "#edf0f4",
                exponentformat: "e",
            },
            uirevision: `performance:${String(currentCase || "")}:${key}`,
            legend: {
                orientation: "h",
                x: 0.5,
                xanchor: "center",
                y: 1.08,
                yanchor: "bottom",
            },
            margin: { l: 70, r: 24, t: items.length > 1 ? 42 : 20, b: 58 },
            plot_bgcolor: "#fff",
            paper_bgcolor: "#fff",
            hovermode: items.length > 1 ? "x unified" : "x",
            showlegend: items.length > 1,
        }, {
            responsive: true,
            displaylogo: false,
            scrollZoom: true,
            modeBarButtonsToRemove: ["lasso2d", "select2d"],
            toImageButtonOptions: {
                format: "svg",
                filename: imageName,
                width: EXPORT_IMAGE_SIZE.width,
                height: EXPORT_IMAGE_SIZE.height,
                scale: 1,
            },
        });
    });
    plotElement.scrollTop = previousScroll;
    if (structureChanged) schedulePlotResize();
}

function renderPlot(selected) {
    const metric = element("metricSelect").value;
    if (metric === "performance") {
        renderPerformance(selected);
        return;
    }
    const records = recordsFromSelected(selected).filter(
        (item) => isDisplayEquation(item.equation),
    );
    const equations = Array.from(
        new Set(records.map((item) => String(item.equation || ""))),
    ).filter(Boolean);
    updateEquationControls(equations);
    updateInfo(selected, records);

    if (typeof Plotly === "undefined") {
        showPlotWaiting("Plotly 未加载", "无法绘制收敛残差。");
        return;
    }
    if (records.length === 0) {
        showPlotWaiting(
            "等待完整残差迭代",
            "工况会在 CFX 真正启动后动态出现。",
        );
        return;
    }
    clearPlotContainer(false);
    const metricLabel = {
        rms_res: "RMS Residual",
        max_res: "Max Residual",
        rate: "Rate",
    }[metric];
    const traces = [];
    for (const equation of equations) {
        if (!selectedEquations.has(equation)) continue;
        const series = records
            .filter((item) => item.equation === equation)
            .sort((left, right) => Number(left.iteration) - Number(right.iteration));
        traces.push({
            x: series.map((item) => item.iteration),
            y: series.map((item) => item[metric]),
            name: equation,
            mode: "lines+markers",
            marker: { size: 4 },
            line: {
                width: 1.8,
                color: EQUATION_COLORS[colorIndexForEquation(equation)],
            },
            hovertemplate:
                "<b>" + equation + "</b><br>迭代 %{x}<br>" +
                metricLabel + " %{y:.4e}<extra></extra>",
        });
    }
    const caseLabel = selected.label || selected.case_name || currentCase;
    const layout = {
        title: { text: caseLabel, x: 0.5, xanchor: "center", font: { size: 16 } },
        xaxis: { title: "Outer-loop iteration", gridcolor: "#edf0f4" },
        yaxis: {
            title: metricLabel,
            type: metric === "rate" ? "linear" : "log",
            gridcolor: "#edf0f4",
            exponentformat: "e",
        },
        legend: { orientation: "h", y: -0.2 },
        margin: { l: 72, r: 28, t: 54, b: 92 },
        plot_bgcolor: "#fff",
        paper_bgcolor: "#fff",
        hovermode: "x unified",
    };
    const imageName =
        "convergence_" + String(currentCase || "case").replace(/[^a-zA-Z0-9_-]/g, "_");
    const plotConfig = {
        responsive: true,
        displaylogo: false,
        scrollZoom: true,
        modeBarButtonsToRemove: ["lasso2d", "select2d"],
        toImageButtonOptions: {
            format: "svg",
            filename: imageName,
            width: EXPORT_IMAGE_SIZE.width,
            height: EXPORT_IMAGE_SIZE.height,
            scale: 1,
        },
        modeBarButtonsToAdd: [{
            name: "下载 PNG",
            icon: Plotly.Icons.camera,
            click: (graph) => Plotly.downloadImage(graph, {
                format: "png",
                filename: imageName,
                width: EXPORT_IMAGE_SIZE.width,
                height: EXPORT_IMAGE_SIZE.height,
                scale: 2,
            }),
        }],
    };
    Plotly.react("plot", traces, layout, plotConfig);
    schedulePlotResize();
}

function clearRefreshTimer() {
    if (refreshTimer === null) return;
    window.clearTimeout(refreshTimer);
    refreshTimer = null;
}

function cancelRefreshCycle() {
    clearRefreshTimer();
    refreshGeneration += 1;
    if (refreshController !== null) {
        refreshController.abort();
        refreshController = null;
    }
}

function refreshIsCurrent(generation, controller) {
    return (
        generation === refreshGeneration &&
        refreshController === controller &&
        !controller.signal.aborted
    );
}

function scheduleNextRefresh(generation) {
    if (generation !== refreshGeneration) return;
    clearRefreshTimer();
    refreshTimer = window.setTimeout(() => {
        refreshTimer = null;
        if (generation === refreshGeneration) refreshSnapshot();
    }, monitorConfig.refresh_interval_ms);
}

async function requestSnapshot(caseId, controller) {
    const query = caseId
        ? "?case_id=" + encodeURIComponent(caseId)
        : "";
    const response = await fetch(monitorConfig.snapshot_url + query, {
        cache: "no-store",
        signal: controller.signal,
    });
    if (!response.ok) throw new Error("snapshot request failed");
    return response.json();
}

async function refreshSnapshot() {
    clearRefreshTimer();
    if (refreshController !== null) refreshController.abort();
    const generation = ++refreshGeneration;
    const controller = new AbortController();
    refreshController = controller;
    const requestedCase = currentCase;

    try {
        let snapshot = await requestSnapshot(requestedCase, controller);
        if (!refreshIsCurrent(generation, controller)) return;

        const targetCase = preferredCaseId(snapshot);
        if (
            targetCase &&
            String(snapshot.selected_case_id || "") !== targetCase
        ) {
            snapshot = await requestSnapshot(targetCase, controller);
            if (!refreshIsCurrent(generation, controller)) return;
        }

        const finalCase = preferredCaseId(snapshot);
        if (String(snapshot.selected_case_id || "") !== finalCase) return;
        commitCurrentCase(finalCase);
        latestSnapshot = snapshot;
        renderSummary(snapshot);
        renderCases(snapshot);
        const selected = snapshot.selected_case;
        renderPlot(selected || { records: [], current_iteration: 0 });
    } catch (error) {
        if (
            error.name === "AbortError" ||
            !refreshIsCurrent(generation, controller)
        ) {
            return;
        }
        console.error("CFX monitor refresh failed:", error);
        setStatus("waiting", "连接中断");
    } finally {
        if (refreshIsCurrent(generation, controller)) {
            refreshController = null;
            scheduleNextRefresh(generation);
        }
    }
}

document.addEventListener("DOMContentLoaded", () => {
    if (monitorConfig.registry_mode) {
        element("dirPanel").classList.add("is-hidden");
    }
    element("loadDirBtn").addEventListener("click", loadDirectory);
    element("dirInput").addEventListener("keydown", (event) => {
        if (event.key === "Enter") loadDirectory();
    });
    element("caseSelect").addEventListener("change", (event) => {
        currentCase = event.target.value;
        element("followActive").checked = false;
        resetEquationSelection();
        refreshSnapshot();
    });
    element("followActive").addEventListener("change", () => refreshSnapshot());
    element("metricSelect").addEventListener("change", () => {
        if (latestSnapshot && latestSnapshot.selected_case) {
            renderPlot(latestSnapshot.selected_case);
        }
    });
    element("equationControls").addEventListener("change", (event) => {
        const checkbox = event.target;
        if (!checkbox.matches('input[type="checkbox"]')) return;
        if (checkbox.dataset.performanceSeries !== undefined) {
            const name = checkbox.dataset.performanceSeries;
            if (checkbox.checked) {
                selectedPerformanceSeries.add(name);
            } else {
                selectedPerformanceSeries.delete(name);
            }
        } else if (checkbox.dataset.equation !== undefined) {
            const equation = checkbox.dataset.equation;
            if (checkbox.checked) {
                selectedEquations.add(equation);
            } else {
                selectedEquations.delete(equation);
            }
        } else {
            return;
        }
        if (latestSnapshot && latestSnapshot.selected_case) {
            renderPlot(latestSnapshot.selected_case);
        }
    });

    observePlotContainer();
    startElapsedClock();
    loadCurrentDir();
    refreshSnapshot();
});
