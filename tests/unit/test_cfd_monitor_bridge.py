from __future__ import annotations

from engine_agent.platform import Settings
from engine_agent.web.cfd_monitor_launcher import build_packaged_cfd_monitor_launcher


def test_built_monitor_launcher_binds_settings_and_controller(monkeypatch, tmp_path):
    from engine_agent.web import cfd_monitor

    calls = []

    def start(*args, **kwargs):
        calls.append((args, kwargs))
        return {"port": kwargs["port"]}

    monkeypatch.setattr(cfd_monitor, "start_web_monitor", start)
    settings = Settings.from_env({}, project_root=tmp_path, warn_legacy=False)

    def stop_request(**_kwargs):
        return None

    launcher = build_packaged_cfd_monitor_launcher(
        settings,
        stop_request=stop_request,
    )
    result = launcher("case", port=54321, open_browser=False)

    assert result == {"port": 54321}
    assert calls == [
        (
            ("case",),
            {
                "port": 54321,
                "open_browser": False,
                "settings": settings,
                "stop_request": stop_request,
            },
        )
    ]
