#!/usr/bin/env python3
"""Inspect or explicitly run controlled external-engineering acceptance checks.

``inspect`` is read-only unless ``--write`` is supplied.  ``run`` never
constructs solver commands: an operator must provide a complete, reviewed JSON
command specification and acknowledge commercial-software execution.
"""

from __future__ import annotations

import argparse
import base64
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from typing import Any, Callable, Mapping, Protocol, Sequence

if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from engine_agent.engineering.compressor.paths import CompressorPaths
from engine_agent.platform.process import CommandResult, CommandRunner, CommandSpec
from engine_agent.platform.settings import Settings
from engine_agent.engineering.compressor.contracts import (
    BLADE_PARAMETER_SPECS,
    validate_blade_parameters,
)

SCHEMA_VERSION = 3
COMMAND_SPEC_SCHEMA_VERSION = 2
GOLDEN_SCHEMA_VERSION = 2
CHAINS = (
    "geometry",
    "numeca",
    "cfx-pre",
    "cfx-solve",
    "cfx-post",
    "cfx-stop",
    "structural",
    "full-chain",
)
ACCEPTANCE_MODES = (
    "component",
    "full-chain",
)
MODEL_SUFFIXES = frozenset({".pth", ".pt", ".npy", ".npz", ".csv", ".json"})
REQUIRED_MODEL_ASSETS = (
    "best_hyperparameters.json",
    "best_model_in_validation.pth",
    "design_parameters_results_delivery.csv",
    "fm_cfg.pth",
    "model_input_parameter_ranges.csv",
)
REQUIRED_CFX_SEED_ASSETS = (
    "WP100_Comp_170W.trb",
    "WP100_Comp_base.def",
    "initial.res",
    "centrifugal_template.ccl",
    "performance.cse",
    "whole_flowpath_multispan.cse",
)
GEOMETRY_EXECUTABLES = ("blade3d_cen.exe",)
REQUIRED_GEOMETRY_ASSETS = (
    *GEOMETRY_EXECUTABLES,
    "design_para2d_span.json",
    "design3d_input.json",
    "filtered_hub_casing.json",
    "flowpath_geom.json",
    "project_id.json",
    "row_basic.json",
    "WP100_comp.geomTurbo",
    "WP100_impeller_template.geomTurbo",
    "matlab_runtime/installer/MyAppInstaller_mcr.exe",
)
STRUCTURAL_EXECUTABLES = (
    "Blade_DTrans.exe",
    "Blade_mesh.exe",
    "Solve_3D20.exe",
)
REQUIRED_STRUCTURAL_ASSETS = (
    *STRUCTURAL_EXECUTABLES,
    "Bladename.dat",
    "libiomp5md.dll",
    "MeshPar.dat",
    "strBC.dat",
    "strmat.dat",
    "TBc.dat",
    "Tmat.dat",
    "WP100_comp.geomTurbo",
)
# 2026-07-16 排查证实：EXE 存在性体检查不出许可层故障（NX 主机名不匹配、
# NUMECA vendor daemon 抢占 ANSYS lmgrd 端口）。以下默认值可用环境变量覆盖。
DEFAULT_LICENSE_SERVICES = (
    "ANSYS, Inc. License Manager CVD",
    "NUMECA Licence Server",
)
DEFAULT_ANSYS_LICENSE_PORT = 1055
DEFAULT_SIEMENS_LICENSE_FILE = r"C:\Program Files\Siemens\PLMLicenseServer\splm6.lic"


class ValidationRefused(RuntimeError):
    """A commercial run failed a mandatory preflight condition."""


class Runner(Protocol):
    def run(self, spec: CommandSpec) -> CommandResult: ...


@dataclass(frozen=True, slots=True)
class RunRequest:
    chain: str
    case: Path
    golden: Path
    license_evidence: Path
    command_spec: Path
    output: Path
    timeout_seconds: float
    acknowledge_commercial_software: bool = False
    acceptance_mode: str = "component"


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    before = path.stat()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise RuntimeError(f"file changed while hashing: {path}")
    return digest.hexdigest()


def _text_sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _is_sha256(value: Any) -> bool:
    return bool(
        isinstance(value, str)
        and len(value) == 64
        and value == value.lower()
        and all(character in "0123456789abcdef" for character in value)
    )


def _hash_path(path: Path) -> dict[str, Any]:
    expanded = path.expanduser()
    if expanded.is_symlink():
        raise ValidationRefused(f"symlink evidence path is not allowed: {expanded}")
    resolved = expanded.resolve()
    if resolved.is_file():
        return {
            "kind": "file",
            "path": str(resolved),
            "size": resolved.stat().st_size,
            "sha256": _sha256_file(resolved),
        }
    if not resolved.is_dir():
        raise ValidationRefused(f"required evidence path does not exist: {resolved}")

    entries = []
    combined = hashlib.sha256()
    for root, directories, filenames in os.walk(resolved, followlinks=False):
        root_path = Path(root)
        symlink_directories = [
            root_path / name for name in directories if (root_path / name).is_symlink()
        ]
        if symlink_directories:
            raise ValidationRefused(
                f"symlink evidence entry is not allowed: {symlink_directories[0]}"
            )
        directories[:] = sorted(name for name in directories if not (root_path / name).is_symlink())
        for name in sorted(filenames):
            candidate = root_path / name
            if candidate.is_symlink():
                raise ValidationRefused(f"symlink evidence entry is not allowed: {candidate}")
            if not candidate.is_file():
                continue
            relative = candidate.relative_to(resolved).as_posix()
            digest = _sha256_file(candidate)
            size = candidate.stat().st_size
            entries.append({"path": relative, "size": size, "sha256": digest})
            combined.update(relative.encode("utf-8"))
            combined.update(b"\0")
            combined.update(str(size).encode("ascii"))
            combined.update(b"\0")
            combined.update(digest.encode("ascii"))
            combined.update(b"\n")
    return {
        "kind": "directory",
        "path": str(resolved),
        "file_count": len(entries),
        "sha256": combined.hexdigest(),
        "files": entries,
    }


def _check_input_integrity(
    stage: str,
    baselines: Mapping[str, tuple[Path, Mapping[str, Any]]],
) -> dict[str, Any]:
    records: dict[str, Any] = {}
    succeeded = True
    for label, (path, baseline) in baselines.items():
        try:
            actual = _hash_path(path)
            unchanged = actual == baseline
            record = {
                "expected_sha256": baseline.get("sha256"),
                "actual_sha256": actual.get("sha256"),
                "unchanged": unchanged,
            }
        except (OSError, RuntimeError, ValidationRefused) as exc:
            unchanged = False
            record = {
                "expected_sha256": baseline.get("sha256"),
                "actual_sha256": None,
                "unchanged": False,
                "error": f"{type(exc).__name__}: {exc}",
            }
        records[label] = record
        succeeded = succeeded and unchanged
    return {"stage": stage, "success": succeeded, "inputs": records}


def _inventory(root: Path, predicate: Callable[[Path], bool]) -> dict[str, Any]:
    resolved = root.expanduser().resolve()
    files = []
    if resolved.is_dir():
        for walk_root, directories, filenames in os.walk(resolved, followlinks=False):
            root_path = Path(walk_root)
            directories[:] = sorted(
                name for name in directories if not (root_path / name).is_symlink()
            )
            for name in sorted(filenames):
                candidate = root_path / name
                if candidate.is_symlink() or not candidate.is_file() or not predicate(candidate):
                    continue
                try:
                    digest = _sha256_file(candidate)
                    error = None
                except (OSError, RuntimeError) as exc:
                    digest = None
                    error = str(exc)
                record = {
                    "path": candidate.relative_to(resolved).as_posix(),
                    "size": candidate.stat().st_size,
                    "sha256": digest,
                }
                if error is not None:
                    record["error"] = error
                files.append(record)
    files.sort(key=lambda item: item["path"])
    return {"root": str(resolved), "exists": resolved.is_dir(), "files": files}


