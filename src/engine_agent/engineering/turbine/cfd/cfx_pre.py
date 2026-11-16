"""ANSYS CFX-Pre batch adapter for one frozen WP100 case."""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import re
import shutil
import tempfile
import time
from typing import Callable, Iterable, Mapping

from engine_agent.engineering.turbine.cfd.cfx_profile import (
    CFXProfileV1,
    resolve_cfx_template_package,
)
from engine_agent.engineering.turbine.runner import ExternalProcessResult, run_external_process
from engine_agent.engineering.turbine.geometry3d.output_paths import validate_3d_output_path

_SHARING_VIOLATION_DELAYS_SECONDS = (0.05, 0.1, 0.2, 0.4, 0.8, 1.0)


@dataclass(frozen=True)
class CFXOperatingConditionOverrides:
    """Optional operating-condition and solver-control CCL replacements."""

    inlet_total_temperature_k: float | None = None
    inlet_total_pressure_pa: float | None = None
    outlet_static_pressure_pa: float | None = None
    rotation_speed_rpm: float | None = None
    minimum_iterations: int | None = None
    maximum_iterations: int | None = None

    def __post_init__(self) -> None:
        for name, value in self.as_dict().items():
            if name in {"minimum_iterations", "maximum_iterations"}:
                if value is not None and (type(value) is not int or value < 1):
                    raise ValueError(
                        f"CFX {name} must be a positive integer"
                    )
                continue
            if value is not None and (not math.isfinite(value) or value <= 0.0):
                raise ValueError(
                    f"CFX operating condition {name} must be finite and positive"
                )
        if (
            self.minimum_iterations is not None
            and self.maximum_iterations is not None
            and self.minimum_iterations > self.maximum_iterations
        ):
            raise ValueError(
                "CFX minimum_iterations cannot exceed maximum_iterations"
            )

    def as_dict(self) -> dict[str, float | int | None]:
        return {
            "inlet_total_temperature_k": self.inlet_total_temperature_k,
            "inlet_total_pressure_pa": self.inlet_total_pressure_pa,
            "outlet_static_pressure_pa": self.outlet_static_pressure_pa,
            "rotation_speed_rpm": self.rotation_speed_rpm,
            "minimum_iterations": self.minimum_iterations,
            "maximum_iterations": self.maximum_iterations,
        }


@dataclass(frozen=True)
class CFXPreRequest:
    case_id: str
    executable: Path
    profile: CFXProfileV1
    template_root: Path
    cgns_path: Path
    output_root: Path
    condition_id: str = "design"
    template_condition_id: str | None = None
    operating_condition: CFXOperatingConditionOverrides | None = None


@dataclass(frozen=True)
class CFXPreValidation:
    domains: tuple[str, ...]
    boundaries: tuple[str, ...]
    interfaces: tuple[str, ...]
    required_locations_present: bool
    required_physics_present: bool
    reopened: bool
    definition_reopened: bool = False


@dataclass(frozen=True)
class CFXPreResult:
    request: CFXPreRequest
    output_root: Path
    case_path: Path
    definition_path: Path
    build_session_path: Path
    reopen_session_path: Path
    validated_case_state_path: Path
    validated_definition_state_path: Path
    manifest_path: Path
    process: ExternalProcessResult | None
    validation_process: ExternalProcessResult | None
    validation: CFXPreValidation
    reused: bool


