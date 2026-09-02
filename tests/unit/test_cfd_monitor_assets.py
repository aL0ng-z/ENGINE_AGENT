from __future__ import annotations

import json
import re
import threading
from pathlib import Path

import pytest

from engine_agent.web import cfd_monitor
from engine_agent.engineering.compressor.cfd.monitoring import (
    CfxPipelineMonitor,
    MonitorGroupKey,
)
from engine_agent.platform.public_payload import PUBLIC_PATH_REDACTION

PROJECT_ROOT = Path(__file__).resolve().parents[2]
WEB_ROOT = PROJECT_ROOT / "src" / "engine_agent" / "web"


class _FakeServer:
    server_port = 54321

    def __init__(self, app) -> None:
        self.app = app
        self.timeout = None
        self.closed = False

    def handle_request(self) -> None:
        raise AssertionError("pre-set stop event must skip the request loop")

    def server_close(self) -> None:
        self.closed = True


def _build_monitor_app(
    monkeypatch,
    tmp_path,
    *,
    stop_request=None,
    session_id=None,
    scheme_index=None,
    monitor=None,
):
    captured = {}

    def fake_make_server(host, port, app, *, threaded):
        assert host == "127.0.0.1"
        assert port == 5001
        assert threaded is True
        server = _FakeServer(app)
        captured["server"] = server
        return server

    monkeypatch.setattr(
        cfd_monitor,
        "_candidate_monitor_ports",
        lambda host, requested_port: (requested_port,),
    )
    monkeypatch.setattr(cfd_monitor, "make_server", fake_make_server)
    stop_event = threading.Event()
    stop_event.set()

    info = cfd_monitor.start_web_monitor(
        str(tmp_path),
        port=5001,
        host="127.0.0.1",
        stop_event=stop_event,
        open_browser=False,
        stop_request=stop_request,
        session_id=session_id,
        scheme_index=scheme_index,
        monitor=monitor,
    )

    assert info["port"] == 54321
    assert captured["server"].closed is True
    return captured["server"].app


def test_monitor_source_contains_no_embedded_document_styles_or_javascript():
    source = (WEB_ROOT / "cfd_monitor.py").read_text(encoding="utf-8")
    template = (WEB_ROOT / "templates" / "cfd_monitor.html").read_text(encoding="utf-8")

    assert "render_template_string" not in source
    assert "HTML_TEMPLATE" not in source
    assert "<!DOCTYPE" not in source
    assert "<style" not in template
    assert "onclick=" not in template
    assert "onchange=" not in template
    assert "style=" not in template
    assert "monitor_config | tojson | forceescape" in template


