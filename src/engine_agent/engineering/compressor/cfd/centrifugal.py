"""Pure file builders for the complete three-domain centrifugal CFD case."""

from __future__ import annotations

import re
from pathlib import Path


CFD_DOMAINS = ("impeller", "diff_rad", "diff_ax")
CFD_SPANS = (0.1, 0.5, 0.9)
TARGET_PERFORMANCE_FIELDS = ("IsEff2", "MassOut", "PressRatio")

_COMPOSITES = (
    "Primitive 2D,Primitive 2D A,Primitive 2D AA,Primitive 2D AB,"
    "Primitive 2D AC,Primitive 2D B,Primitive 2D C,Primitive 2D D,"
    "Primitive 2D E,Primitive 2D F,Primitive 2D G,Primitive 2D H,"
    "Primitive 2D I,Primitive 2D K,Primitive 2D L,Primitive 2D M,"
    "Primitive 2D N,Primitive 2D O,Primitive 2D P,Primitive 2D Q,"
    "Primitive 2D R,Primitive 2D S,Primitive 2D T,Primitive 2D U,"
    "Primitive 2D V,Primitive 2D W,Primitive 2D X,Primitive 2D Z,"
    "Rotor_stator_10_left,Rotor_stator_10_right,Rotor_stator_20_left,"
    "Rotor_stator_20_right,bc_11,bc_11 11,bc_12 13,bc_12 14,bc_13,"
    "bc_13 2,bc_13 6,bc_14 6,bc_14 7,bc_14 8,bc_15 3,"
    "diffuser_axial,diffuser_axial_HUB,diffuser_axial_HUB_DOWNSTREAM_1,"
    "diffuser_axial_HUB_UPSTREAM_1,diffuser_axial_OUTFLOW,"
    "diffuser_axial_PER1,diffuser_axial_PER2,diffuser_axial_SHROUD,"
    "diffuser_axial_diff_ax,diffuser_radial,diffuser_radial_HUB,"
    "diffuser_radial_HUB_UPSTREAM_1,diffuser_radial_PER1,"
    "diffuser_radial_PER2,diffuser_radial_SHROUD,diffuser_radial_diff_rad,"
    "impeller,impeller_HUB,impeller_HUB_DOWNSTREAM_1,"
    "impeller_HUB_UPSTREAM_1,impeller_INFLOW,impeller_PER1,impeller_PER2,"
    "impeller_SHROUD,impeller_SHROUD_DOWNSTREAM_1,"
    "impeller_SHROUD_UPSTREAM_1,impeller_imp_main,impeller_imp_spl"
)


def render_autogrid_script(project_trb: str | Path, mesh_output: str | Path) -> str:
    """Open a case-owned TRB/geomTurbo pair and export its three-domain CGNS mesh."""

    project = Path(project_trb).resolve().as_posix()
    mesh = Path(mesh_output).resolve().as_posix()
    return (
        "script_version(2.2)\n"
        f'a5_open_project("{project}")\n'
        "select_all_rows()\n"
        "a5_generate_b2b()\n"
        "a5_start_3d_generation()\n"
        f'a5_save_mesh("{mesh}")\n'
    )


def render_cfx_pre_session(
    base_def: str | Path,
    cgns_file: str | Path,
    output_def: str | Path,
    *,
    cfx_version: str = "21.2",
) -> str:
    """Replace the baseline mesh while retaining its complete domain setup."""

    base = Path(base_def).resolve().as_posix()
    cgns = Path(cgns_file).resolve().as_posix()
    output = Path(output_def).resolve().as_posix()
    return f"""# Centrifugal CFX-Pre session
COMMAND FILE:
  CFX Pre Version = {cfx_version}
END

>load filename="{base}", mode=def, recoverSession=no, replaceFlow=yes, overwrite=yes
> update
>gtmAction, op=deleteComposite, {_COMPOSITES}
>gtmAction, op=deleteAssembly, Assembly,Assembly 2,Assembly 3
> update
>gtmImport filename="{cgns}", type=CGNS, units=mm, genOpt= -n, specOpt= -P -E -c -f -i0, nameStrategy= Assembly
> update
>writeCaseFile filename="{output}",operation=write def file
> update
"""


