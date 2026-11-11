"""Contract tests for shared characteristic logic and platform adapters."""

from __future__ import annotations

import csv
import inspect
import json
import math
from pathlib import Path
import threading
from types import SimpleNamespace

import pytest

from engine_agent.bootstrap import create_application_container
from engine_agent.engineering.compressor.characteristic import (
    CharacteristicExecutionAdapter,
    PointSolveRequest,
    PostProcessRequest,
    build_characteristic_statistics,
    format_pressure,
    nearest_initial_field,
    parse_numeric_value,
    parse_performance_lines,
)

from engine_agent.engineering.compressor.characteristic import artifacts as windows_artifacts
from engine_agent.engineering.compressor.characteristic import adapter_windows
from engine_agent.engineering.compressor.characteristic import step_windows as windows_entry
from engine_agent.platform import Settings
from engine_agent.tooling import RunContext


@pytest.fixture(autouse=True)
def _bound_compressor_runtime(tmp_path):
    container = create_application_container(
        Settings.from_env({}, project_root=tmp_path, warn_legacy=False),
        viewer_launcher=lambda **_kwargs: True,
        monitor_launcher=lambda *_args, **_kwargs: None,
    )
    run_context = RunContext(
        run_id="r_0000000000000042",
        design_task_id="task_20260720_140000",
        scheme_index=1,
        design_version=1,
        attempt=1,
    )
    context = container.execution_context(
        session_id="characteristic-tests",
        task_id="task_20260720_140000_characteristic",
        run_context=run_context,
        metadata={"run_logs_root": tmp_path / "run-logs"},
    )
    with container.component_runtime("compressor").bind(context):
        yield


SAMPLE_DATA = [
    {
        "BackPressure": 175000,
        "MassOut": "0.90 [kg s^-1]",
        "PressRatio": "4.50",
        "IsEff2": "0.74",
    },
    {
        "BackPressure": 180000,
        "MassOut": 0.88,
        "PressRatio": "4.68 [-]",
        "IsEff2": "0.755 [-]",
    },
]

SOLVER_SETTINGS_CCL = """FLOW: Flow Analysis 1
  DOMAIN: R0
    FLUID MODELS:
      TURBULENCE MODEL:
        Option = k epsilon
      END
    END
  END
  SOLVER CONTROL:
    CONVERGENCE CONTROL:
      Maximum Number of Iterations = 500
    END
  END
END
"""


@pytest.mark.unit
def test_shared_filename_numeric_and_nearest_field_contracts():
    assert format_pressure(-1200) == "01200"
    assert format_pressure(0) == "0"
    assert format_pressure(6000) == "6000"

    assert parse_numeric_value(" 2.75 [kg s^-1]") == 2.75
    assert parse_numeric_value(-3) == -3.0
    assert parse_numeric_value("not-a-number [Pa]") == 0.0
    assert parse_numeric_value(None) == 0.0

    fields = {4000: "low.res", 6000: "high.res"}
    assert nearest_initial_field(5500, fields) == "high.res"
    # Preserve dict insertion order as the tie breaker used by both adapters.
    assert nearest_initial_field(5000, fields) == "low.res"
    with pytest.raises(ValueError, match="No available initial-field files"):
        nearest_initial_field(5000, {})


@pytest.mark.unit
def test_shared_performance_parser_and_statistics():
    parsed = parse_performance_lines(
        ["IsEff2\tMassOut\tPressRatio\n", "0.754\t0.879 [kg/s]\t4.68\n"],
        pressure=180000,
    )
    assert parsed == {
        "BackPressure": 180000,
        "IsEff2": "0.754",
        "MassOut": "0.879 [kg/s]",
        "PressRatio": "4.68",
    }

    statistics = build_characteristic_statistics(SAMPLE_DATA)
    assert statistics.mass_flows == (0.9, 0.88)
    assert statistics.pressure_ratios == (4.5, 4.68)
    assert statistics.efficiencies == (0.74, 0.755)
    assert statistics.choke_index == 0
    assert statistics.peak_efficiency_index == 1
    assert statistics.near_stall_index == 1


