from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]


def test_main_template_uses_split_versioned_assets():
    web_root = PROJECT_ROOT / "src" / "engine_agent" / "web"
    template = (web_root / "templates" / "index_multi_agent.html").read_text(encoding="utf-8")
    assert "<style" not in template
    assert '<link rel="stylesheet" href="/static/css/main.css">' in template
    assert '<link rel="stylesheet" href="/static/css/language.css">' in template

    expected_scripts = [
        "core.js",
        "solutions.js",
        "layout.js",
        "visualization.js",
        "sessions.js",
        "progress.js",
        "streaming.js",
        "collaboration.js",
        "background_tasks.js",
    ]
    positions = []
    for filename in expected_scripts:
        reference = f"/static/js/app/{filename}"
        positions.append(template.index(reference))
        asset = web_root / "static" / "js" / "app" / filename
        assert asset.is_file()
        assert asset.stat().st_size > 100
    assert positions == sorted(positions)


def test_main_styles_are_external_assets():
    web_root = PROJECT_ROOT / "src" / "engine_agent" / "web"
    for relative in ("static/css/main.css", "static/css/language.css"):
        asset = web_root / relative
        assert asset.is_file()
        assert asset.read_text(encoding="utf-8").strip()


def test_collaboration_panel_displays_component_scoped_experts():
    web_root = PROJECT_ROOT / "src" / "engine_agent" / "web"
    collaboration = (
        web_root / "static" / "js" / "app" / "collaboration.js"
    ).read_text(encoding="utf-8")
    progress = (web_root / "static" / "js" / "app" / "progress.js").read_text(
        encoding="utf-8"
    )

    assert "function componentAwareAgentInfo(agentId, componentId)" in collaboration
    assert "`${componentName}智能体`" in collaboration
    assert "`${componentAgentName} · ${base.name || agentId}`" in collaboration
    assert "component_id" in collaboration
    assert "addTimelineItem(from_agent, to_agent, action, true, component_id)" in collaboration
    assert "updateAgentNodeStatus(displayAgent, component_id)" in collaboration
    assert "componentNames[data.component_id]" in progress
    assert "`${componentLabel} · ${taskLabelBase}`" in progress
    assert "function finalizeAgentWorkflowStatus(outcome = 'completed', issues = [])" in collaboration
    assert "data.workflow_status || 'completed'" in progress
    assert "data.issues || []" in progress
    assert "finalizeAgentWorkflowStatus('failed')" in progress


def test_live_workspace_switch_preserves_sse_and_collaboration_state():
    web_root = PROJECT_ROOT / "src" / "engine_agent" / "web"
    core = (web_root / "static" / "js" / "app" / "core.js").read_text(
        encoding="utf-8"
    )
    sessions = (web_root / "static" / "js" / "app" / "sessions.js").read_text(
        encoding="utf-8"
    )
    progress = (web_root / "static" / "js" / "app" / "progress.js").read_text(
        encoding="utf-8"
    )
    collaboration = (
        web_root / "static" / "js" / "app" / "collaboration.js"
    ).read_text(encoding="utf-8")

    switch_body = core.split("async function changeActiveComponent", 1)[1].split(
        "function syncRoutedComponent", 1
    )[0]
    assert "请等待当前任务结束后再切换部件" not in switch_body
    # 切部件始终保留共享对话的进度及协作历史，清空只发生在切会话时。
    # 行为由 test_background_tasks_frontend 的真实 JS 场景覆盖。
    assert "resetWorkspaceBoundView({preserveLiveProgress: true})" in switch_body
    assert "workspaceAlreadyReset: true" in switch_body
    assert "workspaceSelectionPinned = true" in switch_body
    assert "if (preserveLiveProgress && workspaceSelectionPinned) return false" in core

    preserve_branch = sessions.split("function resetWorkspaceBoundView", 1)[1].split(
        "function resetSessionBoundView", 1
    )[0]
    assert "if (!preserveLiveProgress)" in preserve_branch
    assert "closeProgressStream()" in preserve_branch
    assert "resetCollaborationHistory()" not in preserve_branch
    assert "resetAgentStatus()" not in preserve_branch
    assert "rememberLiveComponentWorkspace(routedComponent, workspaceUpdate)" in progress
    assert "结果已缓存，保留用户当前查看的工作区" in progress
    assert "ensureCollaborationStatusFromResponse" in collaboration
    assert "ensureCollaborationStatusFromResponse(" in progress