def generate_cfx_pre_case(request: CFXPreRequest) -> CFXPreResult:
    """Import one CGNS mesh and CCL template, then write and reopen CFX/DEF files."""

    resolved = _resolve_request(request)
    package = resolve_cfx_template_package(
        resolved.profile,
        resolved.template_root,
        _template_condition_id(resolved),
    )
    existing = _existing_result(resolved)
    if existing is not None:
        return existing
    output = resolved.output_root
    output.parent.mkdir(parents=True, exist_ok=True)
    cfx_case_id = build_cfx_case_id(resolved.case_id, resolved.condition_id)
    condition_suffix = (
        "" if resolved.condition_id == "design" else f"_{resolved.condition_id}"
    )
    staging = Path(
        tempfile.mkdtemp(dir=output.parent, prefix=f".{cfx_case_id}.cfxpre.")
    )
    try:
        prefix = cfx_case_id
        case_path = staging / f"{prefix}.cfx"
        definition_path = staging / f"{prefix}.def"
        build_session_path = staging / f"cfxpre_build{condition_suffix}.pre"
        reopen_session_path = staging / f"cfxpre_reopen{condition_suffix}.pre"
        validated_case_state_path = (
            staging / f"validated_case_state{condition_suffix}.ccl"
        )
        validated_definition_state_path = staging / (
            f"validated_definition_state{condition_suffix}.ccl"
        )
        staged_inputs = staging / "inputs"
        staged_inputs.mkdir()
        staged_cgns = staged_inputs / resolved.cgns_path.name
        staged_ccl = staged_inputs / package.ccl_path.name
        shutil.copy2(resolved.cgns_path, staged_cgns)
        condition_details = prepare_cfx_condition_ccl(
            package.ccl_path,
            staged_ccl,
            resolved.operating_condition,
        )
        template_validation = inspect_cfx_state(
            staged_ccl,
            resolved.profile,
            reopened=False,
        )
        _require_complete_validation(
            template_validation,
            resolved.profile,
            "CFX CCL template",
        )

        build_session_path.write_text(
            render_cfx_pre_session(
                template_path=package.build_pre_path,
                cgns_path=Path("inputs") / staged_cgns.name,
                ccl_template_path=Path("inputs") / staged_ccl.name,
                case_path=Path(case_path.name),
                definition_path=Path(definition_path.name),
                mesh_units=resolved.profile.mesh_import.units,
            ),
            encoding="utf-8",
            newline="\n",
        )
        build_stdout = staging / f"cfxpre_build{condition_suffix}.stdout.log"
        build_stderr = staging / f"cfxpre_build{condition_suffix}.stderr.log"
        process = run_external_process(
            resolved.executable,
            ("-batch", str(build_session_path)),
            working_directory=staging,
            stdout_path=build_stdout,
            stderr_path=build_stderr,
            timeout_seconds=resolved.profile.execution.timeout_seconds,
            environment=resolved.profile.execution.environment_overrides,
        )
        assert_cfx_pre_batch_succeeded(build_stdout, build_stderr)
        _require_nonempty(case_path, "CFX case")
        _require_nonempty(definition_path, "CFX solver definition")

        reopen_session_path.write_text(
            render_cfx_reopen_session(
                template_path=package.reopen_pre_path,
                case_path=Path(case_path.name),
                definition_path=Path(definition_path.name),
                validated_case_state_path=Path(validated_case_state_path.name),
                validated_definition_state_path=Path(
                    validated_definition_state_path.name
                ),
            ),
            encoding="utf-8",
            newline="\n",
        )
        reopen_stdout = staging / f"cfxpre_reopen{condition_suffix}.stdout.log"
        reopen_stderr = staging / f"cfxpre_reopen{condition_suffix}.stderr.log"
        validation_process = run_external_process(
            resolved.executable,
            ("-batch", str(reopen_session_path)),
            working_directory=staging,
            stdout_path=reopen_stdout,
            stderr_path=reopen_stderr,
            timeout_seconds=resolved.profile.execution.timeout_seconds,
            environment=resolved.profile.execution.environment_overrides,
        )
        assert_cfx_pre_batch_succeeded(reopen_stdout, reopen_stderr)
        _require_nonempty(validated_case_state_path, "reopened CFX case state")
        _require_nonempty(
            validated_definition_state_path, "reopened CFX definition state"
        )
        validation = inspect_cfx_state(
            validated_case_state_path,
            resolved.profile,
            reopened=True,
        )
        _require_complete_validation(validation, resolved.profile, "reopened CFX case")
        definition_validation = inspect_cfx_state(
            validated_definition_state_path,
            resolved.profile,
            reopened=True,
        )
        _require_complete_validation(
            definition_validation,
            resolved.profile,
            "reopened CFX definition",
        )
        validation = CFXPreValidation(
            domains=validation.domains,
            boundaries=validation.boundaries,
            interfaces=validation.interfaces,
            required_locations_present=validation.required_locations_present,
            required_physics_present=validation.required_physics_present,
            reopened=True,
            definition_reopened=True,
        )

        engine_log = staging / "cfxpre_engine_error.log"
        if engine_log.is_file() and engine_log.stat().st_size:
            raise RuntimeError(f"CFX-Pre wrote an engine error log: {engine_log}")
        if engine_log.exists():
            try:
                _retry_windows_sharing_violation(engine_log.unlink)
            except OSError as cleanup_error:
                if getattr(cleanup_error, "winerror", None) != 32:
                    raise
        empty_log_names = list(_remove_empty_logs(staging.glob("*.log")))

        candidates = {
            path.name: path
            for path in staging.iterdir()
            if path.is_file()
        }
        manifest_path = output / f"cfx_manifest{condition_suffix}.json"
        manifest = _manifest_payload(
            resolved,
            process=process,
            validation_process=validation_process,
            validation=validation,
            output_files=tuple(sorted(candidates)),
            operating_condition=condition_details,
        )
        staged_manifest = staging / manifest_path.name
        _write_json(staged_manifest, manifest)
        candidates[manifest_path.name] = staged_manifest
        targets = {name: output / name for name in candidates}
        _preflight_publish(targets)
        output.mkdir(parents=True, exist_ok=True)
        for name in empty_log_names:
            try:
                _retry_windows_sharing_violation(
                    lambda path=output / name: path.unlink(missing_ok=True)
                )
            except OSError as cleanup_error:
                if getattr(cleanup_error, "winerror", None) != 32:
                    raise
        for name, source in candidates.items():
            target = output / name
            os.replace(source, target)
        try:
            _retry_windows_sharing_violation(lambda: shutil.rmtree(staging))
        except OSError as cleanup_error:
            if getattr(cleanup_error, "winerror", None) != 32:
                raise
        return CFXPreResult(
            request=resolved,
            output_root=output,
            case_path=output / case_path.name,
            definition_path=output / definition_path.name,
            build_session_path=output / build_session_path.name,
            reopen_session_path=output / reopen_session_path.name,
            validated_case_state_path=output / validated_case_state_path.name,
            validated_definition_state_path=output
            / validated_definition_state_path.name,
            manifest_path=manifest_path,
            process=process,
            validation_process=validation_process,
            validation=validation,
            reused=False,
        )
    except Exception as error:
        _write_json(
            staging / f"failure_manifest{condition_suffix}.json",
            {
                "schema_version": "cfx_pre_failure_manifest_v3",
                "case_id": cfx_case_id,
                "geometry_case_id": resolved.case_id,
                "condition_id": resolved.condition_id,
                "error_type": type(error).__name__,
                "error": str(error),
                "diagnostics_retained": True,
            },
        )
        diagnostics = staging
        if not output.exists():
            try:
                _retry_windows_sharing_violation(lambda: os.replace(staging, output))
            except Exception as diagnostics_error:
                error.add_note(
                    "diagnostic directory publication also failed: "
                    f"{diagnostics_error}"
                )
            else:
                diagnostics = output
        raise RuntimeError(
            f"CFX-Pre generation failed; diagnostics retained in {diagnostics.name}"
        ) from error


