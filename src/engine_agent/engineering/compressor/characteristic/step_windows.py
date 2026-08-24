"""Windows characteristic-line steps composed from atomic adapters and search primitives."""

from __future__ import annotations

from contextvars import copy_context
from functools import partial
import json
import math
from numbers import Real
import os
from pathlib import Path
import shutil
import threading
from typing import Any, Dict, List
import uuid

from .adapter import PointSolveTemplate, build_search_callbacks
from .atomic import validate_performance_point
from .contracts import (
    CHARACTERISTIC_ALGORITHM_VERSION,
    CHARACTERISTIC_CACHE_SCHEMA_VERSION,
)
from .artifacts import (
    find_nearest_initial_field,
    format_pressure_for_filename,
    parse_value_to_float,
    plot_characteristics,
    plot_multi_speed_characteristics,
    read_performance_file,
    save_csv,
    save_multi_speed_csv,
    save_txt_summary,
)
from .step import (
    SearchOutcome,
    SeedOutcome,
    find_converged_seed,
    search_choke_curve,
    search_stall_curve,
)
from .adapter_windows import (
    WindowsCFXCharacteristicAdapter,
    run_cfx_characteristic_solve_post,
    run_cfx_post_only,
)


def _log_windows_search_event(event: str, details: Dict[str, Any]) -> None:
    """Render shared search events using the established Windows messages."""

    if event == "stall_started":
        print("\n[失速搜索-阶段1] 粗搜索失速点...")
        print(f"  最高背压限制: {details['max_pressure']} Pa")
        print(f"  压比下降阈值: {details['pressure_ratio_drop_threshold']} " "(相对于上一点)")
    elif event == "stall_stopped":
        phase = "失速二分" if details.get("phase") == "bisection" else "失速搜索"
        print(f"\n[{phase}] ⚠ 收到停止信号，中止搜索")
    elif event == "stall_pressure_limit":
        print(f"\n[失速] 背压过高（> {details['max_pressure']} Pa），停止搜索")
    elif event == "stall_point_started":
        print(
            f"\n[失速] 尝试 {details['iteration']}/{details['max_iterations']}: "
            f"背压 = {details['pressure']} Pa"
        )
    elif event == "stall_point_failed":
        print("  [失速] ✗ 计算失败（可能接近失速点）")
    elif event == "stall_point_succeeded":
        result = details["result"]
        print("  [失速] ✓ 计算成功")
        print(
            f"    流量: {result.get('MassFlow', 'N/A')}, "
            f"压比: {result.get('PressureRatio', 'N/A')}, "
            f"效率: {result.get('Efficiency', 'N/A')}"
        )
    elif event == "stall_pressure_ratio_drop":
        print(
            f"  [失速] ⚠ 压比下降 {details['drop']:.4f} "
            f"(> {details['threshold']})，检测到失速特征"
        )
        print(
            f"  [失速] 上一点压比: {details['previous']:.4f}, "
            f"当前压比: {details['current']:.4f}"
        )
        print("  [失速] 判定为已过失速点，启动二分法精确定位")
    elif event == "stall_bisection_started":
        print("\n[失速搜索-阶段2] 二分法精确定位...")
        print(f"失速区间: [{details['lower_bound']}, " f"{details['upper_bound']}] Pa")
        print(f"二分法精度: {details['tolerance']} Pa")
        if details.get("reference_pressure_ratio") is not None:
            print(f"  参考压比基准: " f"{details['reference_pressure_ratio']:.4f}")
    elif event == "stall_bisection_point_started":
        print(
            f"\n[失速] 二分搜索: 背压 = {details['pressure']} Pa "
            f"(区间: [{details['lower_bound']}, {details['upper_bound']}])"
        )
    elif event == "stall_bisection_point_failed":
        print("  [失速] ✗ 计算失败")
    elif event == "stall_bisection_point_succeeded":
        result = details["result"]
        print(f"  [失速] ✓ 计算成功 - 流量: {result.get('MassFlow', 'N/A')}")
        if details.get("drop") is not None:
            relation = ">" if details["stalled"] else "<"
            conclusion = "判定为失速" if details["stalled"] else "未失速"
            print(
                f"    压比相对参考点下降 {details['drop']:.4f} "
                f"({relation} {details['threshold']})，{conclusion}"
            )
    elif event == "stall_completed":
        print(f"\n[失速] 失速点定位完成: 近失速背压 ≈ {details['pressure']} Pa")
    elif event == "stall_not_reached":
        print("\n[失速] 未达到失速点（已达到最大迭代次数）")
    elif event == "choke_started":
        print("\n[堵点搜索] 开始搜索...")
        print(f"  最低背压限制: {details['min_pressure']} Pa")
    elif event == "choke_stopped":
        print("\n[堵点搜索] ⚠ 收到停止信号，中止搜索")
    elif event == "choke_pressure_limit":
        print(f"\n[堵点] 背压过低（< {details['min_pressure']} Pa），停止搜索")
    elif event == "choke_point_started":
        print(
            f"\n[堵点] 尝试 {details['iteration']}/{details['max_iterations']}: "
            f"背压 = {details['pressure']} Pa"
        )
    elif event == "choke_point_failed":
        print("  [堵点] ✗ 计算失败，停止搜索")
    elif event == "choke_point_succeeded":
        result = details["result"]
        print("  [堵点] ✓ 计算成功")
        print(
            f"    流量: {result.get('MassFlow', 0)}, "
            f"压比: {result.get('PressureRatio', 0)}, "
            f"效率: {result.get('Efficiency', 0)}"
        )
    elif event == "choke_flow_plateau":
        changes = [f"{change:.2f}" for change in details["changes"]]
        print("\n  [堵点] ► 检测到堵点：流量变化小于阈值")
        print(f"    最近{details['check_points']}个点的流量变化: {changes}")
        print(f"    堵点背压 ≈ {details['pressure']} Pa")
    elif event == "choke_pressure_ratio_increase":
        print("\n  [堵点] ► 检测到堵点：压比异常递增")
        print(f"    堵点背压 ≈ {details['pressure']} Pa")
    elif event == "choke_efficiency_increase":
        print("\n  [堵点] ► 检测到堵点：效率异常递增")
        print(f"    堵点背压 ≈ {details['pressure']} Pa")
    elif event == "choke_not_reached":
        print("\n[堵点] 未达到堵点（已达到最大迭代次数）")


def _log_windows_initial_field(direction: str, _pressure: int, initial_result: str) -> None:
    print(f"  [{direction}] 使用初场: {os.path.basename(initial_result)}")


