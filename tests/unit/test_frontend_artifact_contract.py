from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
APP_ASSETS = PROJECT_ROOT / "src" / "engine_agent" / "web" / "static" / "js" / "app"
INDEX_TEMPLATE = (
    PROJECT_ROOT / "src" / "engine_agent" / "web" / "templates" / "index_multi_agent.html"
)


def _asset(name: str) -> str:
    return (APP_ASSETS / name).read_text(encoding="utf-8")


def test_platform_title_uses_the_short_generative_design_name():
    template = INDEX_TEMPLATE.read_text(encoding="utf-8")
    i18n = (
        PROJECT_ROOT / "src" / "engine_agent" / "web" / "static" / "js" / "i18n.js"
    ).read_text(encoding="utf-8")

    assert "航空发动机生成式设计平台" in template
    assert "航空发动机目标驱动生成式设计平台" not in template
    assert '"zh": "航空发动机生成式设计平台"' in i18n
    assert "Aircraft Engine Generative Design Platform" in i18n
    assert "压气机生成式设计、建模、仿真及优化" in template
    assert "离心压气机生成式设计、建模、仿真及优化" not in template


def test_new_session_is_local_switch_and_history_uses_trash_only_lifecycle():
    script = _asset("sessions.js")

    assert "/api/clear" not in script
    assert "/api/sessions/save" not in script
    assert "include_archived=true&include_trashed=true" in script
    assert "legacy archived" in script
    assert "'archive'," not in script
    assert "untrash" in script
    assert "emptySessionTrash" in script
    assert "purge_all_trashed_sessions" in script
    assert "['history', '历史会话', 'History']" in script
    assert "['trash', '回收站', 'Trash']" in script
    assert "list.scrollTop = preservedScroll" in script
    assert "focusIndex" in script
    assert "const phrase = isEn ? 'EMPTY TRASH' : '清空回收站'" in script
    assert "DELETE" in script


def test_session_switch_uses_one_reset_boundary_and_invalidates_stale_views():
    sessions = _asset("sessions.js")
    solutions = _asset("solutions.js")
    visualization = _asset("visualization.js")

    assert "function resetSessionBoundView()" in sessions
    assert sessions.count("resetSessionBoundView();") == 2
    assert "activeProgressTurnId = null" in sessions
    assert "resetVisualizationState()" in sessions
    session_reset = sessions.split("function resetSessionBoundView()", 1)[1].split(
        "async function persistedSessionExists", 1
    )[0]
    assert "resetCollaborationHistory()" in session_reset
    assert "resetDisplayedMessages()" in session_reset
    assert "isCurrentSessionView(savedSessionId, restoredEpoch)" in sessions
    assert "options.skipExistenceCheck === true" in sessions
    assert "skipExistenceCheck: true" in _asset("core.js")
    assert "requestedGeneration" in solutions
    assert "sessionId === requestedSessionId" in solutions
    assert "function resetVisualizationState()" in visualization
    assert "visualizationViewGeneration += 1" in visualization
    assert "isCurrentVisualizationView(requestedSessionId, requestedGeneration)" in visualization
    assert "renderDefaultGalleryPlaceholder()" in visualization
    assert "resetSimulationProgressState()" in visualization


def test_agent_updates_replace_the_standalone_thinking_panel():
    progress = _asset("progress.js")
    template = INDEX_TEMPLATE.read_text(encoding="utf-8")

    assert 'id="thinkingContainer"' not in template
    assert "showAgentUpdateMessage" in progress
    assert "restoreAgentUpdateEvent" in progress
    assert "finalizeAgentUpdateGroup" in progress
    assert "showThinkingContainer" not in progress


def test_session_restore_never_consumes_a_server_folder_path():
    script = _asset("sessions.js")

    assert "visualizationUrlForArtifact(lastViz)" in script
    assert "lastViz.artifact_id" in script
    assert "window.flowfieldInteractiveArtifactId" in script
    assert "folder_path" not in script
    assert "folder=" not in script


