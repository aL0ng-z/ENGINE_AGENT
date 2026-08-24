"""CFX ``.out`` convergence parsing, assessment, and diagnostic artifacts.

The module deliberately has no Web or solver-process dependencies.  A single
incremental reader is shared by the Dashboard, compatibility JSON endpoints,
engineering convergence checks, and artifact generation.
"""

from __future__ import annotations

from collections import defaultdict
import csv
from dataclasses import asdict, dataclass
import hashlib
import json
import math
from pathlib import Path
import re
import threading
import time
from typing import Any, Iterable, Iterator, Mapping, Sequence

_NUMBER_PATTERN = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[EeDd][+-]?\d+)?"
_ITERATION_RE = re.compile(
    r"OUTER\s+LOOP\s+ITERATION\s*=\s*(?P<iteration>\d+)",
    re.IGNORECASE,
)
_CPU_RE = re.compile(
    rf"CPU\s+SECONDS\s*=\s*(?P<cpu>{_NUMBER_PATTERN})",
    re.IGNORECASE,
)
_TABLE_SEPARATOR_RE = re.compile(r"^\s*(?:[+=_-]\s*){5,}$")
_TERMINAL_MARKERS = (
    "cfd solver finished",
    "end of solution stage",
    "solver run finished",
    "solver run completed",
    "execution terminated",
)
_NONTERMINAL_BOUNDARY_MARKERS = ("host memory information",)
_HEADERLESS_EQUATION_RE = re.compile(
    r"(?:mom(?:entum)?|mass|continuity|energy|enthalpy|turb|wall[\s_-]*scale)",
    re.IGNORECASE,
)
_HEADER_ALIASES = {
    "equation": "equation",
    "equations": "equation",
    "rate": "rate",
    "rmsres": "rms_res",
    "rmsresidual": "rms_res",
    "rmsresiduals": "rms_res",
    "maxres": "max_res",
    "maximumres": "max_res",
    "maxresidual": "max_res",
    "maximumresidual": "max_res",
}


