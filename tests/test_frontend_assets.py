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
    existence_lookup = sessions_script.index(
        "const exists = await persistedSessionExists(savedSessionId)"
    )
    existence_guard = sessions_script.index("if (!exists)")
    restore_request = sessions_script.index("/restore`, { method: 'POST' }")
    assert list_request < existence_lookup < existence_guard < restore_request


def test_visualization_extra_declares_desktop_html_export_dependency():
    pyproject = (PROJECT_ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert '"pywebview==6.2.1"' in pyproject
