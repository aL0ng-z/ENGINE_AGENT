#!/usr/bin/env python3
"""Safely inject characteristic CSV results into a persisted session.

The command is deliberately dry-run by default.  It only writes the session
when ``--apply`` is present, and then creates a byte-for-byte backup before an
atomic replacement of the JSON file.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import re
import stat
import sys
import tempfile
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

DEFAULT_PROJECT_ROOT = Path(__file__).resolve().parents[1]
SESSION_SIZE_LIMIT = 128 * 1024 * 1024
CSV_SIZE_LIMIT = 64 * 1024 * 1024
MAX_SCHEMES = 128
TASK_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
REQUIRED_COLUMNS = (
    "BackPressure(Pa)",
    "MassFlow(kg/s)",
    "PressureRatio",
    "Efficiency",
)


class ValidationError(ValueError):
    """Raised when an input is unsafe or does not match the expected schema."""


class ConcurrentModificationError(RuntimeError):
    """Raised when the session changes between validation and replacement."""


@dataclass(frozen=True, order=True)
class SchemeVersion:
    """A positive scheme index and its positive version number."""

    scheme_index: int
    version: int

    @property
    def key(self) -> str:
        return f"scheme{self.scheme_index}_v{self.version}"


@dataclass(frozen=True)
class InjectionSummary:
    """Observable result of a dry run or applied injection."""

    session_path: Path
    input_dir: Path
    task_id: str
    scheme_keys: tuple[str, ...]
    applied: bool
    backup_path: Path | None = None


def parse_scheme(value: str) -> SchemeVersion:
    """Parse an ``INDEX:VERSION`` command-line value."""

    try:
        raw_index, raw_version = value.split(":", 1)
        scheme = SchemeVersion(int(raw_index), int(raw_version))
    except (TypeError, ValueError) as exc:
        raise argparse.ArgumentTypeError(
            f"invalid scheme {value!r}; expected INDEX:VERSION, for example 2:1"
        ) from exc

    if scheme.scheme_index <= 0 or scheme.version <= 0:
        raise argparse.ArgumentTypeError("scheme index and version must both be positive")
    return scheme


def _relative_to_existing_root(path: Path, allowed_root: Path) -> Path | None:
    """Return a relative path while accepting Windows short/long path aliases."""

    try:
        return path.relative_to(allowed_root)
    except ValueError:
        pass

    if os.name == "nt":
        for ancestor in path.parents:
            try:
                if os.path.samefile(ancestor, allowed_root):
                    return path.relative_to(ancestor)
            except OSError:
                continue
    return None


def _ensure_within(path: Path, allowed_root: Path, label: str) -> None:
    if _relative_to_existing_root(path, allowed_root) is None:
        raise ValidationError(f"{label} escapes allowed root {allowed_root}: {path}")


def _resolve_project_root(path: str | os.PathLike[str]) -> Path:
    try:
        resolved = Path(path).expanduser().resolve(strict=True)
    except OSError as exc:
        raise ValidationError(f"project root does not exist: {path}") from exc
    if not resolved.is_dir():
        raise ValidationError(f"project root is not a directory: {resolved}")
    return resolved


def _resolve_configured_runtime_roots(
    project_root: Path,
    *,
    runtime_parts: Sequence[str],
    legacy_parts: Sequence[str],
) -> tuple[Path, ...]:
    """Return existing canonical then legacy roots without creating either."""

    configured = Path(os.getenv("ENGINE_AGENT_DATA_DIR", "var")).expanduser()
    if not configured.is_absolute():
        configured = project_root / configured
    candidates = (configured.joinpath(*runtime_parts), project_root.joinpath(*legacy_parts))
    roots: list[Path] = []
    for candidate in candidates:
        if not candidate.exists():
            continue
        if candidate.is_symlink():
            raise ValidationError(f"runtime root must not be a symbolic link: {candidate}")
        try:
            resolved = candidate.resolve(strict=True)
        except OSError as exc:
            raise ValidationError(f"cannot resolve runtime root: {candidate}") from exc
        if not resolved.is_dir():
            raise ValidationError(f"runtime root is not a directory: {resolved}")
        if resolved not in roots:
            roots.append(resolved)
    if not roots:
        rendered = ", ".join(str(candidate) for candidate in candidates)
        raise ValidationError(f"required runtime directory does not exist; checked: {rendered}")
    return tuple(roots)


def _resolve_existing_path(
    value: str | os.PathLike[str],
    *,
    project_root: Path,
    allowed_root: Path,
    expected_kind: str,
    label: str,
) -> Path:
    candidate = Path(value).expanduser()
    if not candidate.is_absolute():
        candidate = project_root / candidate

    # Normalize '..' lexically before inspecting every component for symlinks.
    lexical = Path(os.path.abspath(candidate))
    relative = _relative_to_existing_root(lexical, allowed_root)
    if relative is None:
        raise ValidationError(f"{label} is outside allowed root {allowed_root}: {lexical}")

    current = allowed_root
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise ValidationError(f"{label} must not traverse a symbolic link: {current}")

    try:
        resolved = lexical.resolve(strict=True)
    except OSError as exc:
        raise ValidationError(f"{label} does not exist: {lexical}") from exc
    _ensure_within(resolved, allowed_root, label)

    if expected_kind == "file" and not resolved.is_file():
        raise ValidationError(f"{label} is not a regular file: {resolved}")
    if expected_kind == "directory" and not resolved.is_dir():
        raise ValidationError(f"{label} is not a directory: {resolved}")
    return resolved


def _resolve_existing_path_from_roots(
    value: str | os.PathLike[str],
    *,
    project_root: Path,
    allowed_roots: Sequence[Path],
    expected_kind: str,
    label: str,
) -> Path:
    failures = []
    for allowed_root in allowed_roots:
        try:
            return _resolve_existing_path(
                value,
                project_root=project_root,
                allowed_root=allowed_root,
                expected_kind=expected_kind,
                label=label,
            )
        except ValidationError as exc:
            failures.append(str(exc))
    roots = ", ".join(str(root) for root in allowed_roots)
    raise ValidationError(
        f"{label} is outside allowed root(s) or unavailable ({roots}): " + "; ".join(failures)
    )


def _validate_task_id(task_id: str) -> str:
    if not TASK_ID_PATTERN.fullmatch(task_id):
        raise ValidationError(
            "task id must be 1-128 ASCII letters, digits, dots, underscores or hyphens "
            "and must start with a letter or digit"
        )
    return task_id


def _validate_schemes(schemes: Sequence[SchemeVersion]) -> tuple[SchemeVersion, ...]:
    if not schemes:
        raise ValidationError("at least one scheme is required")
    normalized = tuple(schemes)
    if len(normalized) > MAX_SCHEMES:
        raise ValidationError(f"at most {MAX_SCHEMES} schemes may be injected at once")
    if any(item.scheme_index <= 0 or item.version <= 0 for item in normalized):
        raise ValidationError("scheme index and version must both be positive")
    if len(set(normalized)) != len(normalized):
        raise ValidationError("duplicate scheme/version arguments are not allowed")
    return normalized


def _load_session(path: Path) -> tuple[dict[str, object], bytes]:
    size = path.stat().st_size
    if size > SESSION_SIZE_LIMIT:
        raise ValidationError(
            f"session JSON exceeds the {SESSION_SIZE_LIMIT // (1024 * 1024)} MiB safety limit"
        )
    original_bytes = path.read_bytes()
    try:
        document = json.loads(original_bytes.decode("utf-8-sig"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValidationError(f"session is not valid UTF-8 JSON: {path}: {exc}") from exc

    if not isinstance(document, dict):
        raise ValidationError("session JSON root must be an object")
    state = document.get("current_state")
    if not isinstance(state, dict):
        raise ValidationError("session JSON must contain a current_state object")
    for field in ("characteristic_results", "performance_comparison"):
        value = state.get(field, {})
        if not isinstance(value, dict):
            raise ValidationError(f"current_state.{field} must be an object when present")
    return document, original_bytes


def read_characteristic_csv(path: Path) -> list[dict[str, float]]:
    """Read and strictly validate one characteristic CSV file."""

    if path.stat().st_size > CSV_SIZE_LIMIT:
        raise ValidationError(
            f"CSV exceeds the {CSV_SIZE_LIMIT // (1024 * 1024)} MiB safety limit: {path}"
        )

    points: list[dict[str, float]] = []
    with path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        fieldnames = reader.fieldnames
        if not fieldnames:
            raise ValidationError(f"CSV has no header: {path}")
        if len(fieldnames) != len(set(fieldnames)):
            raise ValidationError(f"CSV contains duplicate column names: {path}")
        missing = [name for name in REQUIRED_COLUMNS if name not in fieldnames]
        if missing:
            raise ValidationError(f"CSV is missing required columns {missing}: {path}")

        for line_number, row in enumerate(reader, start=2):
            if not row or all(value in (None, "") for value in row.values()):
                continue
            values: dict[str, float] = {}
            for column in REQUIRED_COLUMNS:
                raw_value = row.get(column)
                if raw_value is None or not raw_value.strip():
                    raise ValidationError(
                        f"CSV row {line_number} has no value for {column}: {path}"
                    )
                try:
                    numeric_value = float(raw_value)
                except ValueError as exc:
                    raise ValidationError(
                        f"CSV row {line_number} has a non-numeric {column}: {raw_value!r}"
                    ) from exc
                if not math.isfinite(numeric_value):
                    raise ValidationError(
                        f"CSV row {line_number} has a non-finite {column}: {raw_value!r}"
                    )
                values[column] = numeric_value

            points.append(
                {
                    "BackPressure": values["BackPressure(Pa)"],
                    "MassFlow": round(values["MassFlow(kg/s)"], 4),
                    "PressureRatio": round(values["PressureRatio"], 4),
                    "Efficiency": round(values["Efficiency"], 4),
                }
            )

    if not points:
        raise ValidationError(f"CSV contains no operating points: {path}")
    points.sort(key=lambda point: point["BackPressure"])
    return points


def compute_surge_margin(
    operating_points: Sequence[dict[str, float]], design_backpressure: float
) -> float | None:
    """Compute surge margin using the nearest design point and highest BP point."""

    if len(operating_points) < 2:
        return None
    design_point = min(
        operating_points,
        key=lambda point: abs(point["BackPressure"] - design_backpressure),
    )
    stall_point = max(operating_points, key=lambda point: point["BackPressure"])
    design_mass_flow = design_point["MassFlow"]
    stall_mass_flow = stall_point["MassFlow"]
    design_pressure_ratio = design_point["PressureRatio"]
    stall_pressure_ratio = stall_point["PressureRatio"]
    if stall_mass_flow <= 0 or design_pressure_ratio <= 0:
        return None
    margin = (
        (design_mass_flow / stall_mass_flow) * (stall_pressure_ratio / design_pressure_ratio) - 1
    ) * 100
    return round(margin, 2)


def _build_scheme_result(
    *,
    scheme: SchemeVersion,
    task_id: str,
    operating_points: list[dict[str, float]],
    timestamp: str,
    design_angular_velocity: float,
    speed_fraction: float,
    design_backpressure: float,
    pressure_step: float,
    max_iterations: int,
    convergence_target: float,
) -> dict[str, object]:
    mass_flows = [point["MassFlow"] for point in operating_points]
    efficiencies = [point["Efficiency"] for point in operating_points]
    pressure_ratios = [point["PressureRatio"] for point in operating_points]
    surge_margin = compute_surge_margin(operating_points, design_backpressure)
    speed_key = str(float(speed_fraction))

    return {
        "timestamp": timestamp,
        "status": "success",
        "task_id": task_id,
        "scheme_index": scheme.scheme_index,
        "version": scheme.version,
        "config_used": {
            "pressure_step": pressure_step,
            "max_iterations": max_iterations,
            "speed_fractions": [speed_fraction],
            "design_angular_velocity": design_angular_velocity,
            "convergence_target": convergence_target,
        },
        "speed_results": {
            speed_key: {
                "num_points": len(operating_points),
                "mass_flow_range": [round(min(mass_flows), 4), round(max(mass_flows), 4)],
                "efficiency_range": [
                    round(min(efficiencies), 4),
                    round(max(efficiencies), 4),
                ],
                "pressure_ratio_range": [
                    round(min(pressure_ratios), 4),
                    round(max(pressure_ratios), 4),
                ],
                "operating_points": operating_points,
            }
        },
        "surge_margin": surge_margin,
        "multi_speed_plot": None,
        "multi_speed_csv": None,
    }


def _atomic_replace_with_backup(
    session_path: Path, document: dict[str, object], original_bytes: bytes
) -> Path:
    if session_path.read_bytes() != original_bytes:
        raise ConcurrentModificationError(
            f"session changed after validation; refusing to overwrite: {session_path}"
        )

    file_mode = stat.S_IMODE(session_path.stat().st_mode)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    backup_path = session_path.with_name(
        f"{session_path.name}.{timestamp}.{uuid.uuid4().hex[:8]}.bak"
    )
    backup_flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    backup_descriptor = os.open(backup_path, backup_flags, file_mode)
    with os.fdopen(backup_descriptor, "wb") as backup_handle:
        backup_handle.write(original_bytes)
        backup_handle.flush()
        os.fsync(backup_handle.fileno())
    os.chmod(backup_path, file_mode)

    encoded = (json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    file_descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{session_path.name}.", suffix=".tmp", dir=session_path.parent
    )
    temporary_path = Path(temporary_name)
    try:
        with os.fdopen(file_descriptor, "wb") as temporary_handle:
            temporary_handle.write(encoded)
            temporary_handle.flush()
            os.fsync(temporary_handle.fileno())
        os.chmod(temporary_path, file_mode)

        # A second comparison narrows the race window before os.replace().
        if session_path.read_bytes() != original_bytes:
            raise ConcurrentModificationError(
                f"session changed while preparing update; refusing to overwrite: {session_path}"
            )
        os.replace(temporary_path, session_path)
    finally:
        try:
            temporary_path.unlink(missing_ok=True)
        except OSError:
            pass
    return backup_path


def inject_characteristic_data(
    *,
    project_root: str | os.PathLike[str],
    session_path: str | os.PathLike[str],
    input_dir: str | os.PathLike[str],
    task_id: str,
    schemes: Sequence[SchemeVersion],
    apply: bool = False,
    design_angular_velocity: float = 22080.0,
    speed_fraction: float = 1.0,
    design_backpressure: float = 6000.0,
    pressure_step: float = 1000.0,
    max_iterations: int = 50,
    convergence_target: float = 1e-5,
) -> InjectionSummary:
    """Validate all inputs, build the injection, and optionally persist it."""

    root = _resolve_project_root(project_root)
    session_roots = _resolve_configured_runtime_roots(
        root,
        runtime_parts=("sessions",),
        legacy_parts=("sessions",),
    )
    characteristic_roots = _resolve_configured_runtime_roots(
        root,
        runtime_parts=("geometry_generate", "characteristic_results"),
        legacy_parts=("geometry_generate", "characteristic_results"),
    )
    session = _resolve_existing_path_from_roots(
        session_path,
        project_root=root,
        allowed_roots=session_roots,
        expected_kind="file",
        label="session path",
    )
    if session.suffix.lower() != ".json":
        raise ValidationError(f"session path must end in .json: {session}")
    source_dir = _resolve_existing_path_from_roots(
        input_dir,
        project_root=root,
        allowed_roots=characteristic_roots,
        expected_kind="directory",
        label="input directory",
    )
    task = _validate_task_id(task_id)
    selected_schemes = _validate_schemes(schemes)

    numeric_values = {
        "design angular velocity": design_angular_velocity,
        "speed fraction": speed_fraction,
        "design backpressure": design_backpressure,
        "pressure step": pressure_step,
        "convergence target": convergence_target,
    }
    for label, value in numeric_values.items():
        if not math.isfinite(value):
            raise ValidationError(f"{label} must be finite")
    if design_angular_velocity <= 0:
        raise ValidationError("design angular velocity must be positive")
    if speed_fraction <= 0:
        raise ValidationError("speed fraction must be positive")
    if design_backpressure < 0:
        raise ValidationError("design backpressure must not be negative")
    if pressure_step <= 0 or max_iterations <= 0 or convergence_target <= 0:
        raise ValidationError(
            "pressure step, max iterations and convergence target must be positive"
        )

    speed_percent = speed_fraction * 100
    if not math.isfinite(speed_percent):
        raise ValidationError("speed fraction is too large")
    rounded_percent = round(speed_percent)
    if not math.isclose(speed_percent, rounded_percent, abs_tol=1e-9):
        raise ValidationError(
            "speed fraction must map to a whole-number CSV percentage, for example 1.0 or 0.9"
        )

    document, original_bytes = _load_session(session)
    state = document["current_state"]
    assert isinstance(state, dict)  # Established by _load_session.
    characteristic_results = dict(state.get("characteristic_results", {}))
    performance_comparison = dict(state.get("performance_comparison", {}))
    timestamp = datetime.now(timezone.utc).isoformat()

    for scheme in selected_schemes:
        relative_csv = (
            Path(scheme.key) / f"characteristic_{scheme.scheme_index}_{rounded_percent}pct.csv"
        )
        csv_path = _resolve_existing_path(
            source_dir / relative_csv,
            project_root=root,
            allowed_root=source_dir,
            expected_kind="file",
            label=f"CSV for {scheme.key}",
        )
        points = read_characteristic_csv(csv_path)
        result = _build_scheme_result(
            scheme=scheme,
            task_id=task,
            operating_points=points,
            timestamp=timestamp,
            design_angular_velocity=design_angular_velocity,
            speed_fraction=speed_fraction,
            design_backpressure=design_backpressure,
            pressure_step=pressure_step,
            max_iterations=max_iterations,
            convergence_target=convergence_target,
        )
        characteristic_results[scheme.key] = result
        comparison_entry = performance_comparison.get(scheme.key, {})
        if not isinstance(comparison_entry, dict):
            raise ValidationError(
                f"current_state.performance_comparison.{scheme.key} must be an object"
            )
        updated_comparison = dict(comparison_entry)
        updated_comparison["characteristic"] = {
            "surge_margin": result["surge_margin"],
            "num_speeds": 1,
            "status": "success",
        }
        performance_comparison[scheme.key] = updated_comparison

    state["characteristic_results"] = characteristic_results
    state["performance_comparison"] = performance_comparison
    document["_save_time"] = timestamp

    backup_path = None
    if apply:
        backup_path = _atomic_replace_with_backup(session, document, original_bytes)

    return InjectionSummary(
        session_path=session,
        input_dir=source_dir,
        task_id=task,
        scheme_keys=tuple(scheme.key for scheme in selected_schemes),
        applied=apply,
        backup_path=backup_path,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Validate characteristic CSV files and inject them into a session. "
            "The default mode is dry-run; pass --apply to write."
        )
    )
    parser.add_argument(
        "--project-root",
        default=str(DEFAULT_PROJECT_ROOT),
        help="repository root used to constrain all paths (default: script repository)",
    )
    parser.add_argument(
        "--session",
        required=True,
        help="session JSON under ENGINE_AGENT_DATA_DIR/sessions or legacy sessions/",
    )
    parser.add_argument(
        "--input",
        required=True,
        dest="input_dir",
        help="task result directory under the canonical or legacy characteristic-results root",
    )
    parser.add_argument("--task", required=True, dest="task_id", help="task id to record")
    parser.add_argument(
        "--scheme",
        required=True,
        action="append",
        type=parse_scheme,
        metavar="INDEX:VERSION",
        help="scheme/version to inject; repeat for multiple schemes",
    )
    parser.add_argument("--design-angular-velocity", type=float, default=22080.0)
    parser.add_argument("--speed-fraction", type=float, default=1.0)
    parser.add_argument("--design-backpressure", type=float, default=6000.0)
    parser.add_argument("--pressure-step", type=float, default=1000.0)
    parser.add_argument("--max-iterations", type=int, default=50)
    parser.add_argument("--convergence-target", type=float, default=1e-5)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="create a backup and atomically replace the session (default: dry-run)",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        summary = inject_characteristic_data(
            project_root=args.project_root,
            session_path=args.session,
            input_dir=args.input_dir,
            task_id=args.task_id,
            schemes=args.scheme,
            apply=args.apply,
            design_angular_velocity=args.design_angular_velocity,
            speed_fraction=args.speed_fraction,
            design_backpressure=args.design_backpressure,
            pressure_step=args.pressure_step,
            max_iterations=args.max_iterations,
            convergence_target=args.convergence_target,
        )
    except (ValidationError, ConcurrentModificationError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    mode = "APPLIED" if summary.applied else "DRY RUN"
    print(f"{mode}: validated {len(summary.scheme_keys)} scheme(s)")
    print(f"  session: {summary.session_path}")
    print(f"  input:   {summary.input_dir}")
    print(f"  task:    {summary.task_id}")
    print(f"  schemes: {', '.join(summary.scheme_keys)}")
    if summary.backup_path is not None:
        print(f"  backup:  {summary.backup_path}")
    else:
        print("  no files were changed; pass --apply to persist this validated update")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