@pytest.mark.unit
@pytest.mark.parametrize(
    ("lines", "pressure", "error_fragment"),
    [
        ([], 6000, "至少需要表头和一行数据"),
        (["IsEff2\tMassOut\tPressRatio\n"], 180000, "至少需要表头和一行数据"),
        (
            ["IsEff2\tMassOut\n", "0.754\t0.879\n"],
            180000,
            "PressRatio",
        ),
        (
            ["IsEff2\tMassOut\tPressRatio\n", "0.754\t0.879\n"],
            180000,
            "列数量不一致",
        ),
        (
            ["IsEff2\tMassOut\tPressRatio\n", "0.754\tNaN\t4.68\n"],
            180000,
            "MassOut 必须为有限数",
        ),
        (
            ["IsEff2\tMassOut\tPressRatio\n", "Inf\t0.879\t4.68\n"],
            180000,
            "IsEff2 必须为有限数",
        ),
        (
            ["IsEff2\tMassOut\tPressRatio\n", "0.754\t0.879\t-inf\n"],
            180000,
            "PressRatio 必须为有限数",
        ),
        (
            ["IsEff2\tMassOut\tPressRatio\n", "0.754\t0.879\t4.68\n"],
            math.nan,
            "BackPressure 必须为有限数",
        ),
    ],
    ids=[
        "empty",
        "header-only",
        "missing-column",
        "truncated-row",
        "nan-mass-out",
        "inf-is-eff2",
        "inf-pressure-ratio",
        "nan-back-pressure",
    ],
)
def test_performance_parser_rejects_incomplete_or_nonfinite_points(
    lines,
    pressure,
    error_fragment,
):
    result = parse_performance_lines(lines, pressure)

    assert error_fragment in result["error"]


@pytest.mark.unit
def test_formal_artifact_helpers_keep_names_signatures_and_results(tmp_path: Path):
    assert tuple(inspect.signature(windows_artifacts.save_csv).parameters) == (
        "characteristic_data",
        "case_id",
        "base_dir",
        "speed_frac",
    )
    windows_dir = tmp_path / "windows"
    windows_dir.mkdir()
    windows_csv = windows_artifacts.save_csv(SAMPLE_DATA, 42, str(windows_dir), 0.9)

    assert Path(windows_csv).name == "characteristic_42_90pct.csv"
    with Path(windows_csv).open(newline="", encoding="utf-8") as stream:
        rows = list(csv.reader(stream))
    assert rows[0] == [
        "BackPressure(Pa)",
        "MassOut(kg/s)",
        "PressRatio",
        "IsEff2",
    ]
    assert rows[1] == ["175000", "0.9", "4.5", "0.74"]

    speed_data = {1.0: SAMPLE_DATA, 0.9: SAMPLE_DATA[:1]}
    windows_multi_csv = windows_artifacts.save_multi_speed_csv(
        speed_data, 42, str(windows_dir), 22080.0
    )
    assert Path(windows_multi_csv).name == "multi_speed_characteristic_42.csv"
    with Path(windows_multi_csv).open(newline="", encoding="utf-8") as stream:
        multi_rows = list(csv.reader(stream))
    assert multi_rows[0] == [
        "Speed(%)",
        "RPM",
        "BackPressure(Pa)",
        "MassOut(kg/s)",
        "PressRatio",
        "IsEff2",
    ]
    assert multi_rows[1][:2] == ["100", "22080"]

    precise_csv = windows_artifacts.save_csv(
        SAMPLE_DATA,
        43,
        str(windows_dir),
        0.875,
    )
    assert Path(precise_csv).name == "characteristic_43_87.5pct.csv"
    precise_multi = windows_artifacts.save_multi_speed_csv(
        {0.875: SAMPLE_DATA[:1]},
        43,
        str(windows_dir),
        22080.0,
    )
    with Path(precise_multi).open(newline="", encoding="utf-8") as stream:
        precise_rows = list(csv.reader(stream))
    assert precise_rows[1][:2] == ["87.5", "19320"]
    assert windows_artifacts.format_speed_percentage(0.804) == "80.4"
    assert windows_artifacts.format_speed_percentage(0.805) == "80.5"

    windows_report = windows_artifacts.save_txt_summary(SAMPLE_DATA, 42, str(windows_dir))
    assert "堵点:  背压=175000Pa" in Path(windows_report).read_text(encoding="utf-8")

    assert windows_artifacts.format_pressure_for_filename(-1000) == "01000"
    assert windows_artifacts.parse_value_to_float("3.2 [kg/s]") == 3.2