def _parse_required_assets(
    environ: Mapping[str, str],
    variable: str,
    defaults: Sequence[str],
) -> tuple[str, ...]:
    """Return a complete, explicitly configured relative-path asset set.

    Overrides use a JSON string array so Windows drive separators, whitespace,
    and filenames containing commas are never parsed ambiguously.
    """

    raw = environ.get(variable)
    if raw is None or not raw.strip():
        return tuple(defaults)
    try:
        values = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValidationRefused(f"{variable} must be a JSON string array") from exc
    if (
        not isinstance(values, list)
        or not values
        or any(not isinstance(value, str) or not value.strip() for value in values)
    ):
        raise ValidationRefused(f"{variable} must be a non-empty JSON string array")

    normalized: list[str] = []
    for value in values:
        candidate = Path(value)
        if candidate.is_absolute() or ".." in candidate.parts:
            raise ValidationRefused(
                f"{variable} entries must be relative paths without '..': {value!r}"
            )
        canonical = candidate.as_posix()
        if canonical in normalized:
            raise ValidationRefused(f"{variable} contains duplicate entry: {value!r}")
        normalized.append(canonical)
    return tuple(normalized)


def _require_inventory_files(
    inventory: Mapping[str, Any],
    required_files: Sequence[str],
) -> dict[str, Any]:
    records = {record["path"]: record for record in inventory["files"]}
    required = list(required_files)
    missing = [name for name in required if name not in records]
    unreadable = [
        name
        for name in required
        if name in records and (records[name].get("sha256") is None or records[name].get("error"))
    ]
    return {
        **inventory,
        "required_files": required,
        "missing_required_files": missing,
        "unreadable_required_files": unreadable,
        "complete": bool(inventory["exists"] and not missing and not unreadable),
    }


def _resolve_executable(
    configured: str | os.PathLike[str] | None,
    *,
    project_root: Path,
    which: Callable[[str], str | None],
) -> dict[str, Any]:
    if configured is None or not str(configured).strip():
        return {
            "configured": None,
            "resolved": None,
            "available": False,
            "sha256": None,
            "reason": "not configured",
        }
    raw = os.fspath(configured).strip()
    candidate = Path(raw).expanduser()
    has_separator = any(separator and separator in raw for separator in (os.sep, os.altsep))
    if candidate.is_absolute() or has_separator:
        if not candidate.is_absolute():
            candidate = project_root / candidate
        resolved_value = str(candidate.resolve())
    else:
        resolved_value = which(raw)
    resolved = Path(resolved_value).resolve() if resolved_value else None
    is_file = resolved is not None and resolved.is_file()
    executable = bool(is_file and (os.name == "nt" or os.access(resolved, os.X_OK)))
    return {
        "configured": raw,
        "resolved": str(resolved) if resolved is not None else None,
        "available": executable,
        "sha256": _sha256_file(resolved) if executable else None,
        "reason": None if executable else "executable file not found or not runnable",
    }


def _license_service_names(environ: Mapping[str, str]) -> tuple[tuple[str, ...], str | None]:
    raw = environ.get("ENGINE_AGENT_LICENSE_SERVICES")
    if raw is None or not raw.strip():
        return DEFAULT_LICENSE_SERVICES, None
    try:
        values = json.loads(raw)
    except json.JSONDecodeError as exc:
        return DEFAULT_LICENSE_SERVICES, f"ENGINE_AGENT_LICENSE_SERVICES 不是合法 JSON: {exc}"
    if (
        not isinstance(values, list)
        or not values
        or any(not isinstance(item, str) or not item.strip() for item in values)
    ):
        return (
            DEFAULT_LICENSE_SERVICES,
            "ENGINE_AGENT_LICENSE_SERVICES 必须是非空 JSON 字符串数组",
        )
    return tuple(value.strip() for value in values), None


def _run_powershell_encoded(script: str) -> str:
    """Run one read-only PowerShell probe via ``-EncodedCommand``.

    PowerShell 5.1 的 ``-Command -`` 会逐行解析 stdin，多行块静默失败；
    Base64 编码整段脚本传入没有该问题，也不需要处理引号转义。
    """

    encoded = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    completed = subprocess.run(
        ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        check=False,
    )
    return completed.stdout or ""


def _as_record_list(value: Any) -> list[dict[str, Any]]:
    # PowerShell 的 ConvertTo-Json 会把单元素数组折叠成对象。
    if isinstance(value, dict):
        return [value]
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    return []


def _siemens_license_hostname_check(environ: Mapping[str, str]) -> dict[str, Any]:
    path = Path(
        environ.get("ENGINE_AGENT_SIEMENS_LICENSE_FILE") or DEFAULT_SIEMENS_LICENSE_FILE
    ).expanduser()
    record: dict[str, Any] = {
        "path": str(path),
        "exists": path.is_file(),
        "server_hostname": None,
        "computer_name": environ.get("COMPUTERNAME"),
        "hostname_matches": None,
    }
    if not record["exists"]:
        return record
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[0].upper() == "SERVER":
                record["server_hostname"] = parts[1]
                break
    except OSError as exc:
        record["error"] = str(exc)
        return record
    computer_name = record["computer_name"]
    server_hostname = record["server_hostname"]
    if computer_name and server_hostname:
        # FlexNet 的 SERVER 行主机名与本机计算机名不一致时 lmgrd 启动即退，
        # 表现为几何 EXE 静默失败（2026-07-16 确诊的整链断链根因）。
        record["hostname_matches"] = server_hostname.casefold() == computer_name.casefold()
    return record


