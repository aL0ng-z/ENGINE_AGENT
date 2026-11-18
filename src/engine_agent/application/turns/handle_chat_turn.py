"""Handle one chat turn: lease, acceptance, workflow, and terminal persistence.

The use case owns the turn lifecycle but knows nothing about Flask, LangGraph, or
the Web transport.  Every external mechanism is injected through an application
port; the Web layer adapts the concrete session/checkpoint/progress/runner
services to those ports.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from copy import deepcopy
import traceback
from typing import Any

from ..ports.clock import Clock
from ..ports.execution_lease import ExecutionLease
from ..ports.id_generator import IdGenerator
from ..ports.progress_publisher import ProgressPublisher
from ..ports.request_execution_scope import RequestExecutionScope
from ..ports.session_repository import (
    CachedStateStore,
    SessionRegistry,
    TurnRepository,
)
from ..ports.workflow_runner import WorkflowDetached, WorkflowRunner
from .commands import ChatTurnCommand
from .responses import (
    ChatTurnResponse,
    ChatTurnKind,
    busy,
    conflict,
)


class HandleChatTurn:
    """Orchestrate the accepted/running/waiting/terminal lifecycle of one turn."""

    def __init__(
        self,
        *,
        lease: ExecutionLease,
        registry: SessionRegistry,
        repository: TurnRepository,
        cached_state: CachedStateStore,
        progress: ProgressPublisher,
        scope: RequestExecutionScope,
        runner: WorkflowRunner,
        clock: Clock,
        ids: IdGenerator,
        graph_recursion_limit: int,
        settings: Any,
        build_state: Callable[..., Any],
        resolve_component: Callable[..., str],
        attach_workspace: Callable[[dict[str, Any]], dict[str, Any]],
        extract_final: Callable[[Any], str],
        stamp_messages: Callable[[Any, int, str], None],
        restore_memory: Callable[[Any, Any], Any],
        log_response: Callable[..., None],
        make_presentation_sink: Callable[[str, str], Any],
        sanitize_payload: Callable[[Any], Any],
        public_artifact_url_or_none: Callable[[Any], Any],
        sanitize_visualization_schemes: Callable[[Any], Any],
        merge_native_result: Callable[..., Any] | None = None,
    ) -> None:
        self._lease = lease
        self._registry = registry
        self._repository = repository
        self._cached_state = cached_state
        self._progress = progress
        self._scope = scope
        self._runner = runner
        self._clock = clock
        self._ids = ids
        self._graph_recursion_limit = graph_recursion_limit
        self._settings = settings
        self._build_state = build_state
        self._resolve_component = resolve_component
        self._attach_workspace = attach_workspace
        self._extract_final = extract_final
        self._stamp_messages = stamp_messages
        self._restore_memory = restore_memory
        self._log_response = log_response
        self._make_presentation_sink = make_presentation_sink
        self._sanitize_payload = sanitize_payload
        self._public_artifact_url_or_none = public_artifact_url_or_none
        self._sanitize_visualization_schemes = sanitize_visualization_schemes
        self._merge_native_result = merge_native_result

    def execute(self, command: ChatTurnCommand, *, workflow: Any, resume_pending: bool = False) -> ChatTurnResponse:
        if not self._lease.acquire(command.session_id):
            return busy()
        return self._execute_turn(command, workflow, resume_pending=resume_pending)

    def _execute_turn(
        self,
        command: ChatTurnCommand,
        workflow: Any,
        *,
        resume_pending: bool,
    ) -> ChatTurnResponse:
        session_id = command.session_id
        turn_id = command.turn_id or self._ids.new_turn_id()
        user_message = command.user_message
        language = command.language
        workspace_component_id = command.workspace_component_id
        planning_mode = command.planning_mode

        repository = self._repository
        memory_token = None
        workflow_state: Any = None
        memory: Any = None
        history_start = 0
        execution_id = self._ids.new_execution_id("agent")
        revision_tracker = self._repository.new_revision_tracker()
        try:
            memory_token = self._registry.activate(session_id)
            memory = self._registry.get(session_id)
            full_access_mode = bool(memory.current_state.get("full_access_mode", False))
            existing_turn = repository.get_turn(turn_id)
            if existing_turn is not None and not resume_pending:
                return conflict(turn_id)
            history_start = len(memory.conversation_history)
            checkpoint = repository.get_checkpoint(session_id)
            discard_checkpoint = getattr(workflow, "discard_checkpoint", None)
            if (
                checkpoint is not None
                and checkpoint["stage"] == "terminal"
                and (checkpoint.get("state") or {}).get("workflow_status") == "stopped"
                and discard_checkpoint is not None
                and not discard_checkpoint(session_id)
            ):
                raise RuntimeError("未能清理已取消轮次的执行位置，请重试")
            revision_tracker = self._repository.new_revision_tracker(
                int(checkpoint["revision"]) if checkpoint is not None else 0
            )
            cached = self._cached_state.get_or_create_state(session_id).get("state")
            previous_state = checkpoint.get("state") if checkpoint is not None else cached
            if getattr(workflow, "native_checkpointing", False):
                with memory._lock:
                    previous_state = deepcopy(memory.current_state)
            previous_component_id = (
                str(previous_state.get("component_id") or "compressor")
                if isinstance(previous_state, Mapping)
                else str(memory.current_state.get("component_id") or "compressor")
            )
            component_id = self._resolve_component(
                user_message,
                workspace_component_id=workspace_component_id,
                previous_component_id=previous_component_id,
                previous_state=previous_state,
            )
            workflow_state = self._build_state(
                user_message,
                language,
                previous_state,
                component_id=component_id,
                workspace_component_id=workspace_component_id,
                session_id=session_id,
                turn_id=turn_id,
                execution_id=execution_id,
                planning_mode=planning_mode,
                full_access_mode=full_access_mode,
                checkpoint_stage=(str(checkpoint.get("stage")) if checkpoint is not None else None),
            )
            if resume_pending:
                if (not existing_turn or existing_turn["status"] not in {"accepted", "running"}
                        or not checkpoint or checkpoint["stage"] != "accepted"
                        or checkpoint["state"].get("turn_id") != turn_id):
                    return conflict(turn_id)
                workflow_state = deepcopy(checkpoint["state"])
                execution_id = workflow_state["execution_id"]
            else:
                memory_before_acceptance = memory.snapshot()
                memory.add_user_message(user_message, turn_id=turn_id)
                try:
                    accepted_expected = revision_tracker.expected()
                    with repository.unit_of_work() as uow:
                        uow.save_memory(session_id, memory)
                        uow.begin_turn(session_id, turn_id, status="accepted")
                        accepted_revision = uow.save_checkpoint(
                            session_id,
                            workflow_state,
                            "accepted",
                            expected_revision=accepted_expected,
                        )
                    self._repository.advance_checkpoint_revision(
                        revision_tracker,
                        expected=accepted_expected,
                        saved_revision=accepted_revision,
                    )
                except Exception:
                    self._registry.set(
                        self._restore_memory(memory, memory_before_acceptance),
                        session_id,
                    )
                    memory = None
                    workflow_state = None
                    raise

            self._progress.discard_inactive_turns(session_id, keep_turn_id=turn_id)
            self._progress.clear(session_id, turn_id=turn_id)
            self._progress.publish(
                session_id,
                {
                    "type": "progress",
                    "stage": "init",
                    "progress": 1,
                    "message": "开始处理请求...",
                    "component_id": component_id,
                },
                turn_id=turn_id,
            )
            presentation_sink = self._make_presentation_sink(session_id, turn_id)
            execution_metadata = {
                "settings": self._settings,
                "resume_pending": resume_pending,
            }
            if not getattr(workflow, "native_checkpointing", False):
                execution_metadata["checkpoint_callback"] = (
                    self._repository.build_checkpoint_callback(
                        session_id=session_id,
                        turn_id=turn_id,
                        execution_id=execution_id,
                        revision_tracker=revision_tracker,
                    )
                )
            if presentation_sink is not None:
                execution_metadata["presentation_sink"] = presentation_sink

            repository.update_turn(turn_id, status="running")

            def _persist_node_snapshot() -> None:
                """持久化最近成功节点的 Memory 快照（含当前轮未完成写入）。"""
                self._stamp_messages(memory, history_start, turn_id)
                with repository.unit_of_work() as uow:
                    uow.save_memory(session_id, memory)

            with self._scope.bind(
                session_id=session_id,
                execution_id=execution_id,
                turn_id=turn_id,
                progress_sink=self._progress.execution_sink(session_id, turn_id),
                metadata=execution_metadata,
            ):
                run_result = self._runner.run(
                    workflow,
                    workflow_state,
                    memory=memory,
                    persist_memory=_persist_node_snapshot,
                    recursion_limit=self._graph_recursion_limit,
                    revision_tracker=revision_tracker,
                )
            if run_result.failed:
                # 节点异常：恢复到最近成功节点的 state 与 Memory 快照。
                recovery_state = run_result.recovery_state
                if recovery_state is not None:
                    workflow_state = deepcopy(dict(recovery_state))
                    self._cached_state.get_or_create_state(session_id)["state"] = deepcopy(
                        workflow_state
                    )
                    if self._merge_native_result is not None and getattr(
                        workflow, "native_checkpointing", False
                    ):
                        with memory._lock:
                            self._merge_native_result(
                                memory.current_state, workflow_state, baseline=previous_state
                            )
                    elif run_result.recovery_memory is not None:
                        memory = self._restore_memory(
                            memory,
                            run_result.recovery_memory,
                        )
                        self._registry.set(memory, session_id)
                raise (
                    run_result.error
                    if run_result.error is not None
                    else RuntimeError(f"工作流在节点 {run_result.node_count + 1} 执行失败")
                )

            final_state = self._attach_workspace(dict(run_result.state))
            final_state["full_access_mode"] = full_access_mode
            workflow_state = final_state
            self._cached_state.get_or_create_state(session_id)["state"] = dict(final_state)
            self._stamp_messages(memory, history_start, turn_id)
            for item in final_state.get("_component_intermediate_results") or []:
                if not isinstance(item, Mapping):
                    continue
                intermediate_message = item.get("result")
                if not isinstance(intermediate_message, str) or not intermediate_message.strip():
                    continue
                if any(
                    history_item.get("role") == "assistant"
                    and history_item.get("content") == intermediate_message
                    and history_item.get("turn_id") == turn_id
                    for history_item in memory.conversation_history[history_start:]
                ):
                    continue
                memory.add_assistant_message(intermediate_message, turn_id=turn_id)
            if self._merge_native_result is not None and getattr(
                workflow, "native_checkpointing", False
            ):
                with memory._lock:
                    self._merge_native_result(
                        memory.current_state, final_state, baseline=previous_state
                    )
                    memory.current_state.update(
                        planning_mode=final_state.get("planning_mode", planning_mode),
                        workspace_component_id=workspace_component_id,
                    )
            else:
                if final_state.get("design_params"):
                    memory.current_state["design_params"] = final_state["design_params"]
                memory.current_state["component_id"] = final_state.get("component_id", component_id)
                memory.current_state["planning_mode"] = final_state.get(
                    "planning_mode", planning_mode
                )
                memory.current_state["component_state"] = deepcopy(
                    final_state.get("component_state") or {}
                )
                memory.current_state["component_workspaces"] = deepcopy(
                    final_state.get("component_workspaces") or {}
                )
                if final_state.get("active_design_ref"):
                    memory.current_state["active_design_ref"] = final_state["active_design_ref"]
                memory.current_state["selected_scheme_indices"] = final_state.get(
                    "selected_scheme_indices", []
                )
                memory.current_state["performance_by_scheme"] = final_state.get(
                    "performance_by_scheme", {}
                )

            if final_state.get("waiting_for_user"):
                assistant_message = final_state.get("user_question", "请提供更多信息")
                if not any(
                    item.get("role") == "assistant"
                    and item.get("content") == assistant_message
                    and item.get("turn_id") == turn_id
                    for item in memory.conversation_history[history_start:]
                ):
                    memory.add_assistant_message(assistant_message, turn_id=turn_id)
                waiting_expected = revision_tracker.expected()
                with repository.unit_of_work() as uow:
                    uow.save_memory(session_id, memory)
                    waiting_revision = uow.save_checkpoint(
                        session_id,
                        final_state,
                        "waiting",
                        expected_revision=waiting_expected,
                    )
                    uow.update_turn(
                        turn_id,
                        status="waiting",
                        intent=final_state.get("intent"),
                    )
                self._repository.advance_checkpoint_revision(
                    revision_tracker,
                    expected=waiting_expected,
                    saved_revision=waiting_revision,
                )
                self._log_response(
                    turn_id=turn_id,
                    assistant_message=assistant_message,
                    workflow_status="waiting_for_user",
                )
                response_data = {
                    "message": assistant_message,
                    "component_id": final_state.get("component_id", component_id),
                    "planning_mode": final_state.get("planning_mode", planning_mode),
                    "full_access_mode": bool(final_state.get("full_access_mode", False)),
                    "requires_user_input": True,
                    "type": "question",
                    "intent": final_state.get("intent", "unknown"),
                    "pending_agent": final_state.get("pending_agent"),
                    "timestamp": self._clock.now(),
                    "turn_id": turn_id,
                    "workflow_status": "waiting_for_user",
                    "collaboration_log": final_state.get("collaboration_log", []),
                }
                response_data = self._sanitize_payload(response_data)
                self._progress.publish(
                    session_id,
                    {
                        "type": "complete",
                        "stage": "waiting_for_user",
                        "progress": 100,
                        "message": assistant_message,
                    },
                    turn_id=turn_id,
                )
                return ChatTurnResponse(ChatTurnKind.WAITING_FOR_USER, response_data)

            final_error = final_state.get("error_message")
            workflow_status = (
                "failed"
                if final_error
                else (
                    final_state["workflow_status"]
                    if final_state.get("workflow_status") in {"partial", "stopped"}
                    else "completed"
                )
            )
            issues = final_state.get("issues") or []
            assistant_message = self._extract_final(final_state)
            if not any(
                item.get("role") == "assistant"
                and item.get("content") == assistant_message
                and item.get("turn_id") == turn_id
                for item in memory.conversation_history[history_start:]
            ):
                memory.add_assistant_message(assistant_message, turn_id=turn_id)
            terminal_status = "succeeded" if workflow_status == "completed" else workflow_status
            terminal_expected = revision_tracker.expected()
            with repository.unit_of_work() as uow:
                uow.save_memory(session_id, memory)
                terminal_revision = uow.save_checkpoint(
                    session_id,
                    final_state,
                    "terminal",
                    expected_revision=terminal_expected,
                )
                uow.update_turn(
                    turn_id,
                    status=terminal_status,
                    intent=final_state.get("intent"),
                    error=final_error,
                )
            self._repository.advance_checkpoint_revision(
                revision_tracker,
                expected=terminal_expected,
                saved_revision=terminal_revision,
            )
            if workflow_status == "stopped" and getattr(workflow, "native_checkpointing", False):
                workflow.cancel(session_id)
            self._log_response(
                turn_id=turn_id,
                assistant_message=assistant_message,
                workflow_status=workflow_status,
            )
            token_summary = (
                memory.get_token_summary() if hasattr(memory, "get_token_summary") else {}
            )
            response_data = {
                "message": assistant_message,
                "component_id": final_state.get("component_id", component_id),
                "planning_mode": final_state.get("planning_mode", planning_mode),
                "full_access_mode": bool(final_state.get("full_access_mode", False)),
                "component_state": final_state.get("component_state"),
                "requires_user_input": False,
                "type": "error" if final_error else "response",
                "intent": final_state.get("intent", "unknown"),
                "design_params": final_state.get("design_params"),
                "active_design_ref": final_state.get("active_design_ref"),
                "selected_scheme_indices": final_state.get("selected_scheme_indices", []),
                "performance_by_scheme": final_state.get("performance_by_scheme", {}),
                "evaluation_results": final_state.get("evaluation_results"),
                "visualization_path": self._public_artifact_url_or_none(
                    final_state.get("visualization_path")
                ),
                "visualization_json_path": self._public_artifact_url_or_none(
                    final_state.get("visualization_json_path")
                ),
                "visualization_all_schemes": self._sanitize_visualization_schemes(
                    final_state.get("_visualization_all_schemes")
                ),
                "collaboration_log": final_state.get("collaboration_log", []),
                "agent_messages": final_state.get("agent_messages", []),
                "error": final_error,
                "timestamp": self._clock.now(),
                "turn_id": turn_id,
                "workflow_status": workflow_status,
                "issues": issues,
                "token_usage": token_summary,
            }
            response_data = self._sanitize_payload(response_data)
            self._progress.publish(
                session_id,
                {
                    "type": "error" if final_error else "complete",
                    "stage": (
                        "error"
                        if final_error
                        else "stopped" if workflow_status == "stopped" else "all_complete"
                    ),
                    "progress": 0 if final_error else 100,
                    "message": final_error
                    or (
                        "已取消任务的后续步骤。"
                        if workflow_status == "stopped"
                        else "任务部分完成" if workflow_status == "partial" else "任务已完成"
                    ),
                    "workflow_status": workflow_status,
                    "issues": issues,
                    "token_usage": token_summary,
                },
                turn_id=turn_id,
            )
            return ChatTurnResponse(
                (
                    ChatTurnKind.WORKFLOW_FAILED
                    if final_error
                    else (
                        ChatTurnKind.PARTIAL
                        if workflow_status == "partial"
                        else ChatTurnKind.COMPLETED
                    )
                ),
                response_data,
            )
        except WorkflowDetached:
            return ChatTurnResponse(ChatTurnKind.UNCONFIGURED, {
                "type": "detached", "turn_id": turn_id, "message": "Web 将在重启后继续接收工程结果"
            })
        except Exception as exc:
            traceback.print_exc()
            if memory is not None and workflow_state is not None:
                try:
                    self._stamp_messages(memory, history_start, turn_id)
                    failed_expected = revision_tracker.expected()
                    with repository.unit_of_work() as uow:
                        uow.save_memory(session_id, memory)
                        failed_revision = uow.save_checkpoint(
                            session_id,
                            workflow_state,
                            "terminal",
                            expected_revision=failed_expected,
                        )
                        uow.update_turn(
                            turn_id,
                            status="failed",
                            error={"type": type(exc).__name__, "message": str(exc)},
                        )
                    self._repository.advance_checkpoint_revision(
                        revision_tracker,
                        expected=failed_expected,
                        saved_revision=failed_revision,
                    )
                except Exception:
                    traceback.print_exc()
                    try:
                        repository.update_turn(
                            turn_id,
                            status="failed",
                            error={
                                "type": type(exc).__name__,
                                "message": str(exc),
                            },
                        )
                    except Exception:
                        traceback.print_exc()
            self._progress.publish(
                session_id,
                {
                    "type": "error",
                    "stage": "error",
                    "progress": 0,
                    "message": f"错误: {str(exc)}",
                },
                turn_id=turn_id,
            )
            payload = self._sanitize_payload(
                {
                    "error": f"处理请求时出错: {str(exc)}",
                    "type": "error",
                    "turn_id": turn_id,
                }
            )
            return ChatTurnResponse(ChatTurnKind.INTERNAL_FAILURE, payload)
        finally:
            if memory_token is not None:
                self._registry.deactivate(memory_token)
            self._lease.release()
