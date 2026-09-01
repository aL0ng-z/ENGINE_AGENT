"""CFX .out parsing, convergence export, and log tail helpers."""

from __future__ import annotations

import csv
import re
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Callable


_ITERATION_RE = re.compile(
    r"OUTER LOOP ITERATION\s*=\s*(?P<iteration>\d+)"
    r"(?:.*?CPU SECONDS\s*=\s*(?P<cpu>[+-]?\d+(?:\.\d*)?(?:[Ee][+-]?\d+)?))?",
    re.IGNORECASE,
)
_RESIDUAL_ROW_RE = re.compile(
    r"^\|\s*(?P<equation>[^|]+?)\s*"
    r"\|\s*(?P<rate>[+-]?\d+(?:\.\d*)?(?:[Ee][+-]?\d+)?)\s*"
    r"\|\s*(?P<rms>[+-]?\d+(?:\.\d*)?(?:[Ee][+-]?\d+)?)\s*"
    r"\|\s*(?P<max>[+-]?\d+(?:\.\d*)?(?:[Ee][+-]?\d+)?)\s*"
    r"\|[^|]*\bok\b[^|]*\|$",
    re.IGNORECASE,
)
_RESIDUAL_HEADER_RE = re.compile(
    r"^\|\s*Equation\s*\|\s*Rate\s*\|\s*RMS Res\s*\|\s*Max Res\s*\|\s*Linear Solution\s*\|$",
    re.IGNORECASE,
)
_SECTION_SEPARATOR_RE = re.compile(r"^\s*=+\s*$")
_PLOT_LOCK = threading.Lock()


@dataclass(slots=True)
class ConvergenceRecord:
    iteration: int
    cpu_seconds: float | None
    equation: str
    rate: float
    rms_res: float
    max_res: float

    def as_dict(self) -> dict[str, int | float | str | None]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class OutputFileCursor:
    path: Path
    start_position: int
    marker_position: int
    marker: bytes
    started_ns: int


class CfxOutParser:
    """Incrementally parse CFX residual rows from solver .out text."""

    def __init__(self) -> None:
        self.iteration: int | None = None
        self.cpu_seconds: float | None = None
        self.in_residual_table = False

    def feed_line(self, line: str) -> list[ConvergenceRecord]:
        text = line.strip()
        iteration = _ITERATION_RE.search(line)
        if iteration:
            self.iteration = int(iteration.group("iteration"))
            cpu = iteration.group("cpu")
            self.cpu_seconds = float(cpu) if cpu is not None else None
            self.in_residual_table = False
            return []

        if self.iteration is None:
            return []

        if _RESIDUAL_HEADER_RE.match(text):
            self.in_residual_table = True
            return []
        if text.startswith("End of solution stage.") or "Host Memory Information" in text:
            self.in_residual_table = False
            return []
        if not self.in_residual_table:
            return []

        residual = _RESIDUAL_ROW_RE.match(text)
        if not residual:
            return []

        equation = residual.group("equation").strip()
        if equation.lower() == "equation":
            return []

        return [
            ConvergenceRecord(
                iteration=self.iteration,
                cpu_seconds=self.cpu_seconds,
                equation=equation,
                rate=float(residual.group("rate")),
                rms_res=float(residual.group("rms")),
                max_res=float(residual.group("max")),
            )
        ]


def capture_output_cursor(out_file: str | Path, marker_bytes: int = 4096) -> OutputFileCursor:
    path = Path(out_file)
    started_ns = time.time_ns()
    if not path.exists():
        return OutputFileCursor(path=path, start_position=0, marker_position=0, marker=b"", started_ns=started_ns)

    try:
        stat = path.stat()
        marker_position = max(0, stat.st_size - marker_bytes)
        with path.open("rb") as handle:
            handle.seek(marker_position)
            marker = handle.read()
        return OutputFileCursor(
            path=path,
            start_position=stat.st_size,
            marker_position=marker_position,
            marker=marker,
            started_ns=started_ns,
        )
    except OSError:
        return OutputFileCursor(path=path, start_position=0, marker_position=0, marker=b"", started_ns=started_ns)


def resolve_output_start(out_file: str | Path, cursor: OutputFileCursor | None = None) -> int:
    path = Path(out_file)
    if cursor is None or cursor.start_position <= 0:
        return 0
    if not path.exists():
        return 0

    try:
        stat = path.stat()
        if stat.st_size < cursor.start_position:
            return 0
        if not cursor.marker:
            return cursor.start_position
        with path.open("rb") as handle:
            handle.seek(cursor.marker_position)
            current_marker = handle.read(len(cursor.marker))
        return cursor.start_position if current_marker == cursor.marker else 0
    except OSError:
        return 0


