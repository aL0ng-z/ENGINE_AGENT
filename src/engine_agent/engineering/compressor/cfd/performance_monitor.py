"""CFX-native performance-history extraction for the live solver monitor."""

from __future__ import annotations

import csv
import math
import os
from pathlib import Path
import re
import shutil
import tempfile
import threading
from typing import Any, Mapping, Sequence
import uuid

from engine_agent.platform.bounded_process import (
    BoundedProcessTreeRunner,
    ProcessTreeCleanupError,
    ProcessTreeLockTimeout,
)
from engine_agent.platform.process import CommandResult, CommandRunner, CommandSpec

from ..matplotlib_policy import matplotlib_serialized
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
import numpy as np
import pandas as pd

DEFAULT_COMMAND_TIMEOUT_SECONDS = 30.0
DEFAULT_MAX_PAYLOAD_POINTS = 1500
PERFORMANCE_VARIABLE_PREFIXES = ("USER POINT,", "EFFICIENCY,")
_HEADER_WITH_UNIT = re.compile(r"^(?P<name>.*?)\s*\[(?P<unit>[^\]]*)\]\s*$")
_MASS_FLOW_PANEL_LABELS = {
    "mass_in": "Mass_in",
    "mass_out": "Mass_out",
}
_MONDATA_COMMAND_LOCK = threading.Lock()


class PerformanceMonitorError(RuntimeError):
    """Base extraction error with retry semantics."""

    retryable = False


class PerformanceSourceNotReady(PerformanceMonitorError):
    retryable = True


class PerformanceSnapshotInvalid(PerformanceMonitorError):
    retryable = True


class MondataCommandRunner(BoundedProcessTreeRunner):
    """Run ``cfx5mondata`` without anonymous output pipes.

    ANSYS command launchers may leave Perl descendants holding inherited standard
    handles. Diagnostics therefore go to ordinary files, while timeout cleanup
    terminates the complete launcher tree before result collection.
    """

    def __init__(self, *, base_env: Mapping[str, str] | None = None) -> None:
        super().__init__(
            base_env=base_env,
            shared_lock=_MONDATA_COMMAND_LOCK,
            diagnostic_prefix="engine-agent-mondata-",
        )


def resolve_cfx_mondata_path(
    explicit: str | os.PathLike[str] | None = None,
    *,
    solve_executable: str | os.PathLike[str] | None = None,
    environ: Mapping[str, str] | None = None,
) -> Path | None:
    """Resolve ``cfx5mondata`` without launching any ANSYS process."""

    environment = os.environ if environ is None else environ
    configured = (
        explicit
        or environment.get("ENGINE_AGENT_CFX_MONDATA_EXE")
        or environment.get("CFX_MONDATA_EXE")
    )
    if configured:
        path = Path(configured).expanduser()
        if path.is_file():
            return path.resolve()
        return None

    if solve_executable:
        solve_path = Path(solve_executable).expanduser()
        for name in ("cfx5mondata.exe", "cfx5mondata"):
            candidate = solve_path.parent / name
            if candidate.is_file():
                return candidate.resolve()

    discovered = shutil.which("cfx5mondata.exe") or shutil.which("cfx5mondata")
    return Path(discovered).resolve() if discovered else None


def source_option(source: str | os.PathLike[str]) -> str:
    path = Path(source)
    if path.name.casefold() == "mon":
        return "-mon"
    suffix = path.suffix.casefold()
    try:
        return {".dir": "-dir", ".res": "-res", ".mon": "-mon"}[suffix]
    except KeyError as exc:
        raise ValueError("CFX monitor source must end with .dir, .res, or .mon") from exc


def source_is_fresh(
    source: str | os.PathLike[str],
    *,
    not_before_ns: int | None = None,
) -> bool:
    """Return whether a source exists and belongs to the current solver run."""

    path = Path(source)
    if not path.exists():
        return False
    if not_before_ns is None:
        return True
    try:
        if path.stat().st_mtime_ns >= int(not_before_ns):
            return True
        if path.is_dir():
            for child in path.rglob("*"):
                try:
                    if child.stat().st_mtime_ns >= int(not_before_ns):
                        return True
                except OSError:
                    continue
    except OSError:
        return False
    return False


def _command_environment(environ: Mapping[str, str] | None = None) -> dict[str, str]:
    selected = dict(os.environ if environ is None else environ)
    selected["LANG"] = "C"
    selected["LC_ALL"] = "C"
    return selected


