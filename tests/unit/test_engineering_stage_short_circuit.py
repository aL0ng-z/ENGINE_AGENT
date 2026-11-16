from __future__ import annotations

import ast
from pathlib import Path
from types import SimpleNamespace

import pytest

from engine_agent.engineering.compressor.cfd.control import SimulationController
from engine_agent.engineering.compressor.cfd import step_solve, step_support
from engine_agent.engineering.compressor.cfd.stage import CfdStageSteps, execute_cfd_tasks
from engine_agent.engineering.compressor.geometry import stage as geometry_stage
from engine_agent.engineering.compressor.structural.stage import (
    StructuralStageSteps,
    execute_structural_tasks,
)
from engine_agent.engineering.compressor.pipeline import execute_engineering_pipeline
from engine_agent.tooling.contracts import CancellationToken, ExecutionCancelled


def _recording_step(calls, name, result):
    def run(*_args, **_kwargs):
        calls.append(name)
        if isinstance(result, BaseException):
            raise result
        return dict(result)

    return run


def _cfd_steps(calls, **overrides):
    success = {
        "geometry": {"status": "success", "geomturbo_path": "blade.geomTurbo"},
        "mesh": {"status": "success", "def_path": "blade.def"},
        "solve": {"status": "success", "res_path": "blade.res"},
        "post": {"status": "success", "flowfield_dir": "flow"},
        "visualization": {"status": "success", "visualization_url": "http://viz"},
    }
    success.update(overrides)
    return CfdStageSteps(
        **{name: _recording_step(calls, name, result) for name, result in success.items()}
    )


def _run_cfd(tasks, steps):
    return execute_cfd_tasks(
        tasks,
        csv_path="design.csv",
        scheme_index=1,
        task_timestamp="20260720_120000",
        task_id="task_20260720_120000",
        version=1,
        initial_state={},
        steps=steps,
        path_exists=lambda _path: True,
    )


def test_cfd_failure_stops_all_downstream_steps():
    calls = []
    steps = _cfd_steps(calls, mesh={"status": "error", "message": "mesh failed"})

    result = _run_cfd(("geometry", "mesh_pre", "solve", "post"), steps)

    assert calls == ["geometry", "mesh"]
    assert result["status"] == "error"
    assert result["completed_steps"] == ["geometry"]
    # 失败阶段保留诊断，但不得计入完成列表或继续执行 solve/post。
    assert list(result["results"]) == ["geometry", "mesh_pre"]
    assert result["results"]["mesh_pre"] == {"status": "error", "message": "mesh failed"}


def test_cfd_stopped_solve_does_not_run_post_processing():
    calls = []
    steps = _cfd_steps(
        calls,
        solve={
            "status": "stopped",
            "stop_mode": "forced",
            "message": "CFX 已强制停止（完整进程树）",
            "res_path": "partial.res",
        },
    )

    result = execute_cfd_tasks(
        ("solve", "post", "cfd_visualization"),
        csv_path="design.csv",
        scheme_index=1,
        task_timestamp="20260720_120000",
        task_id=None,
        version=None,
        initial_state={"def_path": "blade.def"},
        steps=steps,
        path_exists=lambda _path: True,
    )

    assert calls == ["solve"]
    assert result["status"] == "stopped"
    assert result["stop_mode"] == "forced"
    assert "强制停止" in result["message"]
    assert result["completed_steps"] == ["solve"]
    assert list(result["results"]) == ["solve"]


def test_cfd_usable_graceful_stop_continues_post_processing():
    calls = []
    steps = _cfd_steps(
        calls,
        solve={
            "status": "partial",
            "usable": True,
            "publish_partial": True,
            "termination_reason": "user_requested",
            "stop_mode": "graceful",
            "result_file_valid": True,
            "res_path": "partial.res",
            "message": "提前结束结果有效",
        },
    )

    result = _run_cfd(("solve", "post", "cfd_visualization"), steps)

    assert calls == ["solve", "post", "visualization"]
    assert result["status"] == "partial"
    assert result["usable"] is True
    assert result["publish_partial"] is True
    assert result["postprocessing_succeeded"] is True
    assert result["completed_steps"] == ["solve", "post", "cfd_visualization"]


