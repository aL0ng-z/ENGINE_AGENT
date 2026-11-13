from flask import (
    Blueprint,
    Flask,
    current_app,
    jsonify,
    render_template,
    request,
    send_file,
    url_for,
)
from flask import has_app_context
from collections import OrderedDict
from dataclasses import dataclass, field
from importlib import import_module
import os
from pathlib import Path
import traceback
import time
import io
import json
import math
import re
import tempfile
import threading
import uuid
from typing import Any, Dict, Optional, Protocol, Tuple
from urllib.parse import urlsplit
from engine_agent.platform import RuntimePaths, Settings, load_settings
from engine_agent.platform.public_payload import sanitize_public_text
from engine_agent.platform.run_manager import RunManager
from .flow import FlowFieldProcessor, FlowParserLimits
from .structural import StructuralParserLimits, StructuralStrengthProcessor

VIEWER_RUNTIME_EXTENSION = "engine_agent.viewer_runtime"
_ARTIFACT_ID_PATTERN = re.compile(r"^a_[0-9a-f]{16}$")
_USABLE_ARTIFACT_STATUSES = frozenset({"published", "ready", "available"})


class ViewerRepository(Protocol):
    """Read boundary required by the public Viewer entry point."""

    def get_artifact(self, artifact_id: str) -> dict[str, Any] | None: ...


def _create_session_repository(paths: RuntimePaths) -> ViewerRepository:
    """Load the concrete SQLite repository lazily across the Viewer layer boundary."""

    repository_module = import_module("engine_agent.agents.session")
    repository_type = repository_module.SqliteSessionRepository
    return repository_type(paths.state_db, runtime_root=paths.data_dir)


def _read_bounded_env_int(
    settings: Settings,
    name: str,
    default: int,
    minimum: int,
    maximum: int,
) -> int:
    """读取有界整数环境变量；配置错误时回退，而不是让服务在导入阶段崩溃。"""
    raw_value = settings.environment_value(name, str(default))
    try:
        value = int(raw_value)
    except (TypeError, ValueError):
        print(f"[Warning] {name}={raw_value!r} 不是有效整数，使用默认值 {default}")
        return default
    return min(max(value, minimum), maximum)


_package_dir = Path(__file__).resolve().parent


@dataclass(slots=True)
class ViewerRuntime:
    """All Viewer configuration and mutable service state for one container."""

    settings: Settings
    runtime_paths: RuntimePaths
    repository: ViewerRepository
    project_root: Path
    scene_dir: Path
    default_artifact_id: str
    main_app_base_url: str
    max_viewer_states: int
    viewer_state_ttl_seconds: int
    scene_ttl_seconds: int
    max_scene_files: int
    max_screenshot_dimension: int
    max_render_locations: int
    viewer_start_timeout_seconds: int
    flow_parser_limits: FlowParserLimits
    structural_parser_limits: StructuralParserLimits
    viewer_states: OrderedDict[str, Any] = field(default_factory=OrderedDict, init=False)
    viewer_states_lock: threading.RLock = field(default_factory=threading.RLock, init=False)
    scene_cleanup_lock: threading.Lock = field(default_factory=threading.Lock, init=False)
    render_lock: threading.RLock = field(default_factory=threading.RLock, init=False)
    viewer_start_lock: threading.Lock = field(default_factory=threading.Lock, init=False)

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        runtime_paths: RuntimePaths | None = None,
        *,
        repository: ViewerRepository | None = None,
    ) -> "ViewerRuntime":
        paths = runtime_paths or RuntimePaths.from_settings(settings)
        paths.ensure_layout()
        if repository is None:
            repository = _create_session_repository(paths)
        default_artifact_id = (
            settings.environment_value("ENGINE_AGENT_VIZ_DEFAULT_ARTIFACT_ID", "") or ""
        ).strip()
        if default_artifact_id and not _ARTIFACT_ID_PATTERN.fullmatch(default_artifact_id):
            raise ValueError("ENGINE_AGENT_VIZ_DEFAULT_ARTIFACT_ID is invalid")
        return cls(
            settings=settings,
            runtime_paths=paths,
            repository=repository,
            project_root=settings.project_root,
            scene_dir=paths.scenes_dir,
            default_artifact_id=default_artifact_id,
            main_app_base_url=(
                settings.environment_value(
                    "ENGINE_AGENT_MAIN_APP_URL",
                    "http://127.0.0.1:5002",
                )
                or "http://127.0.0.1:5002"
            ).rstrip("/"),
            max_viewer_states=_read_bounded_env_int(
                settings, "ENGINE_AGENT_VIZ_MAX_STATES", 8, 1, 128
            ),
            viewer_start_timeout_seconds=_read_bounded_env_int(
                settings,
                "ENGINE_AGENT_VIZ_START_TIMEOUT_SECONDS",
                15,
                1,
                120,
            ),
            viewer_state_ttl_seconds=_read_bounded_env_int(
                settings, "ENGINE_AGENT_VIZ_STATE_TTL", 3600, 60, 86400
            ),
            scene_ttl_seconds=_read_bounded_env_int(
                settings, "ENGINE_AGENT_VIZ_SCENE_TTL", 900, 60, 86400
            ),
            max_scene_files=_read_bounded_env_int(
                settings, "ENGINE_AGENT_VIZ_MAX_SCENES", 64, 1, 1024
            ),
            max_screenshot_dimension=_read_bounded_env_int(
                settings,
                "ENGINE_AGENT_VIZ_MAX_SCREENSHOT_DIMENSION",
                4096,
                512,
                8192,
            ),
            max_render_locations=_read_bounded_env_int(
                settings, "ENGINE_AGENT_VIZ_MAX_LOCATIONS", 32, 1, 256
            ),
            flow_parser_limits=FlowParserLimits.from_environment(settings.environment),
            structural_parser_limits=StructuralParserLimits.from_environment(settings.environment),
        )

    def with_default_artifact(self, artifact_id: str | None) -> "ViewerRuntime":
        if artifact_id is not None and (
            not isinstance(artifact_id, str) or not _ARTIFACT_ID_PATTERN.fullmatch(artifact_id)
        ):
            raise ValueError("artifact_id is invalid")
        from copy import copy

        runtime = copy(self)
        runtime.default_artifact_id = artifact_id or self.default_artifact_id
        return runtime


