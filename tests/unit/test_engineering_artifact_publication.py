from __future__ import annotations

from pathlib import Path

from engine_agent.engineering.compressor.contracts import BLADE_22D_BASELINE
from engine_agent.engineering.compressor.component import build_compressor_runtime
from engine_agent.engineering.compressor.geometry import step as geometry_step
from engine_agent.engineering.compressor.visualization import service
from engine_agent.engineering.compressor.visualization.tool import build_tool_spec
from engine_agent.platform import RuntimePaths, Settings
from engine_agent.tooling import ExecutionContext, TaskStatus


class _RecordingArtifactStore:
    def __init__(self) -> None:
        self.calls: list[tuple[Path, str, str, str, str, str | None, object]] = []

    def publish(
        self,
        source: Path,
        *,
        session_id: str,
        execution_id: str,
        turn_id: str,
        category: str,
        name: str | None = None,
        run_context=None,
    ) -> str:
        assert source.is_file()
        self.calls.append(
            (source, session_id, execution_id, turn_id, category, name, run_context)
        )
        return f"/api/artifacts/a_{len(self.calls):016x}"


def test_real_visualization_tool_returns_registered_artifact_urls(tmp_path, monkeypatch):
    settings = Settings.from_env({}, project_root=tmp_path, warn_legacy=False)
    runtime = build_compressor_runtime(settings, RuntimePaths.from_settings(settings))
    store = _RecordingArtifactStore()
    context = ExecutionContext(
        session_id="session_1",
        task_id="task_20260720_120000",
        artifact_store=store,
    )
    geomturbo = tmp_path / "complete.geomTurbo"
    geomturbo.write_text("complete centrifugal geometry", encoding="utf-8")
    image = tmp_path / "assembly.png"
    payload = tmp_path / "assembly.json"
    image.write_bytes(b"png")
    payload.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        geometry_step,
        "generate_geometry_from_params",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("展示不得生成几何")),
    )

    def fake_render(_path, *, runtime, context):
        del runtime
        return {
            "image_path": context.publish_artifact(image, category="images"),
            "json_path": context.publish_artifact(payload, category="images"),
            "description": "complete centrifugal assembly",
            "message": "complete centrifugal assembly rendered",
            "status": "success",
        }

    monkeypatch.setattr(service, "_render_assembly", fake_render)
    monkeypatch.setattr(
        service,
        "_render_section_meridional",
        lambda *_args, **_kwargs: {
            "status": "success",
            "message": "diagnostic view",
            "image_path": "",
            "schema_version": "centrifugal-diagnostics-v1",
        },
    )

    result = build_tool_spec(runtime).invoke(
        {"geometry_reference": str(geomturbo)}, context
    )

    assert result.status is TaskStatus.SUCCESS
    assert set(result.data) == {
        "image_path",
        "json_path",
        "description",
        "message",
        "status",
        "diagnostic_image_path",
        "diagnostic_summary",
        "views",
        "geometry_reference",
        "solver_started",
        "geomturbo_path",
    }
    assert result.data["image_path"] == "/api/artifacts/a_0000000000000002"
    assert result.data["json_path"] == "/api/artifacts/a_0000000000000003"
    assert result.artifacts == {}
    assert [call[4] for call in store.calls] == ["geometry", "images", "images"]
    assert [call[0].suffix for call in store.calls] == [".geomTurbo", ".png", ".json"]
    assert all(
        call[1:4]
        == ("session_1", "task_20260720_120000", "task_20260720_120000")
        for call in store.calls
    )