def build_cfx_case_id(geometry_case_id: str, condition_id: str = "design") -> str:
    """Build one CFX case ID from a geometry ID and operating-condition ID."""

    if not re.fullmatch(r"[A-Za-z0-9_-]+", geometry_case_id):
        raise ValueError(
            "geometry_case_id may contain only letters, digits, underscore, and hyphen"
        )
    if not re.fullmatch(r"[A-Za-z0-9-]+", condition_id):
        raise ValueError("condition_id may contain only letters, digits, and hyphen")
    if condition_id == "design":
        return geometry_case_id
    return f"{geometry_case_id}_{condition_id}"


def _retry_windows_sharing_violation(operation: Callable[[], None]) -> None:
    """Retry one filesystem operation while a Windows handle is being released."""

    for delay_seconds in _SHARING_VIOLATION_DELAYS_SECONDS:
        try:
            operation()
        except OSError as error:
            if getattr(error, "winerror", None) != 32:
                raise
        else:
            return
        time.sleep(delay_seconds)
    operation()


def _remove_empty_logs(paths: Iterable[Path]) -> tuple[str, ...]:
    """Remove successful zero-byte logs while retaining non-empty evidence."""

    removed: list[str] = []
    for path in paths:
        if not path.is_file() or path.stat().st_size != 0:
            continue
        removed.append(path.name)
        _retry_windows_sharing_violation(path.unlink)
    return tuple(removed)