def _viewer_runtime(runtime: ViewerRuntime | None = None) -> ViewerRuntime:
    if runtime is not None:
        return runtime
    if has_app_context():
        configured = current_app.extensions.get(VIEWER_RUNTIME_EXTENSION)
        if isinstance(configured, ViewerRuntime):
            return configured
        raise RuntimeError("Viewer runtime was not installed on the Flask application")
    raise RuntimeError("Viewer runtime must be supplied outside an application context")


viewer_blueprint = Blueprint("engine_agent_viewer", __name__)


@viewer_blueprint.after_app_request
def add_security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    main_app = urlsplit(_viewer_runtime().main_app_base_url)
    if main_app.scheme in {"http", "https"} and main_app.netloc:
        frame_ancestors = f"'self' {main_app.scheme}://{main_app.netloc}"
    else:
        frame_ancestors = "'self'"
    response.headers.setdefault("Content-Security-Policy", f"frame-ancestors {frame_ancestors}")
    if request.path.startswith("/api/") or request.path in {"/render", "/screenshot"}:
        response.headers.setdefault("Cache-Control", "no-store")
    return response


@dataclass
class ViewerState:
    """一次页面加载对应的独立数据集状态，避免标签页/对比视图串数据。"""

    processor: Any
    data_type: str
    artifact_id: str | None = None
    last_access: float = field(default_factory=time.time)
    scene_settings: Dict[str, Dict[str, Any]] = field(default_factory=dict)
    lock: threading.RLock = field(default_factory=threading.RLock, repr=False)


def _register_viewer_state(
    processor: Any,
    data_type: str,
    runtime: ViewerRuntime | None = None,
    *,
    artifact_id: str | None = None,
) -> str:
    runtime = _viewer_runtime(runtime)
    dataset_id = uuid.uuid4().hex
    with runtime.viewer_states_lock:
        now = time.time()
        for existing_id, state in runtime.viewer_states.items():
            if state.processor is processor and state.artifact_id == artifact_id:
                state.last_access = now
                return existing_id
        expired = [
            key
            for key, state in runtime.viewer_states.items()
            if now - state.last_access > runtime.viewer_state_ttl_seconds
        ]
        for key in expired:
            runtime.viewer_states.pop(key, None)
        runtime.viewer_states[dataset_id] = ViewerState(
            processor=processor,
            data_type=data_type,
            artifact_id=artifact_id,
        )
        while len(runtime.viewer_states) > runtime.max_viewer_states:
            runtime.viewer_states.popitem(last=False)
    return dataset_id


def _get_viewer_state(
    dataset_id: str,
    runtime: ViewerRuntime | None = None,
) -> Optional[ViewerState]:
    runtime = _viewer_runtime(runtime)
    if not dataset_id or not re.fullmatch(r"[0-9a-f]{32}", str(dataset_id)):
        return None
    with runtime.viewer_states_lock:
        state = runtime.viewer_states.get(str(dataset_id))
        if state is None:
            return None
        if time.time() - state.last_access > runtime.viewer_state_ttl_seconds:
            runtime.viewer_states.pop(str(dataset_id), None)
            return None
        state.last_access = time.time()
        runtime.viewer_states.move_to_end(str(dataset_id))
        return state


def _remove_scene_metadata(
    filename: str,
    runtime: ViewerRuntime | None = None,
) -> None:
    runtime = _viewer_runtime(runtime)
    with runtime.viewer_states_lock:
        for state in runtime.viewer_states.values():
            with state.lock:
                state.scene_settings.pop(filename, None)


