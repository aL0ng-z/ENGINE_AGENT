"""CFX performance monitor extraction and dashboard serialization helpers.

The functions in this module are deliberately independent of the dashboard
server and of any polling/thread lifecycle.  They provide one-shot operations
that can be composed by :mod:`monitor.sampling`:

* resolve and invoke ``cfx5mondata`` without a shell;
* discover and select performance variables;
* validate and atomically publish the native CFX CSV; and
* turn a validated snapshot into a bounded JSON payload or a final PNG.
"""

from __future__ import annotations

import csv
import math
import os
import re
import shutil
import subprocess
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Mapping, Sequence

import pandas as pd


COMMAND_TIMEOUT_SECONDS = 30.0
DEFAULT_MAX_DASHBOARD_POINTS = 1500
AUTO_VARIABLE_PREFIXES = ("USER POINT,", "EFFICIENCY,")
SOURCE_OPTIONS = {
    ".dir": "-dir",
    ".res": "-res",
    ".mon": "-mon",
}
_HEADER_UNIT_RE = re.compile(r"^(?P<label>.*?)\s*\[(?P<unit>[^\]]*)\]\s*$")
_MONDATA_COMMAND_LOCK = threading.Lock()
_MASS_FLOW_GROUP = "mass-flow"
_MASS_FLOW_GROUP_TITLE = "USER POINT,Mass_in / Mass_out"
_MASS_FLOW_ROLE_ALIASES = {
    "massin": "Mass_in",
    "massflowin": "Mass_in",
    "inletmassflow": "Mass_in",
    "massout": "Mass_out",
    "massflowout": "Mass_out",
    "outletmassflow": "Mass_out",
}
_PLOT_LINE_COLORS = ("#1f77b4", "#d62728", "#2ca02c", "#9467bd")


class MonitorError(RuntimeError):
    """Base class for expected CFX performance-monitor failures."""


class SourceNotReadyError(MonitorError):
    """The requested CFX source is not ready for monitor extraction."""


class ToolResolutionError(MonitorError):
    """The ``cfx5mondata`` executable could not be resolved."""


class VariableSelectionError(MonitorError):
    """Requested monitor variables were unavailable."""


class MonitorDataError(MonitorError):
    """Exported monitor data are missing, incomplete, or malformed."""


class PublishError(MonitorError):
    """A validated CSV or rendered PNG could not be atomically published."""


@dataclass(slots=True)
class MonitorSnapshot:
    """Validated numeric monitor data suitable for plots and JSON output."""

    frame: pd.DataFrame
    x_column: str
    value_columns: list[str]


CommandRunner = Callable[[Sequence[str], float], subprocess.CompletedProcess[str]]


def _read_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.is_file():
        return values
    for raw_line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def _configured_path(value: str | Path, base_dir: Path) -> Path:
    path = Path(str(value).strip()).expanduser()
    if not path.is_absolute():
        path = base_dir / path
    return path.resolve()