def render_cfx_pre_session(
    *,
    template_path: Path,
    cgns_path: Path,
    ccl_template_path: Path,
    case_path: Path,
    definition_path: Path,
    mesh_units: str = "mm",
) -> str:
    """Render one case from the versioned CFX-Pre build template."""

    paths = [cgns_path, ccl_template_path, case_path, definition_path]
    encoded = [path.as_posix() for path in paths]
    return _render_pre_template(
        template_path,
        {
            "CGNS_PATH": encoded[0],
            "CCL_TEMPLATE_PATH": encoded[1],
            "CASE_PATH": encoded[2],
            "DEFINITION_PATH": encoded[3],
            "MESH_UNITS": mesh_units,
        },
    )


def render_cfx_reopen_session(
    *,
    template_path: Path,
    case_path: Path,
    definition_path: Path,
    validated_case_state_path: Path,
    validated_definition_state_path: Path,
) -> str:
    """Render one case from the versioned CFX/DEF reopen template."""

    case = case_path.as_posix()
    definition = definition_path.as_posix()
    case_state = validated_case_state_path.as_posix()
    definition_state = validated_definition_state_path.as_posix()
    rendered = _render_pre_template(
        template_path,
        {
            "CASE_PATH": case,
            "DEFINITION_PATH": definition,
            "VALIDATED_CASE_STATE_PATH": case_state,
            "VALIDATED_DEFINITION_STATE_PATH": definition_state,
        },
    )
    rendered = rendered.replace(
        f'> load filename="{case}", mode=automatic',
        f'> load filename="{case}", mode=cfx',
    )
    rendered = rendered.replace(
        f'> load filename="{definition}", mode=automatic',
        f'> load filename="{definition}", mode=def',
    )
    return rendered


def _render_pre_template(template_path: Path, values: Mapping[str, str]) -> str:
    """Replace all declared double-brace tokens and reject stale placeholders."""

    _require_nonempty(template_path, "CFX-Pre session template")
    text = template_path.read_text(encoding="utf-8-sig")
    declared = set(re.findall(r"\{\{([A-Z0-9_]+)\}\}", text))
    expected = set(values)
    if declared != expected:
        raise ValueError(
            f"CFX-Pre template tokens differ: missing={sorted(expected - declared)}, "
            f"unexpected={sorted(declared - expected)}"
        )
    for name, value in values.items():
        token = "{{" + name + "}}"
        if name.endswith("_PATH"):
            text = text.replace('"' + token + '"', token)
            # GTM 的 filename 参数按逗号分隔，外层引号会成为网格文件名内容。
            # load/writeCaseFile 等命令保留各自原有的路径引用方式。
            if name != "CGNS_PATH":
                value = '"' + value + '"'
        text = text.replace(token, value)
    if re.search(r"\{\{[A-Z0-9_]+\}\}", text):
        raise ValueError("CFX-Pre template contains unresolved tokens")
    text, version_count = re.subn(
        r"(?m)^(?P<prefix>\s*CFX Pre Version\s*=\s*)\d+(?:\.\d+)?\s*$",
        r"\g<prefix>21.2",
        text,
    )
    if version_count != 1:
        raise ValueError("CFX-Pre template must declare exactly one version")
    return text.rstrip() + "\n"