def _cleanup_old_scenes(runtime: ViewerRuntime | None = None) -> None:
    """有界清理运行时场景；串行化避免并发请求互删元数据。"""
    runtime = _viewer_runtime(runtime)
    runtime.scene_cleanup_lock.acquire()
    try:
        now = time.time()
        scene_paths = [
            path
            for path in runtime.scene_dir.glob("scene_*.*")
            if path.is_file() and path.suffix.lower() in {".html", ".png"}
        ]

        def scene_mtime(path: Path) -> float:
            try:
                return path.stat().st_mtime
            except OSError:
                return 0

        scene_paths.sort(key=scene_mtime)
        excess_count = max(0, len(scene_paths) - runtime.max_scene_files)
        for index, path in enumerate(scene_paths):
            try:
                if index < excess_count or now - path.stat().st_mtime > runtime.scene_ttl_seconds:
                    path.unlink()
                    _remove_scene_metadata(path.name, runtime)
            except OSError:
                continue
    finally:
        runtime.scene_cleanup_lock.release()


class ArtifactResolutionError(ValueError):
    """A public artifact identifier cannot resolve to a usable Viewer dataset."""


def resolve_artifact_directory(
    artifact_id: str,
    runtime: ViewerRuntime | None = None,
) -> Path:
    """Resolve a directory Artifact without exposing its server-side path."""

    runtime = _viewer_runtime(runtime)
    if not isinstance(artifact_id, str) or not _ARTIFACT_ID_PATTERN.fullmatch(artifact_id):
        raise ArtifactResolutionError("Artifact is unavailable")
    try:
        record = runtime.repository.get_artifact(artifact_id)
    except Exception as exc:
        raise ArtifactResolutionError("Artifact is unavailable") from exc
    if record is None:
        raise ArtifactResolutionError("Artifact is unavailable")
    if str(record.get("status", "")).lower() not in _USABLE_ARTIFACT_STATUSES:
        raise ArtifactResolutionError("Artifact is unavailable")
    if record.get("is_directory") is not True:
        raise ArtifactResolutionError("Artifact is not a directory dataset")
    try:
        resolved = RunManager(
            runtime.runtime_paths,
            runtime.repository,
        ).verify_artifact_record(record)
    except (OSError, TypeError, ValueError) as exc:
        raise ArtifactResolutionError("Artifact is unavailable") from exc

    scene_root = runtime.scene_dir.resolve()
    try:
        resolved.relative_to(scene_root)
    except ValueError:
        pass
    else:
        raise ArtifactResolutionError("Artifact is unavailable")
    return resolved


def detect_data_type(folder_path: str) -> str:
    """
    自动检测数据类型：流场数据或结构强度数据
    - 如果包含 *_flow.csv 文件，则为流场数据
    - 如果包含 *.plt 文件，则为结构强度数据
    """
    import glob

    flow_files = glob.glob(os.path.join(folder_path, "*_flow.csv"))
    plt_files = glob.glob(os.path.join(folder_path, "*.plt"))

    if flow_files:
        return "flow_field"
    elif plt_files:
        return "structural_strength"
    else:
        return "unknown"


def load_folder(
    folder_path: str,
    runtime: ViewerRuntime | None = None,
) -> Tuple[Any, str]:
    """解析一个数据目录并返回独立处理器；失败时抛出可展示的 ValueError。"""
    runtime = _viewer_runtime(runtime)
    if not folder_path:
        raise ValueError("数据文件夹不存在或不是目录")
    folder = Path(folder_path).expanduser().resolve()
    runtime_root = runtime.runtime_paths.data_dir.resolve()
    try:
        folder.relative_to(runtime_root)
    except ValueError as exc:
        raise ValueError("数据目录不在运行时范围内") from exc
    if folder.is_symlink() or not folder.is_dir():
        raise ValueError("数据文件夹不存在或不是目录")
    folder_path = os.fspath(folder)

    detected_type = detect_data_type(folder_path)
    if detected_type == "flow_field":
        loaded_processor = FlowFieldProcessor(
            folder_path,
            parser_limits=runtime.flow_parser_limits,
        )
    elif detected_type == "structural_strength":
        loaded_processor = StructuralStrengthProcessor(
            folder_path,
            parser_limits=runtime.structural_parser_limits,
        )
    else:
        raise ValueError("无法识别数据类型：目录需包含 *_flow.csv 或 *.plt 文件")

    if not loaded_processor.height_keys or not loaded_processor.scalar_variables:
        raise ValueError("数据文件存在，但未解析出可用网格或标量变量")

    print(f"[Info] 成功加载 {detected_type} 数据: {folder_path}")
    return loaded_processor, detected_type


