"""Publish solver-terminal evidence from local CFX artifacts only."""

from __future__ import annotations

from dataclasses import dataclass, field
import math
import os
from pathlib import Path
import re
import shutil
import uuid
from typing import Any, Callable, Literal, Sequence

from .cfx import (
    parse_cfx_out,
    parse_completed_cfx_out,
    plot_convergence_png,
    write_convergence_csv,
)
from .performance import (
    MonitorSnapshot,
    ToolResolutionError,
    discover_available_variables,
    export_monitor_snapshot,
    plot_performance_png,
    select_monitor_variables,
)


EvidenceStability = Literal["available", "uncertain"]


@dataclass(slots=True)
class FinalEvidence:
    """Run-local residual and performance-history evidence for one Solver case."""

    convergence_csv: Path | None = None
    convergence_png: Path | None = None
    performance_history_csv: Path | None = None
    performance_history_png: Path | None = None
    final_max_rms: float | None = None
    mass_imbalance_rel: float | None = None
    monitor_records: list[dict[str, Any]] = field(default_factory=list)
    stability: EvidenceStability = "uncertain"
    warnings: list[str] = field(default_factory=list)


def resolve_cfx_mondata_executable(
    shared_executable: str | Path | None = None,
    machine_executable: str | Path | None = None,
    solver_executable: str | Path | None = None,
    *,
    base_dir: str | Path | None = None,
    which: Callable[[str], str | None] = shutil.which,
) -> Path:
    """Resolve mondata as shared config, machine config, Solver sibling, then PATH."""

    root = Path(base_dir or Path.cwd()).expanduser().resolve()
    attempted: list[Path] = []
    for raw in (shared_executable, machine_executable):
        if raw is None or not str(raw).strip():
            continue
        candidate = Path(str(raw).strip()).expanduser()
        candidate = candidate if candidate.is_absolute() else root / candidate
        candidate = candidate.resolve()
        attempted.append(candidate)
        if candidate.is_file():
            return candidate

    if solver_executable is not None and str(solver_executable).strip():
        solver = Path(str(solver_executable).strip()).expanduser()
        solver = solver if solver.is_absolute() else root / solver
        solver = solver.resolve()
        sibling = solver.with_name(
            "cfx5mondata.exe" if solver.suffix.lower() == ".exe" else "cfx5mondata"
        )
        attempted.append(sibling)
        if sibling.is_file():
            return sibling

    found = which("cfx5mondata")
    if found:
        candidate = Path(found).expanduser().resolve()
        if candidate.is_file():
            return candidate
    detail = ", ".join(str(path) for path in attempted) or "no configured candidates"
    raise ToolResolutionError(
        "cfx5mondata was not found in shared config, machine config, the CFX "
        f"Solver directory, or PATH. Attempted: {detail}"
    )