def _iter_text_lines(out_file: str | Path, start_position: int = 0):
    with Path(out_file).open("rb") as handle:
        if start_position > 0:
            handle.seek(start_position)
        for raw_line in handle:
            yield _decode_cfx_line(raw_line)


def _decode_cfx_line(raw_line: bytes) -> str:
    return raw_line.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")


def parse_cfx_out(out_file: str | Path, start_position: int = 0) -> list[ConvergenceRecord]:
    parser = CfxOutParser()
    records: list[ConvergenceRecord] = []
    for line in _iter_text_lines(out_file, start_position=start_position):
        records.extend(parser.feed_line(line))
    return records


def parse_completed_cfx_out(out_file: str | Path, start_position: int = 0) -> list[ConvergenceRecord]:
    parser = CfxOutParser()
    records: list[ConvergenceRecord] = []
    pending: list[ConvergenceRecord] = []

    def flush_pending() -> None:
        nonlocal pending
        if pending:
            records.extend(pending)
            pending = []

    for line in _iter_text_lines(out_file, start_position=start_position):
        text = line.strip()
        if _ITERATION_RE.search(line):
            flush_pending()

        parsed = parser.feed_line(line)
        if parsed:
            pending.extend(parsed)
            continue

        if pending and _SECTION_SEPARATOR_RE.match(text):
            flush_pending()

    return records


