from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from engine_agent.engineering.compressor.component import build_compressor_runtime
from engine_agent.engineering.compressor.context import (
    current_compressor_runtime,
    current_engineering_context,
)
from engine_agent.platform import RuntimePaths, Settings
from engine_agent.tooling import ExecutionContext


def test_request_scoped_paths_do_not_mutate_shared_runtime(tmp_path: Path) -> None:
    settings = Settings.from_env({}, project_root=tmp_path, warn_legacy=False)
    runtime = build_compressor_runtime(settings, RuntimePaths.from_settings(settings))
    original_geometry = runtime.paths.geometry_dir
    roots = [
        tmp_path / "runs" / f"r_{index:016x}" / "work" / "publication" / "engineering"
        for index in (1, 2)
    ]

    def observe(index: int) -> tuple[Path, Path, Path, Path]:
        scoped = runtime.paths.for_geometry_root(roots[index])
        execution = ExecutionContext(
            session_id=f"session_{index}",
            task_id=f"task_20260721_12000{index}",
            metadata={"compressor_paths": scoped},
        )
        with runtime.bind(execution):
            active = current_compressor_runtime()
            task_dir = Path(active.paths.cfd.get_task_dir("20260721_120000"))
            return (
                active.paths.geometry_dir,
                task_dir,
                active.paths.designs_dir,
                active.paths.geometry_asset_dir,
            )

    with ThreadPoolExecutor(max_workers=2) as executor:
        observed = list(executor.map(observe, range(2)))

    for index, (geometry, task_dir, designs, geometry_assets) in enumerate(observed):
        assert geometry == roots[index].resolve()
        assert task_dir.is_relative_to(geometry)
        assert designs == runtime.paths.designs_dir
        assert geometry_assets == runtime.paths.geometry_asset_dir
    assert observed[0][0] != observed[1][0]
    assert runtime.paths.geometry_dir == original_geometry


