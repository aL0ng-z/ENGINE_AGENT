"""NUMECA IGG/AutoGrid adapter shared by single-case and batch workflows."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
from typing import Mapping

from engine_agent.engineering.turbine.cfd.mesh_profile import (
    MeshBoundaryRequirementV1,
    MeshProfileV1,
    resolve_mesh_template_package,
)
from engine_agent.engineering.turbine.runner import ExternalProcessResult, run_external_process
from engine_agent.engineering.turbine.geometry3d.output_paths import validate_3d_output_path


_ADAPTER_CONTRACT = "autogrid_adapter_v5"
_MESH_MANIFEST_SCHEMA = "autogrid_mesh_manifest_v5"


@dataclass(frozen=True)
class AutoGridRequest:
    case_id: str
    executable: Path
    geomturbo_path: Path
    template_root: Path
    profile: MeshProfileV1
    output_root: Path
    replace: bool = False


@dataclass(frozen=True)
class AutoGridRowQuality:
    name: str
    point_count: int | None


@dataclass(frozen=True)
class AutoGridQuality:
    mesh_valid: bool
    negative_cells: int
    point_count: int
    row_count: int
    rows: tuple[AutoGridRowQuality, ...]
    boundary_identifiers: tuple[str, ...]

    @property
    def row_names(self) -> tuple[str, ...]:
        return tuple(row.name for row in self.rows)

    @property
    def row_point_counts(self) -> dict[str, int | None]:
        return {row.name: row.point_count for row in self.rows}


@dataclass(frozen=True)
class AutoGridValidationCheck:
    check_id: str
    passed: bool
    expected: str
    actual: str


@dataclass(frozen=True)
class AutoGridValidation:
    checks: tuple[AutoGridValidationCheck, ...]

    @property
    def passed(self) -> bool:
        return all(check.passed for check in self.checks)

    @property
    def failures(self) -> tuple[AutoGridValidationCheck, ...]:
        return tuple(check for check in self.checks if not check.passed)


@dataclass(frozen=True)
class AutoGridResult:
    request: AutoGridRequest
    output_root: Path
    project_path: Path
    mesh_path: Path
    cgns_path: Path
    bcs_path: Path
    quality_report_path: Path
    manifest_path: Path
    process: ExternalProcessResult | None
    quality: AutoGridQuality
    validation: AutoGridValidation
    reused: bool


def generate_autogrid_mesh(request: AutoGridRequest) -> AutoGridResult:
    """Generate and profile-validate one AutoGrid project, mesh, and CGNS export."""

    resolved = _resolve_request(request)
    templates = resolve_mesh_template_package(
        resolved.profile,
        resolved.template_root,
    )
    existing = _existing_result(resolved)
    if existing is not None:
        return existing
    output = resolved.output_root
    output.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(
        tempfile.mkdtemp(dir=output.parent, prefix=f".{resolved.case_id}.autogrid.")
    )
    try:
        prefix = resolved.case_id
        template_bundle = staging / "template_bundle"
        template_bundle.mkdir()
        staged_template = template_bundle / templates.trb_path.name
        staged_template_geometry = template_bundle / (
            templates.trb_path.stem + ".geomTurbo"
        )
        staged_reference_mesh = template_bundle / (templates.trb_path.stem + ".igg")
        shutil.copyfile(templates.trb_path, staged_template)
        # Keep the frozen three-file template bundle internally consistent while
        # it is opened. The current case geometry is then imported explicitly before
        # regenerating flow paths, topology, B2B grids, and the 3D grid for every row.
        shutil.copyfile(templates.reference_geomturbo_path, staged_template_geometry)
        shutil.copyfile(templates.reference_igg_path, staged_reference_mesh)
        script_path = staging / "autogrid_batch.py"
        project_path = staging / f"{prefix}.trb"
        mesh_path = staging / f"{prefix}.igg"
        cgns_path = staging / f"{prefix}.cgns"
        script_path.write_text(
            render_autogrid_script(
                geomturbo_path=resolved.geomturbo_path,
                template_path=staged_template,
                project_path=project_path,
                mesh_path=mesh_path,
            ),
            encoding="utf-8",
            newline="\n",
        )
        stdout_path = staging / "autogrid.stdout.log"
        stderr_path = staging / "autogrid.stderr.log"
        process = run_external_process(
            resolved.executable,
            ("-autoGrid5", "-batch", "-script", str(script_path)),
            working_directory=staging,
            stdout_path=stdout_path,
            stderr_path=stderr_path,
            timeout_seconds=resolved.profile.execution.timeout_seconds,
        )
        bcs_path = staging / f"{prefix}.bcs"
        quality_report_path = staging / f"{prefix}.qualityReport"
        required = (project_path, mesh_path, cgns_path, bcs_path, quality_report_path)
        for path in required:
            _require_nonempty(path, "AutoGrid output")
        quality = inspect_autogrid_outputs(quality_report_path, bcs_path)
        validation = validate_autogrid_quality(quality, resolved.profile)
        if not validation.passed:
            failures = "; ".join(
                f"{check.check_id}: expected {check.expected}, got {check.actual}"
                for check in validation.failures
            )
            raise ValueError(f"AutoGrid mesh failed profile validation: {failures}")

        for path in (stdout_path, stderr_path):
            if path.is_file() and path.stat().st_size == 0:
                path.unlink()
        durable_files = (*required, stdout_path, stderr_path)
        manifest = _manifest_payload(
            resolved,
            process=process,
            quality=quality,
            validation=validation,
            output_files=tuple(
                sorted(path.name for path in durable_files if path.is_file())
            ),
        )
        manifest_path = staging / "mesh_manifest.json"
        _write_json(manifest_path, manifest)
        shutil.rmtree(template_bundle)
        script_path.unlink()
        _publish_success(staging, output, replace=resolved.replace)
        return AutoGridResult(
            request=resolved,
            output_root=output,
            project_path=output / project_path.name,
            mesh_path=output / mesh_path.name,
            cgns_path=output / cgns_path.name,
            bcs_path=output / bcs_path.name,
            quality_report_path=output / quality_report_path.name,
            manifest_path=output / manifest_path.name,
            process=process,
            quality=quality,
            validation=validation,
            reused=False,
        )
    except Exception as error:
        failure_manifest = {
            "schema_version": "autogrid_failure_manifest_v5",
            "case_id": resolved.case_id,
            "status": "failed",
            "adapter_contract": _ADAPTER_CONTRACT,
            "profile_id": resolved.profile.profile_id,
            "input": _input_payload(resolved),
            "error_type": type(error).__name__,
            "error": _portable_error_message(error, resolved, staging),
            "diagnostic_files": sorted(
                path.relative_to(staging).as_posix()
                for path in staging.rglob("*")
                if path.is_file()
            ),
        }
        _write_json(staging / "failure_manifest.json", failure_manifest)
        diagnostics = _publish_failure(
            staging,
            output,
            replace=resolved.replace,
        )
        raise RuntimeError(
            f"AutoGrid generation failed; diagnostics retained at {diagnostics}"
        ) from error


def render_autogrid_script(
    *,
    geomturbo_path: Path,
    template_path: Path,
    project_path: Path,
    mesh_path: Path,
) -> str:
    """Render the AutoGrid 5 Python-2-compatible batch script."""

    paths = [geomturbo_path, template_path, project_path, mesh_path]
    encoded = [json.dumps(path.resolve().as_posix()) for path in paths]
    return "\n".join(
        (
            "igg_script_version(1)",
            'set_preference("CGNS_patch_info_saving", 1)',
            'set_preference("CGNS_patch_info_saving_ansys", 1)',
            'set_preference("Export_short_family_names", 0)',
            'set_preference("Blade_pressure_suction_sides_family_name", 0)',
            f"a5_open_template({encoded[1]})",
            f"a5_import_and_replace_geometry_file({encoded[0]})",
            "row_ids = range(1, a5_get_row_number() + 1)",
            "def require_success(stage, result):",
            '    print "AUTOGRID_STAGE", stage, result',
            "    if not result[0]:",
            '        raise RuntimeError(stage + " failed: " + result[1])',
            'require_success("flow_paths", a5_generate_flow_paths_rows(row_ids))',
            'require_success("initialize_topology", '
            'a5_initialize_topology_rows(row_ids, 50.0))',
            'require_success("b2b", a5_generate_b2b_rows(row_ids, 50.0))',
            'require_success("mesh_3d", a5_generate_3d('
            '[row(row_id) for row_id in row_ids]))',
            f"a5_save_project({encoded[2]})",
            # a5_save_mesh writes the IGG plus its CFX-ready CGNS/BCS sidecars.
            # Pin its naming preferences so a clean Windows user profile still
            # writes stator/rotor family names expected by the frozen CFX CCL.
            f"a5_save_mesh({encoded[3]})",
            "",
        )
    )


def inspect_autogrid_outputs(
    quality_report_path: str | Path,
    bcs_path: str | Path,
) -> AutoGridQuality:
    """Parse AutoGrid quality and boundary outputs without project assumptions."""

    quality_path = Path(quality_report_path)
    boundary_path = Path(bcs_path)
    _require_nonempty(quality_path, "AutoGrid quality report")
    _require_nonempty(boundary_path, "AutoGrid boundary file")
    report = quality_path.read_text(encoding="utf-8", errors="replace")
    boundaries = boundary_path.read_text(encoding="utf-8", errors="replace")
    point_match = re.search(r"NUMBER OF POINTS\s+(\d+)", report, flags=re.IGNORECASE)
    row_match = re.search(r"NUMBER OF ROWS\s+(\d+)", report, flags=re.IGNORECASE)
    project_info_match = re.search(
        r"NI_BEGIN PROJECT_INFO(.*?)NI_END PROJECT_INFO",
        report,
        flags=re.IGNORECASE | re.DOTALL,
    )
    project_info = project_info_match.group(1) if project_info_match else report
    rows: list[AutoGridRowQuality] = []
    for match in re.finditer(
        r"ROW NAME:\s*([^\r\n]+)(.*?)(?=ROW NAME:|\Z)",
        project_info,
        flags=re.IGNORECASE | re.DOTALL,
    ):
        name = match.group(1).strip().lower()
        row_points = re.search(
            r"NUMBER OF POINTS\s+(\d+)",
            match.group(2),
            flags=re.IGNORECASE,
        )
        rows.append(
            AutoGridRowQuality(
                name=name,
                point_count=int(row_points.group(1)) if row_points else None,
            )
        )
    negative_matches = re.findall(
        r"NEGATIVE_CELLS\s+(\d+)", report, flags=re.IGNORECASE
    )
    if negative_matches:
        negative_cells = max(int(value) for value in negative_matches)
    elif re.search(r"\bNo Negative Cell(?:s)?\b", report, flags=re.IGNORECASE):
        negative_cells = 0
    else:
        negative_cells = -1
    identifiers = tuple(
        dict.fromkeys(
            token.lower()
            for token in re.findall(r"[A-Za-z][A-Za-z0-9_()\-]*", boundaries)
        )
    )
    return AutoGridQuality(
        mesh_valid=bool(
            re.search(r"Mesh Validity\s*:\s*OK", report, flags=re.IGNORECASE)
        ),
        negative_cells=negative_cells,
        point_count=int(point_match.group(1)) if point_match else 0,
        row_count=int(row_match.group(1)) if row_match else len(rows),
        rows=tuple(rows),
        boundary_identifiers=identifiers,
    )


def validate_autogrid_quality(
    quality: AutoGridQuality,
    profile: MeshProfileV1,
) -> AutoGridValidation:
    """Evaluate parsed AutoGrid outputs against one mesh profile."""

    rules = profile.validation
    checks: list[AutoGridValidationCheck] = []
    if rules.require_mesh_valid:
        checks.append(
            AutoGridValidationCheck(
                check_id="mesh_valid",
                passed=quality.mesh_valid,
                expected="true",
                actual=str(quality.mesh_valid).lower(),
            )
        )
    checks.append(
        AutoGridValidationCheck(
            check_id="negative_cells",
            passed=0 <= quality.negative_cells <= rules.max_negative_cells,
            expected=f"<= {rules.max_negative_cells}",
            actual=str(quality.negative_cells),
        )
    )
    if rules.expected_total_points is not None:
        checks.append(
            AutoGridValidationCheck(
                check_id="total_points",
                passed=quality.point_count == rules.expected_total_points,
                expected=str(rules.expected_total_points),
                actual=str(quality.point_count),
            )
        )
    expected_names = tuple(row.name for row in rules.expected_rows)
    checks.append(
        AutoGridValidationCheck(
            check_id="row_count",
            passed=quality.row_count == len(expected_names),
            expected=str(len(expected_names)),
            actual=str(quality.row_count),
        )
    )
    checks.append(
        AutoGridValidationCheck(
            check_id="row_names",
            passed=set(quality.row_names) == set(expected_names),
            expected=",".join(expected_names),
            actual=",".join(quality.row_names),
        )
    )
    actual_points = quality.row_point_counts
    for row in rules.expected_rows:
        if row.expected_point_count is None:
            continue
        actual = actual_points.get(row.name)
        checks.append(
            AutoGridValidationCheck(
                check_id=f"row_points.{row.name}",
                passed=actual == row.expected_point_count,
                expected=str(row.expected_point_count),
                actual=str(actual),
            )
        )
    for requirement in rules.boundary_requirements:
        matched = _boundary_requirement_matches(
            requirement,
            quality.boundary_identifiers,
        )
        checks.append(
            AutoGridValidationCheck(
                check_id=f"boundary.{requirement.requirement_id}",
                passed=matched,
                expected=_boundary_expectation(requirement),
                actual="matched" if matched else "missing",
            )
        )
    return AutoGridValidation(checks=tuple(checks))


def _boundary_requirement_matches(
    requirement: MeshBoundaryRequirementV1,
    identifiers: tuple[str, ...],
) -> bool:
    def contains(token: str) -> bool:
        return any(token in identifier for identifier in identifiers)

    return all(contains(token) for token in requirement.all_of) and (
        not requirement.any_of
        or any(contains(token) for token in requirement.any_of)
    )


def _boundary_expectation(requirement: MeshBoundaryRequirementV1) -> str:
    parts: list[str] = []
    if requirement.all_of:
        parts.append("all(" + ",".join(requirement.all_of) + ")")
    if requirement.any_of:
        parts.append("any(" + ",".join(requirement.any_of) + ")")
    return " + ".join(parts)


def _resolve_request(request: AutoGridRequest) -> AutoGridRequest:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", request.case_id):
        raise ValueError("case_id may contain only letters, digits, underscore, and hyphen")
    executable = Path(request.executable).expanduser().resolve()
    geomturbo = Path(request.geomturbo_path).expanduser().resolve()
    template_root = Path(request.template_root).expanduser().resolve()
    output = validate_3d_output_path(request.output_root)
    _require_nonempty(executable, "NUMECA IGG executable")
    _require_nonempty(geomturbo, "geomTurbo input")
    if geomturbo.suffix.lower() != ".geomturbo":
        raise ValueError("AutoGrid geometry input must use .geomTurbo")
    if not template_root.is_dir():
        raise FileNotFoundError(
            f"AutoGrid template package does not exist: {template_root}"
        )
    return AutoGridRequest(
        case_id=request.case_id,
        executable=executable,
        geomturbo_path=geomturbo,
        template_root=template_root,
        profile=request.profile,
        output_root=output,
        replace=request.replace,
    )


def _existing_result(
    request: AutoGridRequest,
) -> AutoGridResult | None:
    manifest_path = request.output_root / "mesh_manifest.json"
    if not request.output_root.exists():
        return None
    if request.replace:
        return None
    if not request.output_root.is_dir() or not manifest_path.is_file():
        raise FileExistsError(
            "existing AutoGrid output has no supported completed manifest; "
            "use replace=True or choose another output root"
        )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if (
        manifest.get("schema_version") != _MESH_MANIFEST_SCHEMA
        or manifest.get("adapter_contract") != _ADAPTER_CONTRACT
        or manifest.get("status") != "completed"
    ):
        raise FileExistsError(
            "existing AutoGrid output was not generated by the current safe "
            "batch adapter; "
            "use replace=True or choose another output root"
        )
    if _input_identity(manifest.get("input")) != _input_identity(
        _input_payload(request)
    ):
        raise FileExistsError("existing AutoGrid manifest belongs to different inputs")
    prefix = request.case_id
    required = tuple(
        request.output_root / f"{prefix}{suffix}"
        for suffix in (".trb", ".igg", ".cgns", ".bcs", ".qualityReport")
    )
    for path in required:
        _require_nonempty(path, "existing AutoGrid output")
    quality_report = request.output_root / f"{prefix}.qualityReport"
    bcs = request.output_root / f"{prefix}.bcs"
    quality = inspect_autogrid_outputs(quality_report, bcs)
    validation = validate_autogrid_quality(quality, request.profile)
    if not validation.passed:
        raise ValueError("existing AutoGrid output failed current profile validation")
    return AutoGridResult(
        request=request,
        output_root=request.output_root,
        project_path=request.output_root / f"{prefix}.trb",
        mesh_path=request.output_root / f"{prefix}.igg",
        cgns_path=request.output_root / f"{prefix}.cgns",
        bcs_path=bcs,
        quality_report_path=quality_report,
        manifest_path=manifest_path,
        process=None,
        quality=quality,
        validation=validation,
        reused=True,
    )


def _manifest_payload(
    request: AutoGridRequest,
    *,
    process: ExternalProcessResult,
    quality: AutoGridQuality,
    validation: AutoGridValidation,
    output_files: tuple[str, ...],
) -> dict[str, object]:
    return {
        "schema_version": _MESH_MANIFEST_SCHEMA,
        "case_id": request.case_id,
        "status": "completed",
        "adapter": "numeca_igg_autogrid5",
        "adapter_contract": _ADAPTER_CONTRACT,
        "profile_id": request.profile.profile_id,
        "executable_name": request.executable.name,
        "command_pattern": [
            "<executable>",
            "-autoGrid5",
            "-batch",
            "-script",
            "<attempt_root>/autogrid_batch.py",
        ],
        "returncode": process.returncode,
        "elapsed_seconds": process.elapsed_seconds,
        "input": _input_payload(request),
        "quality": {
            "mesh_valid": quality.mesh_valid,
            "negative_cells": quality.negative_cells,
            "point_count": quality.point_count,
            "row_count": quality.row_count,
            "rows": [
                {"name": row.name, "point_count": row.point_count}
                for row in quality.rows
            ],
        },
        "validation": {
            "passed": validation.passed,
            "checks": [
                {
                    "check_id": check.check_id,
                    "passed": check.passed,
                    "expected": check.expected,
                    "actual": check.actual,
                }
                for check in validation.checks
            ],
        },
        "output_files": list(output_files),
    }


def _input_payload(
    request: AutoGridRequest,
) -> dict[str, object]:
    package = request.profile.template_package
    return {
        "adapter_contract": _ADAPTER_CONTRACT,
        "case_id": request.case_id,
        "geomturbo": {
            "artifact_name": request.geomturbo_path.name,
            "sha256": _sha256(request.geomturbo_path),
            "geometry_application": "explicit_full_replace_after_template",
        },
        "template_package": {
            "package_id": package.package_id,
            "files": sorted(
                (
                    package.trb.relative_path,
                    package.reference_igg.relative_path,
                    package.reference_geomturbo.relative_path,
                )
            ),
        },
    }


def _input_identity(payload: object) -> tuple[object, ...] | None:
    if not isinstance(payload, Mapping):
        return None
    geomturbo = payload.get("geomturbo")
    template_package = payload.get("template_package")
    if not isinstance(geomturbo, Mapping) or not isinstance(template_package, Mapping):
        return None
    files = template_package.get("files")
    if isinstance(files, Mapping):
        file_names = tuple(sorted(str(name) for name in files))
    elif isinstance(files, list):
        file_names = tuple(sorted(str(name) for name in files))
    else:
        return None
    return (
        payload.get("adapter_contract"),
        payload.get("case_id"),
        geomturbo.get("artifact_name"),
        geomturbo.get("sha256"),
        geomturbo.get("geometry_application"),
        template_package.get("package_id"),
        file_names,
    )


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _publish_success(staging: Path, output: Path, *, replace: bool) -> None:
    if not output.exists():
        os.replace(staging, output)
        return
    if not replace:
        raise FileExistsError(f"AutoGrid output already exists: {output}")
    if not output.is_dir():
        raise FileExistsError(f"AutoGrid output is not a directory: {output}")
    candidates = {path.name: path for path in staging.iterdir() if path.is_file()}
    for name, source in candidates.items():
        os.replace(source, output / name)
    shutil.rmtree(staging)


def _publish_failure(staging: Path, output: Path, *, replace: bool) -> Path:
    if not output.exists():
        os.replace(staging, output)
        return output
    if replace and output.is_dir():
        for source in staging.iterdir():
            destination = output / source.name
            if destination.is_dir():
                shutil.rmtree(destination)
            elif destination.exists():
                destination.unlink()
            os.replace(source, destination)
        shutil.rmtree(staging)
        return output
    suffix = staging.name.rsplit(".", 1)[-1]
    destination = output.parent / f"{output.name}.failed.{suffix}"
    os.replace(staging, destination)
    return destination


def _portable_error_message(
    error: Exception,
    request: AutoGridRequest,
    staging: Path,
) -> str:
    message = str(error)
    replacements = (
        (staging, "<attempt_root>"),
        (request.executable, f"<executable>/{request.executable.name}"),
        (request.geomturbo_path, f"<geomturbo>/{request.geomturbo_path.name}"),
        (request.template_root, "<template_root>"),
        (request.output_root, "<output_root>"),
    )
    for path, replacement in replacements:
        message = message.replace(str(path), replacement)
        message = message.replace(path.as_posix(), replacement)
    return message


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