def assert_cfx_pre_batch_succeeded(stdout_path: Path, stderr_path: Path) -> None:
    """Reject CFX-Pre batch failures because its wrapper can still return exit code zero."""

    text = "\n".join(
        path.read_text(encoding="utf-8", errors="replace")
        for path in (stdout_path, stderr_path)
        if path.is_file()
    )
    lower = text.lower()
    errors = ("failed due to", "-- error --", "internal error detected")
    if any(token in lower for token in errors):
        raise RuntimeError("CFX-Pre batch log contains an application error")
    if "completed successfully" not in lower:
        raise RuntimeError("CFX-Pre batch log has no successful completion marker")


def inspect_cfx_state(
    path: str | Path,
    profile: CFXProfileV1,
    *,
    reopened: bool,
) -> CFXPreValidation:
    """Inspect profile-required objects and physics tokens in exported CCL text."""

    source = Path(path)
    _require_nonempty(source, "CFX CCL state")
    text = source.read_text(encoding="utf-8-sig", errors="replace")
    domains = tuple(
        dict.fromkeys(
            match.strip()
            for match in re.findall(r"^\s+DOMAIN:\s*([^\r\n]+)", text, re.MULTILINE)
        )
    )
    boundaries = tuple(
        dict.fromkeys(
            match.strip()
            for match in re.findall(r"^\s+BOUNDARY:\s*([^\r\n]+)", text, re.MULTILINE)
        )
    )
    interfaces = tuple(
        dict.fromkeys(
            match.strip()
            for match in re.findall(
                r"^\s+DOMAIN INTERFACE:\s*([^\r\n]+)", text, re.MULTILINE
            )
        )
    )
    return CFXPreValidation(
        domains=domains,
        boundaries=boundaries,
        interfaces=interfaces,
        required_locations_present=all(
            token in text for token in profile.validation.required_location_tokens
        ),
        required_physics_present=all(
            token in text for token in profile.validation.required_physics_tokens
        ),
        reopened=reopened,
    )


def _resolve_request(request: CFXPreRequest) -> CFXPreRequest:
    build_cfx_case_id(request.case_id, request.condition_id)
    executable = Path(request.executable).expanduser().resolve()
    cgns = Path(request.cgns_path).expanduser().resolve()
    template_root = Path(request.template_root).expanduser().resolve()
    output = validate_3d_output_path(request.output_root)
    _require_nonempty(executable, "CFX-Pre executable")
    _require_nonempty(cgns, "CGNS mesh")
    if not template_root.is_dir():
        raise FileNotFoundError(f"CFX template package does not exist: {template_root}")
    if cgns.suffix.lower() != ".cgns":
        raise ValueError("CFX-Pre mesh input must use .cgns")
    resolve_cfx_template_package(
        request.profile,
        template_root,
        _template_condition_id(request),
    )
    return CFXPreRequest(
        case_id=request.case_id,
        executable=executable,
        profile=request.profile,
        template_root=template_root,
        cgns_path=cgns,
        output_root=output,
        condition_id=request.condition_id,
        template_condition_id=request.template_condition_id,
        operating_condition=request.operating_condition,
    )


