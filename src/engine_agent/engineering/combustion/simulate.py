#!/usr/bin/env python3
"""单工况、CSV 批处理和独立后处理的统一命令行入口。"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path
from typing import IO, Sequence

from .common import (
    CSV_HEADERS,
    GEOMETRY_IDS,
    PROJECT_ROOT,
    CaseSpec,
    PipelineError,
    ProjectPaths,
    ValidationError,
    case_from_mapping,
    parse_input,
)
from .fluent_runner import (
    DEFAULT_CORES,
    DEFAULT_FLUENT_PATH,
    BatchInterrupted,
    PopenFactory,
    PostprocessCallable,
    PreparedCase,
    prepare_cases,
    run_case,
)


def positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("必须是正整数") from exc
    if number <= 0:
        raise argparse.ArgumentTypeError("必须是正整数")
    return number


def _add_fluent_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--cores",
        type=positive_int,
        default=DEFAULT_CORES,
        metavar="N",
        help=f"Fluent 并行核数（默认 {DEFAULT_CORES}）",
    )
    parser.add_argument(
        "--fluent",
        type=Path,
        default=DEFAULT_FLUENT_PATH,
        metavar="PATH",
        help="本机 Fluent 可执行文件",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只做完整预检和命令预览，不创建任何文件",
    )


def _add_case_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--case-id", required=True, metavar="ID", help="任务标识")
    parser.add_argument(
        "--geometry-id",
        required=True,
        choices=GEOMETRY_IDS,
        metavar="SCHEME",
        help="任务关联方案 scheme_01～scheme_10",
    )
    parser.add_argument("--mfr-a", required=True, type=float, metavar="KG_S")
    parser.add_argument("--mfr-f", required=True, type=float, metavar="KG_S")
    parser.add_argument("--p0", required=True, type=float, metavar="PA")
    parser.add_argument("--t-f", required=True, type=float, metavar="K")
    parser.add_argument("--t-a", required=True, type=float, metavar="K")
    parser.add_argument("--fuel-lhv", required=True, type=float, metavar="J_KG")
    parser.add_argument("--its", required=True, type=positive_int, metavar="N")
    parser.add_argument("--out", required=True, metavar="NAME")


def build_argument_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="燃烧室 Fluent 21.2 仿真与后处理流水线"
    )
    commands = parser.add_subparsers(dest="command", required=True)

    run_parser = commands.add_parser("run", help="执行一个工况")
    _add_case_arguments(run_parser)
    _add_fluent_options(run_parser)

    batch_parser = commands.add_parser("batch", help="按 CSV 顺序执行工况")
    batch_parser.add_argument(
        "--input", required=True, type=Path, metavar="CSV", help="新工况数据合同 CSV"
    )
    _add_fluent_options(batch_parser)

    post_parser = commands.add_parser("postprocess", help="独立重建工况报告")
    post_parser.add_argument(
        "--case", required=True, type=Path, metavar="DIR", help="工况目录或 OUT 名"
    )
    post_parser.add_argument(
        "--overwrite", action="store_true", help="覆盖已知的后处理报告文件"
    )
    return parser


def _case_from_args(args: argparse.Namespace) -> CaseSpec:
    values = {
        "CASE_ID": args.case_id,
        "GEOMETRY_ID": args.geometry_id,
        "MFR_A": args.mfr_a,
        "MFR_F": args.mfr_f,
        "P0": args.p0,
        "T_F": args.t_f,
        "T_A": args.t_a,
        "FUEL_LHV": args.fuel_lhv,
        "ITS": args.its,
        "OUT": args.out,
    }
    # 显式检查入口与 CSV 合同没有分叉。
    if tuple(values) != CSV_HEADERS:
        raise RuntimeError("单工况 CLI 与 CSV 合同不一致")
    return case_from_mapping(values, context="单工况参数")


def _print_dry_run(prepared_cases: Sequence[PreparedCase], console: IO[str]) -> None:
    console.write(f"预检通过，共 {len(prepared_cases)} 个工况；dry-run 零写入。\n")
    for prepared in prepared_cases:
        console.write(
            f"[{prepared.spec.case_id}] GEOMETRY_ID={prepared.spec.geometry_id} "
            f"OUT={prepared.spec.out}\n"
        )
        console.write(f"  ITERATIONS_TO_ADD={prepared.spec.iterations}\n")
        console.write(f"  COMMAND={subprocess.list2cmdline(prepared.command)}\n")
    console.flush()


def _execute_cases(
    prepared_cases: Sequence[PreparedCase],
    *,
    paths: ProjectPaths,
    popen_factory: PopenFactory | None,
    postprocess_func: PostprocessCallable | None,
    stdout: IO[str],
    stderr: IO[str],
) -> int:
    """顺序执行并在首个失败工况后立即停止。"""

    for prepared in prepared_cases:
        stdout.write(
            f"开始工况 {prepared.spec.case_id}（{prepared.spec.geometry_id}），"
            f"输出 {prepared.output_dir}\n"
        )
        stdout.flush()
        result = run_case(
            prepared,
            root=paths.root,
            popen_factory=popen_factory,
            postprocess_func=postprocess_func,
            console=stdout,
        )
        if not result.succeeded:
            stderr.write(
                f"工况 {prepared.spec.case_id} 失败，批处理按 fail-fast 停止："
                f"{result.status.get('failure_reason')}\n"
            )
            stderr.flush()
            return 1
        stdout.write(f"工况 {prepared.spec.case_id} 完整流水线验收成功。\n")
        stdout.flush()
    return 0


def _resolve_postprocess_case(raw: Path, paths: ProjectPaths) -> Path:
    output_root = paths.simulation_outputs.resolve(strict=False)
    if raw.is_absolute():
        candidate = raw.resolve(strict=False)
    else:
        from_project = (paths.root / raw).resolve(strict=False)
        candidate = (
            from_project
            if from_project.is_relative_to(output_root)
            else (output_root / raw).resolve(strict=False)
        )
    if not candidate.is_relative_to(output_root) or candidate.parent != output_root:
        raise ValidationError("--case 必须是 runs/simulation 的直接子目录")
    if not candidate.is_dir():
        raise ValidationError(f"工况目录不存在：{candidate}")
    return candidate


def _run_postprocess_command(
    case_dir: Path,
    *,
    overwrite: bool,
    postprocess_func: PostprocessCallable | None,
) -> object:
    if postprocess_func is not None:
        return postprocess_func(case_dir)
    from .postprocess import postprocess_case

    return postprocess_case(case_dir, overwrite=overwrite)


def configure_standard_streams() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(encoding="utf-8", errors="replace")


def main(
    argv: Sequence[str] | None = None,
    *,
    root: Path | str | None = None,
    popen_factory: PopenFactory | None = None,
    postprocess_func: PostprocessCallable | None = None,
    console: IO[str] | None = None,
    error_console: IO[str] | None = None,
) -> int:
    args = build_argument_parser().parse_args(argv)
    paths = ProjectPaths.from_root(root if root is not None else PROJECT_ROOT)
    stdout = console if console is not None else sys.stdout
    stderr = error_console if error_console is not None else sys.stderr

    try:
        if args.command == "postprocess":
            case_dir = _resolve_postprocess_case(args.case, paths)
            _run_postprocess_command(
                case_dir,
                overwrite=args.overwrite,
                postprocess_func=postprocess_func,
            )
            stdout.write(f"后处理完成：{case_dir}\n")
            stdout.flush()
            return 0

        cases = (
            [_case_from_args(args)]
            if args.command == "run"
            else parse_input(
                args.input
                if args.input.is_absolute()
                else paths.root / args.input
            )
        )
        prepared = prepare_cases(
            cases,
            paths=paths,
            fluent_path=args.fluent,
            cores=args.cores,
        )
        if args.dry_run:
            _print_dry_run(prepared, stdout)
            return 0
        return _execute_cases(
            prepared,
            paths=paths,
            popen_factory=popen_factory,
            postprocess_func=postprocess_func,
            stdout=stdout,
            stderr=stderr,
        )
    except BatchInterrupted as exc:
        stderr.write(f"仿真已中断：{exc}\n")
        stderr.flush()
        return 130
    except KeyboardInterrupt:
        stderr.write("仿真已在启动 Fluent 前被用户中断。\n")
        stderr.flush()
        return 130
    except (ValidationError, PipelineError, OSError, ValueError) as exc:
        stderr.write(f"错误：{exc}\n")
        stderr.flush()
        return 2


if __name__ == "__main__":
    configure_standard_streams()
    raise SystemExit(main())
