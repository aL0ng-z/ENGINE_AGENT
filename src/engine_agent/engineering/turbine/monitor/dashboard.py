"""Self-contained HTML presentation for the persistent Dashboard service."""

from __future__ import annotations

import json


def dashboard_html(viewer_id: str | None = None) -> str:
    html = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Pipeline Solver Monitor</title>
  <style>
    :root {
      color-scheme: dark;
      --bg: #111315;
      --panel: #191d21;
      --panel-2: #101214;
      --line: #2d343b;
      --text: #e9edf1;
      --muted: #9ba7b2;
      --accent: #4fb3ff;
      --ok: #72d28b;
      --warn: #ffb84f;
      --bad: #ff6b5f;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      min-height: 100vh;
      background: var(--bg);
      color: var(--text);
      font-family: "Segoe UI", "Microsoft YaHei", sans-serif;
    }
    header {
      height: 56px;
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 16px;
      padding: 0 20px;
      border-bottom: 1px solid var(--line);
      background: #15181b;
    }
    h1 {
      margin: 0;
      font-size: 18px;
      font-weight: 650;
      letter-spacing: 0;
    }
    .status {
      color: var(--ok);
      font-size: 13px;
      white-space: nowrap;
    }
    main {
      display: grid;
      grid-template-columns: 280px minmax(420px, 1.1fr) minmax(360px, 0.9fr);
      gap: 1px;
      height: calc(100vh - 56px);
      background: var(--line);
    }
    section, aside {
      min-width: 0;
      min-height: 0;
      background: var(--panel);
      display: flex;
      flex-direction: column;
    }
    .section-head {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: 12px;
      min-height: 45px;
      padding: 10px 16px;
      border-bottom: 1px solid var(--line);
      color: var(--muted);
      font-size: 12px;
    }
    .case-tools {
      padding: 10px 14px;
      border-bottom: 1px solid var(--line);
      color: var(--muted);
      font-size: 12px;
    }
    .selector-grid {
      display: grid;
      gap: 8px;
      margin-bottom: 10px;
    }
    .selector-label {
      display: grid;
      grid-template-columns: 58px minmax(0, 1fr);
      align-items: center;
      gap: 8px;
    }
    .selector-label select {
      min-width: 0;
      width: 100%;
      padding: 5px 7px;
      border: 1px solid #39434c;
      border-radius: 4px;
      background: #101418;
      color: var(--text);
      font: inherit;
    }
    .run-summary {
      min-height: 34px;
      padding: 8px 14px;
      border-bottom: 1px solid var(--line);
      color: var(--muted);
      font-size: 11px;
      line-height: 1.45;
      overflow-wrap: anywhere;
    }
    .follow-label {
      display: inline-flex;
      align-items: center;
      gap: 7px;
      cursor: pointer;
      user-select: none;
    }
    .follow-label input {
      margin: 0;
      accent-color: var(--accent);
    }
    #cases {
      overflow: auto;
      padding: 8px;
    }
    .stage-group { margin-bottom: 10px; }
    .stage-title {
      padding: 4px 8px 7px;
      color: var(--muted);
      font-size: 10px;
      font-weight: 700;
      letter-spacing: .08em;
      text-transform: uppercase;
    }
    .case-item {
      width: 100%;
      display: grid;
      grid-template-columns: 8px 1fr;
      gap: 9px;
      align-items: start;
      margin: 0 0 6px;
      padding: 9px;
      border: 1px solid transparent;
      border-radius: 6px;
      background: transparent;
      color: var(--text);
      text-align: left;
      cursor: pointer;
      font: inherit;
    }
    .case-item:hover, .case-item.active {
      border-color: #3b4650;
      background: #14181c;
    }
    .case-dot {
      width: 7px;
      height: 7px;
      margin-top: 7px;
      border-radius: 50%;
      background: var(--muted);
    }
    .case-dot.running { background: var(--accent); }
    .case-dot.postprocessing { background: var(--warn); }
    .case-dot.success { background: var(--ok); }
    .case-dot.error { background: var(--bad); }
    .case-dot.skipped { background: #7f8b96; }
    .case-title {
      font-size: 13px;
      line-height: 1.25;
      overflow-wrap: anywhere;
    }
    .case-meta {
      margin-top: 4px;
      color: var(--muted);
      font-size: 11px;
      line-height: 1.35;
      overflow-wrap: anywhere;
    }
    .chart-tools {
      display: flex;
      align-items: center;
      gap: 12px;
      min-height: 38px;
      padding: 8px 16px;
      border-bottom: 1px solid var(--line);
      background: #14181c;
      overflow-x: auto;
      color: var(--muted);
      font-size: 12px;
    }
    .curve-tabs {
      display: flex;
      align-items: stretch;
      min-height: 39px;
      padding: 0 12px;
      border-bottom: 1px solid var(--line);
      background: #14181c;
    }
    .curve-tab {
      min-width: 118px;
      padding: 9px 14px 8px;
      border: 0;
      border-bottom: 2px solid transparent;
      background: transparent;
      color: var(--muted);
      cursor: pointer;
      font: 600 12px/1.5 "Segoe UI", "Microsoft YaHei", sans-serif;
    }
    .curve-tab:hover { color: var(--text); background: #171c20; }
    .curve-tab.active { border-bottom-color: var(--accent); color: var(--text); }
    .chart-pane { display: none; flex: 1; min-height: 0; flex-direction: column; }
    .chart-pane.active { display: flex; }
    .filter-label {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      white-space: nowrap;
      cursor: pointer;
      user-select: none;
    }
    .filter-label input {
      width: 13px;
      height: 13px;
      margin: 0;
      accent-color: var(--equation-color);
      cursor: pointer;
    }
    .filter-swatch {
      width: 12px;
      height: 2px;
      background: var(--equation-color);
      flex: 0 0 auto;
    }
    #chart, .performance-canvas {
      width: 100%;
      flex: 1;
      min-height: 0;
      display: block;
      background: var(--panel-2);
    }
    .performance-summary {
      min-height: 38px;
      padding: 8px 16px;
      border-bottom: 1px solid var(--line);
      background: #14181c;
      color: var(--muted);
      font-size: 12px;
      line-height: 21px;
      overflow-wrap: anywhere;
    }
    .performance-summary.ready, .performance-summary.complete { color: var(--ok); }
    .performance-summary.waiting, .performance-summary.disabled,
    .performance-summary.sampling, .performance-summary.finalizing { color: var(--muted); }
    .performance-summary.stale { color: var(--warn); }
    .performance-summary.error, .performance-summary.missing,
    .performance-summary.unavailable { color: var(--bad); }
    .performance-grid {
      display: grid;
      grid-template-columns: minmax(0, 1fr);
      gap: 8px;
      flex: 1;
      min-height: 0;
      overflow: auto;
      padding: 8px;
      background: #121619;
    }
    .performance-grid.two-columns { grid-template-columns: repeat(2, minmax(280px, 1fr)); }
    .performance-grid.four-plots {
      grid-template-rows: minmax(0, 1.08fr) minmax(0, 0.92fr);
      overflow: hidden;
    }
    .performance-empty {
      align-self: stretch;
      min-height: 210px;
      padding: 28px 24px;
      background: var(--panel-2);
      color: var(--muted);
      font-size: 13px;
    }
    .performance-empty.error { color: var(--bad); }
    .performance-card {
      display: flex;
      flex-direction: column;
      min-width: 0;
      min-height: 260px;
      background: var(--panel-2);
      border: 1px solid #293139;
      border-radius: 6px;
      overflow: hidden;
    }
    .performance-grid.four-plots .performance-card {
      min-height: 0;
    }
    .performance-card-head {
      display: flex;
      align-items: flex-start;
      justify-content: space-between;
      gap: 12px;
      min-height: 50px;
      padding: 9px 13px 8px;
      border-bottom: 1px solid #242a30;
      background: #12171b;
    }
    .performance-title { color: var(--text); font-size: 12px; line-height: 1.35; overflow-wrap: anywhere; }
    .performance-unit { margin-top: 2px; color: var(--muted); font-size: 10px; }
    .performance-latest {
      color: var(--accent);
      font: 600 12px/1.4 Consolas, "Cascadia Mono", monospace;
      text-align: right;
      white-space: nowrap;
    }
    .performance-latest-list {
      display: flex;
      flex-direction: column;
      align-items: flex-end;
      gap: 3px;
      min-width: 150px;
    }
    .performance-latest-row {
      display: grid;
      grid-template-columns: 11px auto auto;
      align-items: center;
      gap: 5px;
      width: 100%;
      color: var(--muted);
      font-size: 10px;
      white-space: nowrap;
    }
    .performance-latest-row .performance-latest {
      color: var(--text);
      font-size: 11px;
    }
    .performance-line-swatch {
      width: 10px;
      height: 2px;
      background: var(--series-color);
    }
    .performance-canvas { min-height: 198px; }
    .performance-grid.four-plots .performance-canvas { min-height: 0; }
    #log {
      margin: 0;
      padding: 14px 16px;
      flex: 1;
      overflow: auto;
      background: #0d0f11;
      color: #d8dee5;
      font: 12px/1.45 Consolas, "Cascadia Mono", monospace;
      white-space: pre-wrap;
    }
    @media (max-width: 1100px) {
      main { grid-template-columns: 240px 1fr; grid-template-rows: 52vh 1fr; }
      section.log-panel { grid-column: 1 / 3; }
    }
    @media (max-width: 760px) {
      header { align-items: flex-start; height: auto; padding: 12px 16px; flex-direction: column; }
      main { grid-template-columns: 1fr; grid-template-rows: 190px 45vh 1fr; height: auto; min-height: calc(100vh - 80px); }
      section.log-panel { grid-column: auto; }
      .performance-grid.two-columns {
        grid-template-columns: minmax(0, 1fr);
        grid-template-rows: none;
        overflow: auto;
      }
      .performance-grid.four-plots .performance-card { min-height: 260px; }
      .performance-grid.four-plots .performance-canvas { min-height: 198px; }
    }
  </style>