def load_artifact(
    artifact_id: str,
    runtime: ViewerRuntime | None = None,
) -> Tuple[Any, str]:
    """Resolve an Artifact record, then parse its internal directory path."""

    runtime = _viewer_runtime(runtime)
    directory = resolve_artifact_directory(artifact_id, runtime)
    # 来源仍逐次验证；仅复用已解析网格，不缓存产物完整性判定。
    with runtime.viewer_states_lock:
        for dataset_id, state in list(runtime.viewer_states.items()):
            if state.artifact_id == artifact_id and _get_viewer_state(dataset_id, runtime):
                return state.processor, state.data_type
    try:
        processor, data_type = load_folder(os.fspath(directory), runtime)
        _register_viewer_state(processor, data_type, runtime, artifact_id=artifact_id)
        return processor, data_type
    except Exception as exc:
        raise ArtifactResolutionError("Artifact dataset could not be loaded") from exc


def load_default_artifact(
    runtime: ViewerRuntime | None = None,
) -> Optional[Tuple[Any, str, str]]:
    """Load the configured Artifact identifier, when one was supplied internally."""

    runtime = _viewer_runtime(runtime)
    if not runtime.default_artifact_id:
        return None
    loaded_processor, data_type = load_artifact(runtime.default_artifact_id, runtime)
    return loaded_processor, data_type, runtime.default_artifact_id


@viewer_blueprint.route("/", methods=["GET", "POST"])
def index():
    runtime = _viewer_runtime()
    context = {
        "artifact_id": "",
        "height_keys": [],
        "variables": [],
        "domain_periodicities": {},
        "structural_blade_periodicity": 1,
        "performance": {},
        "stress_stats": {},
        "data_type": None,
        "dataset_id": "",
        "main_session_id": request.args.get("session_id", ""),
        "embed_mode": request.args.get("embed", "").lower() in ("1", "true", "yes"),
    }
    state = None
    active_dataset_id = ""
    response_status = 200
    forbidden_fields = {"folder", "folder_path"}
    request_values: Any
    if request.method == "POST" and request.is_json:
        request_values = request.get_json(silent=True)
        if not isinstance(request_values, dict):
            context["error"] = "Request body must be a JSON object"
            return render_template("index.html", **context), 400
    else:
        request_values = request.form if request.method == "POST" else request.args

    if any(field in request_values for field in forbidden_fields):
        context["error"] = "Server paths are not accepted; use artifact_id"
        return render_template("index.html", **context), 400

    requested_artifact_id = str(request_values.get("artifact_id", "") or "").strip()
    if requested_artifact_id:
        try:
            loaded_processor, loaded_type = load_artifact(requested_artifact_id, runtime)
            dataset_id = _register_viewer_state(
                loaded_processor,
                loaded_type,
                runtime,
                artifact_id=requested_artifact_id,
            )
            state = _get_viewer_state(dataset_id)
            active_dataset_id = dataset_id
            context["artifact_id"] = requested_artifact_id
            context["success"] = f"Loaded {loaded_type} Artifact"
        except ArtifactResolutionError as exc:
            context["error"] = sanitize_public_text(str(exc))
            response_status = 422
    else:
        if request.method == "POST":
            context["error"] = "artifact_id is required"
            response_status = 400
        elif runtime.default_artifact_id:
            try:
                loaded_default = load_default_artifact(runtime)
                if loaded_default is not None:
                    loaded_processor, loaded_type, default_artifact_id = loaded_default
                    dataset_id = _register_viewer_state(
                        loaded_processor,
                        loaded_type,
                        runtime,
                        artifact_id=default_artifact_id,
                    )
                    state = _get_viewer_state(dataset_id)
                    active_dataset_id = dataset_id
                    context["artifact_id"] = default_artifact_id
                    context["success"] = f"Auto-loaded default {loaded_type} Artifact"
            except ArtifactResolutionError as exc:
                context["error"] = sanitize_public_text(str(exc))
                response_status = 422

    if state:
        with state.lock:
            loaded_processor = state.processor
            context["dataset_id"] = active_dataset_id
            context["artifact_id"] = state.artifact_id or ""
            context["height_keys"] = loaded_processor.height_keys
            context["variables"] = loaded_processor.scalar_variables
            context["data_type"] = state.data_type
            if state.data_type == "flow_field":
                context["performance"] = loaded_processor.performance_data
                context["domain_periodicities"] = getattr(
                    loaded_processor, "domain_periodicities", {}
                )
            elif state.data_type == "structural_strength":
                context["stress_stats"] = loaded_processor.stress_stats
                context["structural_blade_periodicity"] = int(
                    getattr(loaded_processor, "blade_periodicity", 1)
                )
            context["default_height"] = loaded_processor.default_height
            context["default_variable"] = loaded_processor.default_variable

    return render_template("index.html", **context), response_status


