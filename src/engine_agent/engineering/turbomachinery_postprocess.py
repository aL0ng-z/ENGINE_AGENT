"""Shared blade-to-blade CFX-Post rendering for compressor and turbine results.

The service deliberately consumes an existing, trusted ``.res`` file.  It does
not create meshes, definitions, initial fields, or solver processes.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from pathlib import Path
import re
import struct
from typing import Iterable, Mapping, Sequence

from PIL import Image, ImageChops

from engine_agent.platform.process import CommandRunner, CommandSpec


@dataclass(frozen=True, slots=True)
class B2BVariable:
    """One natural-language field mapped to a native CFX result variable."""

    key: str
    expression: str
    label_zh: str
    label_en: str
    reference_frame: str
    aliases: tuple[str, ...]


_VARIABLES = (
    B2BVariable(
        "mach_stn",
        "Mach Number in Stn Frame",
        "静止坐标系马赫数",
        "Mach Number in Stationary Frame",
        "stationary",
        (
            "静止坐标系马赫数",
            "静止马赫数",
            "绝对马赫数",
            "stationary mach number",
            "absolute mach number",
            "mach number in stn frame",
        ),
    ),
    B2BVariable(
        "mach",
        "Mach Number",
        "马赫数",
        "Mach Number",
        "component-relative",
        ("相对马赫数", "马赫数", "mach number", "mach"),
    ),
    B2BVariable(
        "total_pressure_stn",
        "Total Pressure in Stn Frame",
        "静止坐标系总压",
        "Total Pressure in Stationary Frame",
        "stationary",
        (
            "静止坐标系总压",
            "静止总压",
            "绝对总压",
            "总压",
            "total pressure in stn frame",
            "stationary total pressure",
            "absolute total pressure",
            "total pressure",
        ),
    ),
    B2BVariable(
        "static_pressure",
        "Pressure",
        "静压",
        "Static Pressure",
        "scalar",
        ("静压力", "静压", "static pressure", "pressure"),
    ),
    B2BVariable(
        "total_temperature_stn",
        "Total Temperature in Stn Frame",
        "静止坐标系总温",
        "Total Temperature in Stationary Frame",
        "stationary",
        (
            "静止坐标系总温",
            "静止总温",
            "绝对总温",
            "总温",
            "total temperature in stn frame",
            "stationary total temperature",
            "absolute total temperature",
            "total temperature",
        ),
    ),
    B2BVariable(
        "static_temperature",
        "Temperature",
        "静温",
        "Static Temperature",
        "scalar",
        (
            "静温度",
            "静温",
            "温度场",
            "温度",
            "static temperature",
            "temperature field",
            "temperature",
        ),
    ),
    B2BVariable(
        "static_entropy",
        "Static Entropy",
        "静熵",
        "Static Entropy",
        "scalar",
        ("静态熵", "静熵", "熵", "static entropy", "entropy"),
    ),
    B2BVariable(
        "velocity_u",
        "Velocity u",
        "速度 u 分量",
        "Velocity u",
        "solver-coordinate",
        ("速度u分量", "速度 u 分量", "x速度分量", "velocity u"),
    ),
    B2BVariable(
        "velocity_v",
        "Velocity v",
        "速度 v 分量",
        "Velocity v",
        "solver-coordinate",
        ("速度v分量", "速度 v 分量", "y速度分量", "velocity v"),
    ),
    B2BVariable(
        "velocity_w",
        "Velocity w",
        "速度 w 分量",
        "Velocity w",
        "solver-coordinate",
        ("速度w分量", "速度 w 分量", "z速度分量", "velocity w"),
    ),
)
VARIABLES_BY_KEY: Mapping[str, B2BVariable] = {item.key: item for item in _VARIABLES}

_PLOT_NOUN = re.compile(
    r"叶高|\bspan\b|云图|等值(?:线|图)|分布(?:图)?|流场图|二维(?:图|云图)?|"
    r"blade\s*[- ]?to\s*[- ]?blade|\bb2b\b|\bcontours?\b",
    re.IGNORECASE,
)
_PLOT_COMMAND = re.compile(
    r"提取|绘制|画|生成|显示|展示|查看|看看|看一下|看下|导出|后处理|可视化|render|plot|draw|"
    r"extract|export|post[ -]?process|show|display",
    re.IGNORECASE,
)
_QUESTION_ONLY = re.compile(
    r"(?:是多少|有多大|怎么样|如何|多少|what\s+is|how\s+much)\s*[？?]?$",
    re.IGNORECASE,
)
_UNSUPPORTED_SCALARS = re.compile(
    r"等熵效率|效率|流量|质量流量|压比|膨胀比|推力|耗油率|"
    r"efficiency|mass\s*flow|pressure\s*ratio|expansion\s*ratio|thrust|\bsfc\b",
    re.IGNORECASE,
)


class UnsupportedB2BVariableError(ValueError):
    """Raised when a contour command asks for a scalar performance metric."""


@dataclass(frozen=True, slots=True)
class B2BRequest:
    """Normalized plot request; spans are fractions strictly between 0 and 1."""

    variables: tuple[B2BVariable, ...]
    spans: tuple[float, ...]
    source_text: str = ""

    def __post_init__(self) -> None:
        if not self.variables:
            raise ValueError("at least one B2B variable is required")
        if not self.spans:
            raise ValueError("at least one span is required")
        if len(self.variables) * len(self.spans) > 12:
            raise ValueError("单次最多生成 12 张叶高云图，请拆分请求")
        for span in self.spans:
            if not 0.0 < float(span) < 1.0:
                raise ValueError("叶高位置必须大于 0% 且小于 100%")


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


def supported_b2b_variables() -> tuple[dict[str, str], ...]:
    """Return the stable user-facing variable catalogue."""

    return tuple(
        {
            "key": item.key,
            "label_zh": item.label_zh,
            "label_en": item.label_en,
            "expression": item.expression,
            "reference_frame": item.reference_frame,
        }
        for item in _VARIABLES
    )


def _ascii_alias_pattern(alias: str) -> re.Pattern[str]:
    escaped = re.escape(alias)
    if any(character.isascii() and character.isalpha() for character in alias):
        return re.compile(rf"(?<![A-Za-z]){escaped}(?![A-Za-z])", re.IGNORECASE)
    return re.compile(escaped, re.IGNORECASE)


def _matched_variables(text: str) -> tuple[B2BVariable, ...]:
    candidates: list[tuple[int, int, int, B2BVariable]] = []
    for priority, variable in enumerate(_VARIABLES):
        for alias in variable.aliases:
            for match in _ascii_alias_pattern(alias).finditer(text):
                if (
                    variable.key == "static_pressure"
                    and alias.casefold() == "pressure"
                    and re.match(r"\s*ratio\b", text[match.end() :], re.IGNORECASE)
                ):
                    continue
                candidates.append((match.start(), match.end(), priority, variable))
    candidates.sort(key=lambda item: (item[0], -(item[1] - item[0]), item[2]))
    occupied: list[tuple[int, int]] = []
    selected: list[B2BVariable] = []
    for start, end, _priority, variable in candidates:
        if any(start < used_end and end > used_start for used_start, used_end in occupied):
            continue
        occupied.append((start, end))
        if variable not in selected:
            selected.append(variable)
    return tuple(selected)


def _parse_spans(text: str) -> tuple[float, ...]:
    normalized = text.casefold()
    named: list[float] = []
    for pattern, value in (
        (r"叶根|近轮毂|\bhub\b|\broot\b", 0.10),
        (r"中叶高|中径|中间叶高|\bmid(?:span)?\b", 0.50),
        (r"叶顶|近机匣|\btip\b|\bshroud\b", 0.90),
    ):
        if re.search(pattern, normalized, re.IGNORECASE):
            named.append(value)

    numeric: list[float] = []
    if re.search(r"叶高|\bspan\b", normalized, re.IGNORECASE):
        shorthand_groups = re.findall(
            r"(?<![\d.])((?:\d+(?:\.\d+)?\s*(?:[/、,，]|和|及)\s*)+"
            r"\d+(?:\.\d+)?)\s*%\s*(?:的\s*)?(?:叶高|\bspan\b)",
            normalized,
            re.IGNORECASE,
        )
        for group in shorthand_groups:
            for raw in re.split(r"\s*(?:[/、,，]|和|及)\s*", group):
                numeric.append(float(raw) / 100.0)
        for raw in re.findall(r"(?<![\d.])(\d+(?:\.\d+)?)\s*%", normalized):
            numeric.append(float(raw) / 100.0)
        for raw in re.findall(
            r"(?:叶高|\bspan\b)\s*(?:=|为|是|at)?\s*(0(?:\.\d+)?|1(?:\.0+)?)",
            normalized,
            re.IGNORECASE,
        ):
            numeric.append(float(raw))
        for raw in re.findall(
            r"(?<![\d.])(0(?:\.\d+)?|1(?:\.0+)?)\s*(?:叶高|\bspan\b)",
            normalized,
            re.IGNORECASE,
        ):
            numeric.append(float(raw))

    values = numeric or named or [0.50]
    unique: list[float] = []
    for value in values:
        rounded = round(float(value), 6)
        if rounded not in unique:
            unique.append(rounded)
    return tuple(unique)


def is_b2b_postprocess_request(text: str) -> bool:
    """Recognize an executable 2-D span contour request without using an LLM."""

    normalized = str(text or "").strip()
    if not normalized or not _PLOT_NOUN.search(normalized):
        return False
    if re.search(
        r"(?:不要|不用|无需|别|禁止).{0,10}(?:云图|等值线|后处理|提取|绘制|画|contour|plot)",
        normalized,
        re.IGNORECASE,
    ):
        return False
    if _QUESTION_ONLY.search(normalized) and not _PLOT_COMMAND.search(normalized):
        return False
    return bool(
        _PLOT_COMMAND.search(normalized)
        or re.search(r"云图|等值(?:线|图)|分布图|流场图|contours?", normalized, re.I)
    )


def parse_b2b_request(text: str) -> B2BRequest | None:
    """Parse one natural-language contour command, or return ``None``."""

    normalized = str(text or "").strip()
    if not is_b2b_postprocess_request(normalized):
        return None
    variables = _matched_variables(normalized)
    if not variables:
        if _UNSUPPORTED_SCALARS.search(normalized):
            raise UnsupportedB2BVariableError(
                "流量、压比、膨胀比和等熵效率是整体性能指标，不能直接绘制为叶高云图；"
                "可绘制马赫数、总压、静压、总温、静温、静熵或速度分量。"
            )
        variables = (VARIABLES_BY_KEY["mach"],)
    return B2BRequest(variables=variables, spans=_parse_spans(normalized), source_text=normalized)


def request_from_payload(
    *, variable_keys: Sequence[str], spans: Sequence[float], source_text: str = ""
) -> B2BRequest:
    """Rebuild the strict request at a component-operation boundary."""

    variables: list[B2BVariable] = []
    for key in variable_keys:
        variable = VARIABLES_BY_KEY.get(str(key))
        if variable is None:
            raise ValueError(f"不支持的叶高云图变量：{key}")
        if variable not in variables:
            variables.append(variable)
    return B2BRequest(tuple(variables), tuple(float(value) for value in spans), source_text)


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
