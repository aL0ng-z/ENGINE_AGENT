"""每个压气机运行时独立持有的 CFX 提前结束控制器。"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
import itertools
import threading
import time
from typing import Any, Callable, Iterator, Mapping

_STOP_REQUESTED_AT_ATTRIBUTE = "_engine_agent_stop_requested_at"
_ACTIVE_STATES = frozenset(
    {
        "running",
        "stop_requested",
        "graceful_signal_pending",
        "graceful_stopping",
    }
)
_STOP_EVENTS = frozenset(
    {
        "stop_requested",
        "stop_signal_sent",
        "stop_confirmed",
        "stop_failed",
    }
)


def _validate_scheme_index(scheme_index: int) -> None:
    if (
        isinstance(scheme_index, bool)
        or not isinstance(scheme_index, int)
        or not 1 <= scheme_index <= 9999
    ):
        raise ValueError(f"scheme_index 必须是 1-9999 的整数: {scheme_index!r}")


def _validate_identity(value: str, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} 不能为空")
    return value.strip()


@dataclass(slots=True)
class ActiveSolveHandle:
    """一次可精确寻址的活动 CFX 运行。"""

    session_id: str
    run_id: str
    scheme_index: int
    analysis_type: str
    stop_event: threading.Event = field(default_factory=threading.Event)
    directory: str | None = None
    stop_state: str = "running"
    requested_at: float | None = None
    native_signal_sent: bool = False
    event_sink: Callable[[str, Mapping[str, Any]], None] | None = field(
        default=None,
        repr=False,
    )


@dataclass(frozen=True, slots=True)
class StopRequestSummary:
    """控制器请求的稳定返回值，供工具与 HTTP 投影。"""

    matched_run_ids: tuple[str, ...]
    stop_state: str

    @property
    def matched_count(self) -> int:
        return len(self.matched_run_ids)


@dataclass(slots=True)
class SimulationController:
    """按 ``run_id`` 隔离 CFD 与特性线求解的提前结束状态。"""

    _handles: dict[str, ActiveSolveHandle] = field(default_factory=dict, init=False)
    _legacy_primary: dict[tuple[str, int], str] = field(default_factory=dict, init=False)
    _legacy_counter: Any = field(
        default_factory=lambda: itertools.count(1),
        init=False,
        repr=False,
    )
    _lock: threading.RLock = field(default_factory=threading.RLock, init=False, repr=False)

    def register(
        self,
        *,
        session_id: str,
        run_id: str,
        scheme_index: int,
        analysis_type: str,
        event_sink: Callable[[str, Mapping[str, Any]], None] | None = None,
    ) -> ActiveSolveHandle:
        """登记一次运行；只有这里会初始化全新的停止事件。"""

        safe_session = _validate_identity(session_id, "session_id")
        safe_run = _validate_identity(run_id, "run_id")
        safe_analysis = _validate_identity(analysis_type, "analysis_type")
        _validate_scheme_index(scheme_index)
        handle = ActiveSolveHandle(
            session_id=safe_session,
            run_id=safe_run,
            scheme_index=scheme_index,
            analysis_type=safe_analysis,
            event_sink=event_sink,
        )
        with self._lock:
            if safe_run in self._handles:
                raise ValueError(f"run_id 已存在活动求解: {safe_run}")
            self._handles[safe_run] = handle
        return handle

    @contextmanager
    def run_scope(
        self,
        *,
        session_id: str,
        run_id: str,
        scheme_index: int,
        analysis_type: str,
        event_sink: Callable[[str, Mapping[str, Any]], None] | None = None,
    ) -> Iterator[ActiveSolveHandle]:
        """登记一次独立运行，并在作用域退出时只清理自身。"""

        handle = self.register(
            session_id=session_id,
            run_id=run_id,
            scheme_index=scheme_index,
            analysis_type=analysis_type,
            event_sink=event_sink,
        )
        try:
            yield handle
        finally:
            self.unregister_run(run_id)

    def get(self, run_id: str) -> ActiveSolveHandle | None:
        with self._lock:
            return self._handles.get(run_id)

    def set_directory(self, run_id: str, directory: str) -> None:
        """补充 ``.dir`` 路径，不得清除已经登记的提前结束请求。"""

        safe_run = _validate_identity(run_id, "run_id")
        safe_directory = _validate_identity(directory, "directory")
        with self._lock:
            handle = self._handles.get(safe_run)
            if handle is None:
                raise KeyError(f"活动求解不存在: {safe_run}")
            handle.directory = safe_directory

    def unregister_run(self, run_id: str) -> None:
        with self._lock:
            self._handles.pop(run_id, None)
            for key, legacy_run in tuple(self._legacy_primary.items()):
                if legacy_run == run_id:
                    self._legacy_primary.pop(key, None)

    def _emit(
        self,
        handle: ActiveSolveHandle,
        event_type: str,
        detail: Mapping[str, Any],
    ) -> None:
        if event_type not in _STOP_EVENTS or handle.event_sink is None:
            return
        try:
            handle.event_sink(event_type, detail)
        except Exception as exc:
            # 停止控制不能因为诊断事件持久化失败而失效。
            print(f"[CFX Stop] 持久化 {event_type} 失败: {type(exc).__name__}")

    def transition(
        self,
        run_id: str,
        stop_state: str,
        *,
        event_type: str | None = None,
        **detail: Any,
    ) -> bool:
        """更新一个活动句柄，并在锁外发送可持久化事件。"""

        with self._lock:
            handle = self._handles.get(run_id)
            if handle is None:
                return False
            handle.stop_state = stop_state
            if event_type == "stop_signal_sent":
                handle.native_signal_sent = True
            payload = {
                "run_id": handle.run_id,
                "scheme_index": handle.scheme_index,
                "analysis_type": handle.analysis_type,
                "stop_state": stop_state,
                **detail,
            }
        if event_type is not None:
            self._emit(handle, event_type, payload)
        return True

    def request_stop_details(
        self,
        *,
        session_id: str | None = None,
        scheme_index: int | None = None,
        run_id: str | None = None,
    ) -> StopRequestSummary:
        """登记幂等的提前结束请求，优先按精确 ``run_id`` 选择。"""

        if scheme_index is not None:
            _validate_scheme_index(scheme_index)
        if session_id is not None:
            session_id = _validate_identity(session_id, "session_id")
        if run_id is not None:
            run_id = _validate_identity(run_id, "run_id")

        emitted: list[tuple[ActiveSolveHandle, dict[str, Any]]] = []
        with self._lock:
            candidates = [
                handle
                for handle in self._handles.values()
                if (run_id is None or handle.run_id == run_id)
                and (session_id is None or handle.session_id == session_id)
                and (scheme_index is None or handle.scheme_index == scheme_index)
            ]
            selected = [
                handle for handle in candidates if handle.stop_state in _ACTIVE_STATES
            ]
            requested_at = time.monotonic()
            for handle in selected:
                first_request = handle.requested_at is None
                if first_request:
                    handle.requested_at = requested_at
                    setattr(
                        handle.stop_event,
                        _STOP_REQUESTED_AT_ATTRIBUTE,
                        requested_at,
                    )
                handle.stop_event.set()
                if handle.stop_state == "running":
                    handle.stop_state = "stop_requested"
                if first_request:
                    emitted.append(
                        (
                            handle,
                            {
                                "run_id": handle.run_id,
                                "scheme_index": handle.scheme_index,
                                "analysis_type": handle.analysis_type,
                                "stop_state": handle.stop_state,
                            },
                        )
                    )

            # Persist the initial request before a solver thread can acquire
            # the controller lock and publish a later stop transition.
            for handle, payload in emitted:
                self._emit(handle, "stop_requested", payload)

            matched_ids = tuple(handle.run_id for handle in selected)
            if len(selected) == 1:
                state = selected[0].stop_state
            elif selected:
                states = {handle.stop_state for handle in selected}
                state = states.pop() if len(states) == 1 else "mixed"
            elif len(candidates) == 1:
                state = candidates[0].stop_state
            else:
                state = "idle"

        return StopRequestSummary(matched_ids, state)

    def request_stop(
        self,
        session_id: str | None = None,
        scheme_index: int | None = None,
        *,
        run_id: str | None = None,
    ) -> int:
        """兼容旧调用方，仅返回实际命中的活动句柄数。"""

        return self.request_stop_details(
            session_id=session_id,
            scheme_index=scheme_index,
            run_id=run_id,
        ).matched_count

    # 以下接口只为旧低层调用/测试保留；生产求解应使用 run_scope。
    def _legacy_run_id(self, session_id: str, scheme_index: int, kind: str) -> str:
        return f"legacy_{kind}_{next(self._legacy_counter)}_{session_id}_{scheme_index}"

    def event(self, session_id: str, scheme_index: int) -> threading.Event:
        _validate_scheme_index(scheme_index)
        safe_session = _validate_identity(session_id, "session_id")
        key = (safe_session, scheme_index)
        with self._lock:
            run_id = self._legacy_primary.get(key)
            handle = self._handles.get(run_id) if run_id is not None else None
            if handle is None:
                run_id = self._legacy_run_id(safe_session, scheme_index, "primary")
                handle = ActiveSolveHandle(
                    session_id=safe_session,
                    run_id=run_id,
                    scheme_index=scheme_index,
                    analysis_type="legacy",
                )
                self._handles[run_id] = handle
                self._legacy_primary[key] = run_id
            return handle.stop_event

    @contextmanager
    def event_scope(
        self,
        session_id: str,
        scheme_index: int,
    ) -> Iterator[threading.Event]:
        safe_session = _validate_identity(session_id, "session_id")
        run_id = self._legacy_run_id(safe_session, scheme_index, "scope")
        with self.run_scope(
            session_id=safe_session,
            run_id=run_id,
            scheme_index=scheme_index,
            analysis_type="legacy",
        ) as handle:
            yield handle.stop_event

    def register_directory(self, session_id: str, scheme_index: int, directory: str) -> None:
        event = self.event(session_id, scheme_index)
        with self._lock:
            for handle in self._handles.values():
                if handle.stop_event is event:
                    handle.directory = _validate_identity(directory, "directory")
                    return

    def unregister(self, session_id: str, scheme_index: int) -> None:
        key = (session_id, scheme_index)
        with self._lock:
            run_id = self._legacy_primary.pop(key, None)
            if run_id is not None:
                self._handles.pop(run_id, None)

    def directory(
        self,
        session_id: str | None = None,
        scheme_index: int | None = None,
        *,
        run_id: str | None = None,
    ) -> str | None:
        with self._lock:
            if run_id is not None:
                handle = self._handles.get(run_id)
                return handle.directory if handle is not None else None
            if session_id is None or scheme_index is None:
                return None
            legacy_run = self._legacy_primary.get((session_id, scheme_index))
            handle = self._handles.get(legacy_run) if legacy_run is not None else None
            return handle.directory if handle is not None else None


def stop_request_started_at(event: threading.Event | ActiveSolveHandle) -> float | None:
    """返回控制器在首次提前结束请求时记录的 monotonic 时间。"""

    if isinstance(event, ActiveSolveHandle):
        value = event.requested_at
    else:
        value = getattr(event, _STOP_REQUESTED_AT_ATTRIBUTE, None)
        if value is None:
            controller_event = getattr(event, "_controller_event", None)
            value = getattr(controller_event, _STOP_REQUESTED_AT_ATTRIBUTE, None)
    return float(value) if isinstance(value, (int, float)) else None


__all__ = [
    "ActiveSolveHandle",
    "SimulationController",
    "StopRequestSummary",
    "stop_request_started_at",
]