def test_browser_artifact_urls_are_manifest_identifiers_only():
    core = _asset("core.js")
    progress = _asset("progress.js")
    streaming = _asset("streaming.js")

    assert "const ARTIFACT_ID_PATTERN = /^a_[0-9a-f]{16}$/" in core
    assert "`/api/artifacts/${normalizedId}`" in core
    assert "artifactUrlFromPayload(" in progress
    assert "plot_artifact_id" in progress
    assert "image_artifact_id" in progress
    assert "visualizationUrlForArtifact(data)" in progress
    assert "/outputs/optimization" not in progress
    assert "/static/images" not in progress
    assert "plotMatch" not in progress
    assert "html_path" not in progress
    assert "/static/images" not in streaming
    assert "artifactDownloadUrl(artifactId)" in streaming


def test_gallery_accepts_extensionless_artifact_urls_and_counts_schemes_once():
    visualization = _asset("visualization.js")
    solutions = _asset("solutions.js")

    assert "artifactResourcePathPattern" in visualization
    assert "isArtifactResource = artifactResourcePathPattern.test(parsed.pathname)" in visualization
    assert "return Array.isArray(task.schemes) ? task.schemes.length : 0;" in solutions
    assert "getTaskVersionCount(task)" in solutions
    assert "个基础方案 / ${versions} 个版本" in solutions
    assert "solution-version-label selected" in solutions
    assert "综合最优" in solutions


def test_turbine_workspace_renders_ranked_candidates_and_restores_scene_selection():
    core = _asset("core.js")
    sessions = _asset("sessions.js")

    assert "function renderTurbineCandidatePreview" in core
    assert "componentState.selected_scheme_index" in core
    assert "预测总压膨胀比" in core
    assert "选择方案${scheme}" in core
    assert "['json_artifact_id']" in sessions
    assert "['jsonPath']" in sessions


def test_gallery_deduplicates_api_and_sse_and_keeps_optimization_results():
    visualization = _asset("visualization.js")
    progress = _asset("progress.js")

    assert "seenGalleryArtifactIds.has(img.artifactId)" in visualization
    assert "visualizationGenerationsWithImages.add(image.generationId)" in visualization
    assert "visualizationGenerationsWithImages.has(generationId)" in progress
    assert "generation_id: scheme.generation_id || ''" in progress
    assert "['plot_artifact_id', 'artifact_id']" in progress
    assert "const optimizationItem = {" in progress
    assert "{replace: false}" in progress
    assert "addImageToGallery(" in progress


def test_simulation_monitor_replay_uses_activation_endpoint_not_historic_port():
    visualization = _asset("visualization.js")

    assert "safeMonitorActivationPath" in visualization
    assert "item.monitor?.activate_url" in visualization
    assert "Boolean(item.monitor?.replay_available)" in visualization
    assert "fetch(activateUrl, {method: 'POST'})" in visualization
    assert "activateSimulationMonitor(run.runId)" in visualization


def test_gallery_template_and_transactional_threejs_contract():
    visualization = _asset("visualization.js")
    template = INDEX_TEMPLATE.read_text(encoding="utf-8")
    required_ids = {
        "galleryPlaceholder",
        "galleryImage",
        "interactiveFrame",
        "imageLabel",
        "taskTypeLabel",
        "galleryNav",
        "galleryCounter",
        "galleryBadge",
        "imageTaskInfo",
        "galleryTitle",
        "viewToggleContainer",
        "threejsCanvas",
    }

    assert "requiredGalleryDom([" in visualization
    assert all(f'id="{element_id}"' in template for element_id in required_ids)
    assert "window.removeEventListener('resize', onWindowResize3D)" in visualization
    assert "candidateModel = new THREE.Group()" in visualization
    assert "disposeThreeObject(candidateModel || candidateScene)" in visualization
    assert visualization.index("createBladeGeometry(bladeData)") < visualization.index(
        "animate3D();"
    )