def test_monitor_template_serves_split_assets_and_safe_route_config(monkeypatch, tmp_path):
    app = _build_monitor_app(monkeypatch, tmp_path)
    client = app.test_client()

    response = client.get("/")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert html.count("CFD 统一求解监控") == 2
    assert "CFX 统一求解监控" not in html
    assert 'href="/static/css/cfd_monitor.css"' in html
    assert 'src="/static/js/cfd_monitor.js"' in html
    assert 'src="/assets/plotly-basic-2.27.0.min.js"' in html
    assert "cdn.plot.ly" not in html
    for dom_id in (
        "statusBadge",
        "statusText",
        "dirInput",
        "loadDirBtn",
        "dirMsg",
        "caseSelect",
        "infoBar",
        "iterValue",
        "elapsedValue",
        "varCount",
        "updateTime",
        "equationControls",
        "plot",
        "waiting",
    ):
        assert f'id="{dom_id}"' in html
    for removed_id in ("stopBtn", "cpuValue", "equationSelect", "logTail"):
        assert f'id="{removed_id}"' not in html

    match = re.search(r'data-config="([^"]+)"', html)
    assert match is not None
    import html as html_module

    config = json.loads(html_module.unescape(match.group(1)))
    assert config == {
        "case_placeholder": "__CASE_NAME__",
        "cases_url": "/api/cases",
        "change_dir_url": "/api/change_dir",
        "current_dir_url": "/api/current_dir",
        "data_url_template": "/api/data/__CASE_NAME__",
        "refresh_interval_ms": 2000,
        "registry_mode": False,
        "snapshot_url": "/api/snapshot",
    }

    css = client.get("/static/css/cfd_monitor.css")
    javascript = client.get("/static/js/cfd_monitor.js")
    plotly = client.get("/assets/plotly-basic-2.27.0.min.js")
    license_file = client.get("/static/vendor/PLOTLY-LICENSE.txt")
    assert css.status_code == javascript.status_code == 200
    assert plotly.status_code == license_file.status_code == 200
    assert b"plotly.js (basic - minified) v2.27.0" in plotly.data[:200]
    assert b".status-badge.running" in css.data
    assert b".equation-controls" in css.data
    assert b".performance-grid" in css.data
    assert b".performance-card" in css.data
    assert b".equation-color-0" in css.data
    assert b".waiting[hidden]" in css.data
    assert b"monitorConfig.current_dir_url" in javascript.data
    assert b"monitorConfig.snapshot_url" in javascript.data
    assert b'addEventListener("click", loadDirectory)' in javascript.data
    assert b'checkbox.type = "checkbox"' in javascript.data
    assert b"formatElapsed(" in javascript.data
    assert b"elapsedSecondsFromTimestamps" in javascript.data
    assert b"iterationDisplay(selected)" in javascript.data
    assert b"Math.floor(totalSeconds / 3600)" in javascript.data
    assert b"customdata" not in javascript.data
    assert b"stopSolver" not in javascript.data
    assert b"log_tail" not in javascript.data
    assert b"normalizeEquationName" in javascript.data
    assert b'"wallscale"' in javascript.data
    assert b"new AbortController()" in javascript.data
    assert b"signal: controller.signal" in javascript.data
    assert b"refreshGeneration" in javascript.data
    assert b"window.setTimeout" in javascript.data
    assert b"window.setInterval(updateElapsedClock, 1000)" in javascript.data
    assert '<option value="performance">Performance</option>' in html
    assert b"renderPerformance" in javascript.data
    assert b"dataset.performanceSeries" in javascript.data
    assert b"performanceStatusText(performance)" in javascript.data
    assert b"performance.row_count" in javascript.data
    assert b"performance.sampled_count" in javascript.data
    assert b"item.latest" in javascript.data
    assert b"item.unit" in javascript.data
    assert b'type: "linear"' in javascript.data
    assert b'for (const kind of ["csv", "png"])' in javascript.data
    assert b'visibleGroups.length > 3 ? " two-columns"' in javascript.data
    assert "快照刷新时间" in html
    assert javascript.get_data(as_text=True).count("Plotly.react(") == 2


def test_monitor_assets_use_full_width_responsive_plot_layout():
    css = (WEB_ROOT / "static" / "css" / "cfd_monitor.css").read_text(encoding="utf-8")
    javascript = (WEB_ROOT / "static" / "js" / "cfd_monitor.js").read_text(encoding="utf-8")

    assert "max-width: 1400px" not in css
    assert "max-width: none;" in css
    assert "overflow-x: hidden;" in css
    assert "--monitor-plot-height: clamp(420px, 68dvh, 900px);" in css
    assert "height: var(--monitor-plot-height);" in css
    assert "height: 530px;" not in css
    assert "grid-template-columns: clamp(220px, 18vw, 320px) minmax(0, 1fr);" in css
    assert "@media (max-width: 900px)" in css
    assert ".performance-grid.two-columns" in css
    assert "grid-template-columns: repeat(2, minmax(0, 1fr));" in css
    assert "max-height: clamp(180px, 32dvh, 260px);" in css
    assert "@media (max-height: 700px) and (min-width: 901px)" in css
    assert "--monitor-plot-height: clamp(300px, 58dvh, 450px);" in css
    assert re.search(r"(?m)^#plot > \.waiting \{$", css)
    assert not re.search(r"(?m)^\.waiting \{$", css)

    assert "new ResizeObserver(() => schedulePlotResize())" in javascript
    assert "window.requestAnimationFrame" in javascript
    assert "Plotly.Plots.resize(graph)" in javascript
    assert "EXPORT_IMAGE_SIZE = Object.freeze({ width: 1400, height: 760 })" in javascript
    assert javascript.count("width: EXPORT_IMAGE_SIZE.width") == 3
    assert javascript.count("height: EXPORT_IMAGE_SIZE.height") == 3


