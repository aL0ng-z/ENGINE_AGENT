"""CFX-Post export for the complete centrifugal compressor flowpath."""

from __future__ import annotations

import csv
from io import StringIO
from pathlib import Path
from typing import Iterable, Sequence

from .adapter import CfxRunner, cfx_post_error_detail
from .centrifugal import CFD_DOMAINS, CFD_SPANS, TARGET_PERFORMANCE_FIELDS
from ..context import current_compressor_runtime


PERFORMANCE_EXPRESSIONS = (
    "IsEff2",
    "MassIn",
    "MassOut",
    "MassDif",
    "PressRatio",
    "TempRatio",
    "PtIn",
    "PtOut",
    "TtIn",
    "TtOut",
    "TorqueRotor",
    "PowerTorque",
    "PowerHt",
    "IsEff1",
    "PolyEff",
    "MaIn",
    "MaOut",
    "HtIn",
    "HtOut",
)
DEFAULT_POST_VARIABLES = (
    "Mach Number",
    "Total Pressure in Stn Frame",
    "Pressure",
    "Total Temperature in Stn Frame",
    "Temperature",
    "Velocity u",
    "Velocity v",
    "Velocity w",
    "Static Entropy",
)


def flow_filename(span: float) -> str:
    return f"{float(span)}_flow.csv"


def _table_cells(expressions: Iterable[str]) -> str:
    letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    values = tuple(expressions)
    if len(values) > len(letters):
        raise ValueError("too many CFX performance expressions")
    return "\n".join(
        f'    {letters[index]}1="{name}"\n    {letters[index]}2="={name}"'
        for index, name in enumerate(values)
    )


