# 提前停止仿真求解

import subprocess
from pathlib import Path
from typing import Union

from engine_agent.engineering.compressor.cfd.adapter import CfxRunner
from engine_agent.engineering.compressor.context import current_compressor_runtime
from engine_agent.platform.process import RunningCommand


def start_cfx5_stop(
    solver_dir: Union[str, Path],
    cfx_bin: Union[str, Path, None] = None,
    *,
    timeout_seconds: float = 60.0,
) -> RunningCommand:
    """Start ``cfx5stop`` without blocking the shared shutdown deadline."""

    runtime = current_compressor_runtime()
    executable = (
        cfx_bin
        or runtime.settings.cfx_stop_executable
        or (r"C:/Program Files/ANSYS Inc/v212/CFX/bin/cfx5stop.exe")
    )
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be greater than zero")
    return CfxRunner(
        command_runner=runtime.command_runner,
        timeout_seconds=float(timeout_seconds),
    ).start_stop(executable, solver_dir)


def stop_cfx5_solver(
    solver_dir: Union[str, Path],
    cfx_bin: Union[str, Path, None] = None,
    *,
    timeout_seconds: float = 60.0,
) -> bool:
    """
    Stop a running ANSYS CFX solver by calling cfx5stop in batch mode.

    This function is typically used after running CFX in command-line mode
    (without GUI) to forcibly stop a solver associated with a given *.dir directory.

    Parameters
    ----------
    solver_dir : str or Path
        Directory containing the CFX solver output (*.dir folder).
        Example:
            E:/case_folder/6376/6376_6000.dir

    cfx_bin : str or Path, optional
        Full path to the cfx5stop executable.
        Default corresponds to ANSYS CFX v21.2 on Windows.

    Returns
    -------
    bool
        True if the solver stop command executed successfully.

    Raises
    ------
    subprocess.CalledProcessError
        If the cfx5stop command fails.

    Notes
    -----
    - This function does NOT check whether the solver is already stopped.
    - Intended for automation, batch runs, or LLM-driven workflow control.
    - Uses a new Windows console and inherits stdout/stderr so CFX native
      shutdown cannot block on unread pipes.
    """

    result = start_cfx5_stop(
        solver_dir,
        cfx_bin,
        timeout_seconds=timeout_seconds,
    ).wait()
    if not result.succeeded:
        raise subprocess.CalledProcessError(
            result.returncode if result.returncode is not None else -1,
            result.argv,
            output=result.stdout,
            stderr=result.stderr or result.launch_error,
        )
    return True


__all__ = ["start_cfx5_stop", "stop_cfx5_solver"]