@viewer_blueprint.route("/render", methods=["POST"])
def render_scene():
    runtime = _viewer_runtime()
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"error": "Request body must be a JSON object"}), 400

    dataset_id = str(data.get("dataset_id", ""))
    state = _get_viewer_state(dataset_id)
    if state is None:
        return (
            jsonify({"error": "Visualization dataset is missing or expired; reload the page"}),
            410,
        )

    try:
        processor = state.processor
        raw_locations = data.get("locations", [])
        if not isinstance(raw_locations, list) or not raw_locations:
            raise ValueError("Select at least one location")
        if len(raw_locations) > runtime.max_render_locations:
            raise ValueError(
                f"At most {runtime.max_render_locations} locations may be rendered at once"
            )
        locations = [str(value) for value in raw_locations]
        if len(set(locations)) != len(locations) or any(
            value not in processor.meshes for value in locations
        ):
            raise ValueError("One or more requested locations are invalid")

        variable = str(data.get("variable", ""))
        if variable not in processor.scalar_variables:
            raise ValueError("Requested scalar variable is invalid")

        raw_blade_count = data.get("blade_count", 1)
        if isinstance(raw_blade_count, bool):
            raise ValueError("blade_count must be an integer")
        blade_count = int(raw_blade_count)
        max_blade_count = (
            int(getattr(processor, "blade_periodicity", 1))
            if state.data_type == "structural_strength"
            else 1
        )
        if not 1 <= blade_count <= max_blade_count:
            raise ValueError(f"blade_count must be between 1 and {max_blade_count}")

        custom_clim = data.get("custom_clim")
        if custom_clim is not None:
            if not isinstance(custom_clim, list) or len(custom_clim) != 2:
                raise ValueError("custom_clim must contain exactly two numbers")
            if any(isinstance(value, bool) for value in custom_clim):
                raise ValueError("custom_clim must contain numbers, not booleans")
            custom_clim = [float(value) for value in custom_clim]
            if (
                not all(math.isfinite(value) for value in custom_clim)
                or custom_clim[0] >= custom_clim[1]
            ):
                raise ValueError("custom_clim must be finite and ordered from min to max")

        settings = {
            "locations": locations,
            "variable": variable,
            "blade_count": blade_count,
            "show_edges": data.get("show_edges") is True,
            "show_shocks": data.get("show_shocks") is True,
            "show_leakage": data.get("show_leakage") is True,
            "show_fitted": data.get("show_fitted") is True,
            "use_global_range": data.get("use_global_range") is not False,
            "custom_clim": custom_clim,
        }

        filename = f"scene_{int(time.time())}_{uuid.uuid4().hex}.html"
        filepath = os.path.join(current_app.config["STATIC_FOLDER"], filename)
        _cleanup_old_scenes(runtime)

        with runtime.render_lock, state.lock:
            if state.data_type == "flow_field":
                if settings["show_shocks"]:
                    processor.detect_shocks(locations)
                if settings["show_leakage"]:
                    processor.detect_leakage(locations)
            processor.export_html(filepath, settings)
            state.scene_settings[filename] = dict(settings)
            state.last_access = time.time()

        # 导出后再次清理，确保场景文件数量始终受上限约束。
        _cleanup_old_scenes(runtime)
        return jsonify({"url": url_for("static", filename=filename), "dataset_id": dataset_id})
    except ValueError as exc:
        return jsonify({"error": sanitize_public_text(str(exc))}), 400
    except Exception:
        traceback.print_exc()
        if "filepath" in locals():
            try:
                os.remove(filepath)
            except OSError:
                pass
        return jsonify({"error": "Scene rendering failed; see server logs for details"}), 500