def _normalise_header(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", value.strip().lower())


def normalise_equation_name(value: str) -> str:
    """Return the canonical identity used for equation-level comparisons."""

    return re.sub(r"[\s_-]+", "", value.strip().lower())


def _parse_number(value: str) -> float:
    return float(value.strip().replace("D", "E").replace("d", "e"))


@dataclass(frozen=True, slots=True)
class ConvergenceRecord:
    """One equation row from one completed CFX outer-loop iteration."""

    iteration: int
    cpu_seconds: float | None
    equation: str
    rate: float | None
    rms_res: float
    max_res: float

    def as_dict(self) -> dict[str, int | float | str | None]:
        return asdict(self)


@dataclass(frozen=True, slots=True)
class OutputFileCursor:
    """Identity of the output file immediately before a solver run starts."""

    path: Path
    start_position: int
    marker_position: int
    marker: bytes
    started_ns: int
    mtime_ns: int | None = None
    prefix_signature: str = ""
    file_identity: tuple[int, int] | None = None


def _file_identity(stat: Any) -> tuple[int, int] | None:
    try:
        return int(stat.st_dev), int(stat.st_ino)
    except (AttributeError, TypeError, ValueError):
        return None


def _sample_prefix_signature(path: Path, size: int, block_size: int = 2048) -> str:
    """Hash stable samples from the pre-run prefix without reading a huge file."""

    if size <= 0:
        return ""
    digest = hashlib.sha256()
    positions = sorted({0, max(0, size // 2 - block_size // 2), max(0, size - block_size)})
    with path.open("rb") as handle:
        for position in positions:
            handle.seek(position)
            data = handle.read(min(block_size, size - position))
            digest.update(position.to_bytes(8, "little", signed=False))
            digest.update(data)
    return digest.hexdigest()


def capture_output_cursor(
    out_file: str | Path,
    *,
    marker_bytes: int = 4096,
) -> OutputFileCursor:
    """Capture enough pre-run state to isolate residuals from an old ``.out``."""

    path = Path(out_file)
    started_ns = time.time_ns()
    try:
        stat = path.stat()
        size = int(stat.st_size)
        marker_position = max(0, size - max(1, int(marker_bytes)))
        with path.open("rb") as handle:
            handle.seek(marker_position)
            marker = handle.read()
        return OutputFileCursor(
            path=path,
            start_position=size,
            marker_position=marker_position,
            marker=marker,
            started_ns=started_ns,
            mtime_ns=int(stat.st_mtime_ns),
            prefix_signature=_sample_prefix_signature(path, size),
            file_identity=_file_identity(stat),
        )
    except OSError:
        return OutputFileCursor(
            path=path,
            start_position=0,
            marker_position=0,
            marker=b"",
            started_ns=started_ns,
        )


def resolve_output_start(
    out_file: str | Path,
    cursor: OutputFileCursor | None,
) -> int:
    """Resolve whether the current file is an append or a replacement."""

    path = Path(out_file)
    if cursor is None or cursor.start_position <= 0:
        return 0
    try:
        stat = path.stat()
        if stat.st_size < cursor.start_position:
            return 0
        current_identity = _file_identity(stat)
        if (
            cursor.file_identity is not None
            and current_identity is not None
            and current_identity != cursor.file_identity
        ):
            return 0
        with path.open("rb") as handle:
            handle.seek(cursor.marker_position)
            current_marker = handle.read(len(cursor.marker))
        if current_marker != cursor.marker:
            return 0
        if cursor.prefix_signature:
            signature = _sample_prefix_signature(path, cursor.start_position)
            if signature != cursor.prefix_signature:
                return 0
        return cursor.start_position
    except OSError:
        return 0


class CfxOutParser:
    """State-machine parser that publishes complete residual tables only."""

    def __init__(self) -> None:
        self.iteration: int | None = None
        self.cpu_seconds: float | None = None
        self.in_residual_table = False
        self.header_columns: dict[str, int] = {}
        self.table_records: list[ConvergenceRecord] = []
        self.iteration_records: list[ConvergenceRecord] = []
        self.completed_records: list[ConvergenceRecord] = []
        self.parse_errors: list[str] = []
        self._published_iteration = 0
        self.terminal = False

    @property
    def current_iteration(self) -> int:
        return int(self.iteration or 0)

    @property
    def published_iteration(self) -> int:
        return self._published_iteration

    def reset(self) -> None:
        self.__init__()

    def _complete_table(self) -> None:
        if not self.table_records:
            return
        self.iteration_records.extend(self.table_records)
        self.table_records.clear()

    def _publish_iteration(self) -> list[ConvergenceRecord]:
        if not self.iteration_records:
            return []

        # CFX can print the same equation in more than one complete residual
        # table during one outer iteration.  Publish one atomic batch and let
        # the last complete table win for a canonical equation identity.
        latest: dict[str, ConvergenceRecord] = {}
        for record in self.iteration_records:
            identity = normalise_equation_name(record.equation)
            if identity in latest:
                del latest[identity]
            latest[identity] = record
        published = list(latest.values())
        self.completed_records.extend(published)
        self._published_iteration = max(
            self._published_iteration,
            max(record.iteration for record in published),
        )
        self.iteration_records.clear()
        return published

    def _finish_iteration(
        self,
        *,
        complete_open_table: bool,
    ) -> list[ConvergenceRecord]:
        if complete_open_table:
            self._complete_table()
        else:
            # EOF alone is not a complete-table boundary.  A force-killed or
            # truncated tail must never become a synthetic convergence point.
            self.table_records.clear()
        published = self._publish_iteration()
        self.in_residual_table = False
        self.header_columns = {}
        return published

    def _start_iteration(
        self, iteration: int, cpu_seconds: float | None
    ) -> list[ConvergenceRecord]:
        published = self._finish_iteration(complete_open_table=True)
        self.iteration = iteration
        self.cpu_seconds = cpu_seconds
        return published

    def finalize(self) -> list[ConvergenceRecord]:
        """Publish only tables that had a complete boundary before EOF."""

        published = self._finish_iteration(complete_open_table=False)
        self.iteration = None
        self.cpu_seconds = None
        self.terminal = True
        return published

    @staticmethod
    def _pipe_cells(line: str) -> list[str] | None:
        stripped = line.strip()
        if "|" not in stripped:
            return None
        cells = [cell.strip() for cell in stripped.split("|")]
        if cells and not cells[0]:
            cells.pop(0)
        if cells and not cells[-1]:
            cells.pop()
        return cells

    def _detect_header(self, cells: Sequence[str]) -> dict[str, int] | None:
        columns: dict[str, int] = {}
        for index, cell in enumerate(cells):
            alias = _HEADER_ALIASES.get(_normalise_header(cell))
            if alias is not None:
                columns[alias] = index
        if {"equation", "rms_res"}.issubset(columns):
            return columns
        return None

    def _record_from_cells(self, cells: Sequence[str]) -> ConvergenceRecord | None:
        if self.iteration is None:
            return None
        required_indexes = [
            self.header_columns["equation"],
            self.header_columns["rms_res"],
        ]
        rate_index = self.header_columns.get("rate")
        max_index = self.header_columns.get("max_res")
        optional_indexes = [index for index in (rate_index, max_index) if index is not None]
        if max(required_indexes + optional_indexes) >= len(cells):
            return None
        equation = cells[self.header_columns["equation"]].strip()
        if not equation or _normalise_header(equation) in {"equation", "equations"}:
            return None
        try:
            rate = _parse_number(cells[rate_index]) if rate_index is not None else None
            rms_res = _parse_number(cells[self.header_columns["rms_res"]])
            max_res = _parse_number(cells[max_index]) if max_index is not None else math.nan
        except ValueError:
            # A pipe row in a residual table with a non-numeric residual is a
            # real parse anomaly, not a synthetic convergence record.
            if any(char.isdigit() for char in "".join(cells)):
                self.parse_errors.append(
                    f"iteration {self.iteration}: malformed residual row for {equation!r}"
                )
            return None
        if max_index is None:
            self.parse_errors.append(
                f"iteration {self.iteration}: maximum residual is unavailable " f"for {equation!r}"
            )
        return ConvergenceRecord(
            iteration=self.iteration,
            cpu_seconds=self.cpu_seconds,
            equation=equation,
            rate=rate,
            rms_res=rms_res,
            max_res=max_res,
        )

    def _infer_headerless_columns(
        self,
        cells: Sequence[str],
    ) -> dict[str, int] | None:
        """Recognise the historic ``Equation | Rate | RMS [| Max]`` row."""

        if self.iteration is None or len(cells) < 3:
            return None
        equation = cells[0].strip()
        if (
            not equation
            or _HEADER_ALIASES.get(_normalise_header(equation))
            or _HEADERLESS_EQUATION_RE.search(equation) is None
        ):
            return None
        try:
            _parse_number(equation)
            return None
        except ValueError:
            pass
        try:
            _parse_number(cells[1])
            _parse_number(cells[2])
        except ValueError:
            return None
        columns = {"equation": 0, "rate": 1, "rms_res": 2}
        if len(cells) > 3:
            try:
                _parse_number(cells[3])
            except ValueError:
                pass
            else:
                columns["max_res"] = 3
        return columns

    def feed_line(self, line: str) -> list[ConvergenceRecord]:
        """Feed one complete text line and return newly published records."""

        published: list[ConvergenceRecord] = []
        if self.terminal:
            return published
        text = line.strip()
        lowered = text.lower()
        if any(marker in lowered for marker in _TERMINAL_MARKERS):
            published.extend(self._finish_iteration(complete_open_table=True))
            self.iteration = None
            self.cpu_seconds = None
            self.terminal = True
            return published
        if any(marker in lowered for marker in _NONTERMINAL_BOUNDARY_MARKERS):
            published.extend(self._finish_iteration(complete_open_table=True))
            return published

        iteration_match = _ITERATION_RE.search(line)
        cpu_match = _CPU_RE.search(line)
        if iteration_match:
            cpu = _parse_number(cpu_match.group("cpu")) if cpu_match else None
            published.extend(self._start_iteration(int(iteration_match.group("iteration")), cpu))
            return published
        if (
            cpu_match
            and self.iteration is not None
            and not self.table_records
            and not self.iteration_records
        ):
            self.cpu_seconds = _parse_number(cpu_match.group("cpu"))

        cells = self._pipe_cells(line)
        if cells is not None:
            header = self._detect_header(cells)
            if header is not None:
                # A new header without a preceding table boundary makes the
                # previous rows ambiguous.  Keep only boundary-confirmed data.
                self.table_records.clear()
                self.header_columns = header
                self.in_residual_table = True
                return published
            if not self.in_residual_table:
                inferred = self._infer_headerless_columns(cells)
                if inferred is not None:
                    self.header_columns = inferred
                    self.in_residual_table = True

        if self.in_residual_table and cells is not None:
            record = self._record_from_cells(cells)
            if record is not None:
                self.table_records.append(record)
                return published

        if self.in_residual_table and self.table_records and _TABLE_SEPARATOR_RE.match(text):
            self._complete_table()
            self.in_residual_table = False
            self.header_columns = {}
        return published


class IncrementalCfxOutReader:
    """Incrementally read a current solver run, including partial UTF-8 lines."""

    def __init__(
        self,
        out_file: str | Path,
        *,
        cursor: OutputFileCursor | None = None,
        log_tail_chars: int = 120000,
    ) -> None:
        self.path = Path(out_file)
        self.cursor = cursor
        self.log_tail_chars = max(0, int(log_tail_chars))
        self.parser = CfxOutParser()
        self.position: int | None = None
        self._partial = b""
        self._log_tail = ""
        self._lock = threading.RLock()
        self._initial_prefix_marker: tuple[int, bytes] | None = None
        self._current_prefix_marker: bytes | None = None
        self._stream_marker: tuple[int, bytes] | None = None
        self._file_identity: tuple[int, int] | None = None
        self.bytes_read = 0
        self.read_calls = 0
        self.last_error: str | None = None
        self.last_mtime: float | None = None

    def _reset_stream(self) -> None:
        self.position = 0
        self._partial = b""
        self._log_tail = ""
        self.parser.reset()
        self._initial_prefix_marker = None
        self._current_prefix_marker = None
        self._stream_marker = None
        self._file_identity = None

    def _initialise_position(self) -> None:
        self.position = resolve_output_start(self.path, self.cursor)
        if self.position > 0 and self.cursor is not None and self.cursor.marker:
            self._initial_prefix_marker = (
                self.cursor.marker_position,
                self.cursor.marker,
            )

    def _prefix_still_matches(self) -> bool:
        try:
            with self.path.open("rb") as handle:
                if self._initial_prefix_marker is not None:
                    marker_position, marker = self._initial_prefix_marker
                    handle.seek(marker_position)
                    if handle.read(len(marker)) != marker:
                        return False
                if self._current_prefix_marker is not None:
                    handle.seek(0)
                    if handle.read(len(self._current_prefix_marker)) != self._current_prefix_marker:
                        return False
                if self._stream_marker is not None:
                    marker_position, marker = self._stream_marker
                    handle.seek(marker_position)
                    if handle.read(len(marker)) != marker:
                        return False
                return True
        except OSError:
            return False

    def _capture_current_prefix(self) -> None:
        if self._initial_prefix_marker is not None or self._current_prefix_marker is not None:
            return
        if not self.position:
            return
        try:
            with self.path.open("rb") as handle:
                self._current_prefix_marker = handle.read(min(4096, int(self.position)))
        except OSError:
            return

    def _capture_stream_marker(self) -> None:
        if not self.position:
            self._stream_marker = None
            return
        marker_size = min(4096, int(self.position))
        marker_position = int(self.position) - marker_size
        try:
            with self.path.open("rb") as handle:
                handle.seek(marker_position)
                self._stream_marker = (marker_position, handle.read(marker_size))
        except OSError:
            return

    def _append_log(self, text: str) -> None:
        if self.log_tail_chars <= 0:
            self._log_tail = ""
            return
        self._log_tail = (self._log_tail + text)[-self.log_tail_chars :]

    def refresh(self) -> list[ConvergenceRecord]:
        """Read only bytes added since the previous call."""

        with self._lock:
            self.read_calls += 1
            try:
                stat = self.path.stat()
            except OSError as exc:
                self.last_error = str(exc)
                return []

            if self.position is None:
                self._initialise_position()
            assert self.position is not None
            current_identity = _file_identity(stat)
            identity_changed = (
                self._file_identity is not None
                and current_identity is not None
                and self._file_identity != current_identity
            )
            if identity_changed or stat.st_size < self.position or not self._prefix_still_matches():
                self._reset_stream()
            self._file_identity = current_identity

            try:
                with self.path.open("rb") as handle:
                    handle.seek(self.position)
                    chunk = handle.read()
                    self.position = handle.tell()
            except OSError as exc:
                self.last_error = str(exc)
                return []

            self.last_error = None
            self.last_mtime = float(stat.st_mtime)
            self.bytes_read += len(chunk)
            if not chunk:
                return []
            self._capture_current_prefix()
            self._capture_stream_marker()

            data = self._partial + chunk
            lines = data.splitlines(keepends=True)
            self._partial = b""
            if lines and not lines[-1].endswith((b"\n", b"\r")):
                self._partial = lines.pop()

            published: list[ConvergenceRecord] = []
            for raw_line in lines:
                line = raw_line.decode("utf-8", errors="replace")
                self._append_log(line)
                published.extend(self.parser.feed_line(line))
            return published

    def complete(self) -> list[ConvergenceRecord]:
        """Consume a final unterminated marker after the solver has exited.

        EOF does not complete an open residual table.  It only lets a complete
        table separator or solver-end marker without a trailing newline close
        that table, then publishes the boundary-confirmed tables as one final
        outer-iteration batch.
        """

        with self._lock:
            self.refresh()
            published: list[ConvergenceRecord] = []
            if self._partial:
                line = self._partial.decode("utf-8", errors="replace")
                self._partial = b""
                self._append_log(line)
                published.extend(self.parser.feed_line(line))
            published.extend(self.parser.finalize())
            return published

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            self.refresh()
            try:
                stat = self.path.stat()
                exists = True
                size = int(stat.st_size)
                mtime = float(stat.st_mtime)
            except OSError:
                exists = False
                size = 0
                mtime = None
            all_records = self.parser.completed_records
            records = [record.as_dict() for record in all_records[-200_000:]]
            return {
                "exists": exists,
                "size": size,
                "mtime": mtime,
                "records": records,
                "records_truncated": max(0, len(all_records) - len(records)),
                "log_tail": self._log_tail,
                "error": self.last_error,
                "current_iteration": self.parser.published_iteration,
                "pending_iteration": (
                    self.parser.iteration
                    if (
                        self.parser.current_iteration > self.parser.published_iteration
                        or self.parser.table_records
                        or self.parser.iteration_records
                    )
                    else None
                ),
                "parse_errors": list(self.parser.parse_errors),
                "bytes_read": self.bytes_read,
            }

    def records(self, *, finalize: bool = False) -> list[ConvergenceRecord]:
        with self._lock:
            if finalize:
                self.complete()
            else:
                self.refresh()
            return list(self.parser.completed_records)


def _iter_complete_lines(path: Path, start_position: int) -> Iterator[str]:
    with path.open("rb") as handle:
        handle.seek(max(0, start_position))
        for raw_line in handle:
            yield raw_line.decode("utf-8", errors="replace")


def parse_completed_cfx_out(
    out_file: str | Path,
    *,
    start_position: int = 0,
) -> list[ConvergenceRecord]:
    """Parse all completed iterations from one file range."""

    path = Path(out_file)
    if not path.is_file():
        return []
    parser = _parse_cfx_file_state(path, start_position, finalize=True)
    return list(parser.completed_records)


def _parse_cfx_file_state(
    path: Path,
    start_position: int,
    *,
    finalize: bool = False,
) -> CfxOutParser:
    parser = CfxOutParser()
    for line in _iter_complete_lines(path, start_position):
        parser.feed_line(line)
    if finalize:
        parser.finalize()
    return parser


def legacy_monitor_payload(
    records: Iterable[ConvergenceRecord],
    *,
    case_name: str,
    current_iteration: int | None = None,
) -> dict[str, Any]:
    """Project canonical records into the historic monitor JSON structure."""

    variables: defaultdict[str, dict[str, list[float | int]]] = defaultdict(
        lambda: {
            "iterations": [],
            "rms_res": [],
        }
    )
    maximum_iteration = 0
    for record in records:
        maximum_iteration = max(maximum_iteration, record.iteration)
        item = variables[record.equation]
        item["iterations"].append(record.iteration)
        item["rms_res"].append(record.rms_res)
    # ``current_iteration`` historically exposed the parser cursor and could
    # therefore get one iteration ahead of the plotted data.  Keep the
    # argument for source compatibility, but the public projection is defined
    # solely by the latest atomically published batch.
    del current_iteration
    return {
        "case_name": case_name,
        "current_iteration": maximum_iteration,
        "variables": dict(variables),
    }


def parse_out_file_direct(out_file_path: str | Path) -> dict[str, Any]:
    """Compatibility wrapper used by legacy CFD Web and batch callers."""

    path = Path(out_file_path)
    if not path.is_file():
        return legacy_monitor_payload([], case_name=path.name)
    try:
        parser = _parse_cfx_file_state(path, 0)
        return legacy_monitor_payload(
            parser.completed_records,
            case_name=path.name,
        )
    except OSError:
        return legacy_monitor_payload([], case_name=path.name)


def assess_convergence_records(
    records: Sequence[ConvergenceRecord],
    *,
    rms_limit: float = 1.0e-4,
    max_limit: float = 1.0e-3,
    parse_errors: Sequence[str] = (),
) -> dict[str, Any]:
    """Assess the highest complete iteration as one atomic equation set."""

    if (
        not math.isfinite(rms_limit)
        or not math.isfinite(max_limit)
        or rms_limit <= 0
        or max_limit <= 0
    ):
        raise ValueError("convergence limits must be finite positive numbers")

    thresholds = {"rms_limit": rms_limit, "max_limit": max_limit}
    if not records:
        return {
            "status": "unknown",
            "converged": None,
            "record_count": 0,
            "final_iteration": None,
            "equations": [],
            "expected_equations": [],
            "missing_equations": [],
            "worst_rms": None,
            "worst_max": None,
            "latest_residuals": {},
            "thresholds": thresholds,
            "reasons": ["未找到完整残差迭代"],
            "basis": "highest_complete_cfx_iteration",
        }

    by_iteration: defaultdict[int, dict[str, ConvergenceRecord]] = defaultdict(dict)
    for record in records:
        identity = normalise_equation_name(record.equation)
        if identity:
            by_iteration[record.iteration][identity] = record

    first_iteration = min(by_iteration)
    final_iteration = max(by_iteration)
    final_records = by_iteration[final_iteration]
    selected = [final_records[name] for name in sorted(final_records)]
    equations = [record.equation for record in selected]
    non_finite = [
        record.equation
        for record in selected
        if not all(math.isfinite(value) for value in (record.rms_res, record.max_res))
    ]
    relevant_parse_errors: list[str] = []
    for error in parse_errors:
        match = re.search(r"\biteration\s+(\d+)\b", str(error), re.IGNORECASE)
        if match is None or int(match.group(1)) == final_iteration:
            relevant_parse_errors.append(str(error))
    reasons: list[str] = []
    status = "converged"
    if relevant_parse_errors:
        status = "unknown"
        reasons.append("残差输出包含无法解析的数值行")
    if non_finite:
        status = "unknown"
        reasons.append(f"最终迭代包含非有限残差：{', '.join(non_finite)}")

    worst_rms = max(record.rms_res for record in selected) if selected and not non_finite else None
    worst_max = max(record.max_res for record in selected) if selected and not non_finite else None
    if status != "unknown":
        if worst_rms is not None and worst_rms > rms_limit:
            status = "not_converged"
            reasons.append(f"RMS 残差 {worst_rms:.3e} 超过阈值 {rms_limit:.3e}")
        if worst_max is not None and worst_max > max_limit:
            status = "not_converged"
            reasons.append(f"最大残差 {worst_max:.3e} 超过阈值 {max_limit:.3e}")
    if not reasons and status == "converged":
        reasons.append("最终完整迭代满足残差阈值")

    latest_residuals: dict[str, dict[str, Any]] = {}
    for record in selected:
        payload = record.as_dict()
        for field in ("cpu_seconds", "rate", "rms_res", "max_res"):
            value = payload.get(field)
            if isinstance(value, float) and not math.isfinite(value):
                payload[field] = None
        latest_residuals[record.equation] = payload

    return {
        "status": status,
        "converged": (
            True if status == "converged" else False if status == "not_converged" else None
        ),
        "record_count": len(records),
        "first_complete_iteration": first_iteration,
        "final_iteration": final_iteration,
        "equations": equations,
        "expected_equations": equations,
        "missing_equations": [],
        "worst_rms": worst_rms,
        "worst_max": worst_max,
        "latest_residuals": latest_residuals,
        "thresholds": thresholds,
        "reasons": reasons,
        "basis": "highest_complete_cfx_iteration",
    }


def assess_cfx_convergence(
    out_file: str | Path,
    *,
    cursor: OutputFileCursor | None = None,
    rms_limit: float = 1.0e-4,
    max_limit: float = 1.0e-3,
) -> dict[str, Any]:
    start = resolve_output_start(out_file, cursor)
    path = Path(out_file)
    if path.is_file():
        parser = _parse_cfx_file_state(path, start, finalize=True)
        records = list(parser.completed_records)
        parse_errors = parser.parse_errors
    else:
        records = []
        parse_errors = []
    return assess_convergence_records(
        records,
        rms_limit=rms_limit,
        max_limit=max_limit,
        parse_errors=parse_errors,
    )


def write_convergence_csv(
    records: Sequence[ConvergenceRecord],
    path: str | Path,
) -> Path:
    output = Path(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=[
                "iteration",
                "cpu_seconds",
                "equation",
                "rate",
                "rms_res",
                "max_res",
            ],
        )
        writer.writeheader()
        for record in records:
            writer.writerow(record.as_dict())
    return output


def plot_convergence_png(
    records: Sequence[ConvergenceRecord],
    path: str | Path,
) -> Path | None:
    """Write an RMS/Max two-panel diagnostic plot when matplotlib is present."""

    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError:
        return None

    output = Path(path)
    output.parent.mkdir(parents=True, exist_ok=True)
    figure, axes = plt.subplots(2, 1, figsize=(9.2, 7.0), dpi=160, sharex=True)
    equations = list(dict.fromkeys(record.equation for record in records))
    for equation in equations:
        series = [record for record in records if record.equation == equation]
        iterations = [record.iteration for record in series]
        axes[0].plot(
            iterations,
            [max(record.rms_res, 1.0e-300) for record in series],
            label=equation,
            linewidth=1.5,
        )
        axes[1].plot(
            iterations,
            [max(record.max_res, 1.0e-300) for record in series],
            label=equation,
            linewidth=1.5,
        )
    if not records:
        for axis in axes:
            axis.text(
                0.5,
                0.5,
                "No complete convergence iteration",
                transform=axis.transAxes,
                ha="center",
                va="center",
            )
    axes[0].set_title("CFX Solver Convergence")
    axes[0].set_ylabel("RMS residual")
    axes[1].set_ylabel("Max residual")
    axes[1].set_xlabel("Outer-loop iteration")
    for axis in axes:
        axis.set_yscale("log")
        axis.grid(True, which="both", linestyle=":", linewidth=0.6, alpha=0.65)
    if equations:
        axes[0].legend(fontsize=8, ncol=2, frameon=False)
    figure.tight_layout()
    figure.savefig(output)
    plt.close(figure)
    return output


def create_convergence_artifacts(
    records: Sequence[ConvergenceRecord],
    output_dir: str | Path,
    *,
    rms_limit: float,
    max_limit: float,
    parse_errors: Sequence[str] = (),
) -> tuple[dict[str, Any], dict[str, str]]:
    """Create CSV, PNG, and JSON without changing solver success semantics."""

    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    assessment = assess_convergence_records(
        records,
        rms_limit=rms_limit,
        max_limit=max_limit,
        parse_errors=parse_errors,
    )
    csv_path = write_convergence_csv(records, directory / "convergence.csv")
    png_path = plot_convergence_png(records, directory / "convergence.png")
    json_path = directory / "convergence.json"
    with json_path.open("w", encoding="utf-8") as handle:
        json.dump(assessment, handle, ensure_ascii=False, indent=2, allow_nan=False)
        handle.write("\n")
    artifacts = {
        "csv": str(csv_path),
        "json": str(json_path),
    }
    if png_path is not None:
        artifacts["png"] = str(png_path)
    return assessment, artifacts


__all__ = [
    "CfxOutParser",
    "ConvergenceRecord",
    "IncrementalCfxOutReader",
    "OutputFileCursor",
    "assess_cfx_convergence",
    "assess_convergence_records",
    "capture_output_cursor",
    "create_convergence_artifacts",
    "legacy_monitor_payload",
    "normalise_equation_name",
    "parse_completed_cfx_out",
    "parse_out_file_direct",
    "plot_convergence_png",
    "resolve_output_start",
    "write_convergence_csv",
]