def generate_centrifugal_post_script(
    res_file: str | Path,
    output_dir: str | Path,
    cse_path: str | Path,
    *,
    spans: Sequence[float] = CFD_SPANS,
    domains: Sequence[str] = CFD_DOMAINS,
    variables: Sequence[str] = DEFAULT_POST_VARIABLES,
) -> Path:
    """Generate three span exports, each containing all three flow domains."""

    if tuple(domains) != CFD_DOMAINS:
        raise ValueError(f"centrifugal post-processing domains must be {CFD_DOMAINS}")
    if tuple(float(span) for span in spans) != CFD_SPANS:
        raise ValueError(f"centrifugal post-processing spans must be {CFD_SPANS}")
    output = Path(output_dir).resolve()
    output.mkdir(parents=True, exist_ok=True)
    performance_file = output / "performance.txt"
    script = f"""COMMAND FILE:
  CFX Post Version = 21.2
END
>load filename={Path(res_file).resolve().as_posix()}, force_reload=true
> turbo init
TABLE:CentrifugalPerformance
  TABLE CELLS:
{_table_cells(PERFORMANCE_EXPRESSIONS)}
  END
END
TABLE:CentrifugalPerformance
  Export Table Only=True
  Table Export Separator=Tab
END
>table save={performance_file.as_posix()}, name=CentrifugalPerformance
"""
    variable_list = ", ".join(variables)
    for span in spans:
        surfaces: list[str] = []
        for domain in domains:
            surface = f"Span {int(round(span * 100)):02d} {domain}"
            surfaces.append(surface)
            script += f"""
TURBO SURFACE:{surface}
  Option=Constant Span
  Turbo Domain List={domain}
  Span={float(span):.12g}
  Surface Type=Slice
END
"""
        locations = ", ".join(f"/TURBO SURFACE:{name}" for name in surfaces)
        script += f"""
EXPORT:
  Export File={(output / flow_filename(span)).as_posix()}
  Export Type=Generic
  CSV Type=CSV
  Location List={locations}
  Separator=", "
  Include Header=On
  Export Connectivity=On
  Precision=8
  Variable List={variable_list}
  Overwrite=On
END
>export
"""
    script += ">quit\n"
    path = Path(cse_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(script, encoding="utf-8")
    return path


def _write_dry_run_flow(path: Path, span: float) -> None:
    sections: list[str] = []
    header = "X, Y, Z, Mach Number, Total Pressure in Stn Frame, Pressure, Total Temperature in Stn Frame, Temperature, Velocity u, Velocity v, Velocity w, Static Entropy"
    for domain_index, domain in enumerate(CFD_DOMAINS):
        base = float(domain_index + 1)
        sections.append(
            "\n".join(
                (
                    "[Name]",
                    f"Span {int(span * 100):02d} {domain}",
                    "[Data]",
                    header,
                    f"{base}, 0, {span}, 0.2, 150000, 120000, 300, 290, 10, 0, 0, 1",
                    f"{base}, 1, {span}, 0.3, 155000, 125000, 302, 292, 11, 0, 0, 1.1",
                    f"{base}, 0, {span + 0.01}, 0.25, 152000, 122000, 301, 291, 10.5, 0, 0, 1.05",
                    "[Faces]",
                    "0, 1, 2",
                )
            )
        )
    path.write_text("\n".join(sections) + "\n", encoding="utf-8")


def run_cfx_post_export(
    res_file: str,
    output_dir: str,
    cfx_post_exe: str | None = None,
    turbo_domain: str | None = None,
    spans: Sequence[float] | None = None,
    variables: Sequence[str] | None = None,
) -> None:
    """Export native performance and 10/50/90%-span data for all domains."""

    del turbo_domain
    runtime = current_compressor_runtime()
    settings = runtime.settings
    output = Path(output_dir).resolve()
    span_values = tuple(float(value) for value in (spans or CFD_SPANS))
    cse = generate_centrifugal_post_script(
        res_file,
        output,
        output / "centrifugal_post.cse",
        spans=span_values,
        variables=tuple(variables or DEFAULT_POST_VARIABLES),
    )
    performance = output / "performance.txt"
    flow_files = [output / flow_filename(span) for span in span_values]
    if settings.cfd_dry_run:
        performance.write_text(
            "IsEff2\tMassOut\tPressRatio\n0.82\t12.5\t3.1\n", encoding="utf-8"
        )
        for span, path in zip(span_values, flow_files, strict=True):
            _write_dry_run_flow(path, span)
        return
    executable = cfx_post_exe or settings.cfx_post_executable
    if not executable:
        raise ValueError("ENGINE_AGENT_CFX_POST_EXE is not configured")
    expected_outputs = (performance, *flow_files)
    error_log = output / "cfdpost_error.log"
    for stale_path in (*expected_outputs, error_log):
        stale_path.unlink(missing_ok=True)
    result = CfxRunner(
        command_runner=runtime.command_runner,
        timeout_seconds=settings.command_timeout_seconds,
    ).run_batch(
        executable,
        cse,
        cwd=output,
        expected_outputs=expected_outputs,
    )
    engine_error = (
        error_log.read_text(encoding="utf-8", errors="replace").strip()
        if error_log.is_file()
        else ""
    )
    reported_error = cfx_post_error_detail(result)
    if not result.succeeded or engine_error or reported_error:
        detail = (
            engine_error
            or reported_error
            or result.stderr.strip()
            or result.launch_error
            or "CFX-Post failed"
        )
        raise RuntimeError(detail)


def read_native_performance(path: str | Path) -> dict[str, float]:
    with Path(path).open("r", encoding="utf-8-sig", newline="") as handle:
        row = next(csv.DictReader(handle, delimiter="\t"), None)
    if row is None:
        raise ValueError(f"performance file has no data: {path}")
    missing = [field for field in TARGET_PERFORMANCE_FIELDS if field not in row]
    if missing:
        raise ValueError(f"performance file is missing native fields: {missing}")
    return {field: float(str(row[field]).split("[", 1)[0].strip()) for field in TARGET_PERFORMANCE_FIELDS}


def read_native_flow_sections(path: str | Path) -> dict[str, list[dict[str, str]]]:
    """Return all three named Data blocks from one native Generic export."""

    lines = Path(path).read_text(encoding="utf-8-sig", errors="strict").splitlines()
    starts = [index for index, line in enumerate(lines) if line.strip() == "[Name]"]
    sections: dict[str, list[dict[str, str]]] = {}
    for block_index, start in enumerate(starts):
        end = starts[block_index + 1] if block_index + 1 < len(starts) else len(lines)
        name = next(line.strip() for line in lines[start + 1 : end] if line.strip())
        data_index = next(index for index in range(start, end) if lines[index].strip() == "[Data]")
        faces_index = next(index for index in range(data_index, end) if lines[index].strip() == "[Faces]")
        table = "\n".join(line for line in lines[data_index + 1 : faces_index] if line.strip())
        sections[name] = list(csv.DictReader(StringIO(table), skipinitialspace=True))
    return sections


__all__ = [
    "DEFAULT_POST_VARIABLES",
    "PERFORMANCE_EXPRESSIONS",
    "flow_filename",
    "generate_centrifugal_post_script",
    "read_native_flow_sections",
    "read_native_performance",
    "run_cfx_post_export",
]