def test_cfd_usable_partial_keeps_convergence_gate_for_downstream_decision():
    calls = []
    steps = _cfd_steps(
        calls,
        solve={
            "status": "partial",
            "usable": True,
            "publish_partial": True,
            "termination_reason": "user_requested",
            "stop_mode": "graceful",
            "result_file_valid": True,
            "convergence_gate_blocked": True,
            "res_path": "partial.res",
        },
    )

    result = _run_cfd(("solve", "post", "cfd_visualization"), steps)

    assert calls == ["solve", "post", "visualization"]
    assert result["status"] == "partial"
    assert result["convergence_gate_blocked"] is True


def test_cfd_usable_result_is_published_when_post_processing_fails():
    calls = []
    steps = _cfd_steps(
        calls,
        solve={
            "status": "partial",
            "usable": True,
            "publish_partial": True,
            "termination_reason": "user_requested",
            "stop_mode": "graceful",
            "result_file_valid": True,
            "res_path": "partial.res",
        },
        post={"status": "error", "message": "CFX-Post 提取失败"},
    )

    result = _run_cfd(("solve", "post", "cfd_visualization"), steps)

    assert calls == ["solve", "post"]
    assert result["status"] == "partial"
    assert result["usable"] is True
    assert result["postprocessing_succeeded"] is False
    assert result["warnings"] == ["CFX-Post 提取失败"]
    assert "不会自动进入结构分析" in result["message"]


def test_cfd_usable_result_survives_missing_visualization_directory():
    calls = []
    steps = _cfd_steps(
        calls,
        solve={
            "status": "partial",
            "usable": True,
            "publish_partial": True,
            "termination_reason": "user_requested",
            "stop_mode": "graceful",
            "result_file_valid": True,
            "res_path": "partial.res",
        },
        post={"status": "success", "flowfield_dir": None},
    )

    result = _run_cfd(("solve", "post", "cfd_visualization"), steps)

    assert calls == ["solve", "post"]
    assert result["status"] == "partial"
    assert result["usable"] is True
    assert result["publish_partial"] is True
    assert result["postprocessing_succeeded"] is True
    assert result["warnings"] == ["提前结束结果缺少可用的流场数据目录"]
    assert result["results"]["cfd_visualization"]["status"] == "error"


def test_cfd_partial_without_valid_publishable_result_fails_closed():
    calls = []
    steps = _cfd_steps(
        calls,
        solve={
            "status": "partial",
            "usable": True,
            "publish_partial": True,
            "termination_reason": "user_requested",
            "stop_mode": "graceful",
            "result_file_valid": False,
            "res_path": "partial.res",
        },
    )

    result = _run_cfd(("solve", "post", "cfd_visualization"), steps)

    assert calls == ["solve"]
    assert result["status"] == "stopped"
    assert result["usable"] is False
    assert result["publish_partial"] is False
    assert result["result_file_valid"] is False
    assert result["completed_steps"] == ["solve"]


def test_cfd_partition_is_forwarded_to_solver_step():
    received = {}

    def solve(*_args, **kwargs):
        received.update(kwargs)
        return {"status": "success", "res_path": "blade.res"}

    steps = _cfd_steps([])
    steps = CfdStageSteps(
        geometry=steps.geometry,
        mesh=steps.mesh,
        solve=solve,
        post=steps.post,
        visualization=steps.visualization,
    )

    result = execute_cfd_tasks(
        ("solve",),
        csv_path="design.csv",
        scheme_index=1,
        task_timestamp="20260720_120000",
        task_id=None,
        version=None,
        initial_state={"def_path": "blade.def"},
        partition=16,
        steps=steps,
    )

    assert result["status"] == "success"
    assert received["partition"] == 16


