"""Shared blade-to-blade CFX-Post rendering for compressor and turbine results.

The service deliberately consumes an existing, trusted ``.res`` file.  It does
not create meshes, definitions, initial fields, or solver processes.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from pathlib import Path
import struct
from typing import Iterable, Mapping

from PIL import Image, ImageChops

from engine_agent.platform.process import CommandRunner, CommandSpec

from engine_agent.orchestration.parsing.b2b import (
    B2BRequest,
    B2BVariable,
    UnsupportedB2BVariableError,
    VARIABLES_BY_KEY,
    is_b2b_postprocess_request,
    parse_b2b_request,
    request_from_payload,
    supported_b2b_variables,
)


@dataclass(frozen=True, slots=True)
class B2BImage:
    variable_key: str
    expression: str
    label_zh: str
    label_en: str
    reference_frame: str
    span: float
    path: Path
    raw_path: Path
    metadata: Mapping[str, object]


@dataclass(frozen=True, slots=True)
class B2BRenderResult:
    component_id: str
    source_result_name: str
    elapsed_seconds: float
    images: tuple[B2BImage, ...]
    manifest_path: Path
    session_path: Path


def _safe_ccl_path(path: Path) -> str:
    value = path.resolve().as_posix()
    if any(character in value for character in ("\n", "\r", ",")):
        raise ValueError(f"path cannot be represented safely in CFX CCL: {path}")
    return value


def _file_key(variable: B2BVariable, span: float) -> str:
    span_token = f"{span * 100:.3f}".rstrip("0").rstrip(".").replace(".", "p")
    return f"{variable.key}_{span_token}span"


def build_b2b_session(
    component_id: str,
    request: B2BRequest,
    raw_dir: Path,
) -> str:
    """Build a CFX 21.2 session using the official Turbo plotting modules."""

    if component_id not in {"compressor", "turbine"}:
        raise ValueError(f"unsupported turbomachinery component: {component_id}")
    machine_label = "Complete Compressor" if component_id == "compressor" else "Complete Turbine"
    lines = [
        "COMMAND FILE:",
        "  CFX Post Version = 21.2",
        "END",
        "",
        "! use PlotToolsExt;",
        "! use TurboSystemExt;",
        "! use strict;",
        "! no warnings qw(redefine);",
        "",
        "! sub runCCL",
        "! {",
        "!   my ($ccl, $echoOnly) = @_;",
        "!   my @list = split('\\n', $ccl);",
        "!   my $line;",
        "!   foreach $line (@list) {",
        "!     if (!$echoOnly) {",
        "$line",
        "!     }",
        "!   }",
        "! }",
        "",
        "> turbo init",
        "> turbo more_vars",
        "! my $case_name = getValue('DATA READER', 'Active Case Name');",
        "! my $ts = new TurboSystemExt($case_name);",
        "! $ts->InitializeFromPostTurboInfo();",
        "! $ts->CreateLocators();",
        "! $ts->SortComponents();",
        "! $ts->FlowType('Compressible');",
        "",
    ]
    plot_index = 0
    for variable in request.variables:
        for span in request.spans:
            raw_path = raw_dir / f"{component_id}_{_file_key(variable, span)}_raw.png"
            label = variable.label_en.replace("'", "")
            lines.extend(
                [
                    f"! my $view_{plot_index} = PlotToolsExt::CreateBladetoBladeContourView(",
                    f"!   '{machine_label}', $ts->Components(), '{variable.expression}', '{label}', {span:.6g}, 24",
                    "! );",
                    f"VIEW:$view_{plot_index}",
                    "  Axis Visibility = false",
                    "  Border Visibility = false",
                    "  Ruler Visibility = false",
                    "END",
                    f">setViewportView cmd=set, view=/VIEW:$view_{plot_index}, viewport=1",
                    ">centerview 1",
                    "HARDCOPY:",
                    f"  Hardcopy Filename = {_safe_ccl_path(raw_path)}",
                    "  Hardcopy Format = png",
                    "  White Background = On",
                    "  Use Screen Size = Off",
                    "  Image Width = 1600",
                    "  Image Height = 900",
                    "  Antialiasing = On",
                    "END",
                    ">print",
                    "",
                ]
            )
            plot_index += 1
    lines.append(">quit")
    return "\n".join(lines) + "\n"


def _png_dimensions(path: Path) -> tuple[int, int]:
    with path.open("rb") as handle:
        signature = handle.read(24)
    if len(signature) != 24 or signature[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError(f"CFX-Post 输出不是有效 PNG：{path.name}")
    return struct.unpack(">II", signature[16:24])


def _digest(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def crop_cfx_hardcopy(source: Path, destination: Path) -> dict[str, object]:
    """Remove the ANSYS logo and excess white border while retaining contours."""

    with Image.open(source) as opened:
        image = opened.convert("RGB")
    width, height = image.size
    if (width, height) != (1600, 900):
        raise ValueError(f"CFX-Post 图片尺寸异常：{image.size}")

    prepared = image.copy()
    logo_left = int(width * 0.82)
    logo_bottom = int(height * 0.16)
    prepared.paste("white", (logo_left, 0, width, logo_bottom))
    difference = ImageChops.difference(prepared, Image.new("RGB", image.size, "white"))
    content_box = difference.getbbox()
    if content_box is None:
        raise ValueError(f"CFX-Post 图片没有可见流场：{source.name}")
    padding = 20
    crop_box = (
        max(0, content_box[0] - padding),
        max(0, content_box[1] - padding),
        min(width, content_box[2] + padding),
        min(height, content_box[3] + padding),
    )
    if crop_box[2] - crop_box[0] < 600 or crop_box[3] - crop_box[1] < 300:
        raise ValueError(f"CFX-Post 检测到的流场区域过小：{content_box}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    prepared.crop(crop_box).save(destination, format="PNG")
    return {
        "raw_dimensions": [width, height],
        "content_box": list(content_box),
        "crop_box": list(crop_box),
        "cropped_dimensions": list(_png_dimensions(destination)),
        "raw_sha256": _digest(source),
        "cropped_sha256": _digest(destination),
        "raw_bytes": source.stat().st_size,
        "cropped_bytes": destination.stat().st_size,
    }


def _validate_regular_file(path: Path, label: str) -> Path:
    candidate = path.expanduser().resolve(strict=True)
    if candidate.is_symlink() or not candidate.is_file() or candidate.stat().st_size <= 0:
        raise FileNotFoundError(f"{label}不可用：{candidate}")
    return candidate


def render_b2b_contours(
    *,
    component_id: str,
    result_file: Path,
    output_dir: Path,
    request: B2BRequest,
    cfx_post_executable: Path,
    command_runner: CommandRunner | None = None,
    timeout_seconds: float = 300.0,
) -> B2BRenderResult:
    """Render and crop one or more contours from an existing CFX result."""

    if component_id not in {"compressor", "turbine"}:
        raise ValueError(f"不支持的后处理部件：{component_id}")
    result_path = _validate_regular_file(Path(result_file), "CFX 结果文件")
    executable = _validate_regular_file(Path(cfx_post_executable), "CFX-Post 程序")
    if result_path.suffix.casefold() != ".res":
        raise ValueError("叶高云图只能读取 CFX .res 结果文件")
    if timeout_seconds <= 0:
        raise ValueError("CFX-Post 超时时间必须大于 0")

    root = Path(output_dir).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    raw_dir = root / "raw"
    image_dir = root / "images"
    raw_dir.mkdir(parents=True, exist_ok=True)
    image_dir.mkdir(parents=True, exist_ok=True)
    session_path = root / "render_b2b.cse"
    session_path.write_text(
        build_b2b_session(component_id, request, raw_dir),
        encoding="utf-8",
        newline="\n",
    )

    expected_raw: list[Path] = []
    for variable in request.variables:
        for span in request.spans:
            raw_path = raw_dir / f"{component_id}_{_file_key(variable, span)}_raw.png"
            raw_path.unlink(missing_ok=True)
            expected_raw.append(raw_path)
    error_log = root / "cfdpost_error.log"
    error_log.unlink(missing_ok=True)

    runner = command_runner or CommandRunner()
    completed = runner.run(
        CommandSpec(
            argv=[str(executable), "-batch", str(session_path), str(result_path)],
            cwd=root,
            env={"LANG": "C", "LC_ALL": "C", "LC_CTYPE": "C"},
            timeout=float(timeout_seconds),
            check=False,
            capture_output=True,
            encoding="utf-8",
            expected_outputs=tuple(expected_raw),
        )
    )
    (root / "stdout.log").write_text(completed.stdout, encoding="utf-8", errors="replace")
    (root / "stderr.log").write_text(completed.stderr, encoding="utf-8", errors="replace")
    semantic_error = (
        error_log.read_text(encoding="utf-8", errors="replace").strip()
        if error_log.is_file()
        else ""
    )
    if completed.failed or semantic_error:
        if completed.timed_out:
            detail = f"超过 {timeout_seconds:g} 秒"
        elif completed.launch_error:
            detail = completed.launch_error
        elif completed.missing_outputs:
            detail = "未生成全部请求图片"
        else:
            detail = semantic_error or completed.stderr[-2000:] or f"退出码 {completed.returncode}"
        raise RuntimeError(f"CFX-Post 叶高云图生成失败：{detail}")

    images: list[B2BImage] = []
    for variable in request.variables:
        for span in request.spans:
            key = _file_key(variable, span)
            raw_path = raw_dir / f"{component_id}_{key}_raw.png"
            image_path = image_dir / f"{component_id}_{key}.png"
            metadata = crop_cfx_hardcopy(raw_path, image_path)
            images.append(
                B2BImage(
                    variable_key=variable.key,
                    expression=variable.expression,
                    label_zh=variable.label_zh,
                    label_en=variable.label_en,
                    reference_frame=variable.reference_frame,
                    span=span,
                    path=image_path,
                    raw_path=raw_path,
                    metadata=metadata,
                )
            )

    manifest_path = root / "b2b_postprocess.json"
    manifest = {
        "schema_version": "cfx-b2b-contour-v1",
        "component_id": component_id,
        "source_result_name": result_path.name,
        "source_result_size_bytes": result_path.stat().st_size,
        "cfx_post_version": "21.2",
        "solver_started": False,
        "axes_visible": False,
        "contour_lines_visible": True,
        "ansys_logo_cropped": True,
        "elapsed_seconds": round(completed.duration_seconds, 3),
        "images": [
            {
                "variable_key": image.variable_key,
                "expression": image.expression,
                "label_zh": image.label_zh,
                "label_en": image.label_en,
                "reference_frame": image.reference_frame,
                "span": image.span,
                "image_name": image.path.name,
                **dict(image.metadata),
            }
            for image in images
        ],
    }
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return B2BRenderResult(
        component_id=component_id,
        source_result_name=result_path.name,
        elapsed_seconds=round(completed.duration_seconds, 3),
        images=tuple(images),
        manifest_path=manifest_path,
        session_path=session_path,
    )


def public_image_payloads(images: Iterable[B2BImage]) -> list[dict[str, object]]:
    """Serialize image metadata without local filesystem paths."""

    return [
        {
            key: value
            for key, value in asdict(image).items()
            if key not in {"path", "raw_path", "metadata"}
        }
        | {"metadata": dict(image.metadata)}
        for image in images
    ]


__all__ = [
    "B2BImage",
    "B2BRenderResult",
    "B2BRequest",
    "B2BVariable",
    "UnsupportedB2BVariableError",
    "VARIABLES_BY_KEY",
    "build_b2b_session",
    "crop_cfx_hardcopy",
    "is_b2b_postprocess_request",
    "parse_b2b_request",
    "public_image_payloads",
    "render_b2b_contours",
    "request_from_payload",
    "supported_b2b_variables",
]