def _existing_result(request: CFXPreRequest) -> CFXPreResult | None:
    cfx_case_id = build_cfx_case_id(request.case_id, request.condition_id)
    condition_suffix = (
        "" if request.condition_id == "design" else f"_{request.condition_id}"
    )
    manifest_path = request.output_root / f"cfx_manifest{condition_suffix}.json"
    if not manifest_path.is_file():
        return None
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if (
        manifest.get("schema_version")
        not in {
            "cfx_pre_manifest_v3",
            "cfx_pre_case_manifest_v2",
        }
        or manifest.get("status") != "completed"
    ):
        raise FileExistsError(
            "existing CFX manifest is not a supported completed result"
        )
    if manifest.get("case_id") != cfx_case_id:
        raise FileExistsError(
            "existing CFX manifest belongs to a different CFX case ID"
        )
    if request.condition_id != "design" and (
        manifest.get("geometry_case_id") != request.case_id
        or manifest.get("condition_id") != request.condition_id
    ):
        raise FileExistsError("existing CFX manifest belongs to a different condition")
    if manifest.get("profile_id") != request.profile.profile_id:
        raise FileExistsError("existing CFX manifest belongs to a different profile")
    if manifest.get("schema_version") == "cfx_pre_manifest_v3" and (
        manifest.get("input") != _input_payload(request)
    ):
        raise FileExistsError("existing CFX manifest belongs to different inputs")
    prefix = cfx_case_id
    validated_case_state_path = (
        request.output_root / f"validated_case_state{condition_suffix}.ccl"
    )
    validated_definition_state_path = (
        request.output_root / f"validated_definition_state{condition_suffix}.ccl"
    )
    required_outputs = (
        request.output_root / f"{prefix}.cfx",
        request.output_root / f"{prefix}.def",
        request.output_root / f"cfxpre_build{condition_suffix}.pre",
        request.output_root / f"cfxpre_reopen{condition_suffix}.pre",
        validated_case_state_path,
        validated_definition_state_path,
    )
    for path in required_outputs:
        _require_nonempty(path, "existing CFX output")
    validation = inspect_cfx_state(
        validated_case_state_path,
        request.profile,
        reopened=True,
    )
    _require_complete_validation(
        validation,
        request.profile,
        "existing reopened CFX case",
    )
    definition_validation = inspect_cfx_state(
        validated_definition_state_path,
        request.profile,
        reopened=True,
    )
    _require_complete_validation(
        definition_validation,
        request.profile,
        "existing reopened CFX definition",
    )
    validation = CFXPreValidation(
        domains=validation.domains,
        boundaries=validation.boundaries,
        interfaces=validation.interfaces,
        required_locations_present=validation.required_locations_present,
        required_physics_present=validation.required_physics_present,
        reopened=True,
        definition_reopened=True,
    )
    return CFXPreResult(
        request=request,
        output_root=request.output_root,
        case_path=request.output_root / f"{prefix}.cfx",
        definition_path=request.output_root / f"{prefix}.def",
        build_session_path=request.output_root / f"cfxpre_build{condition_suffix}.pre",
        reopen_session_path=request.output_root
        / f"cfxpre_reopen{condition_suffix}.pre",
        validated_case_state_path=validated_case_state_path,
        validated_definition_state_path=validated_definition_state_path,
        manifest_path=manifest_path,
        process=None,
        validation_process=None,
        validation=validation,
        reused=True,
    )


def _require_complete_validation(
    validation: CFXPreValidation,
    profile: CFXProfileV1,
    label: str,
) -> None:
    missing_domains = set(profile.validation.required_domains) - set(validation.domains)
    missing_boundaries = set(profile.validation.required_boundaries) - set(
        validation.boundaries
    )
    missing_interfaces = set(profile.validation.required_interfaces) - set(
        validation.interfaces
    )
    failures: list[str] = []
    if missing_domains:
        failures.append(f"domains={sorted(missing_domains)}")
    if missing_boundaries:
        failures.append(f"boundaries={sorted(missing_boundaries)}")
    if missing_interfaces:
        failures.append(f"interfaces={sorted(missing_interfaces)}")
    if not validation.required_locations_present:
        failures.append("required locations")
    if not validation.required_physics_present:
        failures.append("required physics")
    if failures:
        raise ValueError(f"{label} is incomplete: " + "; ".join(failures))


def _manifest_payload(
    request: CFXPreRequest,
    *,
    process: ExternalProcessResult,
    validation_process: ExternalProcessResult,
    validation: CFXPreValidation,
    output_files: tuple[str, ...],
    operating_condition: Mapping[str, object],
) -> dict[str, object]:
    cfx_case_id = build_cfx_case_id(request.case_id, request.condition_id)
    return {
        "schema_version": "cfx_pre_manifest_v3",
        "case_id": cfx_case_id,
        "geometry_case_id": request.case_id,
        "condition_id": request.condition_id,
        "status": "completed",
        "adapter": "ansys_cfx_pre",
        "adapter_contract": "cfx_pre_adapter_v3",
        "executable_name": request.executable.name,
        "command_pattern": [
            "<executable>",
            "-batch",
            "<session.pre>",
        ],
        "profile_id": request.profile.profile_id,
        "mesh_units": request.profile.mesh_import.units,
        "logs_persisted": any(
            name.casefold().endswith(".log") for name in output_files
        ),
        "input": _input_payload(request),
        "operating_condition": dict(operating_condition),
        "build": {
            "returncode": process.returncode,
            "elapsed_seconds": process.elapsed_seconds,
        },
        "reopen_validation": {
            "returncode": validation_process.returncode,
            "elapsed_seconds": validation_process.elapsed_seconds,
            "domains": list(validation.domains),
            "boundaries": list(validation.boundaries),
            "interfaces": list(validation.interfaces),
            "required_locations_present": validation.required_locations_present,
            "required_physics_present": validation.required_physics_present,
            "reopened": validation.reopened,
            "definition_reopened": validation.definition_reopened,
        },
        "output_files": list(output_files),
    }


