#!/usr/bin/env python3
"""Fluent Journal 生成、进程执行、日志、产物和后处理流水线。"""

from __future__ import annotations

from contextlib import closing
from engine_agent.platform.process import iter_process_output
from engine_agent.engineering.combustion.adapters.outbound.process import (
    FluentStopped,
    launch_fluent,
    terminate_process_tree,
)

import locale
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import IO, Callable, Mapping, Sequence

from .common import (
    CaseSpec,
    PipelineError,
    PreparedCase,
    ProjectPaths,
    ValidationError,
    atomic_write_json,
    atomic_write_text,
    validate_case_outputs,
    validate_simulation_assets,
)

DEFAULT_FLUENT_PATH = Path(r"C:\Program Files\ANSYS Inc\v212\fluent\ntbin\win64\fluent.exe")
DEFAULT_CORES = 30
CORE_ARTIFACT_SUFFIXES = (".pdf", ".plt", ".cas.h5", ".dat.h5")
PERFORMANCE_REPORT_NAME = "performance_report.out"
PERFORMANCE_HISTORY_NAME = "performance_history.out"
PERFORMANCE_PROBE_JOURNAL_NAME = "performance_probe.jou"
PERFORMANCE_PROBE_LOG_NAME = "performance_probe.log"
PERFORMANCE_PROBE_CORES = 2
REQUIRED_ARTIFACT_LABELS = (*CORE_ARTIFACT_SUFFIXES, PERFORMANCE_REPORT_NAME)

# 这些是 Journal 真正使用的字段，故意不从 CSV_HEADERS 派生。
# GEOMETRY_ID 只关联任务，FUEL_LHV 只用于 Python 性能计算。
JOURNAL_FIELDS = frozenset(
    {
        "CASE_FILE",
        "DATA_FILE",
        "OUTPUT_DIR",
        "MFR_A",
        "MFR_F",
        "P0",
        "T_F",
        "T_A",
        "ITS",
        "OUT",
    }
)
_PLACEHOLDER_RE = re.compile(r"\{\{([A-Z0-9_]+)\}\}")
_FLUENT_21_2_PICK_INDEX = {
    "perf_mf_air": 4,
    "perf_mf_fuel": 4,
    "perf_mf_out": 4,
    "perf_pt_air": 3,
    "perf_pt_out": 3,
    "perf_tt_air": 3,
    "perf_tt_out": 3,
    "perf_qs_air": 3,
    "perf_qs_fuel": 3,
    "perf_qs_out": 3,
}

_LOG_FAILURE_PATTERNS = (
    ("fatal error", re.compile(r"fatal\s+error", re.IGNORECASE)),
    (
        "floating point exception",
        re.compile(r"floating\s+point\s+exception", re.IGNORECASE),
    ),
    (
        "divergence detected",
        re.compile(r"divergence\s+detected", re.IGNORECASE),
    ),
    (
        "abnormal termination",
        re.compile(r"abnormal\s+termination", re.IGNORECASE),
    ),
    (
        "Fluent Error:",
        re.compile(r"^\s*(?:fluent\s+)?error\s*:", re.IGNORECASE),
    ),
)


class BatchInterrupted(PipelineError):
    """用户中断当前仿真或批处理。"""


@dataclass(frozen=True)
class CaseResult:
    """单工况的终态摘要。"""

    case_id: str
    succeeded: bool
    status: Mapping[str, object]


PopenFactory = Callable[..., subprocess.Popen[bytes]]
PostprocessCallable = Callable[[Path], object]


def _relative_journal_path(path: Path, root: Path) -> str:
    try:
        relative = path.resolve(strict=False).relative_to(root.resolve())
    except ValueError as exc:
        raise ValidationError(f"Journal 路径逃逸 Code 根目录：{path}") from exc
    return "./" + relative.as_posix()


def load_template(path: Path | str) -> str:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ValidationError(f"无法读取 UTF-8 Journal 模板 {path}：{exc}") from exc
    if not text:
        raise ValidationError(f"Journal 模板为空：{path}")
    return text