def _replace_once(text: str, pattern: str, replacement: str, label: str) -> str:
    updated, count = re.subn(pattern, replacement, text, count=1, flags=re.MULTILINE)
    if count != 1:
        raise ValueError(f"complete CCL template has no unique {label}")
    return updated


def render_centrifugal_ccl(
    template_file: str | Path,
    *,
    outlet_pressure_atm: float,
    rotation_speed_rpm: float,
    inlet_total_pressure_atm: float,
    inlet_total_temperature_k: float,
    minimum_iterations: int = 30,
    maximum_iterations: int = 30,
) -> str:
    """Render one private complete CCL without changing its three-domain topology."""

    text = Path(template_file).read_text(encoding="utf-8-sig", errors="strict")
    for domain in CFD_DOMAINS:
        count = len(re.findall(rf"^\s*DOMAIN:\s*{re.escape(domain)}\s*$", text, re.MULTILINE))
        if count != 1:
            raise ValueError(f"CCL must contain exactly one {domain} domain, got {count}")
    replacements = (
        (r"^(\s*BCPsOut\s*=\s*).+$", rf"\g<1>{float(outlet_pressure_atm):.12g} [atm]", "BCPsOut"),
        (r"^(\s*BCPtIn\s*=\s*).+$", rf"\g<1>{float(inlet_total_pressure_atm):.12g} [atm]", "BCPtIn"),
        (r"^(\s*BCRotSpeed\s*=\s*).+$", rf"\g<1>{float(rotation_speed_rpm):.12g} [rev min^-1]", "BCRotSpeed"),
        (r"^(\s*BCTtIn\s*=\s*).+$", rf"\g<1>{float(inlet_total_temperature_k):.12g} [K]", "BCTtIn"),
        (r"^(\s*Minimum Number of Iterations\s*=\s*)\d+\s*$", rf"\g<1>{int(minimum_iterations)}", "minimum iterations"),
        (r"^(\s*Maximum Number of Iterations\s*=\s*)\d+\s*$", rf"\g<1>{int(maximum_iterations)}", "maximum iterations"),
    )
    for pattern, replacement, label in replacements:
        text = _replace_once(text, pattern, replacement, label)
    if minimum_iterations > maximum_iterations:
        raise ValueError("minimum_iterations cannot exceed maximum_iterations")
    return text


def read_centrifugal_ccl_config(path: str | Path) -> dict[str, float | int | str]:
    """读取已发布 CCL 的实际工况；旧文件缺失的字段不由新请求补齐。"""

    source = Path(path)
    if not source.is_file():
        return {}
    text = source.read_text(encoding="utf-8-sig")
    fields = {
        "outlet_pressure": (r"BCPsOut", float),
        "inlet_total_pressure_atm": (r"BCPtIn", float),
        "inlet_total_temperature_k": (r"BCTtIn", float),
        "rotation_speed_rpm": (r"BCRotSpeed", float),
        "min_iterations": (r"Minimum Number of Iterations", int),
        "max_iterations": (r"Maximum Number of Iterations", int),
    }
    result = {}
    for key, (label, convert) in fields.items():
        match = re.search(rf"^\s*{label}\s*=\s*([-+\d.eE]+)", text, re.MULTILINE)
        if match is not None:
            result[key] = convert(match.group(1))
    from .solver_settings import read_cfx_turbulence_model

    turbulence = read_cfx_turbulence_model(text)
    if turbulence is not None:
        result["turbulence_model"] = turbulence
    return result


__all__ = [
    "CFD_DOMAINS",
    "CFD_SPANS",
    "TARGET_PERFORMANCE_FIELDS",
    "render_autogrid_script",
    "render_centrifugal_ccl",
    "render_cfx_pre_session",
    "read_centrifugal_ccl_config",
]