def test_cfd_iteration_override_is_forwarded_to_mesh_step():
    received = {}

    def mesh(*_args, **kwargs):
        received.update(kwargs)
        return {"status": "success", "def_path": "blade.def"}

    steps = _cfd_steps([])
    steps = CfdStageSteps(
        geometry=steps.geometry,
        mesh=mesh,
        solve=steps.solve,
        post=steps.post,
        visualization=steps.visualization,
    )

    result = execute_cfd_tasks(
        ("mesh_pre",),
        csv_path="design.csv",
        scheme_index=1,
        task_timestamp="20260720_120000",
        task_id=None,
        version=None,
        initial_state={"geomturbo_path": "blade.geomTurbo"},
        max_iterations=10,
        steps=steps,
    )

    assert result["status"] == "success"
    assert received["max_iterations"] == 10


def test_cfd_convergence_gate_stops_automatic_downstream_steps():
    calls = []
    steps = _cfd_steps(
        calls,
        solve={
            "status": "success",
            "usable": True,
            "result_file_valid": True,
            "res_path": "blade.res",
            "convergence_gate_blocked": True,
            "convergence_assessment": {"status": "not_converged"},
        },
    )

    result = _run_cfd(("solve", "post", "cfd_visualization"), steps)

    assert calls == ["solve"]
    assert result["status"] == "partial"
    assert result["solver_status"] == "success"
    assert result["usable"] is True
    assert result["result_file_valid"] is True
    assert result["publish_partial"] is True
    assert result["convergence_gate_blocked"] is True
    assert result["completed_steps"] == ["solve"]


def test_cfd_cancellation_is_not_adapted_to_error_payload():
    calls = []
    steps = _cfd_steps(calls, geometry=ExecutionCancelled("cancelled"))

    with pytest.raises(ExecutionCancelled):
        _run_cfd(("geometry", "mesh_pre"), steps)

    assert calls == ["geometry"]


def test_structural_failure_stops_visualization():
    calls = []
    steps = StructuralStageSteps(
        geometry=_recording_step(
            calls,
            "geometry",
            {"status": "success", "geomturbo_path": "blade.geomTurbo"},
        ),
        solve=_recording_step(
            calls,
            "solve",
            {"status": "error", "message": "solver failed"},
        ),
        visualization=_recording_step(
            calls,
            "visualization",
            {"status": "success"},
        ),
    )

    result = execute_structural_tasks(
        ("geometry", "structural_solve", "structural_visualization"),
        csv_path="design.csv",
        scheme_index=1,
        task_timestamp="20260720_120000",
        task_id="task_20260720_120000",
        version=1,
        initial_state={},
        steps=steps,
        path_exists=lambda _path: True,
    )

    assert calls == ["geometry", "solve"]
    assert result["status"] == "error"
    assert result["completed_steps"] == ["geometry"]
    assert list(result["results"]) == ["geometry"]


def test_pipeline_imports_feature_stages_but_no_atomic_or_step_modules():
    pipeline_path = (
        Path(__file__).parents[2]
        / "src"
        / "engine_agent"
        / "engineering"
        / "compressor"
        / "pipeline.py"
    )
    tree = ast.parse(pipeline_path.read_text(encoding="utf-8"))
    relative_imports = [
        node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.level
    ]

    assert relative_imports
    assert all(module and module.endswith(".stage") for module in relative_imports)
    assert not any("atomic" in module or "step" in module for module in relative_imports)


def test_cross_feature_pipeline_stops_after_failed_stage():
    calls = []

    def stage(name, status="success"):
        def run():
            calls.append(name)
            return {"status": status, "message": f"{name} {status}"}

        return run

    result = execute_engineering_pipeline(
        {
            "geometry": stage("geometry"),
            "cfd": stage("cfd", "error"),
            "structural": stage("structural"),
            "characteristic": stage("characteristic"),
        }
    )

    assert calls == ["geometry", "cfd"]
    assert result == {
        "status": "error",
        "completed_stages": ["geometry"],
        "results": {"geometry": {"status": "success", "message": "geometry success"}},
        "message": "cfd error",
    }