def render_journal(template: str, case: CaseSpec, paths: ProjectPaths) -> str:
    """校验并单次替换 Journal 白名单占位符。"""

    names = _PLACEHOLDER_RE.findall(template)
    unknown = sorted(set(names) - JOURNAL_FIELDS)
    missing = sorted(JOURNAL_FIELDS - set(names))
    if unknown or missing:
        details: list[str] = []
        if unknown:
            details.append("未知占位符：" + ", ".join(unknown))
        if missing:
            details.append("缺少占位符：" + ", ".join(missing))
        raise ValidationError("Journal 模板不完整；" + "；".join(details))

    output_dir = paths.simulation_outputs / case.out
    replacements = {
        "CASE_FILE": _relative_journal_path(paths.design_point_case, paths.root),
        "DATA_FILE": _relative_journal_path(paths.design_point_data, paths.root),
        "OUTPUT_DIR": _relative_journal_path(output_dir, paths.root),
        "MFR_A": format(case.mfr_a, ".17g"),
        "MFR_F": format(case.mfr_f, ".17g"),
        "P0": format(case.p0, ".17g"),
        "T_F": format(case.t_f, ".17g"),
        "T_A": format(case.t_a, ".17g"),
        "ITS": str(case.iterations),
        "OUT": case.out,
    }
    rendered = _PLACEHOLDER_RE.sub(lambda match: replacements[match.group(1)], template)
    rendered = rendered.replace(
        "; Fluent 24.2 batch template. All paths are relative to the Code directory.",
        "; Fluent 21.2 batch template. Paths are relative to the EngineAgent project root.",
    )
    # Fluent 21.2's ``pick-a-real`` selector depends on the unit printed in the
    # named-expression table.  Omitting it returns ``#f`` even when evaluation
    # succeeds; the validated selectors below cover kg/s, Pa/K and W outputs.
    for expression_name, token_index in _FLUENT_21_2_PICK_INDEX.items():
        command = f"/define/named-expressions/compute {expression_name}"
        rendered = rendered.replace(
            f'(pick-a-real "{command}")',
            f'(pick-a-real "{command}" {token_index})',
        )
    if "{{" in rendered or "}}" in rendered:
        raise ValidationError("Journal 模板含格式不完整的占位符")
    return rendered


def build_fluent_command(
    fluent_path: Path | str, cores: int, journal_path: Path | str
) -> list[str]:
    if not isinstance(cores, int) or isinstance(cores, bool) or cores <= 0:
        raise ValidationError("--cores 必须是正整数")
    return [
        str(fluent_path),
        "3ddp",
        "-g",
        "-wait",
        f"-t{cores}",
        "-i",
        str(journal_path),
    ]


def render_performance_probe_journal(
    prepared: PreparedCase,
    root: Path | str,
) -> str:
    """生成读取已求解 Case/Data 的零迭代性能提取 Journal。"""

    root_path = Path(root).resolve()
    solved_case = prepared.output_dir / f"{prepared.spec.out}.cas.h5"
    history_path = prepared.output_dir / PERFORMANCE_HISTORY_NAME
    case_path = _relative_journal_path(solved_case, root_path)
    report_path = _relative_journal_path(history_path, root_path)
    definitions = (
        "/solve/report-definitions/add mass_flow_air_in_kg_s flux-massflow zone-names airinlet () q",
        "/solve/report-definitions/add mass_flow_fuel_in_kg_s flux-massflow zone-names fuelinlet () q",
        "/solve/report-definitions/add mass_flow_out_kg_s flux-massflow zone-names outlet () q",
        "/solve/report-definitions/add total_pressure_air_in_pa surface-massavg surface-names airinlet () field total-pressure q",
        "/solve/report-definitions/add total_pressure_out_pa surface-massavg surface-names outlet () field total-pressure q",
        "/solve/report-definitions/add total_temperature_air_in_k surface-massavg surface-names airinlet () field total-temperature q",
        "/solve/report-definitions/add total_temperature_out_k surface-massavg surface-names outlet () field total-temperature q",
        "/solve/report-definitions/add sensible_heat_air_in_w surface-flowrate surface-names airinlet () field sensible-enthalpy q",
        "/solve/report-definitions/add sensible_heat_fuel_in_w surface-flowrate surface-names fuelinlet () field sensible-enthalpy q",
        "/solve/report-definitions/add sensible_heat_out_w surface-flowrate surface-names outlet () field sensible-enthalpy q",
    )
    report_names = " ".join(
        line.split("/solve/report-definitions/add ", 1)[1].split(" ", 1)[0] for line in definitions
    )
    lines = [
        '/file/set-tui-version "21.2"',
        f'/file/read-case-data "{case_path}"',
        "/solve/report-plots/delete-all",
        "yes",
        "/solve/report-definitions/delete-all",
        "yes",
        *definitions,
        (
            "/solve/report-files/add performance_history report-defs "
            f"({report_names}) frequency 1 frequency-of iteration "
            f'file-name "{report_path}" q q'
        ),
        "/solve/iterate 0",
        "exit ok",
    ]
    return "\n".join(lines) + "\n"