def _run_mondata(
    executable: str | os.PathLike[str],
    arguments: Sequence[str],
    *,
    timeout_seconds: float = DEFAULT_COMMAND_TIMEOUT_SECONDS,
    environ: Mapping[str, str] | None = None,
    command_runner: CommandRunner | MondataCommandRunner | None = None,
) -> CommandResult:
    runner = command_runner or MondataCommandRunner(base_env=_command_environment(environ))
    try:
        completed = runner.run(
            CommandSpec(
                argv=[str(executable), *[str(value) for value in arguments]],
                env={"LANG": "C", "LC_ALL": "C"},
                timeout=float(timeout_seconds),
                check=False,
                capture_output=False,
                encoding="utf-8",
            )
        )
    except ProcessTreeCleanupError as exc:
        raise PerformanceMonitorError("cfx5mondata 超时且进程树清理失败，已停止实时重试") from exc
    except ProcessTreeLockTimeout as exc:
        raise PerformanceSourceNotReady("cfx5mondata 正由其他工况使用，本次采样已跳过") from exc
    if completed.timed_out:
        raise PerformanceSourceNotReady("cfx5mondata 暂时超时，已终止进程树")
    if completed.launch_error is not None:
        raise PerformanceMonitorError("无法启动 cfx5mondata")
    if completed.returncode != 0:
        raise PerformanceSourceNotReady(
            f"cfx5mondata 暂未返回有效数据（退出码 {completed.returncode}）"
        )
    return completed


def discover_available_variables(
    executable: str | os.PathLike[str],
    source: str | os.PathLike[str],
    *,
    timeout_seconds: float = DEFAULT_COMMAND_TIMEOUT_SECONDS,
    environ: Mapping[str, str] | None = None,
    command_runner: CommandRunner | MondataCommandRunner | None = None,
) -> list[str]:
    with tempfile.TemporaryDirectory(
        prefix="engine-agent-mondata-vars-",
        ignore_cleanup_errors=True,
    ) as temporary_directory:
        output = Path(temporary_directory) / "variables.txt"
        _run_mondata(
            executable,
            [
                source_option(source),
                str(source),
                "-showvars",
                "-out",
                str(output),
            ],
            timeout_seconds=timeout_seconds,
            environ=environ,
            command_runner=command_runner,
        )
        if not output.is_file():
            raise PerformanceSourceNotReady("cfx5mondata 暂未生成性能变量列表")
        try:
            variable_text = output.read_text(
                encoding="utf-8-sig",
                errors="replace",
            )
        except OSError as exc:
            raise PerformanceSourceNotReady("cfx5mondata 性能变量列表暂不可读取") from exc

    variables: list[str] = []
    seen: set[str] = set()
    for raw in variable_text.splitlines():
        value = raw.strip()
        key = value.casefold()
        if value and key not in seen:
            seen.add(key)
            variables.append(value)
    return variables


def select_monitor_variables(
    available: Sequence[str],
    requested: Sequence[str] | None = None,
) -> list[str]:
    """Select exact requested variables or all supported native categories."""

    if requested is not None:
        lookup = {str(value).casefold(): str(value) for value in available}
        missing = [value for value in requested if str(value).casefold() not in lookup]
        if missing:
            raise PerformanceMonitorError(
                "CFX 性能监控变量不存在: " + ", ".join(str(value) for value in missing)
            )
        return [lookup[str(value).casefold()] for value in requested]
    selected = [
        str(value)
        for value in available
        if str(value)
        .casefold()
        .startswith(tuple(prefix.casefold() for prefix in PERFORMANCE_VARIABLE_PREFIXES))
    ]
    if not selected:
        raise PerformanceSourceNotReady("CFX 尚未提供 USER POINT 或 EFFICIENCY 性能监控变量")
    return selected


def _validate_csv_structure(path: Path) -> None:
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as stream:
            rows = csv.reader(stream)
            header = next(rows, None)
            if not header or len(header) < 2:
                raise PerformanceSnapshotInvalid("性能历史至少需要坐标列和一个数值列")
            normalized = [str(value).strip() for value in header]
            if any(not value for value in normalized) or len(set(normalized)) != len(normalized):
                raise PerformanceSnapshotInvalid("性能历史表头为空或重复")
            row_count = 0
            for row in rows:
                if len(row) != len(header):
                    raise PerformanceSnapshotInvalid("性能历史 CSV 列数不稳定")
                row_count += 1
            if row_count < 1:
                raise PerformanceSnapshotInvalid("性能历史没有数据行")
    except (OSError, UnicodeError, csv.Error) as exc:
        raise PerformanceSnapshotInvalid("性能历史 CSV 暂不可读取") from exc