def test_cross_feature_pipeline_propagates_cancellation_before_downstream_stage():
    token = CancellationToken()
    calls = []

    class Context:
        def check_cancelled(self):
            token.raise_if_cancelled()

    def geometry():
        calls.append("geometry")
        token.cancel()
        return {"status": "success"}

    with pytest.raises(ExecutionCancelled):
        execute_engineering_pipeline(
            {
                "geometry": geometry,
                "cfd": lambda: calls.append("cfd") or {"status": "success"},
            },
            selected_stages=("geometry", "cfd"),
            context=Context(),
        )

    assert calls == ["geometry"]


def test_geometry_stage_delegates_to_step_layer():
    stage_path = (
        Path(__file__).parents[2]
        / "src"
        / "engine_agent"
        / "engineering"
        / "compressor"
        / "geometry"
        / "stage.py"
    )
    source = stage_path.read_text(encoding="utf-8")

    assert "from . import step" in source
    assert "from . import atomic" not in source


def test_geometry_stage_adapts_step_exception_to_existing_payload(monkeypatch):
    def fail(*_args, **_kwargs):
        raise ValueError("invalid tabular design")

    monkeypatch.setattr(geometry_stage.step, "preprocess_geometry", fail)

    assert geometry_stage.preprocess_geometry("design.csv") == {
        "error": "几何前处理失败: invalid tabular design",
        "status": "failed",
    }


def test_cfd_steps_do_not_depend_on_a_monolith_or_stage_layer():
    cfd_root = (
        Path(__file__).parents[2] / "src" / "engine_agent" / "engineering" / "compressor" / "cfd"
    )

    assert not (cfd_root / "windows.py").exists()
    for path in cfd_root.glob("step_*.py"):
        source = path.read_text(encoding="utf-8")
        assert "pipeline" not in source
        assert "from .stage" not in source
        assert "import stage" not in source


def test_characteristic_stage_only_delegates_to_step_layer():
    root = (
        Path(__file__).parents[2]
        / "src"
        / "engine_agent"
        / "engineering"
        / "compressor"
        / "characteristic"
    )
    stage_source = (root / "stage.py").read_text(encoding="utf-8")
    windows_tree = ast.parse((root / "adapter_windows.py").read_text(encoding="utf-8"))
    windows_functions = {
        node.name for node in windows_tree.body if isinstance(node, ast.FunctionDef)
    }

    assert "from .step_windows" in stage_source
    assert "from .windows" not in stage_source
    assert "calculate_full_characteristic_line" not in windows_functions
    assert "search_stall_point" not in windows_functions
    assert "search_choke_point" not in windows_functions


def test_application_cfx_runners_receive_runtime_command_runner():
    compressor_root = (
        Path(__file__).parents[2] / "src" / "engine_agent" / "engineering" / "compressor"
    )
    paths = [
        *sorted((compressor_root / "cfd").glob("*.py")),
        compressor_root / "characteristic" / "adapter_windows.py",
    ]
    calls = []
    for path in paths:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        calls.extend(
            (path, node)
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "CfxRunner"
        )

    assert calls
    for path, call in calls:
        assert "command_runner" in {keyword.arg for keyword in call.keywords}, path


def test_application_engineering_paths_do_not_spawn_raw_subprocesses():
    compressor_root = (
        Path(__file__).parents[2] / "src" / "engine_agent" / "engineering" / "compressor"
    )
    feature_roots = ["geometry", "cfd", "structural", "characteristic"]
    offenders = []
    for feature in feature_roots:
        for path in (compressor_root / feature).glob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and isinstance(node.func.value, ast.Name)
                    and node.func.value.id == "subprocess"
                    and node.func.attr in {"Popen", "call", "check_call", "check_output", "run"}
                ):
                    offenders.append((path.name, node.lineno, node.func.attr))

    assert offenders == []