@pytest.mark.unit
def test_windows_module_has_no_parameterless_real_solver_example():
    source = Path(windows_entry.__file__).read_text(encoding="utf-8")
    assert 'if __name__ == "__main__"' not in source
    assert "E:\\LLM" not in source


@pytest.mark.unit
def test_formal_performance_reader_keeps_localized_errors(tmp_path: Path):
    performance_file = tmp_path / "performance.txt"
    performance_file.write_text(
        "IsEff2\tMassOut\tPressRatio\n0.754\t0.879\t4.68\n",
        encoding="utf-8",
    )
    expected = {
        "BackPressure": 180000,
        "IsEff2": "0.754",
        "MassOut": "0.879",
        "PressRatio": "4.68",
    }
    assert windows_artifacts.read_performance_file(str(performance_file), 180000) == expected

    missing = str(tmp_path / "missing.txt")
    assert windows_artifacts.read_performance_file(missing, 6000)["error"].startswith(
        "读取性能文件失败:"
    )

    empty = tmp_path / "empty.txt"
    empty.write_text("", encoding="utf-8")
    assert (
        "至少需要表头和一行数据"
        in windows_artifacts.read_performance_file(str(empty), 6000)["error"]
    )


@pytest.mark.unit
def test_windows_adapter_delegates_without_changing_legacy_call(monkeypatch):
    calls = []

    def fake_post(result_file, pressure, work_dir, executable):
        calls.append(("post", result_file, pressure, work_dir, executable))
        return {"BackPressure": pressure}

    def fake_solve(*args, **kwargs):
        calls.append(("solve", args, kwargs))
        return {"BackPressure": args[1]}

    monkeypatch.setattr(adapter_windows, "run_cfx_post_only", fake_post)
    monkeypatch.setattr(adapter_windows, "run_cfx_characteristic_solve_post", fake_solve)
    adapter = adapter_windows.WindowsCFXCharacteristicAdapter()
    assert isinstance(adapter, CharacteristicExecutionAdapter)

    post_request = PostProcessRequest("case.res", 6000, "work", "cfx5post", timeout=12)
    assert adapter.post_process(post_request) == {"BackPressure": 6000}
    solve_request = PointSolveRequest(
        42,
        7000,
        "work",
        "template.ccl",
        "case.def",
        "initial.res",
        "cfx5solve",
        "cfx5post",
        partition=25,
        angular_velocity=20000.0,
    )
    assert adapter.solve_point(solve_request) == {"BackPressure": 7000}
    assert calls[0] == ("post", "case.res", 6000, "work", "cfx5post")
    assert calls[1][2]["partition"] == 25
    assert calls[1][2]["angular_velocity"] == 20000.0