def write_convergence_csv(records: list[ConvergenceRecord], csv_path: str | Path) -> Path:
    path = Path(csv_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = ["iteration", "cpu_seconds", "equation", "rate", "rms_res", "max_res"]
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for record in records:
            writer.writerow(record.as_dict())
    return path


def plot_convergence_png(
    records: list[ConvergenceRecord],
    png_path: str | Path,
    *,
    dpi: int = 180,
) -> Path | None:
    try:
        from matplotlib.backends.backend_agg import FigureCanvasAgg
        from matplotlib.figure import Figure
    except ImportError:
        return None

    path = Path(png_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    # Matplotlib owns process-global font/mathtext caches.  Solver and
    # post-processing remain concurrent; only the short render/publish section
    # is serialized so parallel first-use cannot corrupt those caches.
    with _PLOT_LOCK:
        figure = Figure(figsize=(8.2, 6.4), dpi=int(dpi))
        FigureCanvasAgg(figure)
        axes = figure.subplots(2, 1, sharex=True)
        equations = _ordered_equations(records)
        colors = [
            "#1f77b4",
            "#d62728",
            "#2ca02c",
            "#9467bd",
            "#ff7f0e",
            "#17becf",
            "#8c564b",
            "#e377c2",
        ]

        if records:
            for index, equation in enumerate(equations):
                series = [
                    record for record in records if record.equation == equation
                ]
                x_values = [record.iteration for record in series]
                rms_values = [
                    _positive_log_value(record.rms_res) for record in series
                ]
                max_values = [
                    _positive_log_value(record.max_res) for record in series
                ]
                color = colors[index % len(colors)]
                axes[0].plot(
                    x_values,
                    rms_values,
                    linewidth=1.7,
                    color=color,
                    label=equation,
                )
                axes[1].plot(
                    x_values,
                    max_values,
                    linewidth=1.7,
                    color=color,
                    label=equation,
                )
        else:
            for axis in axes:
                axis.text(
                    0.5,
                    0.5,
                    "No convergence data",
                    ha="center",
                    va="center",
                    transform=axis.transAxes,
                )

        axes[0].set_title("CFX Solver Convergence")
        axes[0].set_ylabel("RMS residual")
        axes[1].set_ylabel("Max residual")
        axes[1].set_xlabel("Outer loop iteration")
        for axis in axes:
            axis.set_yscale("log")
            axis.grid(
                True,
                which="both",
                linestyle=":",
                linewidth=0.6,
                alpha=0.65,
            )
        if records:
            axes[0].legend(
                loc="upper right",
                fontsize=8,
                ncol=2,
                frameon=False,
            )
        figure.tight_layout()
        figure.savefig(path)
    return path


def save_convergence_outputs(
    out_file: str | Path,
    csv_path: str | Path,
    png_path: str | Path,
    start_position: int = 0,
) -> tuple[Path, Path | None]:
    records = parse_cfx_out(out_file, start_position=start_position)
    csv_file = write_convergence_csv(records, csv_path)
    png_file = plot_convergence_png(records, png_path)
    return csv_file, png_file


def dashboard_snapshot(
    out_file: str | Path,
    log_tail_chars: int = 120000,
    cursor: OutputFileCursor | None = None,
) -> dict[str, object]:
    path = Path(out_file)
    snapshot: dict[str, object] = {
        "path": str(path.resolve()),
        "exists": path.exists(),
        "size": 0,
        "mtime": None,
        "start_position": 0,
        "records": [],
        "log_tail": "",
        "error": None,
    }
    if not path.exists():
        return snapshot

    try:
        stat = path.stat()
        start_position = resolve_output_start(path, cursor)
        snapshot["size"] = stat.st_size
        snapshot["mtime"] = stat.st_mtime
        snapshot["start_position"] = start_position
        snapshot["log_tail"] = _read_text_tail(path, log_tail_chars, start_position=start_position)
        snapshot["records"] = [
            record.as_dict() for record in parse_completed_cfx_out(path, start_position=start_position)
        ]
    except OSError as exc:
        snapshot["error"] = str(exc)
    return snapshot


def _read_text_tail(path: Path, max_chars: int, start_position: int = 0) -> str:
    max_bytes = max(4096, max_chars * 4)
    size = path.stat().st_size
    if start_position >= size:
        return ""
    read_start = max(start_position, size - max_bytes)
    with path.open("rb") as handle:
        handle.seek(read_start)
        data = handle.read()
    text = data.decode("utf-8", errors="replace")
    return text[-max_chars:]


def tail_cfx_out(
    out_file: str | Path,
    on_line: Callable[[str], None],
    stop_event: threading.Event,
    poll_seconds: float = 0.5,
    replay_existing: bool = False,
    start_position: int | None = None,
    reset_if_modified_after_ns: int | None = None,
    start_marker: bytes | None = None,
    marker_position: int = 0,
) -> None:
    path = Path(out_file)
    seek_to_end = start_position is None and path.exists() and not replay_existing
    initial_position = start_position
    waiting_for_current_run = reset_if_modified_after_ns is not None
    position = 0

    while not stop_event.is_set():
        if not path.exists():
            time.sleep(poll_seconds)
            continue

        with path.open("rb") as handle:
            if initial_position is not None:
                try:
                    stat = path.stat()
                except OSError:
                    time.sleep(poll_seconds)
                    continue
                size = stat.st_size
                if start_marker is not None:
                    position = _resolve_tail_start_position(path, initial_position, start_marker, marker_position)
                    waiting_for_current_run = False
                elif waiting_for_current_run and stat.st_mtime_ns >= reset_if_modified_after_ns:
                    position = 0
                    waiting_for_current_run = False
                else:
                    position = initial_position if size >= initial_position else 0
                    if position == 0:
                        waiting_for_current_run = False
                handle.seek(position)
                initial_position = None
            elif seek_to_end:
                handle.seek(0, 2)
                position = handle.tell()
                seek_to_end = False

            while not stop_event.is_set():
                try:
                    stat = path.stat()
                except OSError:
                    break
                size = stat.st_size
                if waiting_for_current_run and stat.st_mtime_ns >= reset_if_modified_after_ns:
                    position = 0
                    waiting_for_current_run = False
                    break
                if size < position:
                    position = 0
                    waiting_for_current_run = False
                    break

                raw_line = handle.readline()
                if raw_line:
                    position = handle.tell()
                    on_line(_decode_cfx_line(raw_line))
                else:
                    time.sleep(poll_seconds)


def _resolve_tail_start_position(
    path: Path,
    start_position: int,
    start_marker: bytes,
    marker_position: int,
) -> int:
    if start_position <= 0:
        return 0
    try:
        stat = path.stat()
        if stat.st_size < start_position:
            return 0
        if not start_marker:
            return start_position
        with path.open("rb") as handle:
            handle.seek(marker_position)
            current_marker = handle.read(len(start_marker))
        return start_position if current_marker == start_marker else 0
    except OSError:
        return 0


def _ordered_equations(records: list[ConvergenceRecord]) -> list[str]:
    equations: list[str] = []
    for record in records:
        if record.equation not in equations:
            equations.append(record.equation)
    return equations


def _positive_log_value(value: float) -> float:
    return max(value, 1.0e-300)