def publish_final_evidence(
    *,
    out_file: str | Path | None,
    res_file: str | Path | None,
    output_dir: str | Path,
    shared_mondata_executable: str | Path | None = None,
    machine_mondata_executable: str | Path | None = None,
    solver_executable: str | Path | None = None,
    command_timeout_seconds: float = 30.0,
    plot_dpi: int = 150,
    base_dir: str | Path | None = None,
    save_convergence: bool = True,
) -> FinalEvidence:
    """Publish terminal evidence, optionally omitting residual CSV/PNG files."""

    result = FinalEvidence()
    root = Path(output_dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    out_path = Path(out_file).expanduser().resolve() if out_file is not None else None
    res_path = Path(res_file).expanduser().resolve() if res_file is not None else None
    csv_path = root / "convergence.csv"
    png_path = root / "convergence.png"

    if not save_convergence:
        for stale_path in (csv_path, png_path):
            try:
                stale_path.unlink(missing_ok=True)
            except OSError as exc:
                result.warnings.append(
                    f"stale convergence evidence could not be removed: {exc}"
                )

    if out_path is not None and out_path.is_file():
        try:
            records = parse_cfx_out(out_path)
            completed = parse_completed_cfx_out(out_path)
            final_records = completed or records
            if final_records:
                final_iteration = max(record.iteration for record in final_records)
                rms_values = [
                    abs(float(record.rms_res))
                    for record in final_records
                    if record.iteration == final_iteration
                    and math.isfinite(float(record.rms_res))
                ]
                result.final_max_rms = max(rms_values) if rms_values else None
        except Exception as exc:
            result.warnings.append(
                "local convergence evidence could not be parsed: "
                + (str(exc) or exc.__class__.__name__)
            )
        else:
            if save_convergence:
                try:
                    _publish_convergence(records, csv_path, png_path, dpi=plot_dpi)
                    result.convergence_csv = csv_path
                    result.convergence_png = png_path
                except Exception as exc:
                    result.warnings.append(
                        "local convergence evidence could not be published: "
                        + (str(exc) or exc.__class__.__name__)
                    )

    if res_path is None or not res_path.is_file() or res_path.stat().st_size <= 0:
        result.warnings.append(
            "performance stability is uncertain: no valid local CFX result is available"
        )
        return result

    try:
        tool = resolve_cfx_mondata_executable(
            shared_mondata_executable,
            machine_mondata_executable,
            solver_executable,
            base_dir=base_dir,
        )
        available = discover_available_variables(
            tool,
            res_path,
            timeout_seconds=command_timeout_seconds,
        )
        variables = select_monitor_variables(available)
        csv_path = root / "performance_history.csv"
        png_path = root / "performance_history.png"
        snapshot = export_monitor_snapshot(
            tool,
            res_path,
            variables,
            csv_path,
            timeout_seconds=command_timeout_seconds,
        )
        _require_terminal_performance(snapshot)
        plot_performance_png(snapshot, png_path, dpi=plot_dpi)
        result.performance_history_csv = csv_path
        result.performance_history_png = png_path
        result.monitor_records = _snapshot_records(snapshot)
        result.mass_imbalance_rel = _last_mass_imbalance(result.monitor_records)
        result.stability = "available"
    except Exception as exc:
        result.warnings.append(
            "performance stability is uncertain: "
            + (str(exc) or exc.__class__.__name__)
        )
    return result


def expected_evidence_paths(output_dir: str | Path) -> dict[str, Path]:
    root = Path(output_dir).expanduser().resolve()
    return {
        "convergence_csv": root / "convergence.csv",
        "convergence_png": root / "convergence.png",
        "performance_history_csv": root / "performance_history.csv",
        "performance_history_png": root / "performance_history.png",
    }


def _publish_convergence(
    records: Sequence[Any],
    csv_path: Path,
    png_path: Path,
    *,
    dpi: int,
) -> None:
    token = uuid.uuid4().hex
    temporary_csv = csv_path.with_name(f".{csv_path.stem}.{token}.tmp.csv")
    temporary_png = png_path.with_name(f".{png_path.stem}.{token}.tmp.png")
    try:
        write_convergence_csv(list(records), temporary_csv)
        rendered = plot_convergence_png(list(records), temporary_png, dpi=dpi)
        os.replace(temporary_csv, csv_path)
        if rendered is not None:
            os.replace(temporary_png, png_path)
        else:
            raise RuntimeError("matplotlib is unavailable for convergence plotting")
    finally:
        temporary_csv.unlink(missing_ok=True)
        temporary_png.unlink(missing_ok=True)


def _snapshot_records(snapshot: MonitorSnapshot) -> list[dict[str, Any]]:
    return [
        {
            str(key): (None if _is_missing(value) else float(value))
            for key, value in row.items()
        }
        for row in snapshot.frame.to_dict(orient="records")
    ]


def _is_missing(value: object) -> bool:
    try:
        return bool(value is None or math.isnan(float(value)))
    except (TypeError, ValueError):
        return False


def _normalized(value: object) -> str:
    label = str(value).split("[", 1)[0]
    return re.sub(r"[^a-z0-9]+", "", label.casefold())


def _header_has_role(headers: Sequence[str], aliases: Sequence[str]) -> bool:
    normalized = tuple(_normalized(header) for header in headers)
    return any(
        token == alias
        or token == f"userpoint{alias}"
        or token.endswith(alias)
        or (alias == "efficiency" and token.startswith("efficiency"))
        for token in normalized
        for alias in aliases
    )


def _require_terminal_performance(snapshot: MonitorSnapshot) -> None:
    headers = tuple(snapshot.value_columns)
    required = {
        "inlet mass flow": ("massin", "massflowin", "inletmassflow"),
        "outlet mass flow": (
            "massout",
            "massex",
            "massflowout",
            "outletmassflow",
        ),
        "pressure/expansion ratio": (
            "pressureratio",
            "pressratio",
            "expansionratio",
            "expratio",
            "pr",
            "pre",
            "er",
        ),
        "efficiency": (
            "efficiency",
            "iseff",
            "iseff2",
            "effis",
            "isentropicefficiency",
            "isentropiccompression",
            "isentropicexpansion",
        ),
    }
    missing = [
        label for label, aliases in required.items() if not _header_has_role(headers, aliases)
    ]
    if missing:
        raise ValueError(
            "cfx5mondata performance history lacks " + ", ".join(missing)
        )


def _record_value(record: dict[str, Any], aliases: Sequence[str]) -> float:
    normalized = {_normalized(key): value for key, value in record.items()}
    for key, value in normalized.items():
        if any(key == alias or key == f"userpoint{alias}" or key.endswith(alias) for alias in aliases):
            number = float(value)
            if math.isfinite(number):
                return number
    raise KeyError(aliases[0])


def _last_mass_imbalance(records: Sequence[dict[str, Any]]) -> float | None:
    for record in reversed(records):
        try:
            inlet = abs(
                _record_value(record, ("massin", "massflowin", "inletmassflow"))
            )
            outlet = abs(
                _record_value(
                    record,
                    ("massout", "massex", "massflowout", "outletmassflow"),
                )
            )
        except (KeyError, TypeError, ValueError):
            continue
        average = (inlet + outlet) / 2.0
        return abs(inlet - outlet) / average if average > 0.0 else None
    return None


__all__ = [
    "EvidenceStability",
    "FinalEvidence",
    "expected_evidence_paths",
    "publish_final_evidence",
    "resolve_cfx_mondata_executable",
]