@pytest.mark.unit
def test_formal_adapter_follows_shared_search_curve(monkeypatch, tmp_path):
    initial = {
        "BackPressure": 180000,
        "MassOut": 0.88,
        "PressRatio": 4.68,
        "IsEff2": 0.754,
    }
    curve = {
        185000: (0.875, 4.72, 0.756),
        190000: (0.865, 4.76, 0.752),
        195000: (0.82, 4.40, 0.69),
        192500: (0.85, 4.74, 0.735),
        193750: (0.835, 4.55, 0.71),
        175000: (0.895, 4.58, 0.75),
        170000: (0.899, 4.47, 0.74),
        165000: (0.901, 4.35, 0.73),
    }
    calls = []

    def result_at(pressure):
        calls.append(pressure)
        mass_out, pressure_ratio, efficiency = curve[pressure]
        return {
            "BackPressure": pressure,
            "MassOut": mass_out,
            "PressRatio": pressure_ratio,
            "IsEff2": efficiency,
        }

    monkeypatch.setattr(
        adapter_windows,
        "run_cfx_characteristic_solve_post",
        lambda _case, pressure, *_args, **_kwargs: result_at(pressure),
    )

    pool = {180000: str(tmp_path / "windows.res")}
    lock = threading.Lock()
    stall = windows_entry.search_stall_point(
        42,
        180000,
        str(tmp_path),
        "template.ccl",
        "case.def",
        "solver",
        "post",
        4,
        5000,
        6,
        pool,
        lock,
        1250,
        max_pressure=200000,
        pr_drop_threshold=0.1,
    )
    choke = windows_entry.search_choke_point(
        42,
        180000,
        initial,
        str(tmp_path),
        "template.ccl",
        "case.def",
        "solver",
        "post",
        4,
        5000,
        6,
        0.02,
        3,
        pool,
        lock,
        min_pressure=150000,
    )

    assert [point["BackPressure"] for point in stall] == [
        185000,
        190000,
        192500,
    ]
    assert [point["BackPressure"] for point in choke] == [
        175000,
        170000,
        165000,
    ]
    assert calls == [
        185000,
        190000,
        195000,
        192500,
        193750,
        175000,
        170000,
        165000,
    ]


class _RecordingCfxRunner:
    calls = []
    solve_calls = []
    result = SimpleNamespace(
        returncode=0,
        stdout="",
        stderr="",
        timed_out=False,
        terminated=False,
        launch_error=None,
        missing_outputs=(),
        duration_seconds=0.25,
    )

    def __init__(self, *, timeout_seconds, command_runner=None):
        del command_runner
        self.timeout_seconds = timeout_seconds

    def run_batch(self, executable, script, *, cwd, expected_outputs=()):
        self.calls.append((self.timeout_seconds, executable, script, cwd))
        return self.result

    def run_solve_case(self, executable, definition_file, **kwargs):
        self.solve_calls.append((self.timeout_seconds, executable, definition_file, kwargs))
        for output in kwargs.get("expected_outputs", ()):
            Path(output).touch()
        return self.result


def _write_performance_file(directory: Path, pressure: int = 180000) -> None:
    (directory / f"performance_{pressure}.txt").write_text(
        "IsEff2\tMassOut\tPressRatio\n0.754\t0.879\t4.68\n",
        encoding="utf-8",
    )


def _characteristic_commands(tmp_path: Path) -> dict:
    return json.loads(
        (tmp_path / "run-logs" / "characteristic" / "commands.json").read_text(encoding="utf-8")
    )


@pytest.mark.unit
def test_formal_post_only_entry_uses_shared_cfx_runner(monkeypatch, tmp_path):
    _RecordingCfxRunner.calls = []
    _RecordingCfxRunner.solve_calls = []
    _RecordingCfxRunner.result = SimpleNamespace(
        returncode=0,
        stdout="",
        stderr="",
        timed_out=False,
        terminated=False,
        launch_error=None,
        missing_outputs=(),
        duration_seconds=0.25,
    )
    monkeypatch.setattr(adapter_windows, "CfxRunner", _RecordingCfxRunner)

    work_dir = tmp_path / "formal-post"
    work_dir.mkdir()
    result_file = work_dir / "case.res"
    result_file.touch()
    _write_performance_file(work_dir)

    assert (
        adapter_windows.run_cfx_post_only(
            str(result_file), 180000, str(work_dir), "windows-cfx5post"
        )["MassOut"]
        == "0.879"
    )

    assert _RecordingCfxRunner.calls == [
        (
            600,
            "windows-cfx5post",
            str(work_dir / "performance_extract_180000.cse"),
            str(work_dir),
        ),
    ]
    commands = _characteristic_commands(tmp_path)["commands"]
    assert len(commands) == 1
    assert commands[0]["operation"] == "source_post"
    assert commands[0]["status"] == "succeeded"
    assert commands[0]["returncode"] == 0
    assert commands[0]["timeout_seconds"] == 600
    assert commands[0]["duration_seconds"] == pytest.approx(0.25)
    log_dir = tmp_path / "run-logs" / "characteristic"
    assert (log_dir / commands[0]["stdout_log"]).is_file()
    assert (log_dir / commands[0]["stderr_log"]).is_file()