def search_stall_point(
    case_id: int,
    initial_pressure: int,
    base_dir: str,
    ccl_template_path: str,
    def_file_path: str,
    solver_exe: str,
    cfx_post_exe: str,
    partition: int,
    pressure_step: int,
    max_iterations: int,
    success_results: Dict[int, str],
    success_results_lock: Any,
    binary_search_tolerance: int,
    max_pressure: int = 100000,
    pr_drop_threshold: float = 0.1,
    angular_velocity: float = None,
    design_angular_velocity: float = 22080.0,
    stop_event: threading.Event = None,
    solve_point=None,
    record_success=None,
    return_outcome: bool = False,
    initial_result: dict[str, Any] | None = None,
) -> List[dict] | SearchOutcome:
    """Search toward stall through the shared deterministic search engine."""

    if solve_point is None or record_success is None:
        callbacks = build_search_callbacks(
            WindowsCFXCharacteristicAdapter(),
            PointSolveTemplate(
                case_id=case_id,
                work_dir=base_dir,
                ccl_template=ccl_template_path,
                definition_file=def_file_path,
                solver_executable=solver_exe,
                post_executable=cfx_post_exe,
                partition=partition,
                angular_velocity=angular_velocity,
                design_angular_velocity=design_angular_velocity,
                stop_event=stop_event,
            ),
            success_results=success_results,
            success_results_lock=success_results_lock,
            select_initial_field=find_nearest_initial_field,
            format_pressure=format_pressure_for_filename,
            initial_field_selected=partial(_log_windows_initial_field, "失速"),
        )
        solve_point = callbacks.solve_point
        record_success = callbacks.record_success

    outcome = search_stall_curve(
        initial_pressure=initial_pressure,
        initial_result=initial_result,
        pressure_step=pressure_step,
        max_iterations=max_iterations,
        binary_search_tolerance=binary_search_tolerance,
        max_pressure=max_pressure,
        pressure_ratio_drop_threshold=pr_drop_threshold,
        solve_point=solve_point,
        record_success=record_success,
        should_stop=lambda: bool(stop_event and stop_event.is_set()),
        report=_log_windows_search_event,
        parse_value=parse_value_to_float,
    )
    return outcome if return_outcome else list(outcome.points)


def search_choke_point(
    case_id: int,
    initial_pressure: int,
    last_success_result: dict,
    base_dir: str,
    ccl_template_path: str,
    def_file_path: str,
    solver_exe: str,
    cfx_post_exe: str,
    partition: int,
    pressure_step: int,
    max_iterations: int,
    flow_threshold: float,
    check_points: int,
    success_results: Dict[int, str],
    success_results_lock: Any,
    min_pressure: int = -100000,
    angular_velocity: float = None,
    design_angular_velocity: float = 22080.0,
    stop_event: threading.Event = None,
    solve_point=None,
    record_success=None,
    return_outcome: bool = False,
) -> List[dict] | SearchOutcome:
    """Search toward choke through the shared deterministic search engine."""

    if solve_point is None or record_success is None:
        callbacks = build_search_callbacks(
            WindowsCFXCharacteristicAdapter(),
            PointSolveTemplate(
                case_id=case_id,
                work_dir=base_dir,
                ccl_template=ccl_template_path,
                definition_file=def_file_path,
                solver_executable=solver_exe,
                post_executable=cfx_post_exe,
                partition=partition,
                angular_velocity=angular_velocity,
                design_angular_velocity=design_angular_velocity,
                stop_event=stop_event,
            ),
            success_results=success_results,
            success_results_lock=success_results_lock,
            select_initial_field=find_nearest_initial_field,
            format_pressure=format_pressure_for_filename,
            initial_field_selected=partial(_log_windows_initial_field, "堵点"),
        )
        solve_point = callbacks.solve_point
        record_success = callbacks.record_success

    outcome = search_choke_curve(
        initial_pressure=initial_pressure,
        initial_result=last_success_result,
        pressure_step=pressure_step,
        max_iterations=max_iterations,
        flow_threshold=flow_threshold,
        check_points=check_points,
        min_pressure=min_pressure,
        solve_point=solve_point,
        record_success=record_success,
        should_stop=lambda: bool(stop_event and stop_event.is_set()),
        report=_log_windows_search_event,
        parse_value=parse_value_to_float,
    )
    return outcome if return_outcome else list(outcome.points)


def _write_json_atomic(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.parent / f".{path.name}.{uuid.uuid4().hex}.tmp"
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        indent=2,
        allow_nan=False,
    )
    try:
        with temporary.open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(encoded)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def _point_paths(work_dir: str, case_id: int, pressure: int) -> tuple[Path, Path, Path]:
    token = format_pressure_for_filename(pressure)
    root = Path(work_dir)
    return (
        root / f"{case_id}_{token}.res",
        root / f"performance_{token}.txt",
        root / f"point_{token}.json",
    )


def _point_cache_descriptor(
    *,
    fingerprint: str,
    speed_fraction: float,
    rpm: float,
    pressure: int,
) -> dict[str, Any]:
    return {
        "schema": "engine-agent-characteristic-point-cache",
        "version": CHARACTERISTIC_CACHE_SCHEMA_VERSION,
        "input_fingerprint": fingerprint,
        "speed_fraction": speed_fraction,
        "rpm": rpm,
        "back_pressure": pressure,
    }


def _copy_cache_file_atomic(source: Path, destination: Path) -> None:
    if source.resolve(strict=False) == destination.resolve(strict=False):
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.parent / f".{destination.name}.{uuid.uuid4().hex}.tmp"
    try:
        with source.open("rb") as input_stream, temporary.open("xb") as output_stream:
            shutil.copyfileobj(input_stream, output_stream, length=1024 * 1024)
            output_stream.flush()
            os.fsync(output_stream.fileno())
        os.replace(temporary, destination)
    finally:
        if temporary.exists():
            temporary.unlink()


def _materialize_cached_point(
    *,
    source_paths: tuple[Path, Path, Path],
    work_dir: str,
    case_id: int,
    pressure: int,
) -> tuple[Path, Path, Path]:
    target_paths = _point_paths(work_dir, case_id, pressure)
    if all(
        source.resolve(strict=False) == target.resolve(strict=False)
        for source, target in zip(source_paths, target_paths, strict=True)
    ):
        return source_paths
    # The descriptor is copied last so a partial materialization is never a cache hit.
    for source, target in zip(source_paths[:2], target_paths[:2], strict=True):
        _copy_cache_file_atomic(source, target)
    _copy_cache_file_atomic(source_paths[2], target_paths[2])
    return target_paths