def _input_payload(request: CFXPreRequest) -> dict[str, object]:
    package = resolve_cfx_template_package(
        request.profile,
        request.template_root,
        _template_condition_id(request),
    )
    payload: dict[str, object] = {
        "cgns_artifact_name": request.cgns_path.name,
        "template_package": {
            "package_id": request.profile.template_package.package_id,
            "build_pre": package.build_pre_path.name,
            "reopen_pre": package.reopen_pre_path.name,
            "condition_ccl": package.ccl_path.name,
            "condition_id": package.condition_id,
        },
    }
    if request.operating_condition is not None:
        payload["operating_condition_overrides_si"] = (
            request.operating_condition.as_dict()
        )
    return payload


def _template_condition_id(request: CFXPreRequest) -> str:
    return request.template_condition_id or request.condition_id


_CEL_CONDITION_FIELDS = {
    "BCTtIn": ("inlet_total_temperature_k", "K"),
    "BCPtIn": ("inlet_total_pressure_pa", "Pa"),
    "BCPsOut": ("outlet_static_pressure_pa", "Pa"),
    "BCRotSpeed": ("rotation_speed_rpm", "rev min^-1"),
}


def prepare_cfx_condition_ccl(
    template_path: Path,
    destination_path: Path,
    overrides: CFXOperatingConditionOverrides | None,
) -> dict[str, object]:
    """Freeze one CCL copy and replace explicitly provided condition/control values."""

    _require_nonempty(template_path, "CFX CCL template")
    with template_path.open("r", encoding="utf-8", newline="") as handle:
        text = handle.read()
    values = overrides.as_dict() if overrides is not None else {}
    details: dict[str, object] = {}
    rendered = text
    for expression_name, (field_name, target_unit) in _CEL_CONDITION_FIELDS.items():
        pattern = re.compile(
            rf"^(?P<prefix>\s*{expression_name}\s*=\s*)"
            rf"(?P<value>[^\r\n]+)(?=\r?$)",
            re.MULTILINE,
        )
        matches = tuple(pattern.finditer(rendered))
        if len(matches) != 1:
            raise ValueError(
                f"CFX template must define {expression_name} exactly once; "
                f"found {len(matches)}"
            )
        template_expression = matches[0].group("value").strip()
        template_si = _condition_expression_to_si(
            template_expression,
            field_name=field_name,
        )
        override = values.get(field_name)
        final_si = template_si if override is None else float(override)
        if override is not None:
            replacement = (
                matches[0].group("prefix")
                + f"{_format_cel_number(final_si)} [{target_unit}]"
            )
            rendered = pattern.sub(lambda _match, value=replacement: value, rendered)
        details[field_name] = {
            "cel_expression": expression_name,
            "template_expression": template_expression,
            "template_si_value": template_si,
            "override_si_value": override,
            "final_si_value": final_si,
        }

    minimum_iterations = overrides.minimum_iterations if overrides is not None else None
    minimum_pattern = re.compile(
        r"^(?P<prefix>\s*Minimum Number of Iterations\s*=\s*)"
        r"(?P<value>\d+)(?=\s*(?:#.*)?\r?$)",
        re.MULTILINE,
    )
    minimum_matches = tuple(minimum_pattern.finditer(rendered))
    if len(minimum_matches) != 1:
        raise ValueError(
            "CFX template must define Minimum Number of Iterations exactly once; "
            f"found {len(minimum_matches)}"
        )
    template_minimum_iterations = int(minimum_matches[0].group("value"))
    if minimum_iterations is not None:
        replacement = minimum_matches[0].group("prefix") + str(minimum_iterations)
        rendered = minimum_pattern.sub(
            lambda _match, value=replacement: value,
            rendered,
        )
    minimum_iteration_details = {
        "template_value": template_minimum_iterations,
        "override_value": minimum_iterations,
        "final_value": (
            template_minimum_iterations
            if minimum_iterations is None
            else minimum_iterations
        ),
    }

    maximum_iterations = overrides.maximum_iterations if overrides is not None else None
    iteration_pattern = re.compile(
        r"^(?P<prefix>\s*Maximum Number of Iterations\s*=\s*)"
        r"(?P<value>\d+)(?=\s*(?:#.*)?\r?$)",
        re.MULTILINE,
    )
    iteration_matches = tuple(iteration_pattern.finditer(rendered))
    if len(iteration_matches) != 1:
        raise ValueError(
            "CFX template must define Maximum Number of Iterations exactly once; "
            f"found {len(iteration_matches)}"
        )
    template_iterations = int(iteration_matches[0].group("value"))
    if maximum_iterations is not None:
        replacement = iteration_matches[0].group("prefix") + str(maximum_iterations)
        rendered = iteration_pattern.sub(
            lambda _match, value=replacement: value,
            rendered,
        )
    iteration_details = {
        "template_value": template_iterations,
        "override_value": maximum_iterations,
        "final_value": (
            template_iterations if maximum_iterations is None else maximum_iterations
        ),
    }

    rendered, version_count = re.subn(
        r"(?m)^(?P<prefix>\s*Version\s*=\s*)\d+(?:\.\d+)?\s*$",
        r"\g<prefix>21.2",
        rendered,
    )
    if version_count != 1:
        raise ValueError("CFX CCL template must declare exactly one command-file version")

    destination_path.parent.mkdir(parents=True, exist_ok=True)
    with destination_path.open("w", encoding="utf-8", newline="") as handle:
        handle.write(rendered)
    return {
        "schema_version": "wp100_cfx_operating_condition_resolved_v1",
        "fields": details,
        "minimum_iterations": minimum_iteration_details,
        "maximum_iterations": iteration_details,
    }