@pytest.mark.unit
@pytest.mark.parametrize(
    ("result", "expected_error"),
    [
        (
            SimpleNamespace(
                returncode=None,
                stdout="partial",
                stderr="",
                timed_out=True,
                launch_error=None,
            ),
            "CFX后处理超时（超过10分钟）",
        ),
        (
            SimpleNamespace(
                returncode=None,
                stdout="",
                stderr="",
                timed_out=False,
                launch_error="cannot launch",
            ),
            "CFX后处理异常: cannot launch",
        ),
        (
            SimpleNamespace(
                returncode=2,
                stdout="",
                stderr="post failed",
                timed_out=False,
                launch_error=None,
            ),
            "CFX后处理失败: post failed",
        ),
    ],
    ids=["timeout", "launch-error", "nonzero-exit"],
)
def test_formal_post_only_entry_preserves_error_contract(
    monkeypatch, tmp_path, result, expected_error
):
    _RecordingCfxRunner.calls = []
    _RecordingCfxRunner.result = result
    monkeypatch.setattr(adapter_windows, "CfxRunner", _RecordingCfxRunner)
    result_file = tmp_path / "case.res"
    result_file.touch()

    assert adapter_windows.run_cfx_post_only(
        str(result_file), 6000, str(tmp_path), "windows-cfx5post"
    ) == {"error": expected_error}
    command = _characteristic_commands(tmp_path)["commands"][0]
    assert command["operation"] == "source_post"
    assert command["status"] == ("timed_out" if result.timed_out else "failed")


@pytest.mark.unit
def test_ccl_numeric_replacement_accepts_arbitrary_template_values():
    content = "  BCPsOut = -2.5e3 [ atm ]\n" "BCRotSpeed = +1.8E4 [rev min^-1]\n"

    replaced, error = adapter_windows._replace_unique_ccl_value(
        content,
        pattern=adapter_windows._RELATIVE_PRESSURE_PATTERN,
        value=1.9,
        label="BCPsOut",
    )
    assert error is None
    assert replaced is not None
    replaced, error = adapter_windows._replace_unique_ccl_value(
        replaced,
        pattern=adapter_windows._ANGULAR_VELOCITY_PATTERN,
        value=19872.0,
        label="BCRotSpeed",
    )

    assert error is None
    assert replaced == (
        "  BCPsOut = 1.9 [ atm ]\n" "BCRotSpeed = 19872.0 [rev min^-1]\n"
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("template_content", "angular_velocity", "label", "match_count"),
    [
        (
            "BCRotSpeed = 61000 [rev min^-1]\n",
            None,
            "BCPsOut",
            0,
        ),
        (
            "BCPsOut = 1.8 [atm]\n" "BCPsOut = 1.9 [atm]\n",
            None,
            "BCPsOut",
            2,
        ),
        (
            "BCPsOut = 1.8 [atm]\n",
            55000.0,
            "BCRotSpeed",
            0,
        ),
        (
            "BCPsOut = 1.8 [atm]\n"
            "BCRotSpeed = 61000 [rev min^-1]\n"
            "BCRotSpeed = 55000 [rev min^-1]\n",
            55000.0,
            "BCRotSpeed",
            2,
        ),
    ],
    ids=[
        "missing-pressure",
        "duplicate-pressure",
        "missing-angular-velocity",
        "duplicate-angular-velocity",
    ],
)
def test_characteristic_ccl_requires_exactly_one_target_field_before_launch(
    monkeypatch,
    tmp_path,
    template_content,
    angular_velocity,
    label,
    match_count,
):
    work_dir = tmp_path / "invalid-ccl"
    work_dir.mkdir()
    ccl_template = work_dir / "template.ccl"
    ccl_template.write_text(template_content, encoding="utf-8")

    def forbidden_runner(*_args, **_kwargs):
        pytest.fail("invalid CCL must fail before launching CFX")

    monkeypatch.setattr(adapter_windows, "CfxRunner", forbidden_runner)
    result = adapter_windows.run_cfx_characteristic_solve_post(
        42,
        180000,
        str(work_dir),
        str(ccl_template),
        "case.def",
        "initial.res",
        "windows-cfx5solve",
        "windows-cfx5post",
        angular_velocity=angular_velocity,
    )

    assert label in result["error"]
    assert str(match_count) in result["error"]
    assert not (work_dir / "180000.ccl").exists()