def resolve_cfx_mondata_path(
    explicit: str | Path | None = None,
    *,
    configured_solver: str | Path | None = None,
    environment: Mapping[str, str] | None = None,
    env_file: str | Path | None = None,
    script_dir: str | Path | None = None,
) -> Path:
    """Resolve ``cfx5mondata`` without reading process configuration.

    Precedence is: explicit path, explicitly injected
    ``ENGINE_AGENT_TURBINE_MONITOR_CFX_MONDATA_EXE``, a sibling of ``configured_solver`` (or an
    explicitly injected ``CFD_CFX_SOLVE_EXE``), then the system ``PATH``.
    ``environment`` and ``env_file`` are test/integration injection points;
    neither the operating-system environment nor a package ``.env`` is read
    implicitly.  Normal package callers should resolve :class:`CfdSettings`
    first and pass its paths explicitly.
    """

    base_dir = (
        Path(script_dir).resolve()
        if script_dir is not None
        else Path(__file__).resolve().parents[1]
    )
    injected = dict(environment or {})
    dotenv = (
        _read_env_file(Path(env_file).resolve())
        if env_file is not None
        else {}
    )
    attempted: list[Path] = []

    if explicit is not None:
        candidate = _configured_path(explicit, base_dir)
        if candidate.is_file():
            return candidate
        raise ToolResolutionError(
            f"configured cfx5mondata executable does not exist: {candidate}"
        )

    configured_mondata = injected.get("ENGINE_AGENT_TURBINE_MONITOR_CFX_MONDATA_EXE") or dotenv.get(
        "ENGINE_AGENT_TURBINE_MONITOR_CFX_MONDATA_EXE"
    )
    if configured_mondata:
        candidate = _configured_path(configured_mondata, base_dir)
        attempted.append(candidate)
        if candidate.is_file():
            return candidate

    solver_value = (
        configured_solver
        or injected.get("CFD_CFX_SOLVE_EXE")
        or dotenv.get("CFD_CFX_SOLVE_EXE")
    )
    if solver_value:
        solver = _configured_path(solver_value, base_dir)
        executable_name = (
            "cfx5mondata.exe" if solver.suffix.lower() == ".exe" else "cfx5mondata"
        )
        candidate = solver.with_name(executable_name)
        attempted.append(candidate)
        if candidate.is_file():
            return candidate.resolve()

    on_path = shutil.which("cfx5mondata")
    if on_path:
        candidate = Path(on_path).resolve()
        if candidate.is_file():
            return candidate

    attempted_text = ", ".join(str(path) for path in attempted)
    if not attempted_text:
        attempted_text = "no configured candidates"
    raise ToolResolutionError(
        "cfx5mondata was not found. Configure ENGINE_AGENT_TURBINE_MONITOR_CFX_MONDATA_EXE, provide a "
        "CFX solver path, or add cfx5mondata to PATH. "
        f"Attempted: {attempted_text}"
    )


def source_option(source: str | Path) -> str:
    """Return the cfx5mondata source switch for a supported path."""

    suffix = Path(source).suffix.lower()
    try:
        return SOURCE_OPTIONS[suffix]
    except KeyError as exc:
        supported = ", ".join(sorted(SOURCE_OPTIONS))
        raise MonitorError(
            f"unsupported CFX monitor source {source!s}; expected {supported}"
        ) from exc


def _command_environment() -> dict[str, str]:
    environment = os.environ.copy()
    environment["LANG"] = "C"
    environment["LC_ALL"] = "C"
    return environment


def run_command(
    command: Sequence[str], timeout_seconds: float
) -> subprocess.CompletedProcess[str]:
    """Run a CFX helper without a shell and with deterministic locale output."""

    try:
        with _MONDATA_COMMAND_LOCK:
            return subprocess.run(
                [str(part) for part in command],
                shell=False,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=_command_environment(),
                timeout=timeout_seconds,
                check=False,
            )
    except subprocess.TimeoutExpired as exc:
        raise MonitorError(
            f"cfx5mondata timed out after {timeout_seconds:g} seconds"
        ) from exc
    except OSError as exc:
        raise MonitorError(f"failed to start cfx5mondata: {exc}") from exc


def build_showvars_command(tool: str | Path, source: str | Path) -> list[str]:
    return [str(tool), source_option(source), str(source), "-showvars"]


def build_export_command(
    tool: str | Path,
    source: str | Path,
    variables: Sequence[str],
    output_file: str | Path,
    *,
    include_coeff_loops: bool = False,
) -> list[str]:
    """Build one combined-variable native CSV export command."""

    if not variables:
        raise VariableSelectionError("at least one monitor variable must be selected")
    command = [
        str(tool),
        source_option(source),
        str(source),
        "-varlist",
        ";".join(variables),
    ]
    if not include_coeff_loops:
        command.append("-nocoeffloops")
    command.extend(
        ["-units", "-unitsystem", "SI", "-out", str(output_file)]
    )
    return command


