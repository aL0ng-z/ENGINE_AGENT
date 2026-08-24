"""
cfx_post_llm_tool.py
===========后处理
LLM-friendly one-click CFX-Post batch export tool.
"""

import os
import subprocess
from typing import List
from engine_agent.engineering.compressor.cfd.adapter import CfxRunner
from engine_agent.engineering.compressor.context import current_compressor_runtime


def run_cfx_post_export(
    res_file: str,
    output_dir: str,
    cfx_post_exe: str | None = None,
    turbo_domain: str = "R0",
    spans: List[float] | None = None,
    variables: List[str] | None = None,
) -> None:
    """
    【LLM Tool】One-click CFX-Post batch export.
    """

    settings = current_compressor_runtime().settings
    cfx_post_exe = cfx_post_exe or settings.cfx_post_executable
    if not cfx_post_exe:
        raise ValueError("cfx_post_exe is required (or set ENGINE_AGENT_CFX_POST_EXE)")

    # ---------- Defaults ----------
    if spans is None:
        spans = [0.1 * i for i in range(1, 10)]

    if variables is None:
        variables = [
            "Mach Number",
            "Total Pressure in Stn Frame",
            "Pressure",
            "Total Temperature in Stn Frame",
            "Temperature",
            " Velocity u",
            " Velocity v",
            " Velocity w",
            "Static Entropy",
        ]

    os.makedirs(output_dir, exist_ok=True)
    res_file = res_file.replace("\\", "/")
    output_dir = output_dir.replace("\\", "/")

    cse_path = f"{output_dir}/cfx_post_export.cse"
    perf_file = f"{output_dir}/performance.txt"

    var_list = ", ".join(variables)

    # ---------- CFX-Post script ----------
    script = f"""COMMAND FILE:
  CFX Post Version = 21.2
END

>load filename={res_file}, force_reload=true
> turbo init

TABLE:Performance
  TABLE CELLS:
    A1="MassFlow"
    B1="Efficiency"
    C1="PressureRatio"
    A2="=-massFlow()@outlet*16"
    B2="=massFlowAve(Isentropic Compression Efficiency)@outlet"
    C2="=(massFlowAve(Total Pressure in Stn Frame)@outlet+1[atm])/(massFlowAve(Total Pressure in Stn Frame)@inlet+1[atm])"
  END
END

TABLE:Performance
  Export Table Only=True
  Table Export Separator=Tab
END
>table save={perf_file}, name=Performance
"""

    # ---------- Span-wise ----------
    for i, span in enumerate(spans, start=1):
        script += f"""
TURBO SURFACE:Turbo Surface {i}
  Option=Constant Span
  Turbo Domain List={turbo_domain}
  Span={span}
  Surface Type=Slice
END

EXPORT:
  Export File={output_dir}/{span}_flow.csv
  Export Type=Generic
  CSV Type=CSV
  Location List=/TURBO SURFACE:Turbo Surface {i}
  Separator=", "
  Include Header=On
  Export Connectivity=On
  Precision=8
  Variable List={var_list}
  Overwrite=On
END
>export
"""

    # ---------- Blade / Hub / Shroud ----------
    for surface in ("blade", "hub", "shround"):
        script += f"""
EXPORT:
  Export File={output_dir}/{surface}_flow.csv
  Export Type=Generic
  CSV Type=CSV
  Location List={surface}
  Separator=", "
  Include Header=On
  Export Connectivity=On
  Precision=8
  Variable List={var_list}
  Overwrite=On
END
>export
"""

    with open(cse_path, "w", encoding="utf-8") as f:
        f.write(script)

    expected_outputs = [perf_file]
    expected_outputs.extend(f"{output_dir}/{span}_flow.csv" for span in spans)
    expected_outputs.extend(
        f"{output_dir}/{surface}_flow.csv" for surface in ("blade", "hub", "shround")
    )
    result = CfxRunner(
        command_runner=current_compressor_runtime().command_runner,
        timeout_seconds=settings.command_timeout_seconds,
    ).run_batch(
        cfx_post_exe,
        cse_path,
        cwd=output_dir,
        expected_outputs=expected_outputs,
    )
    if not result.succeeded:
        raise subprocess.CalledProcessError(
            result.returncode if result.returncode is not None else -1,
            result.argv,
            output=result.stdout,
            stderr=result.stderr or result.launch_error,
        )


__all__ = ["run_cfx_post_export"]
