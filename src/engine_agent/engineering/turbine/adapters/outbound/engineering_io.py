"""CFX 后处理与结构求解器的原生 I/O 适配器。"""

from __future__ import annotations

import json
import shutil
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from engine_agent.platform.process import CommandRunner, CommandSpec
from engine_agent.platform.settings import Settings
from engine_agent.engineering.turbine.structural import service as structural_service
from engine_agent.engineering.turbomachinery_postprocess import render_b2b_contours


class NativeTurbineEngineeringIO:
    def __init__(self, settings: Settings, assets_root: Path):
        self.settings = settings
        self.assets_root = assets_root

    def resolve_cfd_result(self, source_root: Path) -> Path:
        files = [
            path.resolve()
            for path in sorted(source_root.glob("cfd/**/*.res"))
            if path.is_file() and path.stat().st_size > 0
        ]
        design_point = [path for path in files if "design_point" in path.as_posix().casefold()]
        if len(design_point) == 1:
            result = design_point[0]
        elif len(files) == 1 and "characteristic" not in files[0].relative_to(source_root).parts:
            result = files[0]
        elif not files:
            raise RuntimeError("该涡轮仿真运行中没有可用的 CFX .res 文件")
        else:
            raise RuntimeError("该运行包含多个非设计点工况，请先指定唯一的设计点结果")
        if not result.is_relative_to(source_root):
            raise RuntimeError("涡轮 CFD 结果超出已发布运行目录")
        return result

    def render_b2b(self, *, result_file: Path, output_dir: Path, bundle_dir: Path, request: Any):
        rendered = render_b2b_contours(
            component_id="turbine",
            result_file=result_file,
            output_dir=output_dir,
            request=request,
            cfx_post_executable=Path(
                self.settings.cfx_post_executable
                or r"C:\Program Files\ANSYS Inc\v212\CFX\bin\cfx5post.exe"
            ).resolve(),
            command_runner=CommandRunner(),
            timeout_seconds=self.settings.command_timeout_seconds,
        )
        shutil.copy2(rendered.manifest_path, bundle_dir / rendered.manifest_path.name)
        for image in rendered.images:
            shutil.copy2(image.path, bundle_dir / image.path.name)
        return rendered

    def structural(
        self,
        source_root: Path,
        bundle_dir: Path,
        rotation_speed_rpm: float | None,
        *,
        on_start: Callable[[], None],
        on_complete: Callable[[], None],
        context=None,
    ) -> Mapping[str, Any]:
        geom_candidates = sorted(source_root.glob("geometry/**/*.geomTurbo"))
        result_file = self.resolve_cfd_result(source_root)
        if not geom_candidates:
            raise RuntimeError("结构计算需要已完成的涡轮几何和 CFX 设计点结果")
        solve_executable = Path(
            self.settings.cfx_solve_executable
            or r"C:\Program Files\ANSYS Inc\v212\CFX\bin\cfx5solve.exe"
        ).resolve()
        structural_dir = bundle_dir / "structural"
        argv = [
            "--geom",
            str(geom_candidates[0]),
            "--res",
            str(result_file),
            "--config",
            str(self.assets_root / "structural" / "config.json"),
            "--cfx5export",
            str(solve_executable.parent / "cfx5export.exe"),
            "--output-dir",
            str(structural_dir),
        ]
        if rotation_speed_rpm is not None:
            argv.extend(("--rpm", str(rotation_speed_rpm)))
        on_start()
        def run_command(command, work_dir, *, env=None):
            settings = context.metadata.get("settings", self.settings) if context else self.settings
            environment = {"OMP_NUM_THREADS": "30", "MKL_NUM_THREADS": "30", **(env or {})}
            if context:
                context.check_cancelled()
            running = CommandRunner().start(CommandSpec(command, cwd=work_dir,
                env=environment, timeout=settings.command_timeout_seconds, capture_output=False,
                check=True))
            started = time.monotonic()
            try:
                while running.running and time.monotonic() - started < settings.command_timeout_seconds:
                    if context:
                        context.check_cancelled()
                    time.sleep(0.1)
                return running.wait()
            except BaseException:
                if running.running:
                    running.cancel()
                raise

        if context is None:
            structural_service.main(argv)
        else:
            structural_service.main(argv, run_command=run_command)
        on_complete()
        summary = json.loads((structural_dir / "summary.json").read_text(encoding="utf-8"))
        published_dir = bundle_dir / "structural-published"
        published_results = published_dir / "results"
        published_results.mkdir(parents=True)
        shutil.copy2(
            structural_dir / "resolved_config.json", published_dir / "resolved_config.json"
        )
        raw_results = summary.get("results")
        if not isinstance(raw_results, Mapping) or not raw_results:
            raise RuntimeError("涡轮结构计算未返回可发布的结果文件")
        result_root = (structural_dir / "results").resolve()
        public_paths = {}
        for result_name, source_value in raw_results.items():
            source = Path(str(source_value)).resolve()
            if not source.is_relative_to(result_root):
                raise RuntimeError("涡轮结构结果文件超出私有结果目录")
            if not source.is_file() or source.stat().st_size <= 0:
                raise RuntimeError(f"涡轮结构结果文件无效: {source.name}")
            shutil.copy2(source, published_results / source.name)
            public_paths[str(result_name)] = f"results/{source.name}"
        summary["results"] = public_paths
        (published_dir / "summary.json").write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        if not structural_dir.resolve().is_relative_to(
            bundle_dir.resolve()
        ) or not published_dir.resolve().is_relative_to(bundle_dir.resolve()):
            raise RuntimeError("structural output escaped its private bundle")
        shutil.rmtree(structural_dir)
        published_dir.rename(structural_dir)
        return summary


__all__ = ["NativeTurbineEngineeringIO"]