def test_characteristic_search_threads_inherit_bound_runtime(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from engine_agent.engineering.compressor.characteristic import step_windows

    settings = Settings.from_env({}, project_root=tmp_path, warn_legacy=False)
    runtime = build_compressor_runtime(settings, RuntimePaths.from_settings(settings))
    execution = ExecutionContext(
        session_id="session_1",
        task_id="task_20260720_120000",
    )
    initial_result = tmp_path / "initial.res"
    initial_result.write_bytes(b"result")
    observed: list[tuple[str, object, object]] = []

    monkeypatch.setattr(
        step_windows,
        "run_cfx_post_only",
        lambda *_args, **_kwargs: {
            "BackPressure": 0,
            "MassOut": 0.856,
            "PressRatio": 4.675,
            "IsEff2": 0.85,
        },
    )

    def record(direction: str):
        def search(*_args, **_kwargs):
            observed.append(
                (direction, current_compressor_runtime(), current_engineering_context())
            )
            return []

        return search

    monkeypatch.setattr(step_windows, "search_stall_point", record("stall"))
    monkeypatch.setattr(step_windows, "search_choke_point", record("choke"))
    monkeypatch.setattr(step_windows, "save_txt_summary", lambda *_args, **_kwargs: "a.txt")
    monkeypatch.setattr(step_windows, "save_csv", lambda *_args, **_kwargs: "a.csv")
    monkeypatch.setattr(
        step_windows,
        "plot_characteristics",
        lambda *_args, **_kwargs: "a.png",
    )

    with runtime.bind(execution) as engineering_context:
        result = step_windows.calculate_full_characteristic_line(
            case_id=1,
            initial_pressure=0,
            base_dir=str(tmp_path),
            ccl_template_path="template.ccl",
            def_file_path="case.def",
            initial_res_path=str(initial_result),
            solver_exe="cfx5solve",
            cfx_post_exe="cfx5post",
            max_iterations=1,
            source_cfd={"outlet_pressure": 0},
        )

    assert result["success"] is True
    assert {item[0] for item in observed} == {"stall", "choke"}
    assert all(item[1] is runtime for item in observed)
    assert all(item[2] is engineering_context for item in observed)


def test_multi_scheme_visualization_workers_bind_explicit_runtime(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from engine_agent.engineering.compressor.geometry import step as geometry_step
    from engine_agent.engineering.compressor.visualization import service

    settings = Settings.from_env({}, project_root=tmp_path, warn_legacy=False)
    runtime = build_compressor_runtime(settings, RuntimePaths.from_settings(settings))
    execution = ExecutionContext(
        session_id="session_1",
        task_id="task_20260720_120000",
    )
    dat_files = {}
    for index in (1, 2):
        path = tmp_path / f"scheme{index}.dat"
        path.write_text("geometry", encoding="utf-8")
        dat_files[index] = str(path)

    monkeypatch.setattr(
        geometry_step,
        "generate_geometry_for_schemes",
        lambda *_args, **_kwargs: {
            "status": "success",
            "geomturbo_files": dat_files,
            "warnings": [],
        },
    )
    observed = []

    def fake_render(file_path, *, runtime, context):
        observed.append(
            (
                file_path,
                current_compressor_runtime(),
                current_engineering_context(),
            )
        )
        assert runtime is not None
        assert context is not None
        index = Path(file_path).stem.removeprefix("scheme")
        return {
            "status": "success",
            "image_path": f"/static/images/{index}.png",
            "json_path": f"/static/images/{index}.json",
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

    result = service.visualize_schemes_from_csv(
        "design.csv",
        [1, 2],
        runtime=runtime,
        context=execution,
    )

    assert result["status"] == "success"
    assert set(result["visualizations"]) == {1, 2}
    assert len(observed) == 2
    assert all(item[1] is runtime for item in observed)
    assert all(item[2].execution is execution for item in observed)
    assert all(Path(item[0]).suffix == ".dat" for item in observed)


def test_versioned_visualization_streams_pathless_counts_and_identified_images(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from engine_agent.engineering.compressor.geometry import step as geometry_step
    from engine_agent.engineering.compressor.visualization import service

    class Progress:
        def __init__(self) -> None:
            self.events = []

        def emit(self, event) -> None:
            self.events.append(dict(event))

    dat_files = {}
    csv_files = {}
    for scheme_index in (4, 5):
        dat_path = tmp_path / f"scheme{scheme_index}.dat"
        csv_path = tmp_path / f"scheme{scheme_index}.csv"
        dat_path.write_text("geometry", encoding="utf-8")
        csv_path.write_text("parameters", encoding="utf-8")
        dat_files[scheme_index] = str(dat_path)
        csv_files[scheme_index] = csv_path

    monkeypatch.setattr(
        geometry_step,
        "generate_geometry_for_schemes",
        lambda _csv, schemes, *_args, **_kwargs: {
            "status": "success",
            "geomturbo_files": {schemes[0]: dat_files[schemes[0]]},
            "warnings": [],
        },
    )
    monkeypatch.setattr(
        service,
        "_render_assembly",
        lambda path, **_kwargs: {
            "status": "success",
            "image_path": f"artifact-pending://image-{Path(path).stem}",
            "json_path": f"artifact-pending://json-{Path(path).stem}",
        },
    )
    monkeypatch.setattr(
        service,
        "_render_section_meridional",
        lambda path, **_kwargs: {
            "status": "success",
            "message": "diagnostic view",
            "image_path": f"artifact-pending://diagnostic-{Path(path).stem}",
            "schema_version": "centrifugal-diagnostics-v1",
        },
    )
    progress = Progress()
    context = ExecutionContext(
        session_id="session_1",
        task_id="task_20260723_120000",
        progress_sink=progress,
    )
    settings = Settings.from_env({}, project_root=tmp_path, warn_legacy=False)
    runtime = build_compressor_runtime(settings, RuntimePaths.from_settings(settings))

    result = service.visualize_schemes_versioned(
        "task_20260723_120000",
        [4, 5],
        {4: 2, 5: 2},
        runtime=runtime,
        context=context,
        resolved_csv_paths=csv_files,
        generation_id="viz_generation_contract",
    )

    assert result["status"] == "success"
    assert result["progress_events_emitted"] is True
    assert result["generation_id"] == "viz_generation_contract"
    assert [event["stage"] for event in progress.events] == [
        "visualization_start",
        "visualization_image",
        "visualization_image",
        "visualization_progress",
        "visualization_image",
        "visualization_image",
        "visualization_progress",
    ]
    count_events = [
        event for event in progress.events if event["stage"] == "visualization_progress"
    ]
    assert [event["current_scheme"] for event in count_events] == [1, 2]
    assert all(not any(str(key).endswith("_path") for key in event) for event in count_events)
    image_events = [event for event in progress.events if event["stage"] == "visualization_image"]
    assert [event["scheme_index"] for event in image_events] == [4, 4, 5, 5]
    assert all(event["component_id"] == "compressor" for event in progress.events)
    assert all(event["generation_id"] == "viz_generation_contract" for event in progress.events)