def test_sidebar_config_is_collapsed_while_agent_hierarchy_and_logs_remain_visible():
    web_root = PROJECT_ROOT / "src" / "engine_agent" / "web"
    template = (web_root / "templates" / "index_multi_agent.html").read_text(
        encoding="utf-8"
    )
    styles = (web_root / "static" / "css" / "main.css").read_text(
        encoding="utf-8"
    )
    core = (web_root / "static" / "js" / "app" / "core.js").read_text(
        encoding="utf-8"
    )

    details_opening = template.split('id="configDetails"', 1)[0].rsplit("<details", 1)[1]
    details_content = template.split('id="configDetails"', 1)[1].split("</details>", 1)[0]
    assert " open" not in details_opening
    assert 'id="configForm"' in details_content
    assert 'id="logPanel"' not in details_content
    assert (
        template.index('id="configDetails"')
        < template.index('class="agent-hierarchy-panel"')
        < template.index('id="logPanel"')
    )
    assert 'id="node-chief-agent"' in template
    for component in ("compressor", "combustion", "turbine"):
        assert f'id="node-component-{component}"' in template
    assert "总师智能体" in template
    assert "压气机智能体" in template
    assert "燃烧室智能体" in template
    assert "涡轮智能体" in template
    icon_asset = web_root / "static" / "images" / "agent-component-icons-v1.png"
    assert icon_asset.is_file()
    assert icon_asset.stat().st_size > 100_000
    for description in (
        "总体设计、性能计算、弱耦合与装配展示",
        "压气机生成式设计、建模、仿真及优化",
        "燃烧室库选型、几何导出、展示与 Fluent 仿真",
        "涡轮生成式设计、建模、仿真及优化",
    ):
        assert description in template
    for component_id, icon_class in (
        ("performance", "agent-component-icon--overall"),
        ("compressor", "agent-component-icon--compressor"),
        ("combustion", "agent-component-icon--combustion"),
        ("turbine", "agent-component-icon--turbine"),
    ):
        assert template.count(icon_class) == (1 if component_id == "performance" else 2)
        component_block = core.split(f"id: '{component_id}'", 1)[1].split("}", 1)[0]
        assert f"iconClass: '{icon_class}'" in component_block
    assert "${entry.iconClass}" in core
    assert "agent-component-icons-v1.png" in styles
    assert ".component-agent-node.active" in styles
    assert ".side-details[open]" in styles


def test_send_handlers_are_bound_after_send_message_is_defined():
    web_root = PROJECT_ROOT / "src" / "engine_agent" / "web"
    progress_script = (web_root / "static" / "js" / "app" / "progress.js").read_text(
        encoding="utf-8"
    )
    sessions_script = (web_root / "static" / "js" / "app" / "sessions.js").read_text(
        encoding="utf-8"
    )

    definition = progress_script.index("async function sendMessage()")
    click_binding = progress_script.index("sendButton.addEventListener('click', sendMessage)")
    keyboard_binding = progress_script.index("userInput.addEventListener('keydown'")

    assert definition < click_binding < keyboard_binding
    assert "sendButton.addEventListener('click', sendMessage)" not in sessions_script


def test_shared_planning_mode_control_is_sent_and_restored_per_session():
    web_root = PROJECT_ROOT / "src" / "engine_agent" / "web"
    template = (web_root / "templates" / "index_multi_agent.html").read_text(
        encoding="utf-8"
    )
    styles = (web_root / "static" / "css" / "main.css").read_text(
        encoding="utf-8"
    )
    core = (web_root / "static" / "js" / "app" / "core.js").read_text(
        encoding="utf-8"
    )
    progress = (web_root / "static" / "js" / "app" / "progress.js").read_text(
        encoding="utf-8"
    )
    sessions = (web_root / "static" / "js" / "app" / "sessions.js").read_text(
        encoding="utf-8"
    )

    assert 'data-planning-mode="deep"' in template
    assert 'data-planning-mode="fast"' in template
    assert ".planning-mode-button.active" in styles
    assert "function setPlanningMode(mode, options = {})" in core
    assert "engine_agent_planning_mode_${targetSessionId}" in core
    assert "planning_mode: planningMode" in progress
    assert "data.planning_mode" in progress
    assert "if (restoreConversation) setPlanningMode('fast');" in sessions
    assert "setPlanningMode('deep');" not in sessions