def _validate_source_path(source: Path) -> None:
    option = source_option(source)
    if option == "-dir":
        if not source.is_dir():
            raise SourceNotReadyError(
                f"CFX run directory is not available yet: {source}"
            )
        return
    if not source.is_file():
        raise SourceNotReadyError(f"CFX monitor source does not exist: {source}")


def _command_error(result: subprocess.CompletedProcess[str]) -> str:
    detail = (result.stderr or result.stdout or "").strip()
    if len(detail) > 1200:
        detail = detail[-1200:]
    suffix = f": {detail}" if detail else ""
    return f"cfx5mondata returned {result.returncode}{suffix}"


def parse_showvars_output(output: str) -> list[str]:
    """Parse and case-insensitively de-duplicate ``-showvars`` output."""

    available: list[str] = []
    seen: set[str] = set()
    for raw_line in output.replace("\ufeff", "").splitlines():
        line = raw_line.strip()
        if not line:
            continue
        normalized = line.casefold()
        if normalized in seen:
            continue
        seen.add(normalized)
        available.append(line)
    return available


def discover_available_variables(
    tool: str | Path,
    source: str | Path,
    *,
    runner: CommandRunner = run_command,
    timeout_seconds: float = COMMAND_TIMEOUT_SECONDS,
) -> list[str]:
    """Return variables from one ``-showvars`` invocation."""

    source_path = Path(source)
    _validate_source_path(source_path)
    result = runner(build_showvars_command(tool, source_path), timeout_seconds)
    if result.returncode != 0:
        raise SourceNotReadyError(_command_error(result))
    available = parse_showvars_output(result.stdout)
    if not available:
        raise SourceNotReadyError(
            f"no CFX monitor variables are available in {source_path}"
        )
    return available


def select_monitor_variables(
    available: Sequence[str],
    requested: Sequence[str] | None = None,
) -> list[str]:
    """Select exact requested variables or all performance categories."""

    canonical = {name.casefold(): name for name in available}
    if requested:
        selected: list[str] = []
        missing: list[str] = []
        seen: set[str] = set()
        for name in requested:
            match = canonical.get(name.strip().casefold())
            if match is None:
                missing.append(name)
                continue
            key = match.casefold()
            if key not in seen:
                selected.append(match)
                seen.add(key)
        if missing:
            candidates = [
                name
                for name in available
                if name.upper().startswith(AUTO_VARIABLE_PREFIXES)
            ]
            candidate_text = "\n  ".join(candidates) if candidates else "(none)"
            raise VariableSelectionError(
                "requested monitor variables were not found: "
                + ", ".join(repr(name) for name in missing)
                + "\nAvailable USER POINT/EFFICIENCY variables:\n  "
                + candidate_text
            )
        return selected

    selected = [
        name for name in available if name.upper().startswith(AUTO_VARIABLE_PREFIXES)
    ]
    if selected:
        return selected
    available_text = "\n  ".join(available[:80])
    if len(available) > 80:
        available_text += f"\n  ... ({len(available) - 80} more)"
    raise VariableSelectionError(
        "no USER POINT or EFFICIENCY monitor variables were found.\n"
        f"Available variables:\n  {available_text}"
    )


def _scan_csv_shape(path: Path) -> tuple[list[str], int]:
    try:
        with path.open("r", encoding="utf-8-sig", newline="") as handle:
            reader = csv.reader(handle)
            header: list[str] | None = None
            row_count = 0
            for line_number, row in enumerate(reader, start=1):
                if not row or all(not field.strip() for field in row):
                    continue
                if header is None:
                    header = row
                    if len(header) < 2:
                        raise MonitorDataError(
                            "monitor CSV must contain one coordinate and at least one "
                            "value column"
                        )
                    if any(not field.strip() for field in header):
                        raise MonitorDataError("monitor CSV contains an empty column name")
                    if len(set(header)) != len(header):
                        raise MonitorDataError("monitor CSV contains duplicate column names")
                    continue
                if len(row) != len(header):
                    raise MonitorDataError(
                        f"monitor CSV row {line_number} has {len(row)} fields; "
                        f"expected {len(header)}"
                    )
                row_count += 1
    except UnicodeError as exc:
        raise MonitorDataError(f"monitor CSV is not valid UTF-8/ASCII: {exc}") from exc
    except csv.Error as exc:
        raise MonitorDataError(f"monitor CSV parsing failed: {exc}") from exc
    except OSError as exc:
        raise MonitorDataError(f"monitor CSV could not be read: {exc}") from exc

    if header is None:
        raise MonitorDataError("monitor CSV is empty")
    if row_count == 0:
        raise MonitorDataError("monitor CSV has no data rows")
    return header, row_count