@viewer_blueprint.route("/screenshot", methods=["POST"])
def capture_screenshot():
    """
    截图功能路由：使用PyVista保存高质量PNG
    """
    runtime = _viewer_runtime()
    plotter = None
    png_path = None
    try:
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({"error": "Request body must be a JSON object"}), 400

        dataset_id = str(data.get("dataset_id", ""))
        state = _get_viewer_state(dataset_id)
        if state is None:
            return (
                jsonify({"error": "Visualization dataset is missing or expired; reload the page"}),
                410,
            )
        _cleanup_old_scenes(runtime)

        html_filename = str(data.get("html_file", ""))
        if not re.fullmatch(r"scene_\d+_[0-9a-f]{32}\.html", html_filename):
            return jsonify({"error": "Invalid scene filename"}), 400

        static_root = os.path.realpath(current_app.config["STATIC_FOLDER"])
        html_path = os.path.realpath(os.path.join(static_root, html_filename))
        if os.path.commonpath([static_root, html_path]) != static_root:
            return jsonify({"error": "Invalid scene path"}), 400
        if not os.path.isfile(html_path):
            return jsonify({"error": "Scene file not found or expired"}), 404

        raw_width = data.get("width", 1920)
        raw_height = data.get("height", 1080)
        if isinstance(raw_width, bool) or isinstance(raw_height, bool):
            return jsonify({"error": "Screenshot dimensions must be integers"}), 400
        width = int(raw_width)
        height = int(raw_height)
        if not (
            256 <= width <= runtime.max_screenshot_dimension
            and 256 <= height <= runtime.max_screenshot_dimension
        ):
            return (
                jsonify(
                    {
                        "error": (
                            "Screenshot dimensions must be between 256 and "
                            f"{runtime.max_screenshot_dimension}"
                        )
                    }
                ),
                400,
            )
        if width * height > runtime.max_screenshot_dimension**2:
            return jsonify({"error": "Screenshot pixel count is too large"}), 400

        camera_info = data.get("camera")
        validated_camera = {}
        if camera_info is not None:
            if not isinstance(camera_info, dict):
                return jsonify({"error": "camera must be an object"}), 400
            for key in ("position", "focal_point", "view_up"):
                if key not in camera_info:
                    continue
                vector = camera_info[key]
                if not isinstance(vector, (list, tuple)) or len(vector) != 3:
                    return jsonify({"error": f"camera.{key} must contain three numbers"}), 400
                if any(isinstance(value, bool) for value in vector):
                    return (
                        jsonify({"error": f"camera.{key} must contain numbers, not booleans"}),
                        400,
                    )
                vector = tuple(float(value) for value in vector)
                if not all(math.isfinite(value) for value in vector):
                    return jsonify({"error": f"camera.{key} must contain finite numbers"}), 400
                validated_camera[key] = vector

        with runtime.render_lock, state.lock:
            settings = state.scene_settings.get(html_filename)
            if settings is None:
                return jsonify({"error": "Scene settings are missing or expired"}), 404
            processor = state.processor

            # 检测结果缓存属于处理器而不是场景。截取历史场景前必须按该场景的
            # locations 重算，否则会错误复用最近一次渲染的激波/泄漏结果。
            if state.data_type == "flow_field":
                locations = settings.get("locations", [])
                if settings.get("show_shocks"):
                    processor.detect_shocks(locations)
                if settings.get("show_leakage"):
                    processor.detect_leakage(locations)

            # 重新生成场景并保存为临时 PNG；不在 static 中遗留截图文件。
            import pyvista as pv

            plotter = pv.Plotter(off_screen=True, window_size=[width, height])
            plotter.set_background("white")
            processor._render_to_plotter(plotter, settings)

            # 先 fit，再应用用户相机；不能在应用相机后 reset，否则会覆盖当前视角。
            plotter.reset_camera()
            if validated_camera:
                if "position" in validated_camera:
                    plotter.camera.position = validated_camera["position"]
                if "focal_point" in validated_camera:
                    plotter.camera.focal_point = validated_camera["focal_point"]
                if "view_up" in validated_camera:
                    plotter.camera.view_up = validated_camera["view_up"]
            else:
                plotter.camera_position = "iso"

            fd, png_path = tempfile.mkstemp(prefix="viz_screenshot_", suffix=".png")
            os.close(fd)
            plotter.screenshot(png_path, transparent_background=False)

        with open(png_path, "rb") as image_file:
            png_buffer = io.BytesIO(image_file.read())
        png_buffer.seek(0)
        return send_file(
            png_buffer,
            as_attachment=True,
            download_name=f"CFD_Screenshot_{int(time.time())}.png",
            mimetype="image/png",
        )
    except (TypeError, ValueError) as exc:
        return jsonify({"error": sanitize_public_text(str(exc))}), 400
    except Exception:
        traceback.print_exc()
        return jsonify({"error": "Screenshot failed; see server logs for details"}), 500
    finally:
        if plotter is not None:
            try:
                plotter.close()
            except Exception:
                pass
        if png_path:
            try:
                os.remove(png_path)
            except OSError:
                pass


@viewer_blueprint.route("/api/session_history", methods=["GET"])
def get_session_history():
    """
    获取本次会话的可视化结果历史

    通过代理请求多智能体系统获取数据
    """
    import requests

    runtime = _viewer_runtime()

    try:
        session_id = request.args.get("session_id", "")
        params = {}
        if session_id:
            if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", session_id):
                return (
                    jsonify({"status": "error", "message": "Invalid session_id", "history": []}),
                    400,
                )
            params["session_id"] = session_id
        # 从多智能体系统获取可视化历史
        response = requests.get(
            f"{runtime.main_app_base_url}/api/visualization/history",
            params=params,
            timeout=5,
        )
        if response.status_code == 200:
            data = response.json()
            if not isinstance(data, dict):
                return jsonify({"status": "error", "message": "会话历史格式无效", "history": []})
            public_history = []
            for item in data.get("history", []):
                if not isinstance(item, dict):
                    continue
                artifact_id = item.get("artifact_id")
                if not isinstance(artifact_id, str) or not _ARTIFACT_ID_PATTERN.fullmatch(
                    artifact_id
                ):
                    continue
                public_item = {"artifact_id": artifact_id}
                if isinstance(item.get("label"), str):
                    public_item["label"] = item["label"]
                if item.get("type") in {"cfd", "structural"}:
                    public_item["type"] = item["type"]
                if isinstance(item.get("timestamp"), str):
                    public_item["timestamp"] = item["timestamp"]
                for field_name in ("scheme_index", "version"):
                    field_value = item.get(field_name)
                    if isinstance(field_value, int) and not isinstance(field_value, bool):
                        public_item[field_name] = field_value
                public_history.append(public_item)
            return jsonify(
                {
                    "status": ("success" if data.get("status") == "success" else "error"),
                    "message": "",
                    "history": public_history,
                }
            )
        else:
            return jsonify({"status": "error", "message": "无法获取会话历史", "history": []})
    except requests.exceptions.ConnectionError:
        # 多智能体系统未运行时返回空历史
        return jsonify({"status": "success", "message": "多智能体系统未运行", "history": []})
    except Exception:
        traceback.print_exc()
        return jsonify({"status": "error", "message": "获取会话历史失败", "history": []})