def test_monitor_csp_allows_only_plotly_inline_styles(monkeypatch, tmp_path):
    app = _build_monitor_app(monkeypatch, tmp_path)
    response = app.test_client().get("/")

    directives = {}
    for directive in response.headers["Content-Security-Policy"].split(";"):
        parts = directive.strip().split()
        if parts:
            directives[parts[0]] = parts[1:]

    assert directives["default-src"] == ["'self'"]
    assert directives["script-src"] == ["'self'"]
    assert directives["style-src"] == ["'self'", "'unsafe-inline'"]
    assert "'unsafe-eval'" not in response.headers["Content-Security-Policy"]


def test_monitor_stop_uses_only_the_injected_container_controller(monkeypatch, tmp_path):
    calls = []
    application = _build_monitor_app(
        monkeypatch,
        tmp_path,
        stop_request=lambda **kwargs: calls.append(kwargs) or 1,
        session_id="monitor-session",
        scheme_index=2,
    )

    response = application.test_client().post(
        "/api/simulation/stop",
        json={"scheme_index": 2},
    )

    assert response.status_code == 200
    assert calls == [
        {
            "session_id": "monitor-session",
            "scheme_index": 2,
            "run_id": None,
        }
    ]
    assert response.get_json()["matched_stop_handles"] == 1
    assert response.get_json()["stop_confirm_timeout_seconds"] == 60.0


def test_monitor_stop_forwards_exact_run_and_returns_configured_window(
    monkeypatch,
    tmp_path,
):
    calls = []
    application = _build_monitor_app(
        monkeypatch,
        tmp_path,
        stop_request=lambda **kwargs: calls.append(kwargs)
        or {
            "matched_stop_handles": 1,
                "matched_run_ids": [kwargs["run_id"]],
                "stop_state": "graceful_stopping",
                "stop_confirm_timeout_seconds": 75.0,
        },
        session_id="monitor-session",
        scheme_index=2,
    )

    response = application.test_client().post(
        "/api/simulation/stop",
        json={
            "session_id": "monitor-session",
            "scheme_index": 2,
            "run_id": "r_0123456789abcdef",
        },
    )

    assert response.status_code == 200
    assert calls == [
        {
            "session_id": "monitor-session",
            "scheme_index": 2,
            "run_id": "r_0123456789abcdef",
        }
    ]
    assert response.get_json()["matched_run_ids"] == ["r_0123456789abcdef"]
    assert response.get_json()["stop_confirm_timeout_seconds"] == 75.0


@pytest.mark.parametrize(
    "payload",
    [
        {"scheme_index": 2, "run_id": "../other"},
        {"scheme_index": 2, "force": "true"},
        {"scheme_index": 2, "force": True},
        {"session_id": "other-session", "scheme_index": 2},
    ],
)
def test_monitor_stop_rejects_invalid_exact_run_controls(
    monkeypatch,
    tmp_path,
    payload,
):
    application = _build_monitor_app(
        monkeypatch,
        tmp_path,
        stop_request=lambda **_kwargs: pytest.fail("invalid request must not stop"),
        session_id="monitor-session",
        scheme_index=2,
    )

    assert application.test_client().post("/api/simulation/stop", json=payload).status_code == 400