def _coerce_numeric_column(
    frame: pd.DataFrame, column: str, *, coordinate: bool
) -> pd.Series:
    original = frame[column]
    numeric = pd.to_numeric(original, errors="coerce")
    supplied = original.notna() & original.astype(str).str.strip().ne("")
    invalid = supplied & numeric.isna()
    if invalid.any():
        kind = "coordinate" if coordinate else "monitor value"
        raise MonitorDataError(f"{kind} column {column!r} contains non-numeric values")
    if coordinate and numeric.isna().any():
        raise MonitorDataError(f"coordinate column {column!r} contains missing values")
    finite = numeric.map(lambda value: pd.isna(value) or math.isfinite(float(value)))
    if not bool(finite.all()):
        kind = "coordinate" if coordinate else "monitor value"
        raise MonitorDataError(f"{kind} column {column!r} contains non-finite values")
    return numeric


def load_monitor_snapshot(path: str | Path) -> MonitorSnapshot:
    """Strictly validate a native CFX CSV and return numeric data."""

    csv_path = Path(path)
    header, expected_rows = _scan_csv_shape(csv_path)
    try:
        frame = pd.read_csv(csv_path, encoding="utf-8-sig")
    except Exception as exc:
        raise MonitorDataError(f"Pandas could not parse monitor CSV: {exc}") from exc

    frame = frame.dropna(how="all")
    if len(frame) != expected_rows:
        raise MonitorDataError(
            "monitor CSV row count changed while reading: "
            f"expected {expected_rows}, got {len(frame)}"
        )
    actual_header = [str(column) for column in frame.columns]
    if actual_header != header:
        raise MonitorDataError("monitor CSV header changed while reading")

    x_column = actual_header[0]
    value_columns = actual_header[1:]
    numeric_frame = frame.copy()
    numeric_frame[x_column] = _coerce_numeric_column(
        numeric_frame, x_column, coordinate=True
    )

    has_numeric_value = False
    for column in value_columns:
        values = _coerce_numeric_column(numeric_frame, column, coordinate=False)
        if values.notna().any():
            has_numeric_value = True
        numeric_frame[column] = values
    if not has_numeric_value:
        raise MonitorDataError("monitor CSV contains no numeric monitor values")

    return MonitorSnapshot(
        frame=numeric_frame,
        x_column=x_column,
        value_columns=value_columns,
    )


def _temporary_sibling(target: Path, extension: str) -> Path:
    token = uuid.uuid4().hex
    return target.with_name(
        f".{target.stem}.{os.getpid()}.{token}.tmp{extension}"
    )