@viewer_blueprint.route("/healthz", methods=["GET"])
def healthcheck():
    return jsonify({"status": "ok", "service": "engine-agent-visualization-v3"})


@viewer_blueprint.route("/readyz", methods=["POST"])
def readiness_check():
    """Verify that this Viewer process can load the requested directory Artifact."""

    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify({"status": "error", "message": "请求体必须是 JSON 对象"}), 400
    if "folder" in data or "folder_path" in data:
        return (
            jsonify(
                {
                    "status": "error",
                    "message": "Server paths are not accepted; use artifact_id",
                }
            ),
            400,
        )
    artifact_id = data.get("artifact_id")
    if not isinstance(artifact_id, str) or not artifact_id.strip():
        return jsonify({"status": "error", "message": "artifact_id is required"}), 400
    try:
        _, data_type = load_artifact(artifact_id)
    except ArtifactResolutionError as exc:
        return (
            jsonify({"status": "error", "message": sanitize_public_text(str(exc))}),
            422,
        )
    return jsonify(
        {
            "status": "ok",
            "service": "engine-agent-visualization-v3",
            "data_type": data_type,
        }
    )


def create_app(
    config: dict | None = None,
    *,
    settings: Settings | None = None,
    runtime_paths: RuntimePaths | None = None,
    repository: ViewerRepository | None = None,
    viewer_runtime: ViewerRuntime | None = None,
) -> Flask:
    """Create an independent Viewer Flask application with packaged assets."""

    if viewer_runtime is not None and (
        settings is not None or runtime_paths is not None or repository is not None
    ):
        raise ValueError("viewer_runtime cannot be combined with settings/runtime_paths/repository")
    if viewer_runtime is None:
        settings = settings or load_settings()
        viewer_runtime = ViewerRuntime.from_settings(
            settings,
            runtime_paths,
            repository=repository,
        )
    viewer_runtime.scene_dir.mkdir(parents=True, exist_ok=True)
    _cleanup_old_scenes(viewer_runtime)
    application = Flask(
        __name__,
        static_folder=str(viewer_runtime.scene_dir),
        static_url_path="/static",
        template_folder=str(_package_dir / "templates"),
    )
    application.config.update(
        STATIC_FOLDER=str(viewer_runtime.scene_dir),
        MAX_CONTENT_LENGTH=1024 * 1024,
    )
    if config:
        application.config.update(config)
    application.extensions[VIEWER_RUNTIME_EXTENSION] = viewer_runtime
    from engine_agent.platform.http_security import install_http_security

    install_http_security(application, host=viewer_runtime.settings.viewer_host)
    application.register_blueprint(viewer_blueprint)
    return application


# Import compatibility for callers that historically imported ``viewer.app.app``.
from functools import lru_cache
from werkzeug.local import LocalProxy


@lru_cache(maxsize=1)
def _legacy_application():
    """保留 WSGI 对象，导入时不创建 Viewer 运行目录。"""
    return create_app()


app = LocalProxy(_legacy_application)


def run_cfd_web_viewer(
    artifact_id: str | None = None,
    host: str = "127.0.0.1",
    port: int = 9000,
    debug: bool = False,
    *,
    settings: Settings | None = None,
    runtime_paths: RuntimePaths | None = None,
    repository: ViewerRepository | None = None,
    viewer_runtime: ViewerRuntime | None = None,
):
    """Start the Viewer and optionally select a directory Artifact by identifier."""

    if viewer_runtime is not None and (
        settings is not None or runtime_paths is not None or repository is not None
    ):
        raise ValueError("viewer_runtime cannot be combined with settings/runtime_paths/repository")
    if viewer_runtime is None:
        settings = settings or load_settings()
        viewer_runtime = ViewerRuntime.from_settings(
            settings,
            runtime_paths,
            repository=repository,
        )
    runtime = viewer_runtime.with_default_artifact(artifact_id)

    if artifact_id:
        print(f"[Info] 使用目录 Artifact: {artifact_id}")
    else:
        print(f"[Info] 使用配置的默认 Artifact: {runtime.default_artifact_id or 'none'}")

    application = create_app(viewer_runtime=runtime)
    if host not in {"0.0.0.0", "::"}:
        application.config["TRUSTED_HOSTS"].append(host)

    try:
        application.run(
            host=host,
            port=port,
            debug=debug,
            use_reloader=False,
            threaded=True,
        )
    except Exception as e:
        print(f"[Error] 启动失败: {e}")
        return False

    return True