def test_full_access_mode_button_is_session_scoped_sent_and_restored():
    web_root = PROJECT_ROOT / "src" / "engine_agent" / "web"
    template = (web_root / "templates" / "index_multi_agent.html").read_text(
        encoding="utf-8"
    )
    styles = (web_root / "static" / "css" / "main.css").read_text(
        encoding="utf-8"
    )
    core = (web_root / "static" / "js" / "app" / "core.js").read_text(
        encoding="utf-8"
    )
    progress = (web_root / "static" / "js" / "app" / "progress.js").read_text(
        encoding="utf-8"
    )
    sessions = (web_root / "static" / "js" / "app" / "sessions.js").read_text(
        encoding="utf-8"
    )

    assert 'id="fullAccessModeButton"' in template
    assert 'onclick="toggleFullAccessMode()"' in template
    assert ".full-access-mode-button.active" in styles
    assert "function fullAccessModeStorageKey" in core
    assert "engine_agent_full_access_mode_${targetSessionId}" in core
    assert "async function toggleFullAccessMode()" in core
    assert "'/api/sessions/save'" in core
    assert "full_access_mode: fullAccessMode" in progress
    assert "data.full_access_mode" in progress
    assert "Boolean(data.full_access_mode)" in sessions
    assert "setFullAccessMode(false, {persist: false})" in sessions


def test_overall_workspace_does_not_inject_static_engine_image_on_start():
    core = (
        PROJECT_ROOT
        / "src"
        / "engine_agent"
        / "web"
        / "static"
        / "js"
        / "app"
        / "core.js"
    ).read_text(encoding="utf-8")

    workspace_start = core.index("function updateComponentWorkspace(options = {})")
    workspace_end = core.index("async function changeActiveComponent", workspace_start)
    workspace_function = core[workspace_start:workspace_end]

    assert "engine_cutaway.png" not in workspace_function
    assert "航空发动机总体结构" not in workspace_function
    assert "setGalleryImages" not in workspace_function


def test_language_switch_preserves_dynamic_runtime_content():
    web_root = PROJECT_ROOT / "src" / "engine_agent" / "web"
    i18n_script = (web_root / "static" / "js" / "i18n.js").read_text(encoding="utf-8")
    solutions_script = (web_root / "static" / "js" / "app" / "solutions.js").read_text(
        encoding="utf-8"
    )
    sessions_script = (web_root / "static" / "js" / "app" / "sessions.js").read_text(
        encoding="utf-8"
    )

    assert "JSON.parse(rawParams)" in i18n_script
    assert "t(key, getElementTranslationParams(el))" in i18n_script
    assert "countEl.removeAttribute('data-i18n-params')" in solutions_script
    assert "this.formatCounts(totalBaseSchemes, totalVersions)" in solutions_script
    assert "document.addEventListener('languageChanged'" in solutions_script
    assert "document.addEventListener('languageChanged'" in sessions_script
    assert "renderConfiguredStatus();" in sessions_script
    assert "renderEnvApiReadyPanel(latestRuntimeApiStatus);" in sessions_script


def test_browser_shell_avoids_expected_console_warnings():
    web_root = PROJECT_ROOT / "src" / "engine_agent" / "web"
    viewer_root = PROJECT_ROOT / "src" / "engine_agent" / "viewer"
    main_template = (web_root / "templates" / "index_multi_agent.html").read_text(encoding="utf-8")
    viewer_template = (viewer_root / "templates" / "index.html").read_text(encoding="utf-8")

    favicon = 'rel="icon" href="data:image/svg+xml'
    assert favicon in main_template
    assert favicon in viewer_template
    assert "allow-scripts allow-same-origin" not in viewer_template
    assert viewer_template.count('sandbox="allow-scripts allow-downloads allow-pointer-lock"') == 2
    assert "iframe.setAttribute('sandbox'" not in viewer_template