def _load_cached_point(
    *,
    work_dir: str,
    case_id: int,
    pressure: int,
    fingerprint: str | None,
    speed_fraction: float,
    rpm: float,
    resume_work_dirs: tuple[str, ...] = (),
) -> tuple[dict[str, Any], str] | None:
    if not fingerprint:
        return None
    expected = _point_cache_descriptor(
        fingerprint=fingerprint,
        speed_fraction=speed_fraction,
        rpm=rpm,
        pressure=pressure,
    )
    for directory in (work_dir, *resume_work_dirs):
        result_file, performance_file, metadata_file = _point_paths(
            directory,
            case_id,
            pressure,
        )
        if not all(path.is_file() for path in (result_file, performance_file, metadata_file)):
            continue
        try:
            metadata = json.loads(metadata_file.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            continue
        if metadata != expected:
            continue
        result = read_performance_file(str(performance_file), pressure)
        if "error" in result:
            continue
        try:
            result_file, _performance_file, _metadata_file = _materialize_cached_point(
                source_paths=(result_file, performance_file, metadata_file),
                work_dir=work_dir,
                case_id=case_id,
                pressure=pressure,
            )
        except OSError:
            continue
        return result, str(result_file)
    return None


class _LinePointTracker:
    """Thread-safe point solve/cache accounting shared by both search directions."""

    def __init__(
        self,
        *,
        case_id: int,
        work_dir: str,
        speed_fraction: float,
        rpm: float,
        cache_fingerprint: str | None,
        callbacks,
        success_results,
        success_results_lock,
        resume_work_dirs: tuple[str, ...],
        stop_event,
        progress_callback,
        speed_index: int,
        total_speeds: int,
        max_case_budget: int | None,
        completed_cases_offset: int,
        actual_points_offset: int,
        cache_hits_offset: int,
        point_monitor=None,
    ) -> None:
        self.case_id = case_id
        self.work_dir = work_dir
        self.speed_fraction = speed_fraction
        self.rpm = rpm
        self.cache_fingerprint = cache_fingerprint
        self.callbacks = callbacks
        self.success_results = success_results
        self.success_results_lock = success_results_lock
        self.resume_work_dirs = resume_work_dirs
        self.stop_event = stop_event
        self.progress_callback = progress_callback
        self.speed_index = speed_index
        self.total_speeds = total_speeds
        self.max_case_budget = max_case_budget
        self.completed_cases_offset = completed_cases_offset
        self.actual_points_offset = actual_points_offset
        self.cache_hits_offset = cache_hits_offset
        self.point_monitor = point_monitor
        self._lock = threading.Lock()
        self.point_attempts = 0
        self.actual_points = 0
        self.cache_hits = 0
        self.failed_points: list[dict[str, Any]] = []
        self._result_paths: dict[int, str] = {}

    def _record_result_path(self, pressure: int, result_path: str) -> None:
        with self.success_results_lock:
            self.success_results[pressure] = result_path
        with self._lock:
            self._result_paths[pressure] = result_path

    def _report_point(
        self,
        *,
        pressure: int,
        phase: str,
        success: bool,
        cache_hit: bool,
    ) -> None:
        if self.progress_callback is None:
            return
        with self._lock:
            point_attempts = self.point_attempts
            actual_points = self.actual_points
            cache_hits = self.cache_hits
        self.progress_callback(
            "point_complete",
            {
                "speed_index": self.speed_index,
                "total_speeds": self.total_speeds,
                "speed_fraction": self.speed_fraction,
                "rpm": self.rpm,
                "direction": phase,
                "back_pressure": pressure,
                "pressure": pressure,
                "success": success,
                "cache_hit": cache_hit,
                "point_attempts": point_attempts,
                "completed_cases": self.completed_cases_offset + point_attempts,
                "actual_points": self.actual_points_offset + actual_points,
                "cache_hits": self.cache_hits_offset + cache_hits,
                "max_case_budget": self.max_case_budget,
            },
        )

    def _record_cached_monitor_case(self, pressure: int, phase: str) -> None:
        record_cached = getattr(self.point_monitor, "record_cached", None)
        if not callable(record_cached):
            return
        try:
            record_cached(
                pressure=pressure,
                phase=phase,
                speed_fraction=self.speed_fraction,
                rpm=self.rpm,
            )
        except Exception as exc:
            print(
                "[Characteristic] 缓存工况监控登记失败，不影响计算: "
                f"{type(exc).__name__}"
            )

    def solve(self, pressure: int, *, phase: str) -> dict[str, Any]:
        if self.stop_event is not None and self.stop_event.is_set():
            return {"error": "特性计算已取消", "stopped": True}

        cached = _load_cached_point(
            work_dir=self.work_dir,
            case_id=self.case_id,
            pressure=pressure,
            fingerprint=self.cache_fingerprint,
            speed_fraction=self.speed_fraction,
            rpm=self.rpm,
            resume_work_dirs=self.resume_work_dirs,
        )
        if cached is not None:
            cached_result, cached_result_path = cached
            self._record_cached_monitor_case(pressure, phase)
            self._record_result_path(pressure, cached_result_path)
            with self._lock:
                self.point_attempts += 1
                self.cache_hits += 1
                self.actual_points += 1
            self._report_point(
                pressure=pressure,
                phase=phase,
                success=True,
                cache_hit=True,
            )
            return cached_result

        with self._lock:
            self.point_attempts += 1
        result = self.callbacks.solve_point(pressure, phase)
        if not isinstance(result, dict):
            result = {
                "error": (
                    "性能点数据无效: 求解适配器必须返回字典，" f"实际为 {type(result).__name__}"
                )
            }
        elif "error" not in result:
            try:
                result = validate_performance_point(
                    result,
                    expected_pressure=pressure,
                )
            except ValueError as exc:
                result = {"error": f"性能点数据无效: {exc}"}
        if "error" in result:
            failure = {
                "direction": phase,
                "back_pressure": pressure,
                "error": str(result.get("error") or "unknown solve failure"),
            }
            for key in ("stopped", "stop_mode"):
                if key in result:
                    failure[key] = result[key]
            with self._lock:
                self.failed_points.append(failure)
            self._report_point(
                pressure=pressure,
                phase=phase,
                success=False,
                cache_hit=False,
            )
            return result

        result_file, performance_file, metadata_file = _point_paths(
            self.work_dir,
            self.case_id,
            pressure,
        )
        self._record_result_path(pressure, str(result_file))
        with self._lock:
            self.actual_points += 1
        if self.cache_fingerprint and result_file.is_file() and performance_file.is_file():
            cached_file_result = read_performance_file(str(performance_file), pressure)
            if "error" not in cached_file_result:
                _write_json_atomic(
                    metadata_file,
                    _point_cache_descriptor(
                        fingerprint=self.cache_fingerprint,
                        speed_fraction=self.speed_fraction,
                        rpm=self.rpm,
                        pressure=pressure,
                    ),
                )
        self._report_point(
            pressure=pressure,
            phase=phase,
            success=True,
            cache_hit=False,
        )
        return result

    def reuse_nominal(
        self,
        pressure: int,
        *,
        source_result_file: str,
        post_executable: str,
    ) -> tuple[dict[str, Any], str]:
        """Reuse the published design result before considering a new solve."""

        if self.stop_event is not None and self.stop_event.is_set():
            return {"error": "特性计算已取消", "stopped": True}, source_result_file
        cached = _load_cached_point(
            work_dir=self.work_dir,
            case_id=self.case_id,
            pressure=pressure,
            fingerprint=self.cache_fingerprint,
            speed_fraction=self.speed_fraction,
            rpm=self.rpm,
            resume_work_dirs=self.resume_work_dirs,
        )
        if cached is not None:
            cached_result, cached_result_path = cached
            self._record_cached_monitor_case(pressure, "seed")
            self._record_result_path(pressure, cached_result_path)
            with self._lock:
                self.point_attempts += 1
                self.cache_hits += 1
                self.actual_points += 1
            self._report_point(
                pressure=pressure,
                phase="seed",
                success=True,
                cache_hit=True,
            )
            return cached_result, cached_result_path

        result = run_cfx_post_only(
            source_result_file,
            pressure,
            self.work_dir,
            post_executable,
        )
        if "error" in result:
            with self._lock:
                self.failed_points.append(
                    {
                        "direction": "seed_post",
                        "back_pressure": pressure,
                        "error": str(result.get("error") or "post-process failure"),
                    }
                )
            self._report_point(
                pressure=pressure,
                phase="seed_post",
                success=False,
                cache_hit=False,
            )
            return result, source_result_file
        with self._lock:
            self.point_attempts += 1
            self.actual_points += 1
        self._report_point(
            pressure=pressure,
            phase="seed",
            success=True,
            cache_hit=False,
        )
        return result, source_result_file

    def record_success(self, pressure: int, result: dict[str, Any]) -> None:
        del result
        with self._lock:
            result_path = self._result_paths.get(pressure)
        if result_path is None:
            result_path = str(_point_paths(self.work_dir, self.case_id, pressure)[0])
        self._record_result_path(pressure, result_path)

    def result_path(self, pressure: int) -> str | None:
        with self._lock:
            return self._result_paths.get(pressure)

    def add_exception(self, *, phase: str, error: Exception) -> None:
        with self._lock:
            self.failed_points.append(
                {
                    "direction": phase,
                    "back_pressure": None,
                    "error": str(error),
                }
            )

    def metrics(self) -> tuple[int, int, int, list[dict[str, Any]]]:
        with self._lock:
            return (
                self.point_attempts,
                self.actual_points,
                self.cache_hits,
                list(self.failed_points),
            )


def _coerce_search_outcome(value: Any, *, fallback_reason: str) -> SearchOutcome:
    if isinstance(value, SearchOutcome):
        return value
    if isinstance(value, (list, tuple)):
        return SearchOutcome(tuple(value), fallback_reason)
    raise TypeError(f"unexpected characteristic search result: {type(value).__name__}")


def _stop_mode_from_failures(failures: list[dict[str, Any]]) -> str | None:
    modes = {str(item.get("stop_mode")) for item in failures if item.get("stop_mode")}
    for mode in ("forced", "graceful", "error"):
        if mode in modes:
            return mode
    return None


def _speed_work_dir(base_dir: str, fraction: float) -> str:
    if fraction == 1.0:
        Path(base_dir).mkdir(parents=True, exist_ok=True)
        return base_dir
    directory = Path(base_dir) / _speed_directory_name(fraction)
    directory.mkdir(parents=True, exist_ok=True)
    return str(directory)


def _speed_directory_name(fraction: float) -> str:
    token = format(fraction, ".12g").replace("-", "m").replace(".", "_")
    return f"speed_{token}"


def _source_outlet_pressure_matches(
    source_cfd: dict[str, Any] | None,
    pressure: int,
) -> bool:
    if not source_cfd:
        return False
    value = source_cfd.get("outlet_pressure")
    return (
        isinstance(value, Real)
        and not isinstance(value, bool)
        and math.isfinite(float(value))
        and float(value) == float(pressure)
    )


def _empty_speed_result(
    *,
    fraction: float,
    rpm: float,
    status: str = "failed",
    stop_reasons: dict[str, str] | None = None,
    failed_points: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "success": False,
        "usable": False,
        "status": status,
        "speed_fraction": fraction,
        "rpm": rpm,
        "data": [],
        "num_points": 0,
        "actual_points": 0,
        "point_attempts": 0,
        "completed_cases": 0,
        "cache_hits": 0,
        "failed_points": list(failed_points or []),
        "stop_reasons": dict(stop_reasons or {}),
        "pressure_range": [],
        "txt_file": None,
        "csv_file": None,
        "plot_file": None,
    }


def calculate_full_characteristic_line(
    case_id: int,
    initial_pressure: int,
    base_dir: str,
    ccl_template_path: str,
    def_file_path: str,
    initial_res_path: str,
    solver_exe: str,
    cfx_post_exe: str,
    partition: int = 20,
    pressure_step: int = 1000,
    max_iterations: int = 50,
    choke_flow_threshold: float = 0.02,
    choke_check_points: int = 3,
    binary_search_tolerance: int = 100,
    min_choke_pressure: int = -10000,
    max_stall_pressure: int = 20000,
    stall_pr_drop_threshold: float = 0.02,
    design_angular_velocity: float = 22080.0,
    speed_fractions: List[float] = None,
    generate_plots: bool = True,
    progress_callback=None,
    stop_event: threading.Event = None,
    execution_plan: dict[str, Any] | None = None,
    cache_fingerprint: str | None = None,
    source_cfd: dict[str, Any] | None = None,
    solve_timeout: int | None = 7200,
    post_timeout: int = 600,
    resume_cache_dirs: list[str] | tuple[str, ...] | None = None,
    point_monitor: Any = None,
) -> dict:
    """
    计算完整特性线：从当前工况向失速点和堵点两个方向并行搜索。
    支持单转速和多转速模式，多转速时逐根计算并递推初场。

    Parameters
    ----------
    case_id : int
        案例编号
    initial_pressure : int
        初始背压 / 设计工作点背压 (Pa)，也用于计算稳定裕度中的工作点
    base_dir : str
        工作目录路径
    ccl_template_path : str
        CCL模板文件路径
    def_file_path : str
        DEF文件路径
    initial_res_path : str
        初场文件路径
    solver_exe : str
        CFX求解器路径
    cfx_post_exe : str
        CFX后处理器路径
    partition : int
        并行分区数，默认 20
    pressure_step : int
        背压步长 (Pa)，默认 2000
    max_iterations : int
        每个方向最大搜索次数，默认 50
    choke_flow_threshold : float
        堵塞流量变化阈值 (kg/s)，默认 0.02
    choke_check_points : int
        堵塞判断连续点数，默认 3
    binary_search_tolerance : int
        失速点二分法精度 (Pa)，默认 100
    min_choke_pressure : int
        堵点搜索最低背压限制 (Pa)，默认 -10000
    max_stall_pressure : int
        失速点搜索最高背压限制 (Pa)，默认 20000
    stall_pr_drop_threshold : float
        失速点压比下降阈值，默认 0.02
    design_angular_velocity : float
        CCL模板中的设计转速 (rev/min)，默认 22080
    speed_fractions : list of float, optional
        转速百分比列表，如 [1.0, 0.9, 0.8] 表示 100%/90%/80% 转速。
        默认 None 表示只算设计转速（等价于 [1.0]）。
        多根线时按列表顺序逐根计算，初场递推（上一根设计点 .res → 下一根初场）。
    generate_plots : bool
        是否生成逐转速和多转速合并 PNG，默认 True。
    progress_callback : callable, optional
        进度回调函数，签名: callback(event_type: str, data: dict)
        event_type: "speed_start", "point_complete", "speed_complete", "stopped"
        data: 包含当前转速、进度百分比等信息
    stop_event : threading.Event, optional
        停止事件，set() 后将尽快中止计算并返回已有结果

    Returns
    -------
    dict
        {
            "success": bool,                    # 是否有至少一条转速线计算成功
            "speed_results": {
                1.0: {                           # 转速百分比作为 key
                    "success": bool,
                    "data": [                    # 按背压从小到大排序
                        {"BackPressure": int, "MassFlow": str/float,
                         "PressureRatio": str/float, "Efficiency": str/float},
                        ...
                    ],
                    "num_points": int,
                    "pressure_range": [min_Pa, max_Pa],
                    "txt_file": str,             # TXT 汇总文件路径
                    "csv_file": str,             # CSV 数据文件路径
                    "plot_file": str or None,    # 单根特性线 PNG；禁用或失败时为 None
                },
                0.9: {...},
                ...
            },
            "surge_margin": float or None,       # 100%转速的稳定裕度 (%)
                                                 # SM = ((PR_stall/m_stall)/(PR_work/m_work) - 1) * 100
                                                 # 工作点 = initial_pressure 对应的点
                                                 # 失速点 = 特性线最高背压点
            "multi_speed_plot": str or None,      # 多转速合并 PNG
            "multi_speed_csv": str or None,       # 多转速合并 CSV
            "plot_warnings": list[str],            # 绘图软失败，不影响计算成功
        }
    """

    if speed_fractions is None:
        speed_fractions = [1.0]

    all_speed_data: dict[float, dict[str, Any]] = {}
    plot_warnings: list[str] = []
    output_warnings: list[str] = []
    current_init_res = initial_res_path
    interrupted = False
    total_speeds = len(speed_fractions)
    completed_cases_total = 0
    tracked_actual_total = 0
    cache_hits_total = 0
    global_case_budget = (
        execution_plan.get("max_case_budget") or execution_plan.get("max_point_budget")
        if isinstance(execution_plan, dict)
        else None
    )
    planned_lines = execution_plan.get("lines", []) if isinstance(execution_plan, dict) else []
    cancelled_from_index: int | None = None

    for speed_idx, frac in enumerate(speed_fractions):
        if stop_event and stop_event.is_set():
            interrupted = True
            cancelled_from_index = speed_idx
            print("\n⚠ 收到停止信号，中止特性线计算")
            if progress_callback:
                progress_callback(
                    "stopped",
                    {
                        "completed_speeds": speed_idx,
                        "total_speeds": total_speeds,
                        "completed_cases": completed_cases_total,
                        "actual_points": tracked_actual_total,
                        "cache_hits": cache_hits_total,
                        "max_case_budget": global_case_budget,
                    },
                )
            break

        rpm = design_angular_velocity * frac
        angular_velocity = rpm
        work_dir = _speed_work_dir(base_dir, frac)
        resume_work_dirs = tuple(
            str(Path(root) if frac == 1.0 else Path(root) / _speed_directory_name(frac))
            for root in (resume_cache_dirs or ())
        )
        line_plan = (
            planned_lines[speed_idx]
            if speed_idx < len(planned_lines) and isinstance(planned_lines[speed_idx], dict)
            else {}
        )
        line_case_budget = line_plan.get(
            "max_case_budget",
            line_plan.get("max_point_budget"),
        )

        print("\n" + "=" * 60)
        print(f"开始计算特性线 — {frac*100:.2f}% 转速 ({rpm:.2f} rev/min)")
        print(f"  初场: {os.path.basename(current_init_res)}")
        print("=" * 60)
        if progress_callback:
            progress_callback(
                "speed_start",
                {
                    "speed_index": speed_idx + 1,
                    "total_speeds": total_speeds,
                    "speed_fraction": frac,
                    "rpm": rpm,
                    "max_case_budget": line_case_budget,
                },
            )

        success_results = {initial_pressure: current_init_res}
        success_results_lock = threading.Lock()
        callbacks = build_search_callbacks(
            WindowsCFXCharacteristicAdapter(),
            PointSolveTemplate(
                case_id=case_id,
                work_dir=work_dir,
                ccl_template=ccl_template_path,
                definition_file=def_file_path,
                solver_executable=solver_exe,
                post_executable=cfx_post_exe,
                partition=partition,
                angular_velocity=angular_velocity,
                design_angular_velocity=design_angular_velocity,
                solve_timeout=solve_timeout,
                post_timeout=post_timeout,
                stop_event=stop_event,
                point_monitor=point_monitor,
            ),
            success_results=success_results,
            success_results_lock=success_results_lock,
            select_initial_field=find_nearest_initial_field,
            format_pressure=format_pressure_for_filename,
        )
        tracker = _LinePointTracker(
            case_id=case_id,
            work_dir=work_dir,
            speed_fraction=frac,
            rpm=rpm,
            cache_fingerprint=cache_fingerprint,
            callbacks=callbacks,
            success_results=success_results,
            success_results_lock=success_results_lock,
            resume_work_dirs=resume_work_dirs,
            stop_event=stop_event,
            progress_callback=progress_callback,
            speed_index=speed_idx + 1,
            total_speeds=total_speeds,
            max_case_budget=global_case_budget,
            completed_cases_offset=completed_cases_total,
            actual_points_offset=tracked_actual_total,
            cache_hits_offset=cache_hits_total,
            point_monitor=point_monitor,
        )

        print(f"\n[初始工况] 背压 = {initial_pressure} Pa")
        seed_result_path: str | None = None
        seed: SeedOutcome
        if (
            speed_idx == 0
            and frac == 1.0
            and Path(current_init_res).is_file()
            and _source_outlet_pressure_matches(source_cfd, initial_pressure)
        ):
            reused_result, seed_result_path = tracker.reuse_nominal(
                initial_pressure,
                source_result_file=current_init_res,
                post_executable=cfx_post_exe,
            )
            if "error" not in reused_result:
                seed = SeedOutcome(
                    result=reused_result,
                    pressure=initial_pressure,
                    attempted_pressures=(initial_pressure,),
                    failed_points=(),
                    reason="published_design_point",
                )
            else:
                seed = find_converged_seed(
                    initial_pressure=initial_pressure,
                    pressure_step=pressure_step,
                    max_iterations=max_iterations,
                    min_pressure=min_choke_pressure,
                    solve_point=lambda pressure: tracker.solve(pressure, phase="seed"),
                    record_success=tracker.record_success,
                    should_stop=lambda: bool(stop_event and stop_event.is_set()),
                    report=_log_windows_search_event,
                )
                if seed.pressure is not None:
                    seed_result_path = tracker.result_path(seed.pressure)
        else:
            seed = find_converged_seed(
                initial_pressure=initial_pressure,
                pressure_step=pressure_step,
                max_iterations=max_iterations,
                min_pressure=min_choke_pressure,
                solve_point=lambda pressure: tracker.solve(pressure, phase="seed"),
                record_success=tracker.record_success,
                should_stop=lambda: bool(stop_event and stop_event.is_set()),
                report=_log_windows_search_event,
            )
            if seed.pressure is not None:
                seed_result_path = tracker.result_path(seed.pressure)
        if seed.result is None or seed.pressure is None:
            point_attempts, tracked_actual, cache_hits, failed_points = tracker.metrics()
            completed_cases_total += point_attempts
            tracked_actual_total += tracked_actual
            cache_hits_total += cache_hits
            line_status = "cancelled" if seed.reason == "stopped" else "failed"
            seed_stop_mode = _stop_mode_from_failures(failed_points)
            seed_stop_reasons = {"seed": seed.reason}
            if seed_stop_mode is not None:
                seed_stop_reasons["stop_mode"] = seed_stop_mode
            speed_result = _empty_speed_result(
                fraction=frac,
                rpm=rpm,
                status=line_status,
                stop_reasons=seed_stop_reasons,
                failed_points=failed_points,
            )
            speed_result["stop_mode"] = seed_stop_mode
            speed_result["point_attempts"] = point_attempts
            speed_result["actual_points"] = tracked_actual
            speed_result["cache_hits"] = cache_hits
            speed_result["max_case_budget"] = line_case_budget
            speed_result["max_point_budget"] = line_case_budget
            all_speed_data[frac] = speed_result
            if progress_callback:
                progress_callback(
                    "speed_failed",
                    {
                        "speed_index": speed_idx + 1,
                        "total_speeds": total_speeds,
                        "speed_fraction": frac,
                        "rpm": rpm,
                        "reason": seed.reason,
                        "stop_reason": seed.reason,
                        "point_attempts": point_attempts,
                        "completed_cases": completed_cases_total,
                        "actual_points": tracked_actual_total,
                        "cache_hits": cache_hits_total,
                        "max_case_budget": global_case_budget,
                    },
                )
            if seed.reason == "stopped":
                interrupted = True
                cancelled_from_index = speed_idx + 1
                break
            continue

        seed_pressure = seed.pressure
        initial_result = seed.result
        with success_results_lock:
            success_results.clear()
            if seed_result_path is not None:
                success_results[seed_pressure] = seed_result_path
        print(
            f"  ✓ 收敛种子: 背压={seed_pressure} Pa, "
            f"流量={initial_result.get('MassFlow', 'N/A')}, "
            f"压比={initial_result.get('PressureRatio', 'N/A')}, "
            f"效率={initial_result.get('Efficiency', 'N/A')}"
        )
        print("\n并行搜索失速点和堵点")

        stall_outcome = SearchOutcome((), "not_started")
        choke_outcome = SearchOutcome((), "not_started")

        def search_stall_thread() -> None:
            nonlocal stall_outcome
            try:
                value = search_stall_point(
                    case_id,
                    seed_pressure,
                    work_dir,
                    ccl_template_path,
                    def_file_path,
                    solver_exe,
                    cfx_post_exe,
                    partition,
                    pressure_step,
                    max_iterations,
                    success_results,
                    success_results_lock,
                    binary_search_tolerance,
                    max_stall_pressure,
                    stall_pr_drop_threshold,
                    angular_velocity=angular_velocity,
                    design_angular_velocity=design_angular_velocity,
                    stop_event=stop_event,
                    solve_point=lambda pressure: tracker.solve(pressure, phase="stall"),
                    record_success=tracker.record_success,
                    return_outcome=True,
                    initial_result=initial_result,
                )
                stall_outcome = _coerce_search_outcome(
                    value,
                    fallback_reason="completed",
                )
            except Exception as exc:
                print(f"\n[失速搜索] ✗ 异常: {exc}")
                tracker.add_exception(phase="stall", error=exc)
                stall_outcome = SearchOutcome((), "exception")

        def search_choke_thread() -> None:
            nonlocal choke_outcome
            try:
                value = search_choke_point(
                    case_id,
                    seed_pressure,
                    initial_result,
                    work_dir,
                    ccl_template_path,
                    def_file_path,
                    solver_exe,
                    cfx_post_exe,
                    partition,
                    pressure_step,
                    max_iterations,
                    choke_flow_threshold,
                    choke_check_points,
                    success_results,
                    success_results_lock,
                    min_choke_pressure,
                    angular_velocity=angular_velocity,
                    design_angular_velocity=design_angular_velocity,
                    stop_event=stop_event,
                    solve_point=lambda pressure: tracker.solve(pressure, phase="choke"),
                    record_success=tracker.record_success,
                    return_outcome=True,
                )
                choke_outcome = _coerce_search_outcome(
                    value,
                    fallback_reason="completed",
                )
            except Exception as exc:
                print(f"\n[堵点搜索] ✗ 异常: {exc}")
                tracker.add_exception(phase="choke", error=exc)
                choke_outcome = SearchOutcome((), "exception")

        stall_context = copy_context()
        choke_context = copy_context()
        thread_stall = threading.Thread(
            target=stall_context.run,
            args=(search_stall_thread,),
            name="StallSearch",
            daemon=False,
        )
        thread_choke = threading.Thread(
            target=choke_context.run,
            args=(search_choke_thread,),
            name="ChokeSearch",
            daemon=False,
        )
        thread_stall.start()
        thread_choke.start()
        try:
            while thread_stall.is_alive() or thread_choke.is_alive():
                if thread_stall.is_alive():
                    thread_stall.join(timeout=1)
                if thread_choke.is_alive():
                    thread_choke.join(timeout=1)
        except KeyboardInterrupt:
            if stop_event:
                stop_event.set()
            thread_stall.join()
            thread_choke.join()
            interrupted = True

        if stop_event and stop_event.is_set():
            interrupted = True

        unique_points: dict[int, dict[str, Any]] = {}
        for point in (
            initial_result,
            *stall_outcome.points,
            *choke_outcome.points,
        ):
            pressure = int(point.get("BackPressure", seed_pressure))
            unique_points[pressure] = point
        characteristic_data = [unique_points[key] for key in sorted(unique_points)]
        point_attempts, tracked_actual, cache_hits, failed_points = tracker.metrics()
        completed_cases_total += point_attempts
        tracked_actual_total += tracked_actual
        cache_hits_total += cache_hits
        stop_reasons = {
            "seed": seed.reason,
            "stall": stall_outcome.reason,
            "choke": choke_outcome.reason,
        }
        line_stop_mode = _stop_mode_from_failures(failed_points)
        if line_stop_mode is not None:
            stop_reasons["stop_mode"] = line_stop_mode
        degraded_reasons = {"solve_failure", "exception", "stopped", "max_iterations"}
        line_status = (
            "partial"
            if interrupted
            or stall_outcome.reason in degraded_reasons
            or choke_outcome.reason in degraded_reasons
            else "success"
        )

        line_output_warnings: list[str] = []
        try:
            txt_file = save_txt_summary(characteristic_data, case_id, work_dir)
        except Exception as exc:
            txt_file = None
            line_output_warnings.append(f"{frac*100:.2f}% 转速 TXT 输出失败: {exc}")
        try:
            csv_file = save_csv(
                characteristic_data,
                case_id,
                work_dir,
                speed_frac=frac,
            )
        except Exception as exc:
            csv_file = None
            line_output_warnings.append(f"{frac*100:.2f}% 转速 CSV 输出失败: {exc}")
        if line_output_warnings:
            line_status = "partial"
            stop_reasons["output"] = "artifact_write_failed"
            output_warnings.extend(line_output_warnings)
            for warning in line_output_warnings:
                print(f"\n⚠ {warning}")
        plot_file = None
        if generate_plots:
            try:
                plot_file = plot_characteristics(characteristic_data, case_id, work_dir)
            except Exception as exc:
                warning = f"{frac*100:.2f}% 转速特性图绘制失败: {exc}"
                plot_warnings.append(warning)
                print(f"\n⚠ {warning}")

        speed_result = {
            "success": line_status == "success",
            "usable": True,
            "status": line_status,
            "speed_fraction": frac,
            "rpm": rpm,
            "initial_seed_pressure": seed_pressure,
            "data": characteristic_data,
            "num_points": len(characteristic_data),
            "actual_points": len(characteristic_data),
            "completed_cases": point_attempts,
            "tracked_actual_points": tracked_actual,
            "point_attempts": point_attempts,
            "cache_hits": cache_hits,
            "failed_points": failed_points,
            "stop_reasons": stop_reasons,
            "stop_mode": line_stop_mode,
            "max_case_budget": line_case_budget,
            "max_point_budget": line_case_budget,
            "pressure_range": [
                characteristic_data[0]["BackPressure"],
                characteristic_data[-1]["BackPressure"],
            ],
            "txt_file": txt_file,
            "csv_file": csv_file,
            "plot_file": plot_file,
            "output_warnings": line_output_warnings,
        }
        all_speed_data[frac] = speed_result
        if progress_callback:
            progress_callback(
                "speed_complete",
                {
                    "speed_index": speed_idx + 1,
                    "total_speeds": total_speeds,
                    "speed_fraction": frac,
                    "rpm": rpm,
                    "status": line_status,
                    "num_points": len(characteristic_data),
                    "point_attempts": point_attempts,
                    "completed_cases": completed_cases_total,
                    "actual_points": tracked_actual_total,
                    "cache_hits": cache_hits_total,
                    "max_case_budget": global_case_budget,
                    "failed_points": len(failed_points),
                    "csv_file": csv_file,
                    "stop_reason": (
                        "partial"
                        if line_status == "partial"
                        else f"stall={stall_outcome.reason};choke={choke_outcome.reason}"
                    ),
                },
            )

        with success_results_lock:
            candidates = [
                (abs(pressure - initial_pressure), pressure, result_path)
                for pressure, result_path in success_results.items()
                if Path(result_path).is_file()
            ]
        if candidates:
            current_init_res = min(candidates)[2]
        if interrupted:
            cancelled_from_index = speed_idx + 1
            if progress_callback:
                progress_callback(
                    "stopped",
                    {
                        "completed_speeds": speed_idx + 1,
                        "total_speeds": total_speeds,
                        "completed_cases": completed_cases_total,
                        "actual_points": tracked_actual_total,
                        "cache_hits": cache_hits_total,
                        "max_case_budget": global_case_budget,
                    },
                )
            break

    if interrupted and cancelled_from_index is not None:
        for remaining_index in range(cancelled_from_index, total_speeds):
            remaining_fraction = speed_fractions[remaining_index]
            if remaining_fraction in all_speed_data:
                continue
            remaining_plan = (
                planned_lines[remaining_index]
                if remaining_index < len(planned_lines)
                and isinstance(planned_lines[remaining_index], dict)
                else {}
            )
            remaining_budget = remaining_plan.get(
                "max_case_budget",
                remaining_plan.get("max_point_budget"),
            )
            cancelled_result = _empty_speed_result(
                fraction=remaining_fraction,
                rpm=design_angular_velocity * remaining_fraction,
                status="cancelled",
                stop_reasons={"execution": "stopped_before_start"},
            )
            cancelled_result["max_case_budget"] = remaining_budget
            cancelled_result["max_point_budget"] = remaining_budget
            all_speed_data[remaining_fraction] = cancelled_result

    surge_margin = None
    if 1.0 in all_speed_data and all_speed_data[1.0]["success"]:
        design_data = all_speed_data[1.0]["data"]
        work_point = next(
            (point for point in design_data if point.get("BackPressure") == initial_pressure),
            None,
        )
        stall_point = design_data[-1] if design_data else None
        if work_point is not None and stall_point is not None:
            pr_work = parse_value_to_float(work_point.get("PressureRatio", 0))
            m_work = parse_value_to_float(work_point.get("MassFlow", 0))
            pr_stall = parse_value_to_float(stall_point.get("PressureRatio", 0))
            m_stall = parse_value_to_float(stall_point.get("MassFlow", 0))
            if m_stall > 0 and m_work > 0 and pr_work > 0:
                surge_margin = ((pr_stall / m_stall) / (pr_work / m_work) - 1.0) * 100.0

    multi_speed_plot = None
    multi_speed_csv = None
    plot_data = {
        frac: result["data"] for frac, result in all_speed_data.items() if result["success"]
    }
    if total_speeds > 1 and len(plot_data) >= 2:
        try:
            multi_speed_csv = save_multi_speed_csv(
                plot_data,
                case_id,
                base_dir,
                design_angular_velocity,
            )
        except Exception as exc:
            warning = f"多转速合并CSV保存失败: {exc}"
            plot_warnings.append(warning)
        if generate_plots:
            try:
                multi_speed_plot = plot_multi_speed_characteristics(
                    plot_data,
                    case_id,
                    base_dir,
                    design_angular_velocity,
                )
            except Exception as exc:
                warning = f"多转速特性图绘制失败: {exc}"
                plot_warnings.append(warning)

    usable_results = [result for result in all_speed_data.values() if result.get("usable")]
    successful_results = [result for result in all_speed_data.values() if result["success"]]
    partial_results = [
        result for result in all_speed_data.values() if result.get("status") == "partial"
    ]
    cancelled_results = [
        result
        for result in all_speed_data.values()
        if result.get("status") in {"cancelled", "canceled", "stopped"}
    ]
    partial_lines = len(partial_results)
    cancelled_lines = len(cancelled_results)
    failed_lines = total_speeds - len(successful_results) - partial_lines - cancelled_lines
    if interrupted and not usable_results:
        overall_status = "cancelled"
    elif interrupted or failed_lines or partial_lines:
        overall_status = "partial" if usable_results else "failed"
    else:
        overall_status = "success" if usable_results else "failed"
    actual_points = sum(result["actual_points"] for result in usable_results)
    point_attempts = sum(result["point_attempts"] for result in all_speed_data.values())
    cache_hits = sum(result["cache_hits"] for result in all_speed_data.values())
    failed_points = [
        {"speed_fraction": fraction, **failure}
        for fraction, result in all_speed_data.items()
        for failure in result["failed_points"]
    ]
    stop_reasons = {
        str(fraction): result["stop_reasons"] for fraction, result in all_speed_data.items()
    }
    stop_modes = {
        str(result.get("stop_mode"))
        for result in all_speed_data.values()
        if result.get("stop_mode")
    }
    stop_mode = next(
        (candidate for candidate in ("forced", "graceful", "error") if candidate in stop_modes),
        None,
    )

    manifest_file = None
    manifest_payload = {
        "schema": "engine-agent-characteristic-result",
        "version": 1,
        "algorithm_version": CHARACTERISTIC_ALGORITHM_VERSION,
        "status": overall_status,
        "input_fingerprint": cache_fingerprint,
        "source_cfd": dict(source_cfd or {}),
        "execution_plan": dict(execution_plan or {}),
        "summary": {
            "requested_speeds": total_speeds,
            "successful_speeds": len(successful_results),
            "failed_speeds": failed_lines,
            "partial_speeds": partial_lines,
            "cancelled_speeds": cancelled_lines,
            "actual_points": actual_points,
            "point_attempts": point_attempts,
            "cache_hits": cache_hits,
            "failed_points": failed_points,
            "stop_reasons": stop_reasons,
            "stop_mode": stop_mode,
            "interrupted": interrupted,
            "output_warnings": output_warnings,
        },
        "lines": [
            {
                key: result.get(key)
                for key in (
                    "speed_fraction",
                    "rpm",
                    "status",
                    "initial_seed_pressure",
                    "actual_points",
                    "point_attempts",
                    "cache_hits",
                    "failed_points",
                    "stop_reasons",
                    "output_warnings",
                    "max_case_budget",
                    "max_point_budget",
                )
            }
            for result in all_speed_data.values()
        ],
    }
    try:
        manifest_path = Path(base_dir) / "characteristic_manifest.json"
        _write_json_atomic(manifest_path, manifest_payload)
        manifest_file = str(manifest_path)
    except Exception as exc:
        plot_warnings.append(f"特性结果清单写入失败: {exc}")

    return {
        "success": bool(usable_results),
        "status": overall_status,
        "partial": overall_status == "partial",
        "interrupted": interrupted,
        "resume_available": bool(actual_points or cache_hits),
        "speed_results": all_speed_data,
        "successful_speeds": len(successful_results),
        "failed_speeds": failed_lines,
        "partial_speeds": partial_lines,
        "cancelled_speeds": cancelled_lines,
        "successful_lines": len(successful_results),
        "failed_lines": failed_lines,
        "partial_lines": partial_lines,
        "cancelled_lines": cancelled_lines,
        "actual_points": actual_points,
        "point_attempts": point_attempts,
        "cache_hits": cache_hits,
        "failed_points": failed_points,
        "stop_reasons": stop_reasons,
        "stop_mode": stop_mode,
        "execution_plan": dict(execution_plan or {}),
        "source_cfd": dict(source_cfd or {}),
        "surge_margin": surge_margin,
        "multi_speed_plot": multi_speed_plot,
        "multi_speed_csv": multi_speed_csv,
        "manifest_file": manifest_file,
        "plot_warnings": plot_warnings,
        "output_warnings": output_warnings,
        "warnings": output_warnings,
    }


__all__ = [
    "calculate_full_characteristic_line",
    "plot_multi_speed_characteristics",
    "search_choke_point",
    "search_stall_point",
]