def collect_license_health(
    *,
    environ: Mapping[str, str] | None = None,
    run_powershell: Callable[[str], str] | None = None,
    windows: bool | None = None,
) -> dict[str, Any]:
    """Read-only license-layer health probe (services, port owner, lic hostname).

    只做观测，绝不启动/停止服务或求解器。所有探测失败都降级为记录，不抛异常。
    """

    source = dict(os.environ if environ is None else environ)
    is_windows = (os.name == "nt") if windows is None else windows
    report: dict[str, Any] = {
        "skipped": False,
        "errors": [],
        "environment": {
            "SPLM_LICENSE_SERVER": source.get("SPLM_LICENSE_SERVER"),
            "ANSYSLMD_LICENSE_FILE": source.get("ANSYSLMD_LICENSE_FILE"),
        },
    }
    if not is_windows:
        report["skipped"] = True
        report["reason"] = "license services are Windows-only on this deployment"
        return report

    service_names, service_error = _license_service_names(source)
    if service_error:
        report["errors"].append(service_error)
    try:
        port = int(source.get("ENGINE_AGENT_ANSYS_LICENSE_PORT") or DEFAULT_ANSYS_LICENSE_PORT)
    except ValueError:
        port = DEFAULT_ANSYS_LICENSE_PORT
        report["errors"].append("ENGINE_AGENT_ANSYS_LICENSE_PORT 不是整数，回退默认 1055")

    quoted_names = ", ".join("'" + name.replace("'", "''") + "'" for name in service_names)
    script = f"""
$OutputEncoding = [Console]::OutputEncoding = [Text.UTF8Encoding]::new()
$names = @({quoted_names})
$services = foreach ($n in $names) {{
  $s = Get-Service -ErrorAction SilentlyContinue | Where-Object {{ $_.Name -eq $n -or $_.DisplayName -eq $n }} | Select-Object -First 1
  if ($null -eq $s) {{ @{{ name = $n; found = $false }} }}
  else {{ @{{ name = $n; found = $true; service_name = $s.Name; status = [string]$s.Status; start_type = [string]$s.StartType }} }}
}}
$listeners = @()
try {{
  $conns = @(Get-NetTCPConnection -LocalPort {port} -State Listen -ErrorAction Stop)
  foreach ($c in $conns) {{
    $p = Get-Process -Id $c.OwningProcess -ErrorAction SilentlyContinue
    $listeners += @{{ pid = [int]$c.OwningProcess; process = $(if ($p) {{ $p.ProcessName }} else {{ $null }}); local_address = [string]$c.LocalAddress }}
  }}
}} catch {{ }}
@{{ services = @($services); port_listeners = @($listeners) }} | ConvertTo-Json -Depth 5
"""
    runner = run_powershell or _run_powershell_encoded
    services: list[dict[str, Any]] = []
    listeners: list[dict[str, Any]] = []
    try:
        stdout = runner(script)
        if not stdout.strip():
            # 空输出通常意味着脚本解析失败等被吞掉的错误，必须显式暴露。
            report["errors"].append("PowerShell 探测无输出")
        else:
            payload = json.loads(stdout)
            if isinstance(payload, dict):
                services = _as_record_list(payload.get("services"))
                listeners = _as_record_list(payload.get("port_listeners"))
            else:
                report["errors"].append("PowerShell 探测输出不是 JSON 对象")
    except Exception as exc:  # 探测降级为记录，永不阻断 inspect。
        report["errors"].append(f"PowerShell 探测失败: {type(exc).__name__}: {exc}")

    report["services"] = services
    report["port"] = {"number": port, "listeners": listeners}
    report["siemens_license"] = _siemens_license_hostname_check(source)
    return report