def _safe_unlink(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _atomic_replace(temporary_path: Path, output_path: Path, kind: str) -> None:
    try:
        os.replace(temporary_path, output_path)
    except PermissionError as exc:
        locked_hint = (
            "close the file if it is open in Excel"
            if kind == "CSV"
            else "close the image if another program has locked it"
        )
        raise PublishError(f"cannot replace {output_path}; {locked_hint}") from exc
    except OSError as exc:
        raise PublishError(f"cannot publish {output_path}: {exc}") from exc


def export_monitor_snapshot(
    tool: str | Path,
    source: str | Path,
    variables: Sequence[str],
    output_csv: str | Path,
    *,
    include_coeff_loops: bool = False,
    runner: CommandRunner = run_command,
    timeout_seconds: float = COMMAND_TIMEOUT_SECONDS,
) -> MonitorSnapshot:
    """Export, validate, then atomically publish one complete native CSV."""

    source_path = Path(source)
    _validate_source_path(source_path)
    output_path = Path(output_csv)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = _temporary_sibling(output_path, ".csv")

    try:
        command = build_export_command(
            tool,
            source_path,
            variables,
            temporary_path,
            include_coeff_loops=include_coeff_loops,
        )
        result = runner(command, timeout_seconds)
        if result.returncode != 0:
            raise MonitorDataError(_command_error(result))
        if not temporary_path.is_file():
            raise MonitorDataError(f"cfx5mondata did not create {temporary_path}")

        snapshot = load_monitor_snapshot(temporary_path)
        _atomic_replace(temporary_path, output_path, "CSV")
        return snapshot
    finally:
        _safe_unlink(temporary_path)


def split_header_unit(header: str) -> tuple[str, str]:
    """Split a native CFX ``label [unit]`` header."""

    match = _HEADER_UNIT_RE.match(header.strip())
    if not match:
        return header.strip(), ""
    return match.group("label").strip(), match.group("unit").strip()


def _mass_flow_role(header: str) -> str | None:
    """Return the inlet/outlet role for a CFX USER POINT mass-flow variable."""

    name, _ = split_header_unit(header)
    category, separator, variable = name.partition(",")
    if not separator or category.strip().casefold() != "user point":
        return None
    token = re.sub(r"[^a-z0-9]+", "", variable.casefold())
    return _MASS_FLOW_ROLE_ALIASES.get(token)


def _performance_plot_groups(columns: Sequence[str]) -> list[tuple[str, list[str]]]:
    """Group inlet/outlet mass flow while leaving all other series independent."""

    groups: list[tuple[str, list[str]]] = []
    mass_flow_columns: list[str] | None = None
    for column in columns:
        if _mass_flow_role(column) is not None:
            if mass_flow_columns is None:
                mass_flow_columns = []
                groups.append((_MASS_FLOW_GROUP_TITLE, mass_flow_columns))
            mass_flow_columns.append(column)
            continue
        name, _ = split_header_unit(column)
        groups.append((name, [column]))
    return groups


def _json_number(value: object) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _sample_indices(row_count: int, max_points: int) -> list[int]:
    if max_points < 2:
        raise ValueError("max_points must be at least 2")
    if row_count <= max_points:
        return list(range(row_count))
    # This produces exactly max_points monotonic indices and fixes both ends.
    last = row_count - 1
    divisor = max_points - 1
    return [round(index * last / divisor) for index in range(max_points)]


def snapshot_to_payload(
    snapshot: MonitorSnapshot,
    *,
    max_points: int = DEFAULT_MAX_DASHBOARD_POINTS,
) -> dict[str, object]:
    """Convert a snapshot into bounded, strict-JSON-safe dashboard data."""

    row_count = len(snapshot.frame)
    indices = _sample_indices(row_count, max_points)
    sampled = snapshot.frame.iloc[indices]
    x_name, x_unit = split_header_unit(snapshot.x_column)
    x_values = [_json_number(value) for value in sampled[snapshot.x_column]]

    series: list[dict[str, object]] = []
    for column in snapshot.value_columns:
        name, unit = split_header_unit(column)
        values = [_json_number(value) for value in sampled[column]]
        latest = _json_number(snapshot.frame[column].iloc[-1])
        item: dict[str, object] = {
            "name": name,
            "header": column,
            "unit": unit,
            "values": values,
            "latest": latest,
        }
        mass_flow_role = _mass_flow_role(column)
        if mass_flow_role is not None:
            item.update(
                {
                    "plot_group": _MASS_FLOW_GROUP,
                    "group_title": _MASS_FLOW_GROUP_TITLE,
                    "legend_label": mass_flow_role,
                }
            )
        series.append(item)

    return {
        "x": {"name": x_name, "unit": x_unit, "values": x_values},
        "series": series,
        "row_count": row_count,
        "sampled_count": len(indices),
    }


def plot_performance_png(
    snapshot: MonitorSnapshot,
    output_png: str | Path,
    *,
    title: str = "CFX Performance Monitor History",
    dpi: int = 150,
) -> None:
    """Render independent variable subplots with Agg and publish atomically."""

    # Use the object-oriented Agg canvas directly.  This never opens a window
    # and does not depend on (or mutate) pyplot's process-global backend.
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    plot_groups = _performance_plot_groups(snapshot.value_columns)
    plot_count = len(plot_groups)
    if plot_count == 0:
        raise MonitorDataError("cannot plot a snapshot without monitor variables")
    plot_columns = 1 if plot_count <= 3 else 2
    plot_rows = math.ceil(plot_count / plot_columns)
    width = 8.4 if plot_columns == 1 else 12.0
    height = max(3.0 * plot_rows, 4.2)
    figure = Figure(figsize=(width, height))
    FigureCanvasAgg(figure)
    axes = figure.subplots(plot_rows, plot_columns, squeeze=False).ravel()

    x_values = snapshot.frame[snapshot.x_column]
    x_name, x_unit = split_header_unit(snapshot.x_column)
    x_label = f"{x_name} [{x_unit}]" if x_unit else x_name
    for index, (group_title, columns) in enumerate(plot_groups):
        axis = axes[index]
        units: list[str] = []
        for line_index, column in enumerate(columns):
            y_values = snapshot.frame[column]
            valid = x_values.notna() & y_values.notna()
            name, unit = split_header_unit(column)
            units.append(unit)
            axis.plot(
                x_values[valid],
                y_values[valid],
                color=_PLOT_LINE_COLORS[line_index % len(_PLOT_LINE_COLORS)],
                linewidth=1.6,
                label=_mass_flow_role(column) or name,
            )
        axis.set_title(
            group_title if len(columns) > 1 else split_header_unit(columns[0])[0],
            fontsize=10,
        )
        axis.set_xlabel(x_label)
        shared_units = {unit for unit in units if unit}
        axis.set_ylabel(next(iter(shared_units)) if len(shared_units) == 1 else "Value")
        if len(columns) > 1:
            axis.legend(loc="best", frameon=False, fontsize=8)
        axis.grid(True, linestyle=":", linewidth=0.6, alpha=0.7)
        axis.relim()
        axis.autoscale_view()
    for axis in axes[plot_count:]:
        axis.set_visible(False)

    figure.suptitle(title, fontsize=13)
    figure.tight_layout(rect=(0, 0, 1, 0.965))

    output_path = Path(output_png)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = _temporary_sibling(output_path, ".png")
    try:
        figure.savefig(temporary_path, dpi=dpi, format="png")
        _atomic_replace(temporary_path, output_path, "PNG")
    except PublishError:
        raise
    except Exception as exc:
        raise PublishError(f"could not render {output_path}: {exc}") from exc
    finally:
        figure.clear()
        _safe_unlink(temporary_path)


__all__ = [
    "AUTO_VARIABLE_PREFIXES",
    "COMMAND_TIMEOUT_SECONDS",
    "DEFAULT_MAX_DASHBOARD_POINTS",
    "CommandRunner",
    "MonitorDataError",
    "MonitorError",
    "MonitorSnapshot",
    "PublishError",
    "SourceNotReadyError",
    "ToolResolutionError",
    "VariableSelectionError",
    "build_export_command",
    "build_showvars_command",
    "discover_available_variables",
    "export_monitor_snapshot",
    "load_monitor_snapshot",
    "parse_showvars_output",
    "plot_performance_png",
    "resolve_cfx_mondata_path",
    "run_command",
    "select_monitor_variables",
    "snapshot_to_payload",
    "source_option",
    "split_header_unit",
]
