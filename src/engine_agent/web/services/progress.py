"""Injectable, bounded SSE broadcasting for the Web application."""

from __future__ import annotations

import json
import queue
import threading
import uuid
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from engine_agent.platform.public_payload import sanitize_public_payload


@dataclass(frozen=True, slots=True)
class ProgressBrokerSink:
    """ExecutionContext adapter for one Web session's progress stream."""

    broker: "ProgressBroker"
    session_id: str
    turn_id: str | None = None

    def emit(self, event: Mapping[str, Any]) -> None:
        self.broker.forward_engineering_event(
            self.session_id,
            dict(event),
            turn_id=self.turn_id,
        )


class ProgressBroker:
    """Own per-session/per-turn subscribers and replayable bounded backlogs."""

    def __init__(
        self,
        *,
        max_events: int = 1000,
        max_subscribers: int = 8,
        validate_session: Callable[[str], str] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_events = max(1, int(max_events))
        self.max_subscribers = max(1, int(max_subscribers))
        self.validate_session = validate_session or (lambda value: value)
        # Legacy callers continue to use the plain session id as their key. New
        # browser turns use ``(session_id, turn_id)`` so a terminal event from a
        # previous chat turn can never close the next turn's EventSource.
        self.queues: dict[str | tuple[str, str], dict[str, queue.Queue[str]]] = {}
        self.backlogs: dict[str | tuple[str, str], list[str]] = {}
        self._lock = threading.Lock()
        self._sequences: dict[str | tuple[str, str], int] = {}
        self._terminals: dict[str | tuple[str, str], str] = {}
        self._terminal_times: dict[str | tuple[str, str], float] = {}
        self._clock = clock

    def _prune_locked(self) -> None:
        for key, finished_at in list(self._terminal_times.items()):
            if not self.queues.get(key) and self._clock() - finished_at >= 300:
                self._drop_locked(key)

    def _drop_locked(self, key) -> None:
        self.backlogs.pop(key, None)
        self.queues.pop(key, None)
        self._sequences.pop(key, None)
        self._terminals.pop(key, None)
        self._terminal_times.pop(key, None)

    @staticmethod
    def _resync(sequence: int) -> str:
        return json.dumps(
            {"type": "resync_required", "stage": "resync_required", "sequence": sequence}
        )

    def latest_event(
        self, session_id: str, turn_id: str, *, stage: str | None = None
    ) -> dict[str, Any]:
        """后台任务卡片读取最近一次进度，不影响任何 SSE 订阅。"""
        key = self._channel_key(session_id, turn_id)
        with self._lock:
            for serialized in reversed(self.backlogs.get(key, ())):
                event = json.loads(serialized)
                if stage is None or event.get("stage") == stage:
                    return event
            return {}

    def snapshot(self, session_id: str, turn_id: str | None = None) -> dict[str, Any]:
        key = self._channel_key(session_id, turn_id)
        with self._lock:
            terminal = self._terminals.get(key)
            return {
                "cursor": self._sequences.get(key, 0),
                "terminal_event": json.loads(terminal) if terminal else None,
            }

    def _channel_key(
        self,
        session_id: str,
        turn_id: str | None = None,
    ) -> str | tuple[str, str]:
        session_id = self.validate_session(session_id)
        if turn_id is None:
            return session_id
        return session_id, self.validate_session(turn_id)

    @staticmethod
    def _belongs_to_session(key: str | tuple[str, str], session_id: str) -> bool:
        return key == session_id or (isinstance(key, tuple) and key[0] == session_id)

    def subscribe(
        self,
        session_id: str,
        turn_id: str | None = None,
        *,
        after: int | None = None,
    ) -> queue.Queue[str]:
        channel_key = self._channel_key(session_id, turn_id)
        subscriber_id = uuid.uuid4().hex
        subscriber_queue: queue.Queue[str] = queue.Queue(maxsize=self.max_events)
        with self._lock:
            self._prune_locked()
            session_subscriber_count = sum(
                len(channel_subscribers)
                for key, channel_subscribers in self.queues.items()
                if self._belongs_to_session(
                    key, channel_key[0] if isinstance(channel_key, tuple) else channel_key
                )
            )
            if session_subscriber_count >= self.max_subscribers:
                raise RuntimeError("该会话的 SSE 订阅数已达到上限")
            subscribers = self.queues.setdefault(channel_key, {})
            subscribers[subscriber_id] = subscriber_queue
            backlog = self.backlogs.get(channel_key, [])
            latest = self._sequences.get(channel_key, 0)
            earliest = json.loads(backlog[0])["sequence"] if backlog else latest + 1
            if after is not None and (
                after < earliest - 1
                or after > latest
                or (after == latest and channel_key in self._terminals)
            ):
                subscriber_queue.put_nowait(self._resync(latest))
                return subscriber_queue
            for event in backlog:
                if after is not None and json.loads(event)["sequence"] <= after:
                    continue
                try:
                    subscriber_queue.put_nowait(event)
                except queue.Full:
                    break
        return subscriber_queue

    @staticmethod
    def _put(target: queue.Queue[str], serialized: str, *, resync: str | None = None) -> None:
        try:
            target.put_nowait(serialized)
        except queue.Full:
            while True:
                try:
                    target.get_nowait()
                except queue.Empty:
                    break
            target.put_nowait(resync or serialized)

    def publish(
        self,
        session_id: str,
        progress_data: dict[str, Any],
        *,
        turn_id: str | None = None,
    ) -> None:
        try:
            channel_key = self._channel_key(session_id, turn_id)
            public_data = sanitize_public_payload(progress_data)
            if not isinstance(public_data, dict):
                raise TypeError("progress payload must sanitize to an object")
            with self._lock:
                self._prune_locked()
                sequence = self._sequences.get(channel_key, 0) + 1
                self._sequences[channel_key] = sequence
                public_data["sequence"] = sequence
                serialized = json.dumps(public_data, ensure_ascii=False)
                terminal = public_data.get("type") in {"complete", "error"}
                if terminal:
                    self._terminals[channel_key] = serialized
                    self._terminal_times[channel_key] = self._clock()
                subscribers = list(self.queues.get(channel_key, {}).values())
                backlog = self.backlogs.setdefault(channel_key, [])
                backlog.append(serialized)
                backlog_limit = min(self.max_events, 100)
                if len(backlog) > backlog_limit:
                    del backlog[:-backlog_limit]
                for subscriber_queue in subscribers:
                    self._put(
                        subscriber_queue,
                        serialized,
                        resync=None if terminal else self._resync(sequence),
                    )
        except Exception as exc:  # Preserve the historical fire-and-forget boundary.
            print(f"[进度推送] 失败: {exc}")

    def execution_sink(
        self,
        session_id: str,
        turn_id: str | None = None,
    ) -> ProgressBrokerSink:
        """Return a session-bound sink for formal tool ExecutionContexts."""

        validated_session = self.validate_session(session_id)
        validated_turn = self.validate_session(turn_id) if turn_id is not None else None
        return ProgressBrokerSink(self, validated_session, validated_turn)

    def clear(self, session_id: str, *, turn_id: str | None = None) -> None:
        session_id = self.validate_session(session_id)
        exact_key = self._channel_key(session_id, turn_id) if turn_id is not None else None
        with self._lock:
            keys = (
                [exact_key]
                if exact_key is not None
                else [
                    key
                    for key in set(self.backlogs) | set(self.queues)
                    if self._belongs_to_session(key, session_id)
                ]
            )
            for key in keys:
                self.backlogs.pop(key, None)
                self._terminals.pop(key, None)
                self._terminal_times.pop(key, None)
                if not self.queues.get(key):
                    self._sequences.pop(key, None)
                for subscriber_queue in self.queues.get(key, {}).values():
                    try:
                        while True:
                            subscriber_queue.get_nowait()
                    except queue.Empty:
                        pass

    def discard_inactive_turns(
        self,
        session_id: str,
        *,
        keep_turn_id: str | None = None,
    ) -> None:
        """Drop completed turn backlogs after the browser starts a newer turn."""
        session_id = self.validate_session(session_id)
        keep_key = self._channel_key(session_id, keep_turn_id) if keep_turn_id is not None else None
        with self._lock:
            for key in list(self.backlogs):
                if (
                    isinstance(key, tuple)
                    and key[0] == session_id
                    and key != keep_key
                    and not self.queues.get(key)
                ):
                    self._drop_locked(key)

    def remove(
        self,
        session_id: str,
        expected_queue: queue.Queue[str] | None = None,
        *,
        turn_id: str | None = None,
    ) -> None:
        session_id = self.validate_session(session_id)
        exact_key = self._channel_key(session_id, turn_id) if turn_id is not None else None
        with self._lock:
            if expected_queue is None:
                keys = (
                    [exact_key]
                    if exact_key is not None
                    else [
                        key
                        for key in set(self.backlogs) | set(self.queues)
                        if self._belongs_to_session(key, session_id)
                    ]
                )
                for key in keys:
                    self._drop_locked(key)
                return
            channel_key = self._channel_key(session_id, turn_id)
            subscribers = self.queues.get(channel_key)
            if subscribers:
                for subscriber_id, subscriber_queue in list(subscribers.items()):
                    if subscriber_queue is expected_queue:
                        subscribers.pop(subscriber_id, None)
                        break
                if not subscribers:
                    self.queues.pop(channel_key, None)

    def forward_engineering_event(
        self,
        session_id: str,
        progress_data: dict[str, Any],
        *,
        turn_id: str | None = None,
    ) -> None:
        """Adapt the existing engineering callback payload to the stable SSE schema."""

        progress_data = _sanitize_public_references(progress_data)
        stage = progress_data.get("stage", "")
        if stage != "llm_stream":
            print(f"[进度推送] {_progress_log_metadata(progress_data)}")
        if stage == "all_complete":
            message_type = "complete"
        elif stage == "error":
            message_type = "error"
        else:
            message_type = "progress"

        message: dict[str, Any] = {
            "type": message_type,
            "event_id": progress_data.get("event_id") or f"event_{uuid.uuid4().hex}",
            "stage": stage,
            "progress": progress_data.get("progress", 0),
            "message": progress_data.get("message", ""),
        }
        passthrough_fields = (
            "event_id",
            "timestamp",
            "generation_id",
            "run_id",
            "component_id",
            "role",
            "expert",
            "tool",
            "analysis_type",
            "thinking_type",
            "solve_status",
            "web_monitor_port",
            "web_monitor_url",
            "monitor_id",
            "scheme_index",
            "version",
            "source_version",
            "algorithm",
            "selected",
            "current_scheme",
            "total_schemes",
            "target_task",
            "token_usage",
            "task_id",
            "task_type",
            "subtype",
            "decision",
            "plot_path",
            "history_path",
            "label",
            "image_path",
            "result_image_path",
            "image_artifact_id",
            "json_path",
            "viz_type",
            "artifact_id",
            "visualization_url",
            "viewer_status",
            "retryable",
            "error_code",
            "phase",
            "display_target",
            "source_run_id",
            "workspace_update",
        )
        for field in passthrough_fields:
            if field in progress_data:
                message[field] = progress_data[field]

        if stage == "visualization_image":
            message["image_path"] = progress_data.get("image_path", "")
            message["label"] = progress_data.get("label", "")
            message["json_path"] = progress_data.get("json_path", "")
        if stage == "visualization_interactive":
            for field in (
                "artifact_id",
                "visualization_url",
                "scheme_index",
                "viz_type",
                "run_id",
            ):
                if field in progress_data:
                    message[field] = progress_data[field]
        if stage == "task_result":
            message["task"] = progress_data.get("task", "")
            message["result"] = progress_data.get("result", "")
            message["task_index"] = progress_data.get("task_index", 0)
            message["total_tasks"] = progress_data.get("total_tasks", 0)
            message["phase"] = progress_data.get("phase", "completed")
            if progress_data.get("image_path"):
                message["image_path"] = progress_data["image_path"]
            if progress_data.get("json_path"):
                message["json_path"] = progress_data["json_path"]
        if stage in {"optimization_scheme_complete", "optimization_batch_selected"}:
            for field, default in (
                ("task", ""),
                ("result", ""),
                ("task_id", ""),
                ("scheme_index", 1),
                ("version", ""),
                ("current_scheme", 1),
                ("total_schemes", 1),
            ):
                message[field] = progress_data.get(field, default)
            if progress_data.get("plot_path"):
                message["plot_path"] = progress_data["plot_path"]
            if progress_data.get("history_path"):
                message["history_path"] = progress_data["history_path"]
        if stage == "llm_stream":
            message["token"] = progress_data.get("token", "")
        if stage == "simulation_start":
            message["target_task"] = progress_data.get("target_task", "cfd_visualization")
        if stage == "simulation_complete" and "status" in progress_data:
            message["status"] = progress_data["status"]
        if stage == "characteristic_progress":
            for field, default in (
                ("event", ""),
                ("scheme_index", 1),
                ("planned_speeds", []),
                ("speed_index", 0),
                ("total_speeds", 0),
                ("max_case_budget", 0),
                ("speed_fraction", 1.0),
                ("rpm", 0),
                ("pressure", 0),
                ("direction", ""),
                ("completed_cases", 0),
                ("actual_points", 0),
                ("cache_hits", 0),
                ("num_points", 0),
                ("stop_reason", ""),
                ("successful_lines", 0),
                ("failed_lines", 0),
                ("partial_lines", 0),
                ("cancelled_lines", 0),
                ("status", ""),
            ):
                message[field] = progress_data.get(field, default)
        if stage == "agent_status":
            for field, default in (
                ("from_agent", ""),
                ("to_agent", ""),
                ("action", ""),
                ("task_queue", []),
                ("current_task_index", 0),
                ("task_subtypes", {}),
                ("active_agent", ""),
            ):
                message[field] = progress_data.get(field, default)
        self.publish(session_id, message, turn_id=turn_id)


def _sanitize_public_references(progress_data: Mapping[str, Any]) -> dict[str, Any]:
    sanitized = sanitize_public_payload(progress_data)
    if not isinstance(sanitized, dict):
        raise TypeError("progress payload must sanitize to an object")
    return sanitized


def _progress_log_metadata(progress_data: Mapping[str, Any]) -> dict[str, Any]:
    stage = str(progress_data.get("stage") or "")[:64]
    progress = progress_data.get("progress", 0)
    if not isinstance(progress, (int, float)) or isinstance(progress, bool):
        progress = 0
    fields = sorted(str(key)[:64] for key in progress_data)[:32]
    return {"stage": stage, "progress": progress, "fields": fields}


__all__ = ["ProgressBroker", "ProgressBrokerSink"]
