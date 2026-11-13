"""Flask CFD convergence monitor owned by the Web presentation layer."""

from __future__ import annotations

import os
from pathlib import Path
import threading
import time
import webbrowser
from collections.abc import Callable
from typing import Any

from flask import Flask, jsonify, render_template, request, send_file, url_for
from werkzeug.serving import make_server

from engine_agent.engineering.compressor.cfd.monitoring import CfxPipelineMonitor
from engine_agent.platform import Settings, load_settings, validate_run_id
from engine_agent.platform.public_payload import sanitize_public_payload, sanitize_public_text

from .cfd_monitor_support import (
    DEFAULT_MONITOR_HOST,
    candidate_monitor_ports as _candidate_monitor_ports,
    normalise_monitor_roots as _normalise_monitor_roots,
    parse_monitor_port as _parse_monitor_port,
    parse_out_file_direct,
    path_is_within as _path_is_within,
    resolve_monitor_directory as _resolve_monitor_directory,
    validate_case_name as _validate_case_name,
)


def start_web_monitor(
    base_dir,
    port=5001,
    out_file_pattern=None,
    *,
    host=None,
    allowed_roots=None,
    allowed_cors_origins=None,
    ready_callback=None,
    stop_event=None,
    open_browser=False,
    settings: Settings | None = None,
    stop_request: Callable[..., Any] | None = None,
    session_id: str | None = None,
    scheme_index: int | None = None,
    monitor: CfxPipelineMonitor | None = None,
):
    """
    启动Web监控服务器，实时显示所有case的收敛情况

    Parameters
    ----------
    base_dir : str
        基础目录，支持两种模式：
        1. 传统模式：包含 folder_XXXX 子目录
        2. 直接模式：直接包含 .out 文件
    port : int
        Web服务器端口
    out_file_pattern : str, optional
        可选的 .out 文件匹配模式（如 "scheme*.out"），用于直接模式
    host : str, optional
        监听地址。默认读取 ENGINE_AGENT_CFD_MONITOR_HOST，未配置时仅监听回环地址。
    allowed_roots : iterable[str], optional
        允许切换的目录根。默认仅允许初始 base_dir。
    ready_callback : callable, optional
        服务成功绑定后接收 {host, port, url}，用于主程序获得实际端口。
    stop_event : threading.Event, optional
        置位后安全关闭服务。未提供时服务持续运行到 KeyboardInterrupt。
    open_browser : bool, optional
        是否自动打开浏览器。主 Web 应用默认关闭此行为。
    """
    settings = settings or load_settings()
    host = (
        host
        or settings.environment_value("ENGINE_AGENT_CFD_MONITOR_HOST", DEFAULT_MONITOR_HOST)
        or DEFAULT_MONITOR_HOST
    ).strip()
    if not host:
        host = DEFAULT_MONITOR_HOST
    requested_port = _parse_monitor_port(port)
    if out_file_pattern and (
        not isinstance(out_file_pattern, str)
        or "/" in out_file_pattern
        or "\\" in out_file_pattern
        or len(out_file_pattern) > 255
    ):
        raise ValueError("out_file_pattern 必须是当前目录内的文件名模式")

    registry_mode = monitor is not None
    if allowed_roots is None:
        configured = settings.environment_value("ENGINE_AGENT_CFD_MONITOR_ALLOWED_ROOTS", "") or ""
        allowed_roots = [item for item in configured.split(os.pathsep) if item.strip()]
    monitor_roots = _normalise_monitor_roots(base_dir, allowed_roots)
    base_dir = _resolve_monitor_directory(base_dir, monitor_roots)

    if allowed_cors_origins is None:
        allowed_cors_origins = (
            settings.environment_value("ENGINE_AGENT_CFD_MONITOR_CORS_ORIGINS", "") or ""
        ).split(",")
    allowed_cors_origins = {
        origin.strip().rstrip("/") for origin in allowed_cors_origins if origin.strip()
    }
    stop_event = stop_event or threading.Event()
    app = Flask(__name__)
    from engine_agent.platform.http_security import install_http_security

    install_http_security(app, host=host, allowed_origins=allowed_cors_origins)

    # 使用可变容器存储当前扫描目录，以便 API 运行时可切换
    dir_state = {"current_dir": base_dir}
    dir_state_lock = threading.RLock()

    @app.route("/")
    def index():
        case_placeholder = "__CASE_NAME__"
        monitor_config = {
            "current_dir_url": url_for("get_current_dir"),
            "change_dir_url": url_for("change_dir"),
            "cases_url": url_for("get_cases"),
            "data_url_template": url_for("get_data", case_name=case_placeholder),
            "case_placeholder": case_placeholder,
            "snapshot_url": url_for("get_snapshot"),
            "refresh_interval_ms": settings.cfd_monitor_refresh_interval_ms,
            "registry_mode": registry_mode,
        }
        return render_template("cfd_monitor.html", monitor_config=monitor_config)

    @app.route("/assets/plotly-basic-2.27.0.min.js")
    def plotly_javascript():
        """Serve the vendored Plotly basic bundle without network access."""

        try:
            javascript = (
                Path(app.static_folder or "")
                / "vendor"
                / "plotly-basic-2.27.0.min.js"
            )
            if not javascript.is_file():
                raise FileNotFoundError("bundled Plotly.js is unavailable")
            return send_file(
                javascript,
                mimetype="application/javascript",
                conditional=True,
                max_age=31536000,
            )
        except OSError:
            return (
                "/* Plotly.js 2.27.0 is unavailable; reinstall engine-agent dependencies. */",
                503,
                {"Content-Type": "application/javascript"},
            )

    @app.route("/api/current_dir")
    def get_current_dir():
        """返回当前监控的目录路径"""
        return jsonify({"dir": None})

    def request_origin_is_allowed():
        """Allow same-origin mutations; optional extra origins require explicit config."""
        origin = (request.headers.get("Origin") or "").strip().rstrip("/")
        if not origin:
            return True
        return origin == request.host_url.rstrip("/") or origin in allowed_cors_origins

    def is_safe_out_file(path, current_dir):
        return os.path.isfile(path) and _path_is_within(path, current_dir)

    @app.route("/api/change_dir", methods=["POST"])
    def change_dir():
        """仅在配置的根目录内切换监控目录。"""
        import glob as _glob

        if registry_mode:
            return (
                jsonify(
                    {
                        "status": "error",
                        "message": "Directory switching is disabled for a registered monitor.",
                    }
                ),
                403,
            )
        if not request_origin_is_allowed():
            return (
                jsonify({"status": "error", "message": "Cross-origin request denied."}),
                403,
            )
        if not request.is_json:
            return (
                jsonify({"status": "error", "message": "JSON request body required."}),
                415,
            )
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({"status": "error", "message": "JSON object required."}), 400
        try:
            new_dir = _resolve_monitor_directory(data.get("dir", ""), monitor_roots)
        except ValueError as exc:
            return (
                jsonify({"status": "error", "message": sanitize_public_text(str(exc))}),
                400,
            )

        # 递归扫描：先看当前目录，再看一级子目录
        out_files = [
            path
            for path in _glob.glob(os.path.join(new_dir, "*.out"))
            if is_safe_out_file(path, new_dir)
        ]
        if not out_files:
            for sub in os.listdir(new_dir):
                sub_path = os.path.join(new_dir, sub)
                if os.path.isdir(sub_path) and _path_is_within(sub_path, new_dir):
                    out_files.extend(
                        path
                        for path in _glob.glob(os.path.join(sub_path, "*.out"))
                        if is_safe_out_file(path, new_dir)
                    )

        if not out_files:
            return (
                jsonify(
                    {
                        "status": "error",
                        "message": sanitize_public_text(
                            f"No .out files found in: {new_dir}"
                        ),
                    }
                ),
                400,
            )

        with dir_state_lock:
            dir_state["current_dir"] = new_dir
        print(f"[Web Monitor] Directory switched to: {new_dir} " f"({len(out_files)} .out files)")
        return jsonify({"status": "success", "dir": None, "count": len(out_files)})

    @app.route("/api/cases")
    def get_cases():
        """获取所有可用的case（扫描当前目录下的.out文件）"""
        if monitor is not None:
            snapshot = monitor.snapshot()
            return jsonify(
                {
                    "cases": [
                        item["case_id"] for item in snapshot.get("cases", [])
                    ],
                    "case_details": snapshot.get("cases", []),
                    "active_case_id": snapshot.get("active_case_id"),
                }
            )
        with dir_state_lock:
            current_dir = dir_state["current_dir"]
        cases = []
        try:
            import glob

            # 模式1：直接扫描当前目录中的.out文件
            direct_out_files = glob.glob(os.path.join(current_dir, "*.out"))
            if out_file_pattern:
                direct_out_files = glob.glob(os.path.join(current_dir, out_file_pattern))

            for out_file in direct_out_files:
                if is_safe_out_file(out_file, current_dir):
                    case_name = os.path.basename(out_file).replace(".out", "")
                    cases.append(case_name)

            # 模式2：扫描一级子目录中的.out文件（兼容 folder_XXXX 模式和普通子目录）
            if not cases:
                for item in os.listdir(current_dir):
                    folder_path = os.path.join(current_dir, item)
                    if os.path.isdir(folder_path) and _path_is_within(folder_path, current_dir):
                        # folder_XXXX 传统模式
                        if item.startswith("folder_"):
                            case_id = item.replace("folder_", "")
                            case_folder = os.path.join(folder_path, case_id)
                            if os.path.isdir(case_folder) and _path_is_within(
                                case_folder, current_dir
                            ):
                                for file in os.listdir(case_folder):
                                    candidate = os.path.join(case_folder, file)
                                    if file.endswith(".out") and is_safe_out_file(
                                        candidate, current_dir
                                    ):
                                        cases.append(file.replace(".out", ""))
                        else:
                            # 通用子目录扫描
                            for file in os.listdir(folder_path):
                                candidate = os.path.join(folder_path, file)
                                if file.endswith(".out") and is_safe_out_file(
                                    candidate, current_dir
                                ):
                                    cases.append(file.replace(".out", ""))
        except Exception as exc:
            print(f"获取cases失败: {exc}")
        return jsonify({"cases": sorted(set(cases))})

    @app.route("/api/data/<case_name>")
    def get_data(case_name):
        """获取指定case的收敛数据（直接解析.out文件）"""
        try:
            case_name = _validate_case_name(case_name)
        except ValueError as exc:
            return jsonify({"error": sanitize_public_text(str(exc))}), 400
        if monitor is not None:
            data = monitor.legacy_case_payload(case_name)
            if data is None:
                return jsonify({"error": "Case not found"}), 404
            return jsonify(data)
        with dir_state_lock:
            current_dir = dir_state["current_dir"]
        try:
            # 模式1：直接在当前目录中查找.out文件
            direct_out_file = os.path.join(current_dir, f"{case_name}.out")
            if is_safe_out_file(direct_out_file, current_dir):
                data = parse_out_file_direct(direct_out_file)
                return jsonify(data)

            # 模式2：在子目录中查找
            for item in os.listdir(current_dir):
                folder_path = os.path.join(current_dir, item)
                if os.path.isdir(folder_path) and _path_is_within(folder_path, current_dir):
                    # folder_XXXX 传统模式
                    if item.startswith("folder_"):
                        case_id = item.replace("folder_", "")
                        case_folder = os.path.join(folder_path, case_id)
                        out_file = os.path.join(case_folder, f"{case_name}.out")
                        if is_safe_out_file(out_file, current_dir):
                            data = parse_out_file_direct(out_file)
                            return jsonify(data)
                    else:
                        # 通用子目录
                        out_file = os.path.join(folder_path, f"{case_name}.out")
                        if is_safe_out_file(out_file, current_dir):
                            data = parse_out_file_direct(out_file)
                            return jsonify(data)
            return jsonify({"error": "Case not found"}), 404
        except Exception as exc:
            return jsonify({"error": sanitize_public_text(str(exc))}), 500

    # 添加停止求解的API路由（让监控页面也能发送停止请求）
    def _find_case_out_file(case_name: str) -> str:
        with dir_state_lock:
            current_dir = dir_state["current_dir"]
        direct = os.path.join(current_dir, f"{case_name}.out")
        if is_safe_out_file(direct, current_dir):
            return direct
        for item in os.listdir(current_dir):
            folder = os.path.join(current_dir, item)
            if not os.path.isdir(folder) or not _path_is_within(folder, current_dir):
                continue
            candidates = [os.path.join(folder, f"{case_name}.out")]
            if item.startswith("folder_"):
                candidates.insert(
                    0,
                    os.path.join(
                        folder,
                        item.replace("folder_", ""),
                        f"{case_name}.out",
                    ),
                )
            for candidate in candidates:
                if is_safe_out_file(candidate, current_dir):
                    return candidate
        raise FileNotFoundError("Case not found")

    @app.route("/api/snapshot")
    def get_snapshot():
        """Return a path-free registry snapshot or a legacy projection."""

        requested_case = request.args.get("case_id")
        if monitor is not None:
            snapshot = monitor.snapshot(requested_case)
            selected = snapshot.get("selected_case")
            if isinstance(selected, dict):
                if selected.get("error"):
                    selected["error"] = sanitize_public_text(
                        str(selected["error"])
                    )
            return jsonify(sanitize_public_payload(snapshot))

        cases_response = get_cases()
        cases_payload = cases_response.get_json()
        cases = list((cases_payload or {}).get("cases") or [])
        selected_case = (
            requested_case
            if requested_case in cases
            else (cases[0] if cases else None)
        )
        selected_payload = None
        if selected_case is not None:
            try:
                selected_payload = parse_out_file_direct(
                    _find_case_out_file(selected_case)
                )
                selected_payload["elapsed_seconds"] = None
            except (OSError, ValueError):
                selected_payload = None
        return jsonify(
            {
                "monitor_id": None,
                "analysis_type": "cfx",
                "active_case_id": selected_case,
                "selected_case_id": selected_case,
                "cases": [
                    {
                        "case_id": name,
                        "label": name,
                        "stage": "cfd",
                        "status": "running",
                    }
                    for name in cases
                ],
                "summary": {"total": len(cases), "running": len(cases)},
                "selected_case": selected_payload,
            }
        )

    @app.route("/api/simulation/stop", methods=["POST"])
    def stop_simulation():
        """停止CFD求解（支持按方案停止）"""
        try:
            if not request_origin_is_allowed():
                return (
                    jsonify(
                        {
                            "status": "error",
                            "message": "Cross-origin request denied.",
                        }
                    ),
                    403,
                )
            if not request.is_json:
                return (
                    jsonify(
                        {
                            "status": "error",
                            "message": "JSON request body required.",
                        }
                    ),
                    415,
                )
            data = request.get_json(silent=True)
            if not isinstance(data, dict):
                return (
                    jsonify({"status": "error", "message": "JSON object required."}),
                    400,
                )
            if "force" in data:
                return (
                    jsonify(
                        {
                            "status": "error",
                            "message": (
                                "force has been removed; timeout escalation is automatic."
                            ),
                        }
                    ),
                    400,
                )
            requested_session = data.get("session_id")
            if requested_session is not None and requested_session != session_id:
                return (
                    jsonify(
                        {
                            "status": "error",
                            "message": "session_id does not match this monitor.",
                        }
                    ),
                    400,
                )
            run_id = data.get("run_id")
            if run_id is not None:
                try:
                    run_id = validate_run_id(run_id)
                except ValueError as exc:
                    return (
                        jsonify(
                            {
                                "status": "error",
                                "message": sanitize_public_text(str(exc)),
                            }
                        ),
                        400,
                    )
            requested_scheme = data.get("scheme_index")
            if (
                isinstance(requested_scheme, bool)
                or not isinstance(requested_scheme, int)
                or not 1 <= requested_scheme <= 9999
            ):
                return (
                    jsonify(
                        {
                            "status": "error",
                            "message": "scheme_index must be an integer from 1 to 9999.",
                        }
                    ),
                    400,
                )
            if scheme_index is None:
                return (
                    jsonify(
                        {
                            "status": "error",
                            "message": "Stop is disabled for an unbound directory monitor.",
                        }
                    ),
                    403,
                )
            if requested_scheme != scheme_index:
                return (
                    jsonify(
                        {
                            "status": "error",
                            "message": "scheme_index does not match this monitor.",
                        }
                    ),
                    400,
                )
            if stop_request is None or session_id is None:
                return (
                    jsonify(
                        {
                            "status": "error",
                            "message": "Simulation stop controller is not configured.",
                        }
                    ),
                    503,
                )
            matched = stop_request(
                session_id=session_id,
                scheme_index=scheme_index,
                run_id=run_id,
            )
            matched_run_ids: list[str] = []
            stop_state = "idle"
            stop_confirm_timeout = float(
                settings.cfx_stop_confirm_timeout_seconds
            )
            if isinstance(matched, dict):
                raw_matched = matched.get("matched_stop_handles", 0)
                matched_run_ids = [
                    str(value) for value in matched.get("matched_run_ids", [])
                ]
                stop_state = str(matched.get("stop_state", "idle"))
                stop_confirm_timeout = float(
                    matched.get(
                        "stop_confirm_timeout_seconds",
                        stop_confirm_timeout,
                    )
                )
            elif hasattr(matched, "matched_count"):
                raw_matched = getattr(matched, "matched_count", 0)
                matched_run_ids = [
                    str(value) for value in getattr(matched, "matched_run_ids", ())
                ]
                stop_state = str(getattr(matched, "stop_state", "idle"))
                stop_confirm_timeout = float(
                    getattr(
                        matched,
                        "stop_confirm_timeout_seconds",
                        stop_confirm_timeout,
                    )
                )
            else:
                raw_matched = matched
            try:
                matched_count = int(raw_matched or 0)
            except (TypeError, ValueError):
                matched_count = 0
            if matched_count > 0 and stop_state == "idle":
                stop_state = "stop_requested"
                if run_id is not None and not matched_run_ids:
                    matched_run_ids = [run_id]
            label = f"scheme {scheme_index}"
            if matched_count <= 0:
                return (
                    jsonify(
                        {
                            "status": "idle",
                            "message": "当前无活动求解。",
                            "matched_stop_handles": 0,
                            "matched_run_ids": matched_run_ids,
                            "stop_state": stop_state,
                            "stop_confirm_timeout_seconds": stop_confirm_timeout,
                        }
                    ),
                    409,
                )
            print(f"[Web Monitor] ✅ Stop request received for {label}")
            return jsonify(
                {
                    "status": "success",
                    "message": (
                        f"Stop request sent for {label}; CFX will be terminated "
                        f"automatically if it does not exit within "
                        f"{stop_confirm_timeout:g} seconds."
                    ),
                    "matched_stop_handles": matched_count,
                    "matched_run_ids": matched_run_ids,
                    "stop_state": stop_state,
                    "stop_confirm_timeout_seconds": stop_confirm_timeout,
                }
            )
        except Exception as exc:
            print(f"[Web Monitor] ❌ Stop request processing failed: {exc}")
            return jsonify(
                sanitize_public_payload({"status": "error", "message": str(exc)})
            ), 500

    # 默认同源。只有显式配置的来源才收到 CORS 响应头。
    @app.after_request
    def after_request(response):
        origin = (request.headers.get("Origin") or "").strip().rstrip("/")
        if origin and origin in allowed_cors_origins:
            response.headers["Access-Control-Allow-Origin"] = origin
            response.headers["Access-Control-Allow-Headers"] = "Content-Type"
            response.headers["Access-Control-Allow-Methods"] = "GET,POST,OPTIONS"
            response.headers.add("Vary", "Origin")
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; "
            "style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data: blob:; connect-src 'self'; frame-ancestors 'self'"
        )
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    server = None
    bind_errors = []
    for candidate_port in _candidate_monitor_ports(host, requested_port):
        try:
            server = make_server(host, candidate_port, app, threaded=True)
            break
        except (OSError, SystemExit) as exc:
            bind_errors.append(str(exc))
    if server is None:
        raise RuntimeError("Cannot bind CFD monitor server: " + "; ".join(bind_errors[-3:]))

    actual_port = int(server.server_port)
    display_host = host
    if host in {"0.0.0.0", ""}:
        display_host = "127.0.0.1"
    elif host in {"::", "[::]"}:
        display_host = "::1"
    url_host = (
        f"[{display_host}]"
        if ":" in display_host and not display_host.startswith("[")
        else display_host
    )
    monitor_url = f"http://{url_host}:{actual_port}"
    server_info = {
        "host": host,
        "port": actual_port,
        "url": monitor_url,
        "allowed_roots": monitor_roots,
    }

    print(f"\n{'='*60}")
    print("CFX Convergence Monitor Web Server Starting...")
    print(f"Bind: {host}:{actual_port}")
    print(f"URL: {monitor_url}")
    print(f"Monitor Directory: {base_dir}")
    print(f"{'='*60}\n")

    if host not in {"127.0.0.1", "localhost", "::1", "[::1]"}:
        print("[Web Monitor] ⚠️ Monitor is explicitly exposed beyond loopback.")

    if ready_callback:
        ready_callback(server_info)

    if open_browser:

        def _open_monitor_browser():
            time.sleep(0.5)
            print(f"[Web Monitor] 🌐 Opening browser: {monitor_url}")
            webbrowser.open(monitor_url)

        browser_thread = threading.Thread(target=_open_monitor_browser, daemon=True)
        browser_thread.start()

    # handle_request + timeout gives the owner a deterministic shutdown path.
    server.timeout = 0.25
    try:
        print("[Web Monitor] ✓ Server started")
        while not stop_event.is_set():
            server.handle_request()
    except KeyboardInterrupt:
        stop_event.set()
    finally:
        server.server_close()
        print(f"[Web Monitor] ✓ Server stopped: {monitor_url}")

    return server_info