def test_monitor_public_responses_never_expose_server_directories(monkeypatch, tmp_path):
    secret = tmp_path / "Program Files" / "solver" / "case.res"

    def fail_stop(**_kwargs):
        raise RuntimeError(f"solver failed at {secret}; retry")

    application = _build_monitor_app(
        monkeypatch,
        tmp_path,
        stop_request=fail_stop,
        session_id="monitor-session",
        scheme_index=2,
    )
    client = application.test_client()

    current = client.get("/api/current_dir")
    missing = client.post("/api/change_dir", json={"dir": str(tmp_path)})
    stopped = client.post("/api/simulation/stop", json={"scheme_index": 2})

    assert current.get_json() == {"dir": None}
    assert missing.status_code == 400
    assert stopped.status_code == 500
    for response in (current, missing, stopped):
        body = response.get_data(as_text=True)
        assert str(tmp_path) not in body
    assert PUBLIC_PATH_REDACTION in missing.get_data(as_text=True)
    assert PUBLIC_PATH_REDACTION in stopped.get_data(as_text=True)


def test_unbound_monitor_disables_stop_and_rejects_cross_scheme(monkeypatch, tmp_path):
    unbound = _build_monitor_app(
        monkeypatch,
        tmp_path,
        stop_request=lambda **_kwargs: 1,
        session_id="monitor-session",
    )
    assert (
        unbound.test_client().post("/api/simulation/stop", json={"scheme_index": 2}).status_code
        == 403
    )

    bound = _build_monitor_app(
        monkeypatch,
        tmp_path,
        stop_request=lambda **_kwargs: 1,
        session_id="monitor-session",
        scheme_index=2,
    )
    assert (
        bound.test_client().post("/api/simulation/stop", json={"scheme_index": 3}).status_code
        == 400
    )
    assert bound.test_client().post("/api/simulation/stop", json={}).status_code == 400


def test_registry_snapshot_excludes_log_tail_but_keeps_internal_buffer(
    monkeypatch,
    tmp_path,
):
    output = tmp_path / "case.out"
    output.write_text("", encoding="utf-8")
    monitor = CfxPipelineMonitor(
        MonitorGroupKey("monitor-session", "task", 2, 1),
        log_tail_chars=10000,
    )
    case_id = monitor.register_case(
        stage="cfd",
        run_identity="design",
        label="设计点",
        out_file=output,
    )
    monitor.start_case(case_id)
    output.write_text(
        "OUTER LOOP ITERATION = 1 CPU SECONDS = 1.0\n"
        "| Equation | Rate | RMS Res | Max Res |\n"
        "| H-Energy | 0 | 1e-5 | 2e-5 |\n"
        "+--------------------------------------+\n"
        "OUTER LOOP ITERATION = 2 CPU SECONDS = 2.0\n"
        f"result path: {tmp_path / 'secret.res'}\n",
        encoding="utf-8",
    )
    application = _build_monitor_app(
        monkeypatch,
        tmp_path,
        stop_request=lambda **_kwargs: 0,
        session_id="monitor-session",
        scheme_index=2,
        monitor=monitor,
    )
    client = application.test_client()

    snapshot = client.get(f"/api/snapshot?case_id={case_id}")
    payload = snapshot.get_json()

    assert snapshot.status_code == 200
    assert payload["selected_case_id"] == case_id
    assert payload["selected_case"]["records"][0]["equation"] == "H-Energy"
    assert payload["selected_case"]["current_iteration"] == 1
    assert payload["selected_case"]["pending_iteration"] == 2
    assert payload["selected_case"]["elapsed_seconds"] >= 0
    assert "log_tail" not in payload["selected_case"]
    assert str(tmp_path) not in snapshot.get_data(as_text=True)
    internal = monitor.case(case_id).reader.snapshot()
    assert str(tmp_path / "secret.res") in internal["log_tail"]
    assert client.post("/api/change_dir", json={"dir": str(tmp_path)}).status_code == 403
    stopped = client.post("/api/simulation/stop", json={"scheme_index": 2})
    assert stopped.status_code == 409
    assert stopped.get_json()["matched_stop_handles"] == 0
