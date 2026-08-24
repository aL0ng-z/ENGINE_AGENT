from __future__ import annotations

from pathlib import Path

from engine_agent.engineering.compressor.component import build_compressor_runtime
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


def test_real_visualization_tool_returns_registered_artifact_urls(tmp_path):
    settings = Settings.from_env({}, project_root=tmp_path, warn_legacy=False)
    runtime = build_compressor_runtime(settings, RuntimePaths.from_settings(settings))
    store = _RecordingArtifactStore()
    context = ExecutionContext(
        session_id="session_1",
        task_id="task_20260720_120000",
        artifact_store=store,
    )

    result = build_tool_spec(runtime).invoke({}, context)

    assert result.status is TaskStatus.SUCCESS
    assert set(result.data) == {"image_path", "json_path", "description", "status"}
    assert result.data["image_path"] == "/api/artifacts/a_0000000000000001"
    assert result.data["json_path"] == "/api/artifacts/a_0000000000000002"
    assert result.artifacts == {}
    assert [call[4] for call in store.calls] == ["images", "images"]
    assert [call[0].suffix for call in store.calls] == [".png", ".json"]
    assert all(
        call[1:4]
        == ("session_1", "task_20260720_120000", "task_20260720_120000")
        for call in store.calls
    )