def _validate_fluent_executable(path: Path | str) -> Path:
    executable = Path(path).expanduser().resolve()
    try:
        valid = executable.is_file() and executable.stat().st_size > 0
    except OSError:
        valid = False
    if not valid:
        raise ValidationError(f"Fluent 可执行文件缺失、为空或不是普通文件：{executable}")
    return executable


def prepare_cases(
    cases: Sequence[CaseSpec],
    *,
    paths: ProjectPaths,
    fluent_path: Path | str = DEFAULT_FLUENT_PATH,
    cores: int = DEFAULT_CORES,
    template: str | None = None,
) -> list[PreparedCase]:
    """在任何写入前完成整批资产、路径、模板和命令预检。"""

    validate_simulation_assets(paths)
    validate_case_outputs(cases, paths)
    executable = _validate_fluent_executable(fluent_path)
    if not isinstance(cores, int) or isinstance(cores, bool) or cores <= 0:
        raise ValidationError("--cores 必须是正整数")
    template_text = load_template(paths.journal_template) if template is None else template

    prepared: list[PreparedCase] = []
    for case in cases:
        output_dir = paths.simulation_outputs / case.out
        journal_path = output_dir / "generated.jou"
        prepared.append(
            PreparedCase(
                spec=case,
                journal_text=render_journal(template_text, case, paths),
                output_dir=output_dir,
                journal_path=journal_path,
                command=build_fluent_command(executable, cores, journal_path),
            )
        )
    return prepared


def scan_log_line(line: str) -> list[str]:
    return [label for label, pattern in _LOG_FAILURE_PATTERNS if pattern.search(line)]


def stream_process_output(
    process: subprocess.Popen[bytes],
    log_stream: IO[str],
    console: IO[str] | None = None,
    failure_sink: list[dict[str, str]] | None = None,
    *,
    timeout_seconds: float = 14400.0,
    check_cancelled: Callable[[], None] | None = None,
    terminator: Callable = terminate_process_tree,
) -> tuple[int, list[dict[str, str]]]:
    """将 Fluent 合并输出逐行写入终端与日志。"""

    if process.stdout is None:
        raise PipelineError("Fluent 子进程未提供可读取的合并输出流")
    destination = console if console is not None else sys.stdout
    encoding = locale.getpreferredencoding(False) or "utf-8"
    failures = failure_sink if failure_sink is not None else []
    with closing(
        iter_process_output(
            process,
            timeout_seconds=timeout_seconds,
            check_cancelled=check_cancelled,
            terminate=terminator,
        )
    ) as lines:
        for raw_line in lines:
            line = (
                raw_line.decode(encoding, errors="replace")
                if isinstance(raw_line, bytes)
                else str(raw_line)
            )
            destination.write(line)
            destination.flush()
            log_stream.write(line)
            log_stream.flush()
            failures.extend(
                {"pattern": name, "line": line.rstrip("\r\n")} for name in scan_log_line(line)
            )
    return_code = process.poll()
    if return_code is None:
        raise PipelineError("Fluent 子进程结束后未提供返回码")
    return int(return_code), failures