def build_inspection(
    *,
    settings: Settings | None = None,
    asset_paths: CompressorPaths | None = None,
    environ: Mapping[str, str] | None = None,
    which: Callable[[str], str | None] = shutil.which,
    license_probe: Callable[[], Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    source = dict(os.environ if environ is None else environ)
    configured = settings or Settings.from_env(source, warn_legacy=False)
    assets = asset_paths or CompressorPaths.from_settings(configured)

    required_models = _parse_required_assets(
        source,
        "ENGINE_AGENT_REQUIRED_MODEL_ASSETS",
        REQUIRED_MODEL_ASSETS,
    )
    required_cfx_seed = _parse_required_assets(
        source,
        "ENGINE_AGENT_REQUIRED_CFX_SEED_ASSETS",
        REQUIRED_CFX_SEED_ASSETS,
    )
    model_inventory = _require_inventory_files(
        _inventory(
            assets.model_dir,
            lambda path: path.suffix.lower() in MODEL_SUFFIXES,
        ),
        required_models,
    )
    geometry_inventory = _require_inventory_files(
        _inventory(
            assets.geometry_asset_dir,
            lambda path: True,
        ),
        REQUIRED_GEOMETRY_ASSETS,
    )
    structural_inventory = _require_inventory_files(
        _inventory(
            assets.structural_asset_dir,
            lambda path: path.name in REQUIRED_STRUCTURAL_ASSETS,
        ),
        REQUIRED_STRUCTURAL_ASSETS,
    )
    cfx_inventory = _require_inventory_files(
        _inventory(assets.cfx_seed_dir, lambda path: True),
        required_cfx_seed,
    )

    executable_configuration = {
        "geometry": assets.geometry_asset_dir / GEOMETRY_EXECUTABLES[0],
        "structural_blade_dtrans": assets.structural_asset_dir / STRUCTURAL_EXECUTABLES[0],
        "structural_blade_mesh": assets.structural_asset_dir / STRUCTURAL_EXECUTABLES[1],
        "structural_solve": assets.structural_asset_dir / STRUCTURAL_EXECUTABLES[2],
        "numeca": configured.numeca_executable,
        "cfx_pre": configured.cfx_pre_executable,
        "cfx_solve": configured.cfx_solve_executable,
        "cfx_post": configured.cfx_post_executable,
        "cfx_stop": configured.cfx_stop_executable,
    }
    executables = {
        name: _resolve_executable(
            value,
            project_root=configured.project_root,
            which=which,
        )
        for name, value in sorted(executable_configuration.items())
    }
    inspection: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "mode": "inspect",
        "project_root": str(configured.project_root),
        "paths": {
            "asset_dir": str(assets.asset_dir),
            "model_dir": str(assets.model_dir),
            "geometry_asset_dir": str(assets.geometry_asset_dir),
            "cfx_seed_dir": str(assets.cfx_seed_dir),
            "structural_asset_dir": str(assets.structural_asset_dir),
            "default_output": str(configured.releases_dir / "validation" / "external-inspect.json"),
        },
        "assets": {
            "models": model_inventory,
            "geometry": geometry_inventory,
            "structural": structural_inventory,
            "cfx_seed": cfx_inventory,
        },
        "executables": executables,
        "ready": {
            "models": model_inventory["complete"],
            "geometry": bool(
                geometry_inventory["complete"] and executables["geometry"]["available"]
            ),
            "structural": all(
                executables[name]["available"]
                for name in (
                    "structural_blade_dtrans",
                    "structural_blade_mesh",
                    "structural_solve",
                )
            )
            and structural_inventory["complete"],
            "cfx_seed": cfx_inventory["complete"],
            "numeca": executables["numeca"]["available"],
            "cfx_pre": executables["cfx_pre"]["available"],
            "cfx_solve": executables["cfx_solve"]["available"],
            "cfx_post": executables["cfx_post"]["available"],
            "cfx_stop": executables["cfx_stop"]["available"],
        },
    }
    # 许可体检是附加观测：不并入 ready 判定，也不影响无探测调用的确定性输出。
    if license_probe is not None:
        inspection["license_health"] = dict(license_probe())
    return inspection


def _canonical_json(evidence: Mapping[str, Any]) -> str:
    return json.dumps(evidence, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def write_evidence(path: Path, evidence: Mapping[str, Any]) -> Path:
    target = path.expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{target.name}.",
        suffix=".tmp",
        dir=target.parent,
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as stream:
            descriptor = -1
            stream.write(_canonical_json(evidence))
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass
    return target


def _load_command_spec(
    path: Path,
    request: RunRequest,
    case_sha256: str,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValidationRefused(f"invalid command specification: {exc}") from exc
    if not isinstance(document, dict):
        raise ValidationRefused("command specification must be a JSON object")
    if document.get("schema_version") != COMMAND_SPEC_SCHEMA_VERSION:
        raise ValidationRefused(
            "command specification schema_version must be "
            f"{COMMAND_SPEC_SCHEMA_VERSION}; legacy specs are not accepted"
        )
    if document.get("chain") != request.chain:
        raise ValidationRefused("command specification chain does not match --chain")
    declared_case_sha256 = document.get("case_sha256")
    if not _is_sha256(declared_case_sha256):
        raise ValidationRefused(
            "command specification case_sha256 must be 64 lowercase hex characters"
        )
    if declared_case_sha256 != case_sha256:
        raise ValidationRefused(
            "command specification case_sha256 does not match the actual --case"
        )
    unknown_document_fields = set(document) - {
        "schema_version",
        "chain",
        "case_sha256",
        "case_binding",
        "commands",
    }
    if unknown_document_fields:
        raise ValidationRefused(
            "command specification has unknown fields: " f"{sorted(unknown_document_fields)}"
        )
    commands = document.get("commands")
    if not isinstance(commands, list) or not commands:
        raise ValidationRefused("command specification must contain a non-empty commands array")
    normalized = []
    global_outputs: dict[str, int] = {}
    for index, command in enumerate(commands, start=1):
        if not isinstance(command, dict):
            raise ValidationRefused(f"command {index} must be an object")
        unknown = set(command) - {
            "argv",
            "cwd",
            "expected_outputs",
            "input_bindings",
        }
        if unknown:
            raise ValidationRefused(f"command {index} has unknown fields: {sorted(unknown)}")
        argv = command.get("argv")
        cwd = command.get("cwd")
        expected_outputs = command.get("expected_outputs")
        if (
            not isinstance(argv, list)
            or not argv
            or any(not isinstance(item, str) or not item for item in argv)
        ):
            raise ValidationRefused(f"command {index} argv must be non-empty strings")
        if not isinstance(cwd, str) or not cwd:
            raise ValidationRefused(f"command {index} must provide an explicit cwd")
        cwd_path = Path(cwd).expanduser().resolve()
        if not cwd_path.is_dir():
            raise ValidationRefused(f"command {index} cwd does not exist: {cwd_path}")
        if (
            not isinstance(expected_outputs, list)
            or not expected_outputs
            or any(not isinstance(item, str) or not item for item in expected_outputs)
        ):
            raise ValidationRefused(
                f"command {index} expected_outputs must be a non-empty explicit array"
            )
        resolved_outputs = [
            (cwd_path / item).resolve() if not Path(item).is_absolute() else Path(item).resolve()
            for item in expected_outputs
        ]
        for output in resolved_outputs:
            try:
                relative_output = output.relative_to(cwd_path)
            except ValueError as exc:
                raise ValidationRefused(
                    f"command {index} expected output escapes cwd: {output}"
                ) from exc
            if relative_output == Path("."):
                raise ValidationRefused(f"command {index} expected output must be a child of cwd")
        normalized_outputs = [os.path.normcase(str(path)) for path in resolved_outputs]
        if len(normalized_outputs) != len(set(normalized_outputs)):
            raise ValidationRefused(f"command {index} expected_outputs contains duplicates")
        for normalized_output, output in zip(normalized_outputs, resolved_outputs, strict=True):
            previous = global_outputs.get(normalized_output)
            if previous is not None:
                raise ValidationRefused(
                    "expected_outputs must be globally unique; "
                    f"commands {previous} and {index} both declare {output}"
                )
            global_outputs[normalized_output] = index
        normalized.append(
            {
                "argv": argv,
                "cwd": cwd_path,
                "expected_outputs": resolved_outputs,
            }
        )

    binding = document.get("case_binding")
    if request.chain == "full-chain" and binding is None:
        raise ValidationRefused(
            "full-chain command specification requires case_binding for command 1"
        )
    if binding is not None:
        if not isinstance(binding, dict) or set(binding) != {"command", "argv_index"}:
            raise ValidationRefused(
                "command specification case_binding must contain only command and argv_index"
            )
        command_number = binding["command"]
        argv_index = binding["argv_index"]
        if (
            isinstance(command_number, bool)
            or not isinstance(command_number, int)
            or not 1 <= command_number <= len(normalized)
        ):
            raise ValidationRefused("case_binding.command is outside the commands array")
        if request.chain == "full-chain" and command_number != 1:
            raise ValidationRefused("full-chain case_binding.command must be 1")
        argv = normalized[command_number - 1]["argv"]
        if (
            isinstance(argv_index, bool)
            or not isinstance(argv_index, int)
            or not 0 <= argv_index < len(argv)
        ):
            raise ValidationRefused("case_binding.argv_index is outside the bound argv")
        bound_argument = Path(argv[argv_index]).expanduser()
        if not bound_argument.is_absolute():
            raise ValidationRefused("case_binding must reference an absolute argv path")
        if bound_argument.resolve() != request.case.expanduser().resolve():
            raise ValidationRefused("case_binding argv does not resolve to the actual --case path")

    dependency_lengths = {"full-chain": 8, "structural": 3}
    dependency_length = dependency_lengths.get(request.chain)
    if dependency_length is not None:
        if len(commands) != dependency_length:
            raise ValidationRefused(
                f"{request.chain} command specification must contain exactly "
                f"{dependency_length} commands"
            )
        if "input_bindings" in commands[0]:
            raise ValidationRefused(f"{request.chain} command 1 must not declare input_bindings")
        reachable = {1}
        for command_number in range(2, dependency_length + 1):
            raw_bindings = commands[command_number - 1].get("input_bindings")
            if not isinstance(raw_bindings, list) or not raw_bindings:
                raise ValidationRefused(
                    f"{request.chain} command {command_number} requires non-empty " "input_bindings"
                )
            current = normalized[command_number - 1]
            seen_sources: set[str] = set()
            seen_argv_indexes: set[int] = set()
            normalized_bindings = []
            depends_on_reachable = False
            for binding_index, input_binding in enumerate(raw_bindings, start=1):
                label = (
                    f"{request.chain} command {command_number} " f"input_binding {binding_index}"
                )
                if not isinstance(input_binding, dict) or set(input_binding) != {
                    "source_command",
                    "source_output",
                    "argv_index",
                }:
                    raise ValidationRefused(
                        f"{label} must contain only source_command, source_output, "
                        "and argv_index"
                    )
                source_command = input_binding["source_command"]
                if (
                    isinstance(source_command, bool)
                    or not isinstance(source_command, int)
                    or not 1 <= source_command < command_number
                ):
                    raise ValidationRefused(
                        f"{label}.source_command must reference an earlier command"
                    )
                raw_source_output = input_binding["source_output"]
                if not isinstance(raw_source_output, str) or not raw_source_output:
                    raise ValidationRefused(f"{label}.source_output must be non-empty")
                source = normalized[source_command - 1]
                source_candidate = Path(raw_source_output).expanduser()
                source_output = (
                    source_candidate.resolve()
                    if source_candidate.is_absolute()
                    else (Path(source["cwd"]) / source_candidate).resolve()
                )
                declared_source_outputs = {
                    os.path.normcase(str(path)) for path in source["expected_outputs"]
                }
                normalized_source = os.path.normcase(str(source_output))
                if normalized_source not in declared_source_outputs:
                    raise ValidationRefused(
                        f"{label}.source_output is not declared by source_command"
                    )
                argv_index = input_binding["argv_index"]
                if (
                    isinstance(argv_index, bool)
                    or not isinstance(argv_index, int)
                    or not 0 <= argv_index < len(current["argv"])
                ):
                    raise ValidationRefused(f"{label}.argv_index is outside command argv")
                raw_bound_input = Path(current["argv"][argv_index]).expanduser()
                bound_input = (
                    raw_bound_input.resolve()
                    if raw_bound_input.is_absolute()
                    else (Path(current["cwd"]) / raw_bound_input).resolve()
                )
                if bound_input != source_output:
                    raise ValidationRefused(
                        f"{label} argv path does not equal the referenced source output"
                    )
                if normalized_source in seen_sources or argv_index in seen_argv_indexes:
                    raise ValidationRefused(f"{label} duplicates a source output or argv_index")
                seen_sources.add(normalized_source)
                seen_argv_indexes.add(argv_index)
                depends_on_reachable = depends_on_reachable or source_command in reachable
                normalized_bindings.append(
                    {
                        "source_command": source_command,
                        "source_output": source_output,
                        "argv_index": argv_index,
                    }
                )
            if not depends_on_reachable:
                raise ValidationRefused(
                    f"{request.chain} command {command_number} is not reachable " "from command 1"
                )
            current["input_bindings"] = normalized_bindings
            reachable.add(command_number)
        if reachable != set(range(1, dependency_length + 1)):
            raise ValidationRefused(
                f"{request.chain} dependency graph is not reachable from command 1"
            )
    elif any("input_bindings" in command for command in commands):
        raise ValidationRefused(
            "input_bindings are only valid for full-chain or structural commands"
        )
    return document, normalized


def _read_json_object(path: Path, label: str) -> dict[str, Any]:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValidationRefused(f"invalid {label}: {exc}") from exc
    if not isinstance(document, dict):
        raise ValidationRefused(f"{label} must be a JSON object")
    return document


def _finite_number(value: Any, label: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValidationRefused(f"{label} must be a finite number")
    number = float(value)
    if not math.isfinite(number):
        raise ValidationRefused(f"{label} must be a finite number")
    return number


def _resolve_expected_output(
    *,
    command_number: Any,
    raw_path: Any,
    commands: Sequence[Mapping[str, Any]],
    label: str,
) -> tuple[int, Path]:
    if (
        isinstance(command_number, bool)
        or not isinstance(command_number, int)
        or not 1 <= command_number <= len(commands)
    ):
        raise ValidationRefused(f"{label}.command must be an integer from 1 to {len(commands)}")
    if not isinstance(raw_path, str) or not raw_path:
        raise ValidationRefused(f"{label}.path must be a non-empty string")
    command = commands[command_number - 1]
    candidate = Path(raw_path).expanduser()
    resolved = (
        candidate.resolve()
        if candidate.is_absolute()
        else (Path(command["cwd"]) / candidate).resolve()
    )
    allowed = {os.path.normcase(str(Path(path).resolve())) for path in command["expected_outputs"]}
    if os.path.normcase(str(resolved)) not in allowed:
        raise ValidationRefused(
            f"{label} must reference one of command {command_number}'s expected_outputs"
        )
    return command_number, resolved


def _load_mode_case(request: RunRequest) -> dict[str, Any]:
    if request.acceptance_mode == "component":
        return {"acceptance_mode": "component"}
    if not request.case.expanduser().is_file():
        raise ValidationRefused(
            f"{request.acceptance_mode} requires --case to be a JSON manifest file"
        )
    document = _read_json_object(request.case, "case manifest")
    if document.get("schema_version") != 1:
        raise ValidationRefused("case manifest schema_version must be 1")
    allowed = {"schema_version", "metadata"}
    if "metadata" in document and not isinstance(document["metadata"], dict):
        raise ValidationRefused("case manifest metadata must be an object")

    if request.acceptance_mode == "full-chain":
        allowed.update({"parameter_names", "design_parameters"})
        unknown = set(document) - allowed
        if unknown:
            raise ValidationRefused(f"case manifest has unknown fields: {sorted(unknown)}")
        expected_names = [spec.name for spec in BLADE_PARAMETER_SPECS]
        parameter_names = document.get("parameter_names")
        if parameter_names != expected_names:
            raise ValidationRefused(
                "full-chain case parameter_names must exactly match the canonical "
                "BLADE_PARAMETER_SPECS order"
            )
        parameters = document.get("design_parameters")
        if not isinstance(parameters, list):
            raise ValidationRefused("full-chain case design_parameters must be an array")
        try:
            normalized = validate_blade_parameters(parameters, strict_bounds=True)
        except ValueError as exc:
            raise ValidationRefused(f"invalid full-chain design_parameters: {exc}") from exc
        return {
            "acceptance_mode": request.acceptance_mode,
            "design_dimension": len(normalized),
            "parameter_names": expected_names,
        }

    raise ValidationRefused(f"unknown acceptance mode: {request.acceptance_mode}")


def _load_golden(
    path: Path,
    request: RunRequest,
    commands: Sequence[Mapping[str, Any]],
    case_contract: Mapping[str, Any],
    case_sha256: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    document = _read_json_object(path, "golden specification")
    allowed_document_fields = {
        "schema_version",
        "chain",
        "acceptance_mode",
        "case_sha256",
        "artifacts",
        "metrics",
        "design_dimension",
    }
    unknown_document_fields = set(document) - allowed_document_fields
    if unknown_document_fields:
        raise ValidationRefused(
            "golden specification has unknown fields: " f"{sorted(unknown_document_fields)}"
        )
    if document.get("schema_version") != GOLDEN_SCHEMA_VERSION:
        raise ValidationRefused(
            f"golden specification schema_version must be {GOLDEN_SCHEMA_VERSION}"
        )
    if document.get("chain") != request.chain:
        raise ValidationRefused("golden specification chain does not match --chain")
    if document.get("acceptance_mode") != request.acceptance_mode:
        raise ValidationRefused(
            "golden specification acceptance_mode does not match --acceptance-mode"
        )
    declared_case_sha256 = document.get("case_sha256")
    if not _is_sha256(declared_case_sha256):
        raise ValidationRefused(
            "golden specification case_sha256 must be 64 lowercase hex characters"
        )
    if declared_case_sha256 != case_sha256:
        raise ValidationRefused("golden specification case_sha256 does not match the actual --case")

    raw_artifacts = document.get("artifacts", [])
    raw_metrics = document.get("metrics", [])
    if not isinstance(raw_artifacts, list) or not isinstance(raw_metrics, list):
        raise ValidationRefused("golden artifacts and metrics must be arrays")
    if not raw_artifacts and not raw_metrics:
        raise ValidationRefused(
            "golden specification must compare at least one artifact SHA-256 or metric"
        )

    artifacts: list[dict[str, Any]] = []
    metrics: list[dict[str, Any]] = []
    for index, item in enumerate(raw_artifacts, start=1):
        label = f"golden artifact {index}"
        if not isinstance(item, dict):
            raise ValidationRefused(f"{label} must be an object")
        unknown = set(item) - {"command", "path", "sha256"}
        if unknown:
            raise ValidationRefused(f"{label} has unknown fields: {sorted(unknown)}")
        command_number, output = _resolve_expected_output(
            command_number=item.get("command"),
            raw_path=item.get("path"),
            commands=commands,
            label=label,
        )
        sha256 = item.get("sha256")
        if not _is_sha256(sha256):
            raise ValidationRefused(f"{label}.sha256 must be 64 lowercase hex characters")
        normalized = {
            "command": command_number,
            "path": output,
            "sha256": sha256,
        }
        artifacts.append(normalized)

    for index, item in enumerate(raw_metrics, start=1):
        label = f"golden metric {index}"
        if not isinstance(item, dict):
            raise ValidationRefused(f"{label} must be an object")
        allowed = {
            "command",
            "path",
            "json_path",
            "expected",
            "absolute_tolerance",
            "relative_tolerance",
        }
        unknown = set(item) - allowed
        if unknown:
            raise ValidationRefused(f"{label} has unknown fields: {sorted(unknown)}")
        command_number, output = _resolve_expected_output(
            command_number=item.get("command"),
            raw_path=item.get("path"),
            commands=commands,
            label=label,
        )
        json_path = item.get("json_path")
        if (
            not isinstance(json_path, list)
            or not json_path
            or any(
                isinstance(part, bool)
                or not isinstance(part, (str, int))
                or (isinstance(part, str) and not part)
                or (isinstance(part, int) and part < 0)
                for part in json_path
            )
        ):
            raise ValidationRefused(
                f"{label}.json_path must be a non-empty array of keys/non-negative indexes"
            )
        if "absolute_tolerance" not in item or "relative_tolerance" not in item:
            raise ValidationRefused(
                f"{label} must explicitly define absolute_tolerance and relative_tolerance"
            )
        expected = _finite_number(item.get("expected"), f"{label}.expected")
        absolute_tolerance = _finite_number(
            item["absolute_tolerance"], f"{label}.absolute_tolerance"
        )
        relative_tolerance = _finite_number(
            item["relative_tolerance"], f"{label}.relative_tolerance"
        )
        if absolute_tolerance < 0 or relative_tolerance < 0:
            raise ValidationRefused(f"{label} tolerances must be non-negative")
        normalized = {
            "command": command_number,
            "path": output,
            "json_path": json_path,
            "expected": expected,
            "absolute_tolerance": absolute_tolerance,
            "relative_tolerance": relative_tolerance,
        }
        metrics.append(normalized)

    if request.acceptance_mode == "full-chain":
        if len(commands) != 8:
            raise ValidationRefused(
                "full-chain command specification must contain exactly 8 commands"
            )
        if document.get("design_dimension") != 22:
            raise ValidationRefused("full-chain golden design_dimension must be 22")
        if case_contract.get("design_dimension") != 22:
            raise ValidationRefused("full-chain case is not a 22-dimensional sample")
        covered_commands = {item["command"] for item in (*artifacts, *metrics)}
        if covered_commands != set(range(1, 9)):
            raise ValidationRefused(
                "full-chain golden must cover a distinct expected output from each "
                "of commands 1 through 8"
            )
        covered_paths = {os.path.normcase(str(item["path"])) for item in (*artifacts, *metrics)}
        if len(covered_paths) < 8:
            raise ValidationRefused(
                "full-chain golden command evidence must use at least 8 distinct outputs"
            )
        if not metrics or not any(item["path"].suffix.lower() == ".json" for item in metrics):
            raise ValidationRefused(
                "full-chain golden requires an engineering JSON numeric metric with tolerances"
            )
    else:
        if "design_dimension" in document:
            raise ValidationRefused("component golden must not contain full-chain-only fields")

    return document, {"artifacts": artifacts, "metrics": metrics}


def _metadata_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    resolved = path.resolve()
    candidates = [resolved]
    if resolved.is_dir():
        for root, directories, filenames in os.walk(resolved, followlinks=False):
            root_path = Path(root)
            for name in sorted((*directories, *filenames)):
                candidates.append(root_path / name)
    for candidate in sorted(candidates, key=lambda item: item.as_posix()):
        if candidate.is_symlink():
            raise ValidationRefused(f"symlink output evidence is not allowed: {candidate}")
        stat = candidate.stat()
        relative = "." if candidate == resolved else candidate.relative_to(resolved).as_posix()
        digest.update(relative.encode("utf-8"))
        digest.update(b"\0")
        digest.update(str(stat.st_mtime_ns).encode("ascii"))
        digest.update(b"\0")
        digest.update(str(stat.st_size).encode("ascii"))
        digest.update(b"\n")
    return digest.hexdigest()


def _snapshot_output(path: Path) -> dict[str, Any]:
    resolved = path.resolve()
    if not resolved.exists():
        return {"path": str(resolved), "exists": False}
    evidence = _hash_path(resolved)
    return {
        **evidence,
        "exists": True,
        "metadata_sha256": _metadata_sha256(resolved),
    }


def _output_freshness(before: Mapping[str, Any], after: Mapping[str, Any]) -> dict[str, Any]:
    created = bool(not before["exists"] and after["exists"])
    content_changed = bool(
        before["exists"]
        and after["exists"]
        and (before.get("kind") != after.get("kind") or before.get("sha256") != after.get("sha256"))
    )
    mtime_changed = bool(
        before["exists"]
        and after["exists"]
        and before.get("metadata_sha256") != after.get("metadata_sha256")
    )
    return {
        "created": created,
        "content_changed": content_changed,
        "mtime_changed": mtime_changed,
        "fresh": created,
    }


def _json_metric_value(path: Path, json_path: Sequence[str | int]) -> float:
    try:
        before = path.stat()
        value: Any = json.loads(path.read_text(encoding="utf-8"))
        after = path.stat()
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"cannot read metric JSON: {exc}") from exc
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise ValueError("metric JSON changed while reading")
    try:
        for part in json_path:
            if isinstance(part, int):
                if not isinstance(value, list):
                    raise TypeError(f"expected array before index {part}")
                value = value[part]
            else:
                if not isinstance(value, dict):
                    raise TypeError(f"expected object before key {part!r}")
                value = value[part]
    except (IndexError, KeyError, TypeError) as exc:
        raise ValueError(f"metric json_path is unavailable: {exc}") from exc
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError("metric value is not numeric")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError("metric value is not finite")
    return result


def _evaluate_golden(contract: Mapping[str, Any]) -> dict[str, Any]:
    comparisons: list[dict[str, Any]] = []
    for artifact in contract["artifacts"]:
        actual = _snapshot_output(artifact["path"])
        actual_sha256 = actual.get("sha256") if actual["exists"] else None
        comparison = {
            "kind": "artifact_sha256",
            "command": artifact["command"],
            "path": str(artifact["path"]),
            "expected_sha256": artifact["sha256"],
            "actual_sha256": actual_sha256,
            "success": actual_sha256 == artifact["sha256"],
        }
        comparisons.append(comparison)

    for metric in contract["metrics"]:
        comparison = {
            "kind": "numeric_metric",
            "command": metric["command"],
            "path": str(metric["path"]),
            "json_path": metric["json_path"],
            "expected": metric["expected"],
            "absolute_tolerance": metric["absolute_tolerance"],
            "relative_tolerance": metric["relative_tolerance"],
        }
        try:
            actual = _json_metric_value(metric["path"], metric["json_path"])
            comparison["actual"] = actual
            comparison["absolute_error"] = abs(actual - metric["expected"])
            comparison["success"] = math.isclose(
                actual,
                metric["expected"],
                abs_tol=metric["absolute_tolerance"],
                rel_tol=metric["relative_tolerance"],
            )
        except ValueError as exc:
            comparison["actual"] = None
            comparison["error"] = str(exc)
            comparison["success"] = False
        comparisons.append(comparison)
    return {
        "success": bool(comparisons and all(item["success"] for item in comparisons)),
        "comparisons": comparisons,
    }


_CHAIN_EXECUTABLES = {
    "geometry": ("geometry",),
    "numeca": ("numeca",),
    "cfx-pre": ("cfx_pre",),
    "cfx-solve": ("cfx_solve",),
    "cfx-post": ("cfx_post",),
    "cfx-stop": ("cfx_stop",),
    "structural": (
        "structural_blade_dtrans",
        "structural_blade_mesh",
        "structural_solve",
    ),
    "full-chain": (
        "geometry",
        "numeca",
        "cfx_pre",
        "cfx_solve",
        "cfx_post",
        "structural_blade_dtrans",
        "structural_blade_mesh",
        "structural_solve",
    ),
}
_COMMAND_EXECUTABLES = dict(_CHAIN_EXECUTABLES)
_FULL_CHAIN_ORDER = _CHAIN_EXECUTABLES["full-chain"]
_STRUCTURAL_ORDER = _CHAIN_EXECUTABLES["structural"]


def _normalized_executable(path: str) -> str:
    return os.path.normcase(os.path.realpath(path))


def _validate_run_request(request: RunRequest) -> None:
    if request.chain not in CHAINS:
        raise ValidationRefused(f"unknown validation chain: {request.chain}")
    if request.acceptance_mode not in ACCEPTANCE_MODES:
        raise ValidationRefused(f"unknown acceptance mode: {request.acceptance_mode}")
    if request.chain == "full-chain" and request.acceptance_mode != "full-chain":
        raise ValidationRefused("full-chain requires --acceptance-mode full-chain")
    if request.chain != "full-chain" and request.acceptance_mode != "component":
        raise ValidationRefused(f"{request.chain} only supports --acceptance-mode component")
    if not request.acknowledge_commercial_software:
        raise ValidationRefused("commercial-software acknowledgement is required")
    if request.timeout_seconds <= 0:
        raise ValidationRefused("timeout must be greater than zero")
    for label, path in (
        ("case", request.case),
        ("golden", request.golden),
        ("license evidence", request.license_evidence),
        ("command specification", request.command_spec),
    ):
        if not path.expanduser().exists():
            raise ValidationRefused(f"required {label} path does not exist: {path}")
    if not request.license_evidence.expanduser().is_file():
        raise ValidationRefused("license evidence must be an explicit regular file")
    if not request.golden.expanduser().is_file():
        raise ValidationRefused("golden specification must be an explicit JSON file")
    if not request.command_spec.expanduser().is_file():
        raise ValidationRefused("command specification must be an explicit JSON file")


def _preflight_run(
    request: RunRequest,
    inspection: Mapping[str, Any],
    commands: Sequence[Mapping[str, Any]],
    *,
    which: Callable[[str], str | None],
) -> None:
    executable_records = inspection["executables"]
    for name in _CHAIN_EXECUTABLES[request.chain]:
        if not executable_records[name]["available"]:
            raise ValidationRefused(f"required executable is unavailable: {name}")
    if request.chain.startswith("cfx-") or request.chain == "full-chain":
        if not inspection["ready"]["cfx_seed"]:
            raise ValidationRefused("required CFX seed inventory is incomplete")
    if request.chain == "full-chain" and not inspection["ready"]["models"]:
        raise ValidationRefused("required model inventory is incomplete")

    command_executables = set()
    command_executable_sequence: list[str] = []
    for command in commands:
        raw = command["argv"][0]
        candidate = Path(raw).expanduser()
        if candidate.is_absolute() or any(
            separator and separator in raw for separator in (os.sep, os.altsep)
        ):
            resolved = (
                candidate if candidate.is_absolute() else Path(command["cwd"]) / candidate
            ).resolve()
        else:
            found = which(raw)
            resolved = Path(found).resolve() if found else candidate
        if not resolved.is_file():
            raise ValidationRefused(f"command executable does not exist: {raw}")
        normalized = _normalized_executable(str(resolved))
        command_executables.add(normalized)
        command_executable_sequence.append(normalized)
    for name in _COMMAND_EXECUTABLES[request.chain]:
        expected = executable_records[name]["resolved"]
        if expected is None or _normalized_executable(expected) not in command_executables:
            raise ValidationRefused(
                f"command specification does not explicitly invoke required executable: {name}"
            )
    if request.chain == "full-chain":
        cursor = -1
        for name in _FULL_CHAIN_ORDER:
            expected = _normalized_executable(executable_records[name]["resolved"])
            try:
                cursor = command_executable_sequence.index(expected, cursor + 1)
            except ValueError as exc:
                raise ValidationRefused(
                    "full-chain command order must be geometry, NUMECA, CFX-Pre, "
                    "CFX solve/post, then the three structural executables"
                ) from exc
    elif request.chain == "structural":
        cursor = -1
        for name in _STRUCTURAL_ORDER:
            expected = _normalized_executable(executable_records[name]["resolved"])
            try:
                cursor = command_executable_sequence.index(expected, cursor + 1)
            except ValueError as exc:
                raise ValidationRefused(
                    "structural command order must be Blade_DTrans, Blade_mesh, " "then Solve_3D20"
                ) from exc


def run_validation(
    request: RunRequest,
    *,
    settings: Settings | None = None,
    asset_paths: CompressorPaths | None = None,
    environ: Mapping[str, str] | None = None,
    which: Callable[[str], str | None] = shutil.which,
    runner: Runner | None = None,
) -> dict[str, Any]:
    _validate_run_request(request)
    case_evidence = _hash_path(request.case)
    case_sha256 = case_evidence["sha256"]
    case_contract = _load_mode_case(request)
    command_spec_evidence = _hash_path(request.command_spec)
    _, commands = _load_command_spec(
        request.command_spec,
        request,
        case_sha256,
    )
    golden_evidence = _hash_path(request.golden)
    _, golden_contract = _load_golden(
        request.golden,
        request,
        commands,
        case_contract,
        case_sha256,
    )
    license_evidence = _hash_path(request.license_evidence)
    input_baselines = {
        "case": (request.case, case_evidence),
        "golden": (request.golden, golden_evidence),
        "license": (request.license_evidence, license_evidence),
        "command_spec": (request.command_spec, command_spec_evidence),
    }
    integrity_checks = [
        {
            "stage": "baseline",
            "success": True,
            "inputs": {
                label: {
                    "expected_sha256": baseline.get("sha256"),
                    "actual_sha256": baseline.get("sha256"),
                    "unchanged": True,
                }
                for label, (_, baseline) in input_baselines.items()
            },
        }
    ]
    inspection = build_inspection(
        settings=settings,
        asset_paths=asset_paths,
        environ=environ,
        which=which,
    )
    _preflight_run(request, inspection, commands, which=which)
    preflight_integrity = _check_input_integrity("after_preflight", input_baselines)
    integrity_checks.append(preflight_integrity)

    initial_output_snapshots = (
        [
            {
                "command": index,
                "outputs": [_snapshot_output(path) for path in command["expected_outputs"]],
            }
            for index, command in enumerate(commands, start=1)
        ]
        if preflight_integrity["success"]
        else []
    )
    preexisting_outputs = [
        output["path"]
        for command_snapshot in initial_output_snapshots
        for output in command_snapshot["outputs"]
        if output["exists"]
    ]
    if preexisting_outputs:
        raise ValidationRefused(
            "expected_outputs must not exist before the run; use a clean output directory: "
            + ", ".join(sorted(preexisting_outputs))
        )

    executor = runner or CommandRunner()
    command_results = []
    all_succeeded = bool(preflight_integrity["success"])
    commands_to_run = commands if all_succeeded else ()
    for index, command in enumerate(commands_to_run, start=1):
        before_integrity = _check_input_integrity(f"before_command_{index}", input_baselines)
        integrity_checks.append(before_integrity)
        if not before_integrity["success"]:
            all_succeeded = False
            break
        spec = CommandSpec(
            command["argv"],
            cwd=command["cwd"],
            timeout=request.timeout_seconds,
            capture_output=True,
            check=False,
            expected_outputs=command["expected_outputs"],
        )
        before_outputs = [_snapshot_output(path) for path in command["expected_outputs"]]
        appeared_before_command = [output["path"] for output in before_outputs if output["exists"]]
        if appeared_before_command:
            raise ValidationRefused(
                "expected_outputs appeared before their command ran: "
                + ", ".join(sorted(appeared_before_command))
            )
        try:
            result = executor.run(spec)
            if not isinstance(result, CommandResult):
                raise TypeError("runner returned a non-CommandResult value")
            after_outputs = [_snapshot_output(path) for path in command["expected_outputs"]]
            missing_after_run = [
                path
                for path, snapshot in zip(command["expected_outputs"], after_outputs, strict=True)
                if not snapshot["exists"]
            ]
            reported_missing = []
            for path in result.missing_outputs:
                candidate = Path(path)
                if not candidate.is_absolute():
                    candidate = Path(command["cwd"]) / candidate
                reported_missing.append(candidate.resolve())
            missing_outputs = sorted(
                {str(path.resolve()) for path in (*missing_after_run, *reported_missing)}
            )
            freshness_records = [
                {
                    "path": str(path),
                    "before": before,
                    "after": after,
                    **_output_freshness(before, after),
                }
                for path, before, after in zip(
                    command["expected_outputs"],
                    before_outputs,
                    after_outputs,
                    strict=True,
                )
            ]
            stale_outputs = sorted(
                record["path"]
                for record in freshness_records
                if record["after"]["exists"] and not record["fresh"]
            )
            output_hashes = [snapshot for snapshot in after_outputs if snapshot["exists"]]
            argv_matches = tuple(result.argv) == tuple(spec.argv)
            succeeded = (
                result.succeeded
                and not result.dry_run
                and argv_matches
                and not missing_outputs
                and not stale_outputs
            )
            record = {
                "index": index,
                "argv": list(spec.argv),
                "runner_argv": list(result.argv),
                "argv_matches": argv_matches,
                "cwd": str(command["cwd"]),
                "timeout_seconds": request.timeout_seconds,
                "returncode": result.returncode,
                "timed_out": result.timed_out,
                "terminated": result.terminated,
                "dry_run": result.dry_run,
                "launch_error": result.launch_error,
                "missing_outputs": missing_outputs,
                "stale_outputs": stale_outputs,
                "duration_seconds": round(result.duration_seconds, 6),
                "stdout_size": len(result.stdout.encode("utf-8")),
                "stdout_sha256": _text_sha256(result.stdout),
                "stderr_size": len(result.stderr.encode("utf-8")),
                "stderr_sha256": _text_sha256(result.stderr),
                "output_evidence": output_hashes,
                "output_freshness": freshness_records,
                "success": succeeded,
            }
        except Exception as exc:
            record = {
                "index": index,
                "argv": list(spec.argv),
                "runner_argv": None,
                "argv_matches": False,
                "cwd": str(command["cwd"]),
                "timeout_seconds": request.timeout_seconds,
                "returncode": None,
                "timed_out": False,
                "terminated": False,
                "dry_run": False,
                "launch_error": f"{type(exc).__name__}: {exc}",
                "missing_outputs": [],
                "stale_outputs": [],
                "duration_seconds": 0.0,
                "stdout_size": 0,
                "stdout_sha256": _text_sha256(""),
                "stderr_size": 0,
                "stderr_sha256": _text_sha256(""),
                "output_evidence": [],
                "output_freshness": [],
                "success": False,
            }
        after_integrity = _check_input_integrity(f"after_command_{index}", input_baselines)
        integrity_checks.append(after_integrity)
        record["input_integrity_success"] = after_integrity["success"]
        if not after_integrity["success"]:
            record["success"] = False
        command_results.append(record)
        if not record["success"]:
            all_succeeded = False
            break

    golden_validation = (
        _evaluate_golden(golden_contract)
        if all_succeeded
        else {
            "success": False,
            "comparisons": [],
            "reason": "one or more commands failed before golden comparison",
        }
    )
    final_integrity = _check_input_integrity("final", input_baselines)
    integrity_checks.append(final_integrity)
    integrity_succeeded = all(check["success"] for check in integrity_checks)
    accepted = bool(all_succeeded and golden_validation["success"] and integrity_succeeded)

    return {
        "schema_version": SCHEMA_VERSION,
        "mode": "run",
        "chain": request.chain,
        "acceptance_mode": request.acceptance_mode,
        "accepted": accepted,
        "status": "success" if accepted else "failed",
        "commercial_software_acknowledged": True,
        "acceptance_contract": case_contract,
        "inputs": {
            "case": case_evidence,
            "golden": golden_evidence,
            "license": license_evidence,
            "command_spec": command_spec_evidence,
        },
        "initial_output_snapshots": initial_output_snapshots,
        "commands": command_results,
        "golden_validation": golden_validation,
        "input_integrity": {
            "success": integrity_succeeded,
            "checks": integrity_checks,
        },
        "inspection": inspection,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="mode", required=True)
    inspect_parser = subparsers.add_parser("inspect", help="read-only asset inspection")
    inspect_parser.add_argument("--project-root", type=Path)
    inspect_parser.add_argument("--output", type=Path)
    inspect_parser.add_argument(
        "--write",
        action="store_true",
        help="write evidence; otherwise JSON is emitted only to stdout",
    )
    inspect_parser.add_argument(
        "--license-health",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="probe license services/port/lic hostname read-only (Windows)",
    )

    run_parser = subparsers.add_parser("run", help="execute one explicitly specified chain")
    run_parser.add_argument("--chain", required=True, choices=CHAINS)
    run_parser.add_argument(
        "--acceptance-mode",
        choices=ACCEPTANCE_MODES,
        default="component",
        help="component (default) or full-chain; full-chain mode is mandatory for that chain",
    )
    run_parser.add_argument("--acknowledge-commercial-software", action="store_true")
    run_parser.add_argument("--case", required=True, type=Path)
    run_parser.add_argument("--golden", required=True, type=Path)
    run_parser.add_argument("--license-evidence", required=True, type=Path)
    run_parser.add_argument("--command-spec", required=True, type=Path)
    run_parser.add_argument("--output", required=True, type=Path)
    run_parser.add_argument("--timeout", required=True, type=float)
    run_parser.add_argument("--project-root", type=Path)
    return parser


def _default_to_inspect(argv: Sequence[str] | None) -> list[str]:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if not arguments or arguments[0] not in {"inspect", "run"}:
        arguments.insert(0, "inspect")
    return arguments


def main(argv: Sequence[str] | None = None) -> int:
    arguments = build_parser().parse_args(_default_to_inspect(argv))
    environ = dict(os.environ)
    settings = Settings.from_env(
        environ,
        project_root=arguments.project_root,
        warn_legacy=False,
    )
    if arguments.mode == "inspect":
        license_probe = (
            (lambda: collect_license_health(environ=environ)) if arguments.license_health else None
        )
        evidence = build_inspection(
            settings=settings,
            environ=environ,
            license_probe=license_probe,
        )
        print(_canonical_json(evidence), end="")
        if arguments.write:
            output = arguments.output or Path(evidence["paths"]["default_output"])
            write_evidence(output, evidence)
        return 0

    request = RunRequest(
        chain=arguments.chain,
        case=arguments.case,
        golden=arguments.golden,
        license_evidence=arguments.license_evidence,
        command_spec=arguments.command_spec,
        output=arguments.output,
        timeout_seconds=arguments.timeout,
        acknowledge_commercial_software=arguments.acknowledge_commercial_software,
        acceptance_mode=arguments.acceptance_mode,
    )
    try:
        evidence = run_validation(request, settings=settings, environ=environ)
    except ValidationRefused as exc:
        evidence = {
            "schema_version": SCHEMA_VERSION,
            "mode": "run",
            "status": "refused",
            "reason": str(exc),
        }
        write_evidence(request.output, evidence)
        print(_canonical_json(evidence), end="")
        return 2
    write_evidence(request.output, evidence)
    print(_canonical_json(evidence), end="")
    return 0 if evidence["status"] == "success" else 1


if __name__ == "__main__":
    raise SystemExit(main())