def _read_numeric_frame(path: Path) -> pd.DataFrame:
    try:
        raw_first = pd.read_csv(path, dtype=str, keep_default_na=False)
        raw_second = pd.read_csv(path, dtype=str, keep_default_na=False)
    except (OSError, UnicodeError, pd.errors.ParserError, pd.errors.EmptyDataError) as exc:
        raise PerformanceSnapshotInvalid("性能历史 CSV 暂不完整") from exc
    if list(raw_first.columns) != list(raw_second.columns) or len(raw_first) != len(raw_second):
        raise PerformanceSnapshotInvalid("性能历史 CSV 正在变化")

    numeric = pd.DataFrame(index=raw_second.index)
    for index, column in enumerate(raw_second.columns):
        values = raw_second[column].astype(str).str.strip()
        converted = pd.to_numeric(values.replace("", np.nan), errors="coerce")
        nonempty = values.ne("")
        if index == 0:
            if converted.isna().any() or not np.isfinite(converted.to_numpy(dtype=float)).all():
                raise PerformanceSnapshotInvalid("性能历史坐标列必须全部为有限数")
        elif (nonempty & converted.isna()).any():
            raise PerformanceSnapshotInvalid("性能历史包含非数值性能字段")
        numeric[str(column)] = converted.astype(float)

    value_columns = list(numeric.columns[1:])
    if not value_columns or numeric[value_columns].isna().all(axis=None):
        raise PerformanceSnapshotInvalid("性能历史的性能列全部为空")
    finite_values = numeric[value_columns].to_numpy(dtype=float)
    if np.isinf(finite_values).any():
        raise PerformanceSnapshotInvalid("性能历史包含无穷数")
    return numeric


def load_monitor_snapshot(path: str | os.PathLike[str]) -> pd.DataFrame:
    selected = Path(path)
    _validate_csv_structure(selected)
    return _read_numeric_frame(selected)


def export_monitor_snapshot(
    executable: str | os.PathLike[str],
    source: str | os.PathLike[str],
    variables: Sequence[str],
    output_path: str | os.PathLike[str],
    *,
    timeout_seconds: float = DEFAULT_COMMAND_TIMEOUT_SECONDS,
    environ: Mapping[str, str] | None = None,
    command_runner: CommandRunner | MondataCommandRunner | None = None,
) -> pd.DataFrame:
    """Export, validate, and atomically publish one complete monitor history."""

    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.stem}.{os.getpid()}.{uuid.uuid4().hex}.tmp.csv")
    try:
        _run_mondata(
            executable,
            [
                source_option(source),
                str(source),
                "-varlist",
                ";".join(str(value) for value in variables),
                "-nocoeffloops",
                "-units",
                "-unitsystem",
                "SI",
                "-out",
                str(temporary),
            ],
            timeout_seconds=timeout_seconds,
            environ=environ,
            command_runner=command_runner,
        )
        frame = load_monitor_snapshot(temporary)
        os.replace(temporary, target)
        return frame
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def _header_parts(header: str) -> tuple[str, str]:
    match = _HEADER_WITH_UNIT.fullmatch(str(header).strip())
    if match is None:
        return str(header).strip(), ""
    return match.group("name").strip(), match.group("unit").strip()


def _mass_flow_panel_label(header: str) -> str | None:
    name, _unit = _header_parts(header)
    variable_name = name.rsplit(",", maxsplit=1)[-1].strip().casefold()
    return _MASS_FLOW_PANEL_LABELS.get(variable_name)


def _group_performance_columns(columns: Sequence[Any]) -> list[list[Any]]:
    panels: list[list[Any]] = []
    mass_flow_panel: list[Any] | None = None
    for column in columns:
        if _mass_flow_panel_label(str(column)) is not None:
            if mass_flow_panel is None:
                mass_flow_panel = []
                panels.append(mass_flow_panel)
            mass_flow_panel.append(column)
        else:
            panels.append([column])
    return panels


def _sample_indices(length: int, maximum: int) -> list[int]:
    if length <= maximum:
        return list(range(length))
    indices = np.linspace(0, length - 1, num=maximum, dtype=int).tolist()
    indices[0] = 0
    indices[-1] = length - 1
    return list(dict.fromkeys(indices))