@pytest.mark.unit
def test_formal_solve_then_post_uses_shared_runner_without_external_software(monkeypatch, tmp_path):
    _RecordingCfxRunner.calls = []
    _RecordingCfxRunner.solve_calls = []
    _RecordingCfxRunner.result = SimpleNamespace(
        returncode=0,
        stdout="api_key=do-not-persist",
        stderr="",
        timed_out=False,
        terminated=False,
        launch_error=None,
        missing_outputs=(),
        duration_seconds=0.5,
    )
    monkeypatch.setattr(adapter_windows, "CfxRunner", _RecordingCfxRunner)

    work_dir = tmp_path / "formal-solve"
    work_dir.mkdir()
    ccl_template = work_dir / "template.ccl"
    template = "BCPsOut = 1.8010919 [atm]\n" + SOLVER_SETTINGS_CCL
    ccl_template.write_text(template, encoding="utf-8")
    _write_performance_file(work_dir)

    class RecordingPointMonitor:
        def __init__(self):
            self.begin_kwargs = {}

        def begin_case(self, **kwargs):
            self.begin_kwargs = kwargs
            return "monitor-case"

        def finish_case(self, *_args, **_kwargs):
            return {}

    point_monitor = RecordingPointMonitor()
    result = adapter_windows.run_cfx_characteristic_solve_post(
        42,
        180000,
        str(work_dir),
        str(ccl_template),
        "case.def",
        "initial.res",
        "windows-cfx5solve",
        "windows-cfx5post",
        partition=25,
        point_monitor=point_monitor,
    )

    assert result["PressRatio"] == "4.68"
    assert _RecordingCfxRunner.solve_calls[0][1] == "windows-cfx5solve"
    assert _RecordingCfxRunner.solve_calls[0][3]["partitions"] == 25
    generated_ccl = (work_dir / "180000.ccl").read_text(encoding="utf-8")
    assert "BCPsOut = 1.776461880088823 [atm]" in generated_ccl
    assert "Maximum Number of Iterations = 30" in generated_ccl
    assert "Option = k epsilon" in generated_ccl
    assert point_monitor.begin_kwargs["performance_source"] == str(
        work_dir / "42_180000.dir" / "mon"
    )
    assert _RecordingCfxRunner.calls == [
        (
            600,
            "windows-cfx5post",
            str(work_dir / "performance_extract_180000.cse"),
            str(work_dir),
        ),
    ]
    commands = _characteristic_commands(tmp_path)["commands"]
    assert [command["operation"] for command in commands] == ["solve", "post"]
    assert [command["status"] for command in commands] == ["succeeded", "succeeded"]
    assert all(command["returncode"] == 0 for command in commands)
    log_dir = tmp_path / "run-logs" / "characteristic"
    assert "do-not-persist" not in "\n".join(
        (log_dir / command["stdout_log"]).read_text(encoding="utf-8") for command in commands
    )
    assert "do-not-persist" not in (work_dir / "cfx_solve_180000.log").read_text(
        encoding="utf-8"
    )