def _nonempty_file(path: Path) -> bool:
    try:
        return path.is_file() and path.stat().st_size > 0
    except OSError:
        return False


def check_artifacts(
    output_dir: Path | str,
    output_name: str,
    *,
    require_performance_history: bool = False,
) -> tuple[bool, dict[str, dict[str, object]]]:
    """验收四类求解文件与必需性能报告。"""

    directory = Path(output_dir)
    targets = {suffix: directory / f"{output_name}{suffix}" for suffix in CORE_ARTIFACT_SUFFIXES}
    targets[PERFORMANCE_REPORT_NAME] = directory / PERFORMANCE_REPORT_NAME
    if require_performance_history:
        targets[PERFORMANCE_HISTORY_NAME] = directory / PERFORMANCE_HISTORY_NAME
    checks = {
        label: {"path": str(path), "ok": _nonempty_file(path)} for label, path in targets.items()
    }
    return all(bool(item["ok"]) for item in checks.values()), checks


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _initial_status(prepared: PreparedCase) -> dict[str, object]:
    return {
        "case_id": prepared.spec.case_id,
        "geometry_id": prepared.spec.geometry_id,
        "execution_status": "running",
        "convergence_status": "not_evaluated",
        "postprocess_status": "pending",
        "performance_status": "pending",
        "performance_invalid_reasons": [],
        "performance_probe_status": "pending",
        "performance_probe_command": [],
        "performance_probe_return_code": None,
        "performance_probe_log_failures": [],
        "parameters": prepared.spec.parameters(),
        "iteration_request": {
            "semantics": "incremental_iterations",
            "count": prepared.spec.iterations,
        },
        "command": list(prepared.command),
        "started_at": _now_iso(),
        "finished_at": None,
        "return_code": None,
        "process_ok": None,
        "log_ok": None,
        "artifacts_ok": None,
        "artifact_checks": {},
        "log_failures": [],
        "failure_reason": None,
    }


def _finish_status(
    status: dict[str, object],
    *,
    execution_status: str,
    postprocess_status: str,
    return_code: int | None,
    process_ok: bool | None,
    log_ok: bool | None,
    artifacts_ok: bool | None,
    artifact_checks: Mapping[str, object],
    log_failures: Sequence[Mapping[str, str]],
    failure_reason: str | None,
) -> None:
    status.update(
        {
            "execution_status": execution_status,
            "postprocess_status": postprocess_status,
            "finished_at": _now_iso(),
            "return_code": return_code,
            "process_ok": process_ok,
            "log_ok": log_ok,
            "artifacts_ok": artifacts_ok,
            "artifact_checks": dict(artifact_checks),
            "log_failures": list(log_failures),
            "failure_reason": failure_reason,
        }
    )


def _popen_kwargs(root: Path) -> dict[str, object]:
    kwargs: dict[str, object] = {
        "cwd": str(root),
        "stdout": subprocess.PIPE,
        "stderr": subprocess.STDOUT,
        "shell": False,
    }
    creation_flag = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    if os.name == "nt" and creation_flag:
        kwargs["creationflags"] = creation_flag
    return kwargs


def _relocate_fluent_sidecars(
    root: Path,
    output_dir: Path,
    process: subprocess.Popen[bytes],
) -> tuple[Path, ...]:
    """Move Fluent's PID-scoped transcript files out of the checkout root."""

    pid = getattr(process, "pid", None)
    if isinstance(pid, bool) or not isinstance(pid, int) or pid <= 0:
        return ()
    relocated: list[Path] = []
    for pattern in (f"fluent-*-{pid}.trn", f"cleanup-fluent-*-{pid}.bat"):
        for source in root.glob(pattern):
            if not source.is_file():
                continue
            destination = output_dir / source.name
            source.replace(destination)
            relocated.append(destination)
    return tuple(relocated)


def _default_postprocess(case_dir: Path) -> object:
    from .postprocess import postprocess_case

    return postprocess_case(case_dir)