def _is_local_port_in_use(port: int) -> bool:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as connection:
        return connection.connect_ex(("127.0.0.1", port)) == 0


def _probe_visualization_service(port: int) -> bool:
    import urllib.request

    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=0.5) as response:
            status = response.status
            payload = json.loads(response.read().decode("utf-8"))
        return (
            status == 200
            and isinstance(payload, dict)
            and payload.get("status") == "ok"
            and payload.get("service") == "engine-agent-visualization-v3"
        )
    except Exception:
        return False


def _probe_visualization_artifact(port: int, artifact_id: str | None) -> bool:
    """Ask the running Viewer to resolve the Artifact before announcing readiness."""

    if not artifact_id:
        return True
    import urllib.request

    request_data = json.dumps({"artifact_id": artifact_id}).encode("utf-8")
    readiness_request = urllib.request.Request(
        f"http://127.0.0.1:{port}/readyz",
        data=request_data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(readiness_request, timeout=30.0) as response:
            status = response.status
            payload = json.loads(response.read().decode("utf-8"))
        return (
            status == 200
            and isinstance(payload, dict)
            and payload.get("status") == "ok"
            and payload.get("service") == "engine-agent-visualization-v3"
        )
    except Exception as exc:
        print(f"[Viz-V3] 目标数据就绪检查失败: {exc}")
        return False


def _start_visualization_server_background_unlocked(
    port: int = 9000,
    artifact_id: str | None = None,
    *,
    viewer_runtime: ViewerRuntime,
) -> bool:
    """Start or reuse a background Viewer for one directory Artifact."""
    viewer_runtime.scene_dir.mkdir(parents=True, exist_ok=True)
    _cleanup_old_scenes(viewer_runtime)
    if _is_local_port_in_use(port):
        # 另一个方案/进程可能刚绑定端口但尚未完成 Flask 启动，短暂等待
        # 身份端点后再判定为端口冲突。
        attempts = max(1, math.ceil(viewer_runtime.viewer_start_timeout_seconds / 0.1))
        for _ in range(attempts):
            if _probe_visualization_service(port):
                if _probe_visualization_artifact(port, artifact_id):
                    print(f"[Viz-V3] 服务已在端口 {port} 运行，目标 Artifact 已就绪")
                    return True
                print(f"[Viz-V3] 服务可用，但无法加载目标 Artifact")
                return False
            time.sleep(0.1)
        print(f"[Viz-V3] 端口 {port} 已被其他服务占用")
        return False

    # 在后台线程中启动服务
    def run_server():
        try:
            run_cfd_web_viewer(
                artifact_id=artifact_id,
                host="127.0.0.1",
                port=port,
                debug=False,
                viewer_runtime=viewer_runtime,
            )
        except Exception as e:
            print(f"[Viz-V3] 后台服务启动失败: {e}")

    server_thread = threading.Thread(target=run_server, daemon=True)
    server_thread.start()

    # 等待服务启动
    attempts = max(1, math.ceil(viewer_runtime.viewer_start_timeout_seconds / 0.1))
    for _ in range(attempts):
        time.sleep(0.1)
        if _probe_visualization_service(port):
            if _probe_visualization_artifact(port, artifact_id):
                print(f"[Viz-V3] ✓ 后台服务已在端口 {port} 启动，目标 Artifact 已就绪")
                return True
            print(f"[Viz-V3] ⚠️ 服务已启动，但无法加载目标 Artifact")
            return False

    print(f"[Viz-V3] ⚠️ 服务启动超时")
    return False


def start_visualization_server_background(
    port: int = 9000,
    artifact_id: str | None = None,
    *,
    settings: Settings | None = None,
    runtime_paths: RuntimePaths | None = None,
    repository: ViewerRepository | None = None,
    viewer_runtime: ViewerRuntime | None = None,
) -> bool:
    """Serialize on-demand Viewer startup across concurrent simulation schemes."""

    if viewer_runtime is not None and (
        settings is not None or runtime_paths is not None or repository is not None
    ):
        raise ValueError("viewer_runtime cannot be combined with settings/runtime_paths/repository")
    if viewer_runtime is None:
        settings = settings or load_settings()
        viewer_runtime = ViewerRuntime.from_settings(
            settings,
            runtime_paths,
            repository=repository,
        )
    with viewer_runtime.viewer_start_lock:
        return _start_visualization_server_background_unlocked(
            port=port,
            artifact_id=artifact_id,
            viewer_runtime=viewer_runtime,
        )


if __name__ == "__main__":
    cli_settings = load_settings()
    cli_runtime = ViewerRuntime.from_settings(cli_settings)
    host = cli_settings.viewer_host
    port = cli_settings.viewer_port
    requested_debug = cli_settings.viewer_debug
    debug = requested_debug and host in ("127.0.0.1", "localhost", "::1")
    run_cfd_web_viewer(
        artifact_id=cli_runtime.default_artifact_id or None,
        host=host,
        port=port,
        debug=debug,
        viewer_runtime=cli_runtime,
    )