def _condition_expression_to_si(expression: str, *, field_name: str) -> float:
    match = re.fullmatch(
        r"\s*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?)\s*" r"\[([^\]]+)\]\s*",
        expression,
    )
    if match is None:
        raise ValueError(f"unsupported CFX condition expression: {expression!r}")
    value = float(match.group(1))
    unit = " ".join(match.group(2).split()).lower()
    if field_name in {"inlet_total_pressure_pa", "outlet_static_pressure_pa"}:
        factors = {"pa": 1.0, "kpa": 1_000.0, "atm": 101_325.0}
    elif field_name == "inlet_total_temperature_k":
        factors = {"k": 1.0}
    else:
        factors = {"rev min^-1": 1.0, "rpm": 1.0}
    if unit not in factors:
        raise ValueError(f"unsupported unit for {field_name}: {match.group(2)!r}")
    result = value * factors[unit]
    if not math.isfinite(result) or result <= 0.0:
        raise ValueError(
            f"template CFX condition {field_name} must be finite and positive"
        )
    return result


def _format_cel_number(value: float) -> str:
    return format(value, ".15g")


def _preflight_publish(targets: Mapping[str, Path]) -> None:
    existing = [target for target in targets.values() if target.exists()]
    if existing:
        raise FileExistsError(
            "refusing to replace existing CFX outputs: "
            + ", ".join(str(path) for path in existing)
        )


def _require_nonempty(path: Path, label: str) -> None:
    if not path.is_file():
        raise FileNotFoundError(f"{label} does not exist: {path}")
    if path.stat().st_size == 0:
        raise ValueError(f"{label} is empty: {path}")


def _write_json(path: Path, payload: Mapping[str, object]) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
        newline="\n",
    )