@pytest.mark.unit
def test_characteristic_solve_checks_stop_event_while_waiting(monkeypatch, tmp_path):
    stop_event = threading.Event()
    stop_event.set()
    work_dir = tmp_path / "cancelled-solve"
    work_dir.mkdir()
    template = work_dir / "template.ccl"
    template.write_text(
        "BCPsOut = 1.8010919 [atm]\n"
        "BCRotSpeed = 61000 [rev min^-1]\n"
        + SOLVER_SETTINGS_CCL,
        encoding="utf-8",
    )

    command_result = SimpleNamespace(
        succeeded=True,
        returncode=0,
        stdout="",
        stderr="",
        timed_out=False,
        launch_error=None,
        missing_outputs=(),
        terminated=False,
    )

    class CompletedStop:
        running = False

        def result(self):
            return command_result

    class Running:
        running = True
        timed_out = False

        def result(self):
            return command_result

        def wait(self):
            self.running = False
            return command_result

        def terminate_tree(self):
            self.running = False
            return command_result

    class CancellableRunner:
        handle = Running()
        stop_calls = []
        start_calls = []

        def __init__(self, *, timeout_seconds, command_runner=None):
            del command_runner
            self.timeout_seconds = timeout_seconds

        def start_solve_case(self, _executable, _definition_file, **kwargs):
            self.start_calls.append((self.timeout_seconds, kwargs))
            solver_dir = Path(kwargs["output_directory"]) / f"{kwargs['fullname']}.dir"
            solver_dir.mkdir()
            return self.handle

        def start_stop(self, executable, solver_directory):
            self.stop_calls.append((self.timeout_seconds, executable, solver_directory))
            self.handle.running = False
            return CompletedStop()

    monkeypatch.setattr(adapter_windows, "CfxRunner", CancellableRunner)
    result = adapter_windows.run_cfx_characteristic_solve_post(
        42,
        180000,
        str(work_dir),
        str(template),
        "case.def",
        "initial.res",
        "cfx5solve",
        "cfx5post",
        partition=16,
        stop_event=stop_event,
        solve_timeout=None,
    )

    assert result == {
        "error": "特性计算已安全停止",
        "stopped": True,
        "stop_mode": "graceful",
        "usable": False,
        "result_file_valid": False,
        "stop_confirm_timeout_seconds": 60.0,
    }
    assert CancellableRunner.start_calls[0][0] is None
    assert CancellableRunner.start_calls[0][1]["partitions"] == 16
    assert len(CancellableRunner.stop_calls) == 1
    assert CancellableRunner.stop_calls[0][0] == 60.0
    assert Path(CancellableRunner.stop_calls[0][1]).name == "cfx5stop.exe"
    command = _characteristic_commands(tmp_path)["commands"][0]
    assert command["operation"] == "solve"
    assert command["status"] == "cancelled"
    assert command["terminated"] is False


@pytest.mark.unit
def test_characteristic_timeout_terminates_tree_and_records_timeout(monkeypatch, tmp_path):
    from engine_agent.platform.process import CommandResult

    work = tmp_path / "timeout-point"
    work.mkdir()
    template = work / "template.ccl"
    template.write_text("BCPsOut = 1.8 [atm]\n" + SOLVER_SETTINGS_CCL, encoding="utf-8")
    calls = []

    class TimedOutCommand:
        running = True
        timed_out = True

        def wait(self):
            pytest.fail("特性线超时不能只停止启动器")

        def terminate_tree(self, **kwargs):
            calls.append(kwargs)
            self.running = False
            return CommandResult(
                argv=("fake",), returncode=None, stdout="", stderr="",
                duration_seconds=1.0, timed_out=True, terminated=True,
            )

    command = TimedOutCommand()
    monkeypatch.setattr(
        adapter_windows, "CfxRunner",
        lambda **_kwargs: SimpleNamespace(start_solve_case=lambda *_a, **_kw: command),
    )
    result = adapter_windows.run_cfx_characteristic_solve_post(
        42, 180000, str(work), str(template), "case.def", "initial.res",
        "fake-solve", "fake-post", stop_event=threading.Event(),
    )
    assert "超时" in result["error"]
    assert calls == [{"timed_out": True}]
    recorded = _characteristic_commands(tmp_path)["commands"][0]
    assert recorded["timed_out"] is True
    assert recorded["terminated"] is True