def _record_performance_status(status: dict[str, object], postprocess_result: object) -> None:
    """从后处理摘要中只提取性能有效性，不复制整组指标。"""

    performance: object = postprocess_result
    if isinstance(postprocess_result, Mapping):
        performance = postprocess_result.get("performance", postprocess_result)
    if not isinstance(performance, Mapping):
        status["performance_status"] = "not_reported"
        status["performance_invalid_reasons"] = ["postprocess_result_missing_performance_status"]
        return
    value = performance.get("performance_status")
    reasons = performance.get("invalid_reasons", [])
    status["performance_status"] = (
        value if value in {"valid", "partial", "invalid"} else "not_reported"
    )
    status["performance_invalid_reasons"] = (
        [str(item) for item in reasons]
        if isinstance(reasons, Sequence) and not isinstance(reasons, (str, bytes))
        else []
    )


def run_case(
    prepared: PreparedCase,
    *,
    root: Path | str,
    popen_factory: PopenFactory | None = None,
    postprocess_func: PostprocessCallable | None = None,
    console: IO[str] | None = None,
    terminator: Callable[[subprocess.Popen[bytes]], None] = terminate_process_tree,
    timeout_seconds: float = 14400.0,
    probe_timeout_seconds: float = 300.0,
    check_cancelled: Callable[[], None] | None = None,
) -> CaseResult:
    """执行单工况，验收必需产物并自动后处理。"""

    root_path = Path(root).resolve()
    output_dir = prepared.output_dir
    status_path = output_dir / "status.json"
    log_path = output_dir / "fluent.log"
    status = _initial_status(prepared)
    process_factory = popen_factory or launch_fluent
    process_postprocess = postprocess_func or _default_postprocess

    process: subprocess.Popen[bytes] | None = None
    probe_process: subprocess.Popen[bytes] | None = None
    return_code: int | None = None
    probe_return_code: int | None = None
    process_error: str | None = None
    probe_error: str | None = None
    stream_complete = True
    probe_stream_complete = True
    log_failures: list[dict[str, str]] = []
    probe_log_failures: list[dict[str, str]] = []
    artifacts_ok: bool | None = None
    artifact_checks: dict[str, dict[str, object]] = {}

    output_dir.parent.mkdir(parents=True, exist_ok=True)
    try:
        output_dir.mkdir(parents=False, exist_ok=False)
    except FileExistsError as exc:
        raise ValidationError(f"输出目录在执行前已出现：{output_dir}") from exc

    try:
        if check_cancelled is not None:
            check_cancelled()
        atomic_write_text(prepared.journal_path, prepared.journal_text)
        atomic_write_json(status_path, status)
        with log_path.open("w", encoding="utf-8", newline="\n") as log_stream:
            try:
                process = process_factory(list(prepared.command), **_popen_kwargs(root_path))
            except OSError as exc:
                process_error = f"Fluent 启动失败：{exc}"
                log_stream.write(process_error + "\n")
                log_stream.flush()
            else:
                try:
                    return_code, _ = stream_process_output(
                        process,
                        log_stream,
                        console,
                        log_failures,
                        timeout_seconds=timeout_seconds,
                        check_cancelled=check_cancelled,
                        terminator=terminator,
                    )
                except FluentStopped:
                    raise
                except Exception as exc:
                    status["timed_out"] = isinstance(exc, TimeoutError)
                    process_error = f"Fluent 日志流或进程等待失败：{exc}"
                    stream_complete = False
                    if process.poll() is None:
                        terminator(process)
                    return_code = process.poll()
                    try:
                        log_stream.write(process_error + "\n")
                        log_stream.flush()
                    except OSError:
                        pass

        if process is not None:
            _relocate_fluent_sidecars(root_path, output_dir, process)

        process_ok = process is not None and process_error is None and return_code == 0
        log_ok = process is not None and stream_complete and not log_failures
        artifacts_ok, artifact_checks = check_artifacts(output_dir, prepared.spec.out)
        solver_ok = bool(process_ok and log_ok and artifacts_ok)
        reasons: list[str] = []
        if process_error:
            reasons.append(process_error)
        elif not process_ok:
            reasons.append(f"Fluent 返回非零状态：{return_code}")
        if not log_ok:
            reasons.append("fluent.log 命中失败模式或日志流不完整")
        if not artifacts_ok:
            reasons.append("一个或多个必需求解/性能产物缺失、为空或不是普通文件")

        performance_probe_ok = False
        if solver_ok:
            if check_cancelled is not None:
                check_cancelled()
            probe_journal_path = output_dir / PERFORMANCE_PROBE_JOURNAL_NAME
            probe_log_path = output_dir / PERFORMANCE_PROBE_LOG_NAME
            core_argument = next(
                (item for item in prepared.command if item.startswith("-t")),
                f"-t{PERFORMANCE_PROBE_CORES}",
            )
            main_cores = int(core_argument[2:])
            probe_cores = min(PERFORMANCE_PROBE_CORES, main_cores)
            probe_command = build_fluent_command(
                prepared.command[0], probe_cores, probe_journal_path
            )
            atomic_write_text(
                probe_journal_path,
                render_performance_probe_journal(prepared, root_path),
            )
            status.update(
                {
                    "performance_probe_status": "running",
                    "performance_probe_command": list(probe_command),
                }
            )
            atomic_write_json(status_path, status)
            with probe_log_path.open("w", encoding="utf-8", newline="\n") as probe_log:
                try:
                    probe_process = process_factory(list(probe_command), **_popen_kwargs(root_path))
                except OSError as exc:
                    probe_error = f"Fluent 性能探针启动失败：{exc}"
                    probe_log.write(probe_error + "\n")
                    probe_log.flush()
                else:
                    try:
                        probe_return_code, _ = stream_process_output(
                            probe_process,
                            probe_log,
                            console,
                            probe_log_failures,
                            timeout_seconds=probe_timeout_seconds,
                            check_cancelled=check_cancelled,
                            terminator=terminator,
                        )
                    except FluentStopped:
                        raise
                    except Exception as exc:
                        status["timed_out"] = isinstance(exc, TimeoutError)
                        probe_error = f"Fluent 性能探针日志流或进程等待失败：{exc}"
                        probe_stream_complete = False
                        if probe_process.poll() is None:
                            terminator(probe_process)
                        probe_return_code = probe_process.poll()
                        probe_log.write(probe_error + "\n")
                        probe_log.flush()

            if probe_process is not None:
                _relocate_fluent_sidecars(root_path, output_dir, probe_process)
            _, artifact_checks = check_artifacts(
                output_dir,
                prepared.spec.out,
                require_performance_history=True,
            )
            history_ok = bool(artifact_checks.get(PERFORMANCE_HISTORY_NAME, {}).get("ok"))
            probe_process_ok = bool(
                probe_process is not None and probe_error is None and probe_return_code == 0
            )
            probe_log_ok = bool(
                probe_process is not None and probe_stream_complete and not probe_log_failures
            )
            performance_probe_ok = bool(probe_process_ok and probe_log_ok and history_ok)
            status.update(
                {
                    "performance_probe_status": ("succeeded" if performance_probe_ok else "failed"),
                    "performance_probe_return_code": probe_return_code,
                    "performance_probe_log_failures": probe_log_failures,
                    "artifact_checks": artifact_checks,
                }
            )
            atomic_write_json(status_path, status)
            if probe_error:
                reasons.append(probe_error)
            elif not probe_process_ok:
                reasons.append(f"Fluent 性能探针返回非零状态：{probe_return_code}")
            if not probe_log_ok:
                reasons.append("Fluent 性能探针日志命中失败模式或不完整")
            if not history_ok:
                reasons.append("Fluent 性能探针未生成有效 performance_history.out")
        else:
            status["performance_probe_status"] = "not_run"

        postprocess_ok = False
        postprocess_status = "not_run"
        if solver_ok:
            # 让后处理读到求解已成功及几何关联；若后处理失败，终态再降级。
            status.update(
                {
                    "execution_status": "succeeded",
                    "postprocess_status": "running",
                    "return_code": return_code,
                    "process_ok": process_ok,
                    "log_ok": log_ok,
                    "artifacts_ok": artifacts_ok,
                    "artifact_checks": artifact_checks,
                    "log_failures": log_failures,
                }
            )
            atomic_write_json(status_path, status)
            try:
                postprocess_result = process_postprocess(output_dir)
            except Exception as exc:
                postprocess_status = "failed"
                status["performance_status"] = "not_evaluated"
                status["performance_invalid_reasons"] = ["postprocess_failed"]
                reasons.append(f"Python 后处理失败：{exc}")
            else:
                _record_performance_status(status, postprocess_result)
                postprocess_ok = True
                postprocess_status = "succeeded"
        else:
            status["performance_status"] = "not_evaluated"
            status["performance_invalid_reasons"] = ["solver_artifacts_not_accepted"]

        performance_ok = status.get("performance_status") == "valid"
        if postprocess_ok and not performance_ok:
            reasons.append(
                "性能检查未通过："
                + ", ".join(
                    status.get("performance_invalid_reasons")
                    or [str(status.get("performance_status") or "not_reported")]
                )
            )
        succeeded = bool(solver_ok and performance_probe_ok and postprocess_ok and performance_ok)
        _finish_status(
            status,
            execution_status="succeeded" if succeeded else "failed",
            postprocess_status=postprocess_status,
            return_code=return_code,
            process_ok=process_ok,
            log_ok=log_ok,
            artifacts_ok=artifacts_ok,
            artifact_checks=artifact_checks,
            log_failures=log_failures,
            failure_reason=None if succeeded else "; ".join(reasons),
        )
        atomic_write_json(status_path, status)
        return CaseResult(prepared.spec.case_id, succeeded, status)
    except FluentStopped as exc:
        for active in (probe_process, process):
            if active is not None and active.poll() is None:
                terminator(active)
        artifacts_ok, artifact_checks = check_artifacts(output_dir, prepared.spec.out)
        _finish_status(
            status,
            execution_status="stopped",
            postprocess_status="not_run",
            return_code=process.poll() if process is not None else None,
            process_ok=False,
            log_ok=False,
            artifacts_ok=artifacts_ok,
            artifact_checks=artifact_checks,
            log_failures=log_failures,
            failure_reason=str(exc),
        )
        status["stop_requested"] = True
        atomic_write_json(status_path, status)
        return CaseResult(prepared.spec.case_id, False, status)
    except KeyboardInterrupt as exc:
        if probe_process is not None:
            terminator(probe_process)
        if process is not None:
            terminator(process)
            return_code = process.poll()
        artifacts_ok, artifact_checks = check_artifacts(output_dir, prepared.spec.out)
        status["performance_status"] = "not_evaluated"
        status["performance_invalid_reasons"] = ["execution_interrupted"]
        _finish_status(
            status,
            execution_status="interrupted",
            postprocess_status="not_run",
            return_code=return_code,
            process_ok=False,
            log_ok=None,
            artifacts_ok=artifacts_ok,
            artifact_checks=artifact_checks,
            log_failures=log_failures,
            failure_reason="用户中断仿真",
        )
        try:
            atomic_write_json(status_path, status)
        except OSError:
            pass
        raise BatchInterrupted("用户中断仿真") from exc
    except (OSError, PipelineError, subprocess.SubprocessError) as exc:
        if probe_process is not None:
            terminator(probe_process)
        if process is not None:
            terminator(process)
            return_code = process.poll()
        if artifacts_ok is None:
            artifacts_ok, artifact_checks = check_artifacts(output_dir, prepared.spec.out)
        status["performance_status"] = "not_evaluated"
        status["performance_invalid_reasons"] = ["execution_failed"]
        _finish_status(
            status,
            execution_status="failed",
            postprocess_status="not_run",
            return_code=return_code,
            process_ok=False,
            log_ok=None,
            artifacts_ok=artifacts_ok,
            artifact_checks=artifact_checks,
            log_failures=log_failures,
            failure_reason=f"仿真执行器 I/O 或进程处理失败：{exc}",
        )
        try:
            atomic_write_json(status_path, status)
        except OSError:
            pass
        return CaseResult(prepared.spec.case_id, False, status)