</head>
<body>
  <header>
    <h1>Pipeline Solver Monitor</h1>
    <div class="status" id="status">waiting for solver output</div>
  </header>
  <main>
    <aside>
      <div class="section-head">
        <span>Cases</span>
        <span id="summary">0 total</span>
      </div>
      <div class="case-tools">
        <div class="selector-grid">
          <label class="selector-label">
            <span>Machine</span>
            <select id="machineSelect" aria-label="Machine"></select>
          </label>
          <label class="selector-label">
            <span>Run</span>
            <select id="runSelect" aria-label="Run"></select>
          </label>
        </div>
        <label class="follow-label">
          <input id="followActive" type="checkbox" checked>
          <span>Follow latest active run / case</span>
        </label>
      </div>
      <div class="run-summary" id="runSummary">Waiting for registered runs.</div>
      <div id="cases"></div>
    </aside>
    <section>
      <div class="section-head">
        <span id="caseTitle">Solver curves</span>
        <span id="count">0 residual rows</span>
      </div>
      <div class="curve-tabs" role="tablist" aria-label="Solver curve views">
        <button class="curve-tab active" id="convergenceTab" type="button" role="tab" aria-selected="true" aria-controls="convergencePane" data-pane="convergence">Convergence</button>
        <button class="curve-tab" id="performanceTab" type="button" role="tab" aria-selected="false" aria-controls="performancePane" data-pane="performance">Performance</button>
      </div>
      <div class="chart-pane active" id="convergencePane" role="tabpanel" aria-labelledby="convergenceTab">
        <div class="chart-tools" id="filters" aria-label="Convergence variable filters"></div>
        <canvas id="chart"></canvas>
      </div>
      <div class="chart-pane" id="performancePane" role="tabpanel" aria-labelledby="performanceTab">
        <div class="performance-summary waiting" id="performanceSummary">Waiting for CFX performance data.</div>
        <div class="performance-grid" id="performanceCharts"></div>
      </div>
    </section>
    <section class="log-panel">
      <div class="section-head">
        <span>Solver log</span>
        <span id="logPath"></span>
      </div>
      <pre id="log"></pre>
    </section>
  </main>
  <script>
    const records = [];
    const logEl = document.getElementById("log");
    const statusEl = document.getElementById("status");
    const countEl = document.getElementById("count");
    const filtersEl = document.getElementById("filters");
    const casesEl = document.getElementById("cases");
    const summaryEl = document.getElementById("summary");
    const caseTitleEl = document.getElementById("caseTitle");
    const logPathEl = document.getElementById("logPath");
    const followActiveEl = document.getElementById("followActive");
    const machineSelectEl = document.getElementById("machineSelect");
    const runSelectEl = document.getElementById("runSelect");
    const runSummaryEl = document.getElementById("runSummary");
    const performanceSummaryEl = document.getElementById("performanceSummary");
    const performanceChartsEl = document.getElementById("performanceCharts");
    const curveTabs = [...document.querySelectorAll(".curve-tab")];
    const chartPanes = [...document.querySelectorAll(".chart-pane")];
    const canvas = document.getElementById("chart");
    const ctx = canvas.getContext("2d");
    const colors = ["#4fb3ff", "#ff6b5f", "#72d28b", "#b78cff", "#ffb84f", "#58d7d3", "#d08968", "#df7fc3"];
    const equationVisibility = new Map();
    const equationOrder = [];
    let selectedCaseId = null;
    let selectedMachineType = null;
    let selectedRunId = null;
    let selectedRun = null;
    let activeCurvePane = "convergence";
    let performanceSnapshot = { status: "waiting", series: [], x: { values: [] } };
    let performanceChartGroups = [];
    let archiveData = null;
    let refreshTimer = null;
    const viewerId = (
      window.crypto && typeof window.crypto.randomUUID === "function"
        ? window.crypto.randomUUID()
        : "viewer-" + Date.now() + "-" + Math.random().toString(16).slice(2)
    );

    function equationsFromRecords() {
      return [...new Set(records.map(r => r.equation))];
    }

    function equationColor(equation) {
      const index = Math.max(0, equationOrder.indexOf(equation));
      return colors[index % colors.length];
    }

    function isEquationVisible(equation) {
      return equationVisibility.get(equation) !== false;
    }

    function isEquationVisibleByDefault(equation) {
      const normalized = String(equation || "").replace(/[^a-z0-9]+/gi, "").toLowerCase();
      return normalized !== "wallscale";
    }

    function visibleRecords() {
      return records.filter(r => isEquationVisible(r.equation));
    }

    function iterationTicks(minIter, maxIter) {
      const lowerValue = Number(minIter);
      const upperValue = Number(maxIter);
      if (!Number.isFinite(lowerValue) || !Number.isFinite(upperValue)) return [1];
      const lower = Math.ceil(Math.min(lowerValue, upperValue));
      const upper = Math.floor(Math.max(lowerValue, upperValue));
      if (upper <= lower) return [Math.round((lowerValue + upperValue) / 2)];
      const targetCount = 6;
      const rawStep = Math.max(1, Math.ceil((upper - lower) / (targetCount - 1)));
      const magnitude = Math.pow(10, Math.floor(Math.log10(rawStep)));
      const candidates = [1, 2, 5, 10].map(value => value * magnitude);
      const step = candidates.find(value => value >= rawStep) || 10 * magnitude;
      const ticks = [];
      for (let iter = lower; iter <= upper; iter += step) ticks.push(iter);
      if (ticks[ticks.length - 1] !== upper) ticks.push(upper);
      return ticks;
    }

    function updateCount() {
      if (activeCurvePane === "performance") {
        const rows = Number(performanceSnapshot.row_count || 0);
        const sampled = Number(performanceSnapshot.sampled_count || rows);
        countEl.textContent = rows + " performance rows";
        if (sampled && sampled !== rows) countEl.textContent += " / " + sampled + " plotted";
        return;
      }
      const visibleCount = visibleRecords().length;
      countEl.textContent = records.length + " residual rows";
      if (records.length && visibleCount !== records.length) {
        countEl.textContent += " / " + visibleCount + " visible";
      }
    }

    function syncEquationControls() {
      const equations = equationsFromRecords();
      equations.forEach(equation => {
        if (!equationOrder.includes(equation)) equationOrder.push(equation);
        if (!equationVisibility.has(equation)) {
          equationVisibility.set(equation, isEquationVisibleByDefault(equation));
        }
      });

      filtersEl.textContent = "";
      if (!equations.length) {
        filtersEl.textContent = "Variables will appear after residual rows arrive.";
        return;
      }

      equations.forEach(equation => {
        const label = document.createElement("label");
        label.className = "filter-label";
        label.style.setProperty("--equation-color", equationColor(equation));

        const input = document.createElement("input");
        input.type = "checkbox";
        input.checked = isEquationVisible(equation);
        input.addEventListener("change", () => {
          equationVisibility.set(equation, input.checked);
          updateCount();
          drawChart();
        });

        const swatch = document.createElement("span");
        swatch.className = "filter-swatch";

        const text = document.createElement("span");
        text.textContent = equation;

        label.append(input, swatch, text);
        filtersEl.appendChild(label);
      });
    }

    function caseKey(item) {
      return [item.machine_type, item.run_id, item.geometry_case_id, item.condition_id]
        .map(value => String(value || ""))
        .join("|");
    }

    function renderCases(run) {
      const summary = run && run.case_summary ? run.case_summary : {};
      summaryEl.textContent = `${summary.total || 0} total / ${summary.accepted || 0} accepted / ${summary.rejected || 0} rejected / ${summary.errors || 0} error`;
      casesEl.textContent = "";
      if (!run || !Array.isArray(run.cases) || !run.cases.length) {
        casesEl.textContent = "Waiting for registered cases.";
        return;
      }
      const stages = Array.isArray(run.stages) && run.stages.length
        ? run.stages
        : [{ stage: "Cases", cases: run.cases }];
      stages.forEach(stage => {
        const group = document.createElement("div");
        group.className = "stage-group";
        const stageTitle = document.createElement("div");
        stageTitle.className = "stage-title";
        stageTitle.textContent = stage.stage || "Cases";
        group.appendChild(stageTitle);
        (stage.cases || []).forEach(item => {
          const identity = caseKey(item);
          const button = document.createElement("button");
          button.className = "case-item" + (identity === selectedCaseId ? " active" : "");
          button.addEventListener("click", () => {
            selectedCaseId = identity;
            followActiveEl.checked = false;
            renderCases(selectedRun);
            if (archiveData) renderArchiveCase();
            else fetchSelectedDetail();
          });

          const dot = document.createElement("span");
          dot.className = "case-dot " + (item.status || "pending");
          const content = document.createElement("span");
          const title = document.createElement("div");
          title.className = "case-title";
          title.textContent = item.label || item.condition_id;
          const meta = document.createElement("div");
          meta.className = "case-meta";
          const operatingData = item.operating_condition || {};
          const operating = [
            operatingData.search_direction,
            operatingData.speed_percent == null ? null : `${formatNumber(operatingData.speed_percent)}%`,
            operatingData.rotation_speed_rpm == null ? null : `${formatNumber(operatingData.rotation_speed_rpm)} rpm`,
            operatingData.outlet_pressure_pa == null ? null : `${formatNumber(operatingData.outlet_pressure_pa)} Pa`
          ].filter(Boolean).join(" · ");
          const assessment = item.assessment || {};
          const convergence = assessment.convergence || assessment;
          const rms = convergence.final_max_rms;
          const acceptance = item.acceptance_status && item.acceptance_status !== "not_assessed"
            ? ` · ${item.acceptance_status}${rms == null ? "" : " · RMS " + formatNumber(rms)}${item.rejection_reason ? ": " + item.rejection_reason : ""}`
            : "";
          meta.textContent = `${item.status || "pending"}${operating ? " · " + operating : ""}${acceptance}${item.message ? " · " + item.message : ""}`;
          content.append(title, meta);
          button.append(dot, content);
          group.appendChild(button);
        });
        casesEl.appendChild(group);
      });
    }

    function resizeCanvas() {
      const rect = canvas.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      const ratio = window.devicePixelRatio || 1;
      canvas.width = Math.max(1, Math.floor(rect.width * ratio));
      canvas.height = Math.max(1, Math.floor(rect.height * ratio));
      ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
      drawChart();
    }

    function drawChart() {
      const width = canvas.clientWidth;
      const height = canvas.clientHeight;
      ctx.clearRect(0, 0, width, height);
      ctx.fillStyle = "#101214";
      ctx.fillRect(0, 0, width, height);

      const pad = { left: 58, right: 18, top: 24, bottom: 42 };
      const plotW = Math.max(1, width - pad.left - pad.right);
      const plotH = Math.max(1, height - pad.top - pad.bottom);
      ctx.strokeStyle = "#2d343b";
      ctx.lineWidth = 1;
      ctx.strokeRect(pad.left, pad.top, plotW, plotH);

      if (!records.length) {
        ctx.fillStyle = "#9ba7b2";
        ctx.font = "13px Segoe UI";
        ctx.fillText("Waiting for residual rows...", pad.left + 18, pad.top + 32);
        return;
      }

      const selectedRecords = visibleRecords();
      if (!selectedRecords.length) {
        ctx.fillStyle = "#9ba7b2";
        ctx.font = "13px Segoe UI";
        ctx.fillText("No variables selected.", pad.left + 18, pad.top + 32);
        return;
      }

      const equations = equationsFromRecords().filter(isEquationVisible);
      const maxIter = Math.max(...records.map(r => r.iteration), 1);
      const values = selectedRecords.map(r => Math.max(Number(r.rms_res), 1e-300));
      const minLog = Math.floor(Math.log10(Math.min(...values)));
      const maxLog = Math.ceil(Math.log10(Math.max(...values)));
      const logSpan = Math.max(1, maxLog - minLog);

      function x(iter) { return pad.left + ((iter - 1) / Math.max(1, maxIter - 1)) * plotW; }
      function y(value) { return pad.top + (maxLog - Math.log10(Math.max(value, 1e-300))) / logSpan * plotH; }

      ctx.strokeStyle = "#263039";
      ctx.fillStyle = "#7f8b96";
      ctx.font = "11px Segoe UI";
      for (let i = minLog; i <= maxLog; i++) {
        const yy = y(Math.pow(10, i));
        ctx.beginPath();
        ctx.moveTo(pad.left, yy);
        ctx.lineTo(pad.left + plotW, yy);
        ctx.stroke();
        ctx.fillText("1e" + i, 10, yy + 4);
      }

      ctx.textAlign = "center";
      ctx.textBaseline = "top";
      iterationTicks(1, maxIter).forEach(iter => {
        const xx = x(iter);
        ctx.beginPath();
        ctx.moveTo(xx, pad.top);
        ctx.lineTo(xx, pad.top + plotH);
        ctx.stroke();
        ctx.fillText(String(iter), xx, pad.top + plotH + 8);
      });
      ctx.textAlign = "left";
      ctx.textBaseline = "alphabetic";

      equations.forEach(equation => {
        const series = records.filter(r => r.equation === equation);
        ctx.strokeStyle = equationColor(equation);
        ctx.lineWidth = 1.8;
        ctx.beginPath();
        series.forEach((r, pointIndex) => {
          const xx = x(r.iteration);
          const yy = y(Number(r.rms_res));
          if (pointIndex === 0) ctx.moveTo(xx, yy);
          else ctx.lineTo(xx, yy);
        });
        ctx.stroke();
      });

      ctx.fillStyle = "#9ba7b2";
      ctx.fillText("Iteration", pad.left + plotW / 2 - 20, height - 14);
      ctx.save();
      ctx.translate(16, pad.top + plotH / 2 + 28);
      ctx.rotate(-Math.PI / 2);
      ctx.fillText("RMS residual", 0, 0);
      ctx.restore();
    }

    function setActiveCurvePane(name) {
      activeCurvePane = name === "performance" ? "performance" : "convergence";
      curveTabs.forEach(tab => {
        const active = tab.dataset.pane === activeCurvePane;
        tab.classList.toggle("active", active);
        tab.setAttribute("aria-selected", active ? "true" : "false");
      });
      chartPanes.forEach(pane => {
        pane.classList.toggle("active", pane.id === activeCurvePane + "Pane");
      });
      updateCount();
      window.requestAnimationFrame(() => {
        if (activeCurvePane === "performance") drawPerformanceCharts();
        else resizeCanvas();
      });
    }

    function formatNumber(value) {
      const number = Number(value);
      if (!Number.isFinite(number)) return "—";
      const magnitude = Math.abs(number);
      if ((magnitude > 0 && magnitude < 1e-3) || magnitude >= 1e4) return number.toExponential(4);
      return Number(number.toPrecision(7)).toString();
    }

    function formatUpdatedAt(value) {
      const timestamp = Number(value);
      if (!Number.isFinite(timestamp) || timestamp <= 0) return "";
      return new Date(timestamp * 1000).toLocaleTimeString();
    }

    function performanceStatusText(performance) {
      const status = String(performance.status || "waiting").toLowerCase();
      const rows = Number(performance.row_count || 0);
      const updated = formatUpdatedAt(performance.updated_at);
      const error = performance.error ? String(performance.error) : "";
      if (status === "disabled") return "Performance monitoring is disabled for this case.";
      if (status === "missing") return "Registered performance history is missing." + (error ? " " + error : "");
      if (status === "unavailable") return "Performance data is unavailable." + (error ? " " + error : "");
      if (status === "error") return "Performance monitor error." + (error ? " " + error : "");
      if (status === "stale") {
        return `Showing ${rows} rows from the last valid update${updated ? " at " + updated : ""}.` +
          (error ? " Latest update failed: " + error : "");
      }
      if (status === "sampling") return `Collecting CFX performance data${rows ? " · " + rows + " rows" : ""}.`;
      if (status === "finalizing") return `Finalizing CFX performance history${rows ? " · " + rows + " rows" : ""}.`;
      if (status === "complete") return `${rows} final performance rows${updated ? " · updated " + updated : ""}`;
      if (status === "ready") {
        return `${rows} performance rows${updated ? " · updated " + updated : ""}`;
      }
      return "Waiting for CFX performance variables and monitor data." + (error ? " " + error : "");
    }

    function buildPerformanceChartGroups(series) {
      const groups = [];
      const groupsByKey = new Map();
      series.forEach((item, seriesIndex) => {
        const declaredGroup = String(item.plot_group || "").trim();
        const key = declaredGroup ? "group:" + declaredGroup : "series:" + seriesIndex;
        let group = groupsByKey.get(key);
        if (!group) {
          group = {
            key,
            title: item.group_title || item.header || item.name || `Performance series ${seriesIndex + 1}`,
            items: []
          };
          groupsByKey.set(key, group);
          groups.push(group);
        }
        group.items.push({ item, seriesIndex });
      });
      return groups;
    }

    function performanceLatestValue(item) {
      const values = Array.isArray(item.values) ? item.values : [];
      const validValues = values.map(numericValue).filter(value => value !== null);
      const explicitLatest = numericValue(item.latest);
      return explicitLatest !== null ? explicitLatest : validValues[validValues.length - 1];
    }

    function renderPerformance(performance) {
      performanceSnapshot = performance && typeof performance === "object"
        ? performance
        : { status: "waiting", series: [], x: { values: [] } };
      const status = String(performanceSnapshot.status || "waiting").toLowerCase();
      const series = Array.isArray(performanceSnapshot.series) ? performanceSnapshot.series : [];
      performanceChartGroups = buildPerformanceChartGroups(series);
      const previousScrollTop = performanceChartsEl.scrollTop;
      performanceSummaryEl.className = "performance-summary " + status;
      performanceSummaryEl.textContent = performanceStatusText(performanceSnapshot);
      performanceChartsEl.textContent = "";
      performanceChartsEl.className = [
        "performance-grid",
        performanceChartGroups.length > 3 ? "two-columns" : "",
        performanceChartGroups.length === 4 ? "four-plots" : ""
      ].filter(Boolean).join(" ");

      if (!performanceChartGroups.length) {
        const empty = document.createElement("div");
        empty.className = "performance-empty" + (["error", "unavailable"].includes(status) ? " error" : "");
        empty.textContent = performanceStatusText(performanceSnapshot);
        performanceChartsEl.appendChild(empty);
        updateCount();
        return;
      }

      performanceChartGroups.forEach((group, groupIndex) => {
        const firstItem = group.items[0].item;
        const units = [...new Set(group.items.map(entry => String(entry.item.unit || "")).filter(Boolean))];
        const unit = units.length === 1 ? units[0] : "";
        const card = document.createElement("article");
        card.className = "performance-card";
        const head = document.createElement("div");
        head.className = "performance-card-head";
        const titleGroup = document.createElement("div");
        const title = document.createElement("div");
        title.className = "performance-title";
        title.textContent = group.items.length > 1
          ? group.title
          : firstItem.header || firstItem.name || `Performance series ${groupIndex + 1}`;
        const unitEl = document.createElement("div");
        unitEl.className = "performance-unit";
        unitEl.textContent = unit ? "Unit: " + unit : "SI units";
        titleGroup.append(title, unitEl);
        let latestEl;
        if (group.items.length === 1) {
          latestEl = document.createElement("div");
          latestEl.className = "performance-latest";
          latestEl.textContent = formatNumber(performanceLatestValue(firstItem)) + (unit ? " " + unit : "");
        } else {
          latestEl = document.createElement("div");
          latestEl.className = "performance-latest-list";
          group.items.forEach(entry => {
            const item = entry.item;
            const itemUnit = String(item.unit || "");
            const row = document.createElement("div");
            row.className = "performance-latest-row";
            const swatch = document.createElement("span");
            swatch.className = "performance-line-swatch";
            swatch.style.setProperty("--series-color", colors[entry.seriesIndex % colors.length]);
            const label = document.createElement("span");
            label.textContent = item.legend_label || item.name || `Series ${entry.seriesIndex + 1}`;
            const value = document.createElement("span");
            value.className = "performance-latest";
            value.textContent = formatNumber(performanceLatestValue(item)) + (itemUnit ? " " + itemUnit : "");
            row.append(swatch, label, value);
            latestEl.appendChild(row);
          });
        }
        const seriesCanvas = document.createElement("canvas");
        seriesCanvas.className = "performance-canvas";
        seriesCanvas.dataset.groupIndex = String(groupIndex);
        head.append(titleGroup, latestEl);
        card.append(head, seriesCanvas);
        performanceChartsEl.appendChild(card);
      });
      updateCount();
      window.requestAnimationFrame(() => {
        performanceChartsEl.scrollTop = previousScrollTop;
        drawPerformanceCharts();
      });
    }

    function numericValue(value) {
      if (value === null || value === undefined || value === "") return null;
      const number = Number(value);
      return Number.isFinite(number) ? number : null;
    }

    function drawPerformanceCharts() {
      if (activeCurvePane !== "performance") return;
      performanceChartsEl.querySelectorAll(".performance-canvas").forEach(seriesCanvas => {
        const index = Number(seriesCanvas.dataset.groupIndex || 0);
        if (performanceChartGroups[index]) {
          drawPerformanceChart(seriesCanvas, performanceChartGroups[index]);
        }
      });
    }

    function drawPerformanceChart(seriesCanvas, group) {
      const rect = seriesCanvas.getBoundingClientRect();
      if (!rect.width || !rect.height) return;
      const ratio = window.devicePixelRatio || 1;
      seriesCanvas.width = Math.max(1, Math.floor(rect.width * ratio));
      seriesCanvas.height = Math.max(1, Math.floor(rect.height * ratio));
      const seriesContext = seriesCanvas.getContext("2d");
      seriesContext.setTransform(ratio, 0, 0, ratio, 0, 0);
      const width = rect.width;
      const height = rect.height;
      seriesContext.fillStyle = "#101214";
      seriesContext.fillRect(0, 0, width, height);

      const xDescriptor = performanceSnapshot.x || {};
      const xValues = Array.isArray(xDescriptor.values) ? xDescriptor.values : [];
      const plottedSeries = group.items.map(entry => {
        const values = Array.isArray(entry.item.values) ? entry.item.values : [];
        const points = [];
        values.forEach((rawValue, pointIndex) => {
          const yValue = numericValue(rawValue);
          const xValue = pointIndex < xValues.length ? numericValue(xValues[pointIndex]) : pointIndex + 1;
          if (xValue !== null && yValue !== null) points.push({ x: xValue, y: yValue });
        });
        return { ...entry, points };
      });
      const allPoints = plottedSeries.flatMap(entry => entry.points);

      const pad = { left: 68, right: 18, top: 16, bottom: 45 };
      const plotWidth = Math.max(1, width - pad.left - pad.right);
      const plotHeight = Math.max(1, height - pad.top - pad.bottom);
      seriesContext.strokeStyle = "#2d343b";
      seriesContext.lineWidth = 1;
      seriesContext.strokeRect(pad.left, pad.top, plotWidth, plotHeight);
      if (!allPoints.length) {
        seriesContext.fillStyle = "#9ba7b2";
        seriesContext.font = "12px Segoe UI";
        seriesContext.fillText("Waiting for numeric samples...", pad.left + 12, pad.top + 27);
        return;
      }

      const xMin = Math.min(...allPoints.map(point => point.x));
      const xMax = Math.max(...allPoints.map(point => point.x));
      let yMin = Math.min(...allPoints.map(point => point.y));
      let yMax = Math.max(...allPoints.map(point => point.y));
      const yMargin = yMax === yMin ? Math.max(Math.abs(yMin) * 0.05, 1e-6) : (yMax - yMin) * 0.08;
      yMin -= yMargin;
      yMax += yMargin;

      const xPosition = value => pad.left + (value - xMin) / Math.max(1, xMax - xMin) * plotWidth;
      const yPosition = value => pad.top + (yMax - value) / (yMax - yMin) * plotHeight;
      const tickCount = 5;
      seriesContext.strokeStyle = "#263039";
      seriesContext.fillStyle = "#7f8b96";
      seriesContext.font = "10px Segoe UI";
      for (let tick = 0; tick < tickCount; tick++) {
        const fraction = tick / (tickCount - 1);
        const yValue = yMax - fraction * (yMax - yMin);
        const yy = pad.top + fraction * plotHeight;
        seriesContext.beginPath();
        seriesContext.moveTo(pad.left, yy);
        seriesContext.lineTo(pad.left + plotWidth, yy);
        seriesContext.stroke();
        seriesContext.textAlign = "right";
        seriesContext.fillText(formatNumber(yValue), pad.left - 7, yy + 3);
      }
      iterationTicks(xMin, xMax).forEach(iter => {
        const xx = xPosition(iter);
        seriesContext.beginPath();
        seriesContext.moveTo(xx, pad.top);
        seriesContext.lineTo(xx, pad.top + plotHeight);
        seriesContext.stroke();
        seriesContext.textAlign = "center";
        seriesContext.fillText(String(iter), xx, pad.top + plotHeight + 15);
      });

      plottedSeries.forEach(entry => {
        const lineColor = colors[entry.seriesIndex % colors.length];
        seriesContext.strokeStyle = lineColor;
        seriesContext.lineWidth = 1.8;
        seriesContext.lineJoin = "round";
        seriesContext.beginPath();
        entry.points.forEach((point, pointIndex) => {
          const xx = xPosition(point.x);
          const yy = yPosition(point.y);
          if (pointIndex === 0) seriesContext.moveTo(xx, yy);
          else seriesContext.lineTo(xx, yy);
        });
        seriesContext.stroke();
        if (entry.points.length === 1) {
          seriesContext.fillStyle = lineColor;
          seriesContext.beginPath();
          seriesContext.arc(
            xPosition(entry.points[0].x),
            yPosition(entry.points[0].y),
            2.7,
            0,
            Math.PI * 2
          );
          seriesContext.fill();
        }
      });

      seriesContext.fillStyle = "#9ba7b2";
      seriesContext.textAlign = "center";
      seriesContext.font = "10px Segoe UI";
      seriesContext.fillText("Iteration", pad.left + plotWidth / 2, height - 7);
      seriesContext.textAlign = "left";
    }

    let latestSnapshot = null;

    function replaceSelectOptions(select, values, selectedValue, labelFor) {
      select.textContent = "";
      values.forEach(value => {
        const option = document.createElement("option");
        option.value = value;
        option.textContent = labelFor(value);
        select.appendChild(option);
      });
      if (selectedValue != null) select.value = selectedValue;
      select.disabled = values.length === 0 || Boolean(archiveData);
    }

    function syncNavigation(snapshot) {
      const runs = Array.isArray(snapshot.runs) ? snapshot.runs : [];
      if (!runs.length) {
        selectedRun = null;
        selectedMachineType = null;
        selectedRunId = null;
        selectedCaseId = null;
        replaceSelectOptions(machineSelectEl, [], null, value => value);
        replaceSelectOptions(runSelectEl, [], null, value => value);
        runSummaryEl.textContent = "Waiting for registered runs.";
        renderCases(null);
        return null;
      }

      let target = runs.find(run =>
        run.machine_type === selectedMachineType && run.run_id === selectedRunId
      );
      if (followActiveEl.checked) {
        target = runs.find(run => String(run.status || "").toLowerCase() === "running") || target || runs[0];
      } else if (!target) {
        target = runs.find(run => run.machine_type === selectedMachineType) || runs[0];
      }
      selectedMachineType = target.machine_type;
      selectedRunId = target.run_id;

      const machineTypes = [...new Set(runs.map(run => run.machine_type))];
      replaceSelectOptions(machineSelectEl, machineTypes, selectedMachineType, value => value);
      const machineRuns = runs.filter(run => run.machine_type === selectedMachineType);
      if (!machineRuns.some(run => run.run_id === selectedRunId)) {
        selectedRunId = machineRuns[0] ? machineRuns[0].run_id : null;
      }
      replaceSelectOptions(
        runSelectEl,
        machineRuns.map(run => run.run_id),
        selectedRunId,
        value => {
          const run = machineRuns.find(item => item.run_id === value);
          return run ? `${run.run_id} · ${run.status}` : value;
        }
      );
      selectedRun = machineRuns.find(run => run.run_id === selectedRunId) || null;
      const cases = selectedRun && Array.isArray(selectedRun.cases) ? selectedRun.cases : [];
      if (followActiveEl.checked) {
        const activeCases = cases
          .filter(item => ["pending", "running", "solving", "postprocessing"].includes(String(item.status || "").toLowerCase()))
          .sort((left, right) => Number(right.updated_at || 0) - Number(left.updated_at || 0));
        if (activeCases.length) selectedCaseId = caseKey(activeCases[0]);
      }
      if (!cases.some(item => caseKey(item) === selectedCaseId)) {
        const newest = [...cases].sort((left, right) => Number(right.updated_at || 0) - Number(left.updated_at || 0))[0];
        selectedCaseId = newest ? caseKey(newest) : null;
      }
      const warnings = selectedRun && selectedRun.summary && Array.isArray(selectedRun.summary.warnings)
        ? selectedRun.summary.warnings.length
        : 0;
      runSummaryEl.textContent = selectedRun
        ? `${selectedRun.machine_type} / ${selectedRun.run_id} · ${selectedRun.status}${selectedRun.message ? " · " + selectedRun.message : ""}${warnings ? " · " + warnings + " warning(s)" : ""}`
        : "Waiting for registered runs.";
      renderCases(selectedRun);
      return selectedRun;
    }

    function selectedCaseSummary() {
      if (!selectedRun || !Array.isArray(selectedRun.cases)) return null;
      return selectedRun.cases.find(item => caseKey(item) === selectedCaseId) || null;
    }

    function renderSnapshot(run, detail, offline = false) {
      selectedRun = run || selectedRun;
      renderCases(selectedRun);
      const selected = detail && detail.case ? detail.case : {};
      const residual = detail && detail.residual ? detail.residual : {};
      const performance = detail && detail.performance ? detail.performance : {};
      caseTitleEl.textContent = selected.label || selected.condition_id || "Solver curves";
      logPathEl.textContent = residual.path || (selected.paths || {}).out_file || "";

      records.length = 0;
      records.push(...(Array.isArray(residual.records) ? residual.records : []));
      syncEquationControls();
      renderPerformance(performance);
      logEl.textContent = residual.log_tail || selected.message || "";
      logEl.scrollTop = logEl.scrollHeight;
      updateCount();
      if (offline) statusEl.textContent = "计算完成 · 离线回看";
      else if (residual.status === "error") statusEl.textContent = "monitor read error";
      else if (["missing", "unavailable"].includes(residual.status)) statusEl.textContent = residual.error || "solver output unavailable";
      else if (!residual.exists) statusEl.textContent = "waiting for output file";
      else statusEl.textContent = records.length ? "receiving solver output" : "waiting for residual rows";
      drawChart();
    }

    function renderArchiveCase() {
      if (!archiveData) return;
      selectedRun = archiveData.run || null;
      const archiveCases = Array.isArray(archiveData.cases) ? archiveData.cases : [];
      if (!archiveCases.some(item => item.case && caseKey(item.case) === selectedCaseId)) {
        selectedCaseId = archiveCases[0] && archiveCases[0].case
          ? caseKey(archiveCases[0].case)
          : null;
      }
      const selected = archiveCases.find(item => item.case && caseKey(item.case) === selectedCaseId) || null;
      renderSnapshot(selectedRun, selected, true);
    }

    async function cacheArchive(reference = selectedRun) {
      if (!reference) return false;
      const query = new URLSearchParams({
        machine_type: reference.machine_type,
        run_id: reference.run_id,
        viewer_id: viewerId,
        ts: String(Date.now())
      });
      const response = await fetch("/api/v1/archive?" + query, { cache: "no-store" });
      if (response.status === 202) return false;
      if (!response.ok) throw new Error("archive request failed: " + response.status);
      const payload = await response.json();
      if (!payload.ok || !payload.archive) return false;
      archiveData = payload.archive;
      selectedMachineType = archiveData.machine_type;
      selectedRunId = archiveData.run_id;
      replaceSelectOptions(
        machineSelectEl,
        [selectedMachineType],
        selectedMachineType,
        value => value
      );
      replaceSelectOptions(
        runSelectEl,
        [selectedRunId],
        selectedRunId,
        value => value + " · archived"
      );
      if (refreshTimer !== null) {
        window.clearInterval(refreshTimer);
        refreshTimer = null;
      }
      followActiveEl.checked = false;
      followActiveEl.disabled = true;
      machineSelectEl.disabled = true;
      runSelectEl.disabled = true;
      renderArchiveCase();
      try {
        await fetch("/api/v1/archive/ack", {
          method: "POST",
          cache: "no-store",
          keepalive: true,
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            machine_type: archiveData.machine_type,
            run_id: archiveData.run_id,
            viewer_id: viewerId
          })
        });
      } catch (error) {
        // The archive is already cached in page memory; server shutdown is expected.
      }
      return true;
    }

    async function fetchSelectedDetail() {
      const selected = selectedCaseSummary();
      if (!selected) {
        renderSnapshot(selectedRun, null);
        return;
      }
      const requestedKey = caseKey(selected);
      const query = new URLSearchParams({
        machine_type: selected.machine_type,
        run_id: selected.run_id,
        geometry_case_id: selected.geometry_case_id,
        condition_id: selected.condition_id,
        viewer_id: viewerId,
        ts: String(Date.now())
      });
      const response = await fetch("/api/v1/cases/detail?" + query, { cache: "no-store" });
      if (!response.ok) throw new Error("case detail request failed: " + response.status);
      const payload = await response.json();
      if (!payload.ok) throw new Error(payload.error || "case detail request failed");
      if (requestedKey === selectedCaseId) renderSnapshot(selectedRun, payload.detail);
    }

    async function refreshSnapshot() {
      if (archiveData) return;
      try {
        const query = new URLSearchParams({ viewer_id: viewerId, ts: String(Date.now()) });
        const response = await fetch("/api/v1/snapshot?" + query, { cache: "no-store" });
        if (!response.ok) throw new Error("snapshot request failed: " + response.status);
        const payload = await response.json();
        if (!payload.ok) throw new Error(payload.error || "snapshot request failed");
        latestSnapshot = payload.snapshot;
        const run = syncNavigation(latestSnapshot);
        await fetchSelectedDetail();
        const availableArchive = Array.isArray(latestSnapshot.available_archives)
          ? latestSnapshot.available_archives[0]
          : null;
        if (availableArchive) {
          await cacheArchive(availableArchive);
        } else if (run && String(run.status || "").toLowerCase() !== "running") {
          await cacheArchive();
        }
      } catch (error) {
        if (!archiveData) statusEl.textContent = "connection closed: " + error;
      }
    }

    followActiveEl.addEventListener("change", () => {
      if (followActiveEl.checked) selectedCaseId = null;
      if (archiveData) renderArchiveCase();
      else refreshSnapshot();
    });
    machineSelectEl.addEventListener("change", () => {
      followActiveEl.checked = false;
      selectedMachineType = machineSelectEl.value;
      selectedRunId = null;
      selectedCaseId = null;
      if (latestSnapshot) syncNavigation(latestSnapshot);
      fetchSelectedDetail().catch(error => { statusEl.textContent = "case detail error: " + error; });
    });
    runSelectEl.addEventListener("change", () => {
      followActiveEl.checked = false;
      selectedRunId = runSelectEl.value;
      selectedCaseId = null;
      if (latestSnapshot) syncNavigation(latestSnapshot);
      fetchSelectedDetail().catch(error => { statusEl.textContent = "case detail error: " + error; });
    });
    curveTabs.forEach(tab => tab.addEventListener("click", () => setActiveCurvePane(tab.dataset.pane)));
    window.addEventListener("resize", () => {
      if (activeCurvePane === "performance") drawPerformanceCharts();
      else resizeCanvas();
    });
    syncEquationControls();
    renderPerformance(performanceSnapshot);
    updateCount();
    resizeCanvas();
    refreshSnapshot();
    refreshTimer = window.setInterval(refreshSnapshot, 2000);
  </script>
</body>
</html>
"""
    if viewer_id is None:
        return html
    marker = "    const viewerId = (\n"
    replacement = f"    const viewerId = {json.dumps(viewer_id)} || (\n"
    return html.replace(marker, replacement, 1)


__all__ = ["dashboard_html"]