def _json_number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def snapshot_to_payload(
    frame: pd.DataFrame,
    *,
    status: str,
    updated_at: float | None = None,
    error: str | None = None,
    max_points: int = DEFAULT_MAX_PAYLOAD_POINTS,
    csv_published: bool = False,
    png_published: bool = False,
    artifacts: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    row_count = len(frame)
    indices = _sample_indices(row_count, max(2, int(max_points)))
    x_header = str(frame.columns[0])
    x_name, x_unit = _header_parts(x_header)
    payload_series = []
    latest: dict[str, float | None] = {}
    for column in frame.columns[1:]:
        header = str(column)
        name, unit = _header_parts(header)
        full_values = frame[column].tolist()
        latest_value = _json_number(full_values[-1]) if full_values else None
        latest[header] = latest_value
        payload_series.append(
            {
                "name": name,
                "header": header,
                "unit": unit,
                "values": [_json_number(full_values[index]) for index in indices],
                "latest": latest_value,
            }
        )
    return {
        "status": status,
        "updated_at": updated_at,
        "row_count": row_count,
        "sampled_count": len(indices),
        "x": {
            "name": x_name or x_header,
            "unit": x_unit,
            "values": [_json_number(frame.iloc[index, 0]) for index in indices],
        },
        "series": payload_series,
        "latest": latest,
        "error": error,
        "csv_published": bool(csv_published),
        "png_published": bool(png_published),
        "artifacts": dict(artifacts or {}),
    }


def empty_performance_payload(
    status: str = "waiting",
    *,
    error: str | None = None,
) -> dict[str, Any]:
    return {
        "status": status,
        "updated_at": None,
        "row_count": 0,
        "sampled_count": 0,
        "x": {"name": "Iteration", "unit": "", "values": []},
        "series": [],
        "latest": {},
        "error": error,
        "csv_published": False,
        "png_published": False,
        "artifacts": {},
    }


@matplotlib_serialized
def generate_performance_png(
    frame: pd.DataFrame,
    output_path: str | os.PathLike[str],
) -> Path:
    """Render linear-axis performance panels with inlet/outlet mass flow combined."""

    value_columns = list(frame.columns[1:])
    if not value_columns:
        raise PerformanceSnapshotInvalid("没有可绘制的性能变量")
    panels = _group_performance_columns(value_columns)
    plot_columns = 1 if len(panels) <= 3 else 2
    rows = int(math.ceil(len(panels) / plot_columns))
    figure = Figure(
        figsize=(7.2 * plot_columns, 3.2 * rows),
        constrained_layout=True,
    )
    FigureCanvasAgg(figure)
    x_values = frame.iloc[:, 0].to_numpy(dtype=float)
    for index, panel_columns in enumerate(panels, start=1):
        axes = figure.add_subplot(rows, plot_columns, index)
        labels: list[str] = []
        units: list[str] = []
        for column in panel_columns:
            y_values = frame[column].to_numpy(dtype=float)
            valid = np.isfinite(x_values) & np.isfinite(y_values)
            name, unit = _header_parts(str(column))
            label = _mass_flow_panel_label(str(column)) or name
            axes.plot(
                x_values[valid],
                y_values[valid],
                linewidth=1.3,
                label=label,
            )
            labels.append(label)
            if unit:
                units.append(unit)
        axes.set_title(" / ".join(labels))
        axes.set_xlabel(_header_parts(str(frame.columns[0]))[0] or "Iteration")
        unique_units = list(dict.fromkeys(units))
        axes.set_ylabel(unique_units[0] if len(unique_units) == 1 else " / ".join(labels))
        axes.grid(True, alpha=0.25)
        if len(panel_columns) > 1:
            axes.legend(frameon=False)

    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        prefix=f".{target.stem}-",
        suffix=".png.tmp",
        dir=target.parent,
        delete=False,
    ) as stream:
        temporary = Path(stream.name)
    try:
        figure.savefig(temporary, format="png", dpi=180, facecolor="white")
        os.replace(temporary, target)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
        figure.clear()
    return target


__all__ = [
    "DEFAULT_COMMAND_TIMEOUT_SECONDS",
    "DEFAULT_MAX_PAYLOAD_POINTS",
    "PERFORMANCE_VARIABLE_PREFIXES",
    "PerformanceMonitorError",
    "PerformanceSnapshotInvalid",
    "PerformanceSourceNotReady",
    "discover_available_variables",
    "empty_performance_payload",
    "export_monitor_snapshot",
    "generate_performance_png",
    "load_monitor_snapshot",
    "resolve_cfx_mondata_path",
    "select_monitor_variables",
    "snapshot_to_payload",
    "source_is_fresh",
    "source_option",
]