def test_session_restore_checks_persistence_before_posting_restore():
    sessions_script = (
        PROJECT_ROOT / "src" / "engine_agent" / "web" / "static" / "js" / "app" / "sessions.js"
    ).read_text(encoding="utf-8")

    list_request = sessions_script.index("fetch('/api/sessions?include_archived=true')")
    existence_lookup = sessions_script.index("await persistedSessionExists(savedSessionId)")
    existence_guard = sessions_script.index("if (!exists)")
    restore_request = sessions_script.index("/restore${componentQuery}`")
    assert list_request < existence_lookup < existence_guard < restore_request


def test_visualization_extra_declares_desktop_html_export_dependency():
    pyproject = (PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert '"pywebview==6.2.1"' in pyproject


def test_overall_workspace_renders_all_ranked_candidates_with_design_point_performance():
    web_root = PROJECT_ROOT / "src" / "engine_agent" / "web"
    core = (web_root / "static" / "js" / "app" / "core.js").read_text(
        encoding="utf-8"
    )
    styles = (web_root / "static" / "css" / "main.css").read_text(encoding="utf-8")

    assert "function renderOverallCandidatePreview(componentState = {})" in core
    assert "componentState.candidates" in core
    assert "设计点计算推力 (N)" in core
    assert "推力偏差" in core
    assert "单位流量推力" in core
    assert "涡轮膨胀比" in core
    assert "renderOverallCandidatePreview(componentState)" in core
    assert "function appendWholeEngineGeometryReadiness" in core
    assert "整机几何装配准备状态" in core
    assert ".overall-candidate-table" in styles


def test_shared_chat_keeps_one_session_and_switches_only_component_workspace():
    web_root = PROJECT_ROOT / "src" / "engine_agent" / "web"
    core = (web_root / "static" / "js" / "app" / "core.js").read_text(
        encoding="utf-8"
    )
    sessions = (web_root / "static" / "js" / "app" / "sessions.js").read_text(
        encoding="utf-8"
    )
    progress = (web_root / "static" / "js" / "app" / "progress.js").read_text(
        encoding="utf-8"
    )

    assert "return 'engine_agent_session_shared'" in core
    switch_body = core.split("async function changeActiveComponent", 1)[1].split(
        "function syncRoutedComponent", 1
    )[0]
    assert "resetWorkspaceBoundView" in switch_body
    assert "resetSessionBoundView" not in switch_body
    assert "restoreConversation: false" in switch_body
    assert "function resetWorkspaceBoundView(options = {})" in sessions
    assert "function resetSessionBoundView()" in sessions
    assert "syncRoutedComponent(data.component_id)" in progress


def test_welcome_starts_from_overall_engine_and_exposes_four_design_entries():
    web_root = PROJECT_ROOT / "src" / "engine_agent" / "web"
    template = (web_root / "templates" / "index_multi_agent.html").read_text(
        encoding="utf-8"
    )
    core = (web_root / "static" / "js" / "app" / "core.js").read_text(
        encoding="utf-8"
    )
    sessions = (web_root / "static" / "js" / "app" / "sessions.js").read_text(
        encoding="utf-8"
    )
    styles = (web_root / "static" / "css" / "main.css").read_text(
        encoding="utf-8"
    )

    assert "从航空发动机整机设计开始" in template
    assert '<option value="performance" selected>总体</option>' in template
    assert '<h1 id="workspaceTitle">总体工作区</h1>' in template
    assert template.count('class="engine-design-entry') == 4
    for component, title in (
        ("performance", "总体设计"),
        ("compressor", "压气机设计"),
        ("combustion", "燃烧室设计"),
        ("turbine", "涡轮设计"),
    ):
        assert f"setEngineDesignHint('{component}')" in template
        assert title in template

    assert ": 'performance';" in core
    assert "const ENGINE_WELCOME_COMPONENTS" in core
    assert "async function setEngineDesignHint(componentId)" in core
    assert "activeComponentId = 'performance';" in sessions
    assert "userInput.value = '';" in sessions
    assert ".engine-design-path" in styles
    assert ".engine-design-entry.recommended" in styles


def test_overall_workspace_shows_cycle_parameters_and_solver_input_contracts():
    core = (
        PROJECT_ROOT
        / "src"
        / "engine_agent"
        / "web"
        / "static"
        / "js"
        / "app"
        / "core.js"
    ).read_text(encoding="utf-8")

    assert "12 项循环设计参数" in core
    assert "总体派生的部件目标与仿真输入条件" in core
    assert "componentState.target_bridge" in core
    assert "component_simulation_boundaries" in core
    assert "component_simulation_controls" in core
    assert "进口总温" in core
    assert "进口总压" in core
    assert "出口静压" in core
    assert "转速" in core
    assert "燃料质量流量" in core
    assert "操作压力" in core


def test_child_workspace_appends_overall_requirements_without_hiding_saved_designs():
    web_root = PROJECT_ROOT / "src" / "engine_agent" / "web"
    core = (web_root / "static" / "js" / "app" / "core.js").read_text(
        encoding="utf-8"
    )
    sessions = (web_root / "static" / "js" / "app" / "sessions.js").read_text(
        encoding="utf-8"
    )
    styles = (web_root / "static" / "css" / "main.css").read_text(
        encoding="utf-8"
    )

    assert "function renderInheritedRequirementPreview(componentState = {}, options = {})" in core
    assert "componentStateSimulationRequirements(componentState, activeComponentId)" in core
    assert "content.querySelectorAll('.inherited-requirement-preview')" in core
    assert "{ append: true }" in sessions
    assert "总体方案已改变；现有部件设计或仿真结果尚未按这组新需求更新。" in core
    assert "从当前总体方案继承的设计目标与仿真条件" in core
    assert "以上是计划采用的求解输入，不是部件 CFD 校核结果" in core
    assert ".inherited-requirement-preview" in styles


def test_multi_panel_workspace_has_narrow_desktop_and_mobile_layouts():
    web_root = PROJECT_ROOT / "src" / "engine_agent" / "web"
    styles = (web_root / "static" / "css" / "main.css").read_text(encoding="utf-8")
    template = (web_root / "templates" / "index_multi_agent.html").read_text(
        encoding="utf-8"
    )

    assert "@media (max-width: 1100px)" in styles
    assert "@media (max-width: 760px)" in styles
    assert ".main-panel,\n    .image-panel,\n    .side-panel" in styles
    assert '<div class="side-panel" id="sidePanel">' in template
    assert 'id="sidePanel" style="width:' not in template


def test_component_assembly_interactive_geometry_hides_axes_and_grid():
    visualization = (
        PROJECT_ROOT
        / "src"
        / "engine_agent"
        / "web"
        / "static"
        / "js"
        / "app"
        / "visualization.js"
    ).read_text(encoding="utf-8")

    assembly_versions = visualization.split(
        "const ASSEMBLY_SCHEMA_VERSIONS", 1
    )[1].split("]);", 1)[0]
    assert "'centrifugal-assembly-v1'" in assembly_versions
    assert "'turbine-assembly-v1'" in assembly_versions
    assert "function isWholeEngineAssemblyData(data)" in visualization
    assert "function createWholeEngineAssemblyGeometry(data)" in visualization
    assert "function setWholeEngineCutaway(enabled)" in visualization

    helper_guard = (
        "const showReferenceHelpers = "
        "!isInstancedAssemblyData(bladeData)\n"
        "            && !isWholeEngineAssemblyData(bladeData)\n"
        "            && bladeData.schema_version !== 'combustor-assembly-v1';"
    )
    guard_position = visualization.index(helper_guard)
    axes_position = visualization.index("new THREE.AxesHelper(0.3)", guard_position)
    grid_position = visualization.index("new THREE.GridHelper(1, 10", guard_position)

    assert guard_position < axes_position < grid_position


def test_geometry_gallery_labels_two_dimensional_and_three_dimensional_views():
    web_root = PROJECT_ROOT / "src" / "engine_agent" / "web"
    progress = (web_root / "static" / "js" / "app" / "progress.js").read_text(
        encoding="utf-8"
    )
    visualization = (
        web_root / "static" / "js" / "app" / "visualization.js"
    ).read_text(encoding="utf-8")

    assert "label: scheme.label || `方案${scheme.scheme}`" in progress
    assert "isSectionMeridionalView" in visualization


def test_geometry_and_simulation_workspace_results_remain_reachable():
    web_root = PROJECT_ROOT / "src" / "engine_agent" / "web"
    visualization = (web_root / "static" / "js" / "app" / "visualization.js").read_text(
        encoding="utf-8"
    )
    progress = (web_root / "static" / "js" / "app" / "progress.js").read_text(
        encoding="utf-8"
    )

    assert "generationHasVisualizationImages" in progress
    assert "visualizationGenerationsWithImages.has(" in progress
    assert "const simulationTaskImage = ['simulate', 'structural'].includes(data.task)" in progress
    assert "if (taskImageUrl && !simulationTaskImage)" in progress
    simulation_start = progress.split("data.stage === 'simulation_start'", 1)[1].split(
        "data.stage === 'simulation_step'", 1
    )[0]
    assert "filterHistoryByType('flowfield_interactive')" in simulation_start

    assert "if (activeHistoryFilter !== 'flowfield_interactive') return;" in visualization
    assert "counts.flowfield_interactive = Math.max(" in visualization
    assert "打开收敛曲线" in visualization
    assert "恢复并打开收敛曲线" in visualization
    assert "打开 CFD 后处理" in visualization
    assert "打开结构后处理" in visualization
    assert "二维叶型截面与子午面图" in visualization
    assert "完整三维交互几何结果" in visualization


def test_whole_engine_interactive_view_uses_four_independent_viewports():
    web_root = PROJECT_ROOT / "src" / "engine_agent" / "web"
    template = (web_root / "templates" / "index_multi_agent.html").read_text(
        encoding="utf-8"
    )
    visualization = (
        web_root / "static" / "js" / "app" / "visualization.js"
    ).read_text(encoding="utf-8")
    styles = (web_root / "static" / "css" / "main.css").read_text(
        encoding="utf-8"
    )

    for panel_id in ("compressor", "combustion", "turbine", "assembly"):
        assert f'id="wholeEnginePanel-{panel_id}"' in template
    assert "function setupWholeEngineFourPanel()" in visualization
    assert "function renderWholeEngineFourPanel()" in visualization
    assert "threeRenderer.setScissorTest(true)" in visualization
    assert "new THREE.OrbitControls(camera, hitbox)" in visualization
    assert "function toggleWholeEnginePanelMaximize(panelId, event = null)" in visualization
    assert "function toggleAssemblyControls()" in visualization
    assert 'id="assemblyControlsCollapse"' in template
    assert "返回四分图" in visualization
    assert ".whole-engine-four-panel" in styles
    assert ".whole-engine-panel-assembly" in styles
    assert ".whole-engine-four-panel.maximized" in styles
    assert ".assembly-controls.collapsed" in styles


def test_result_gallery_filter_is_persistent_visible_and_count_aware():
    web_root = PROJECT_ROOT / "src" / "engine_agent" / "web"
    template = (web_root / "templates" / "index_multi_agent.html").read_text(
        encoding="utf-8"
    )
    visualization = (
        web_root / "static" / "js" / "app" / "visualization.js"
    ).read_text(encoding="utf-8")

    filter_markup = template.split('id="historyFilter"', 1)[1].split("</select>", 1)[0]
    assert "display: none" not in filter_markup
    assert "All (0)" in filter_markup
    assert "Design (0)" in filter_markup
    assert "Geometry (0)" in filter_markup
    assert "disabled" not in filter_markup
    assert "function updateHistoryFilterControls()" in visualization
    assert "historyFilter.style.display = 'inline-block'" in visualization
    assert "option.disabled = false" in visualization
    assert "option.dataset.empty = count === 0 ? 'true' : 'false'" in visualization
    assert "暂无设计图像" in visualization
    assert "设计参数仍可在“方案预览”和聊天阶段卡中查看" in visualization
    assert "renderDefaultGalleryPlaceholder();" in visualization
    assert "activeHistoryFilter = readPersistedHistoryFilter()" in visualization
    assert "persistHistoryFilter();" in visualization
    assert "image.type === 'flowfield_interactive'" in visualization
    assert "|| image.type === 'simulation'" in visualization
    assert "['simulation', 'characteristic'].includes(image.type)" in visualization
    assert "allHistoryImages.length > 1 ? 'inline-block' : 'none'" not in visualization


def test_chat_only_flow_images_restore_without_entering_geometry_gallery():
    web_root = PROJECT_ROOT / "src" / "engine_agent" / "web"
    sessions = (web_root / "static" / "js" / "app" / "sessions.js").read_text(
        encoding="utf-8"
    )
    visualization = (
        web_root / "static" / "js" / "app" / "visualization.js"
    ).read_text(encoding="utf-8")

    assert "data.chat_images || []" in sessions
    assert "addImage(artifactId, image.label || '二维流场云图')" in sessions
    assert "['simulate', 'cfd', 'structural'].includes(rawType)" in visualization


def test_combustion_workspace_renders_candidate_table_and_multi_geometry_gallery_contract():
    web_root = PROJECT_ROOT / "src" / "engine_agent" / "web"
    core = (web_root / "static" / "js" / "app" / "core.js").read_text(
        encoding="utf-8"
    )
    progress = (web_root / "static" / "js" / "app" / "progress.js").read_text(
        encoding="utf-8"
    )
    styles = (web_root / "static" / "css" / "main.css").read_text(
        encoding="utf-8"
    )

    assert "function renderCombustionCandidatePreview(componentState = {})" in core
    assert "function formatCombustionHoleRows(rows, isEn)" in core
    assert "主燃孔参数" in core
    assert "掺混孔参数" in core
    assert "renderCombustionCandidatePreview(componentState)" in core
    assert "从现有库中选择3个燃烧室方案并展示完整几何" in core
    assert "data.visualization_all_schemes" in progress
    assert ".combustion-candidate-table" in styles


def test_b2b_contour_event_is_shown_in_chat_only():
    web_root = PROJECT_ROOT / "src" / "engine_agent" / "web"
    progress = (web_root / "static" / "js" / "app" / "progress.js").read_text(
        encoding="utf-8"
    )
    streaming = (web_root / "static" / "js" / "app" / "streaming.js").read_text(
        encoding="utf-8"
    )

    assert "data.display_target === 'chat_only'" in progress
    assert "const added = !chatOnly" in progress
    assert "const simulationTaskImage" in progress
    assert "const isChatOnlyContourResult" in progress
    assert "scheme.display_target === 'chat_only'" in progress
    assert "const chatOnlyResponseImage = responseTask === 'postprocess'" in progress
    assert "addImage(artifactMatch[1], label)" in progress
    assert "function addImage(artifactId, label = '二维流场云图')" in streaming
    assert "data-image-artifact-id" in streaming


def test_interrupted_web_request_preserves_input_and_hides_raw_fetch_error():
    progress = (
        PROJECT_ROOT / "src" / "engine_agent" / "web" / "static" / "js" / "app" / "progress.js"
    ).read_text(encoding="utf-8")

    assert "userInput.value = message" in progress
    assert "连接中断，正在查询已提交任务状态；不会自动重复执行。" in progress
    assert "网络错误：' + error.message" not in progress


def test_result_preview_keeps_optimization_curves_but_excludes_solver_diagnostics():
    web_root = PROJECT_ROOT / "src" / "engine_agent" / "web"
    progress = (web_root / "static" / "js" / "app" / "progress.js").read_text(
        encoding="utf-8"
    )
    visualization = (
        web_root / "static" / "js" / "app" / "visualization.js"
    ).read_text(encoding="utf-8")

    assert "function isDiagnosticPreviewEntry(rawEntry)" in visualization
    assert "if (isDiagnosticPreviewEntry(rawEntry)) return null;" in visualization
    assert "declaredType.includes('optimization')" in visualization
    assert "type: 'optimization'" in progress
    assert "优化收敛曲线属于优化结果，写入对应部件工作区" in progress
    assert "data.task !== 'optimize'" not in progress
    assert "data.last_task !== 'optimize'" not in progress


def test_detailed_stage_tables_use_wide_scrollable_chat_cards():
    web_root = PROJECT_ROOT / "src" / "engine_agent" / "web"
    progress = (web_root / "static" / "js" / "app" / "progress.js").read_text(
        encoding="utf-8"
    )
    styles = (web_root / "static" / "css" / "main.css").read_text(
        encoding="utf-8"
    )

    assert "contentDiv.querySelector('table')" in progress
    assert "contentDiv.classList.add('has-data-table')" in progress
    assert ".message.assistant .message-content.has-data-table" in styles
    assert "max-width: 100%" in styles
    assert "overflow-x: auto" in styles
    assert ".message-content.has-data-table table" in styles