def test_monitor_launcher_is_bound_to_current_execution_session():
    solve_path = (
        Path(__file__).parents[2]
        / "src"
        / "engine_agent"
        / "engineering"
        / "compressor"
        / "cfd"
        / "step_solve.py"
    )
    tree = ast.parse(solve_path.read_text(encoding="utf-8"))
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "monitor_launcher"
    ]

    assert len(calls) == 1
    assert "session_id" in {keyword.arg for keyword in calls[0].keywords}


def test_execution_cancellation_stops_active_cfx_before_return(monkeypatch, tmp_path):
    token = CancellationToken()
    controller = SimulationController()
    command_runner = object()
    stop_calls = []

    class FakePaths:
        CFX_SOLVE_EXE = "cfx5solve"
        CFX_STOP_EXE = "cfx5stop"

        @staticmethod
        def validate_scheme_index(_scheme_index):
            return None

        @staticmethod
        def get_solve_dir(_task_timestamp):
            return str(tmp_path)

    class FakeContext:
        session_id = "session-cancel"
        execution = SimpleNamespace(cancellation_token=token)

        def report(self, **_event):
            token.raise_if_cancelled()

    class FakeRunningCommand:
        timed_out = False
        _running_reads = 0
        active = True

        @property
        def running(self):
            self._running_reads += 1
            if self._running_reads == 1:
                token.cancel()
            return self.active

        def result(self):
            return SimpleNamespace(succeeded=False)

        def terminate_tree(self):
            self.active = False

    running_command = FakeRunningCommand()

    class FakeRunner:
        def __init__(self, *, command_runner: object, timeout_seconds):
            assert command_runner is runtime.command_runner
            del timeout_seconds

        def start_solve_case(self, _executable, _definition, **kwargs):
            (Path(kwargs["output_directory"]) / f'{kwargs["fullname"]}.dir').mkdir()
            return running_command

    runtime = SimpleNamespace(
        command_runner=command_runner,
        paths=SimpleNamespace(cfx_seed_dir=tmp_path),
        settings=SimpleNamespace(
            cfd_dry_run=False,
            cfx_solve_timeout_seconds=0,
            cfx_stop_confirm_timeout_seconds=60.0,
            cfx_stop_executable=None,
            cfx_max_iterations=300,
            cfx_turbulence_model="SST",
        ),
        simulation_controller=controller,
        monitor_launcher=lambda *_args, **_kwargs: None,
    )
    context = FakeContext()
    definition = tmp_path / "blade.def"
    definition.write_text("definition", encoding="utf-8")

    monkeypatch.setattr(step_solve, "CFDPaths", FakePaths)
    monkeypatch.setattr(step_solve, "CfxRunner", FakeRunner)
    monkeypatch.setattr(step_solve, "current_compressor_runtime", lambda: runtime)
    monkeypatch.setattr(step_solve, "current_engineering_context", lambda: context)
    monkeypatch.setattr(step_support, "current_engineering_context", lambda **_kwargs: context)
    class CompletedStopCommand:
        running = False

        def result(self):
            return SimpleNamespace(
                succeeded=True,
                returncode=0,
                timed_out=False,
                launch_error=None,
            )

    def start_stop(solver_dir, executable, **_kwargs):
        stop_calls.append((solver_dir, executable))
        running_command.active = False
        return CompletedStopCommand()

    monkeypatch.setattr(step_solve, "start_cfx5_stop", start_stop)
    monkeypatch.setattr("platform.system", lambda: "Windows")

    result = step_solve._run_cfd_solve(
        str(definition),
        scheme_index=1,
        task_timestamp="20260720_120000",
        enable_web_monitor=False,
    )

    assert result["status"] == "stopped"
    assert stop_calls == [(str(tmp_path / "blade.dir"), "cfx5stop")]
    assert controller.request_stop(session_id="session-cancel", scheme_index=1) == 0
